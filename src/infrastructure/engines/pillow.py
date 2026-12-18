"""Pillow 引擎适配器：图片转换。

把 Pillow 的函数调用统一成 Engine 协议的 run()。
两个易被忽略但用户一眼能看出来的细节在这里收口：
- EXIF 方向：手机竖拍照片带 Orientation 标记，不转正就会躺倒；
- 动图：GIF/WebP 多帧，直接 save 只留第一帧，需要 save_all 逐帧写出。
"""
from __future__ import annotations

from pathlib import Path

from domain.model import Job, Result

# 支持多帧保存的目标格式
_ANIMATED_TARGETS = ("gif", "webp")
# 可以携带 EXIF 的目标格式
_EXIF_TARGETS = ("jpg", "jpeg", "webp", "tiff")
# 需要 pillow-heif 注册读写器的格式
_HEIF_EXTS = ("heic", "heif", "avif")
_heif_ready: bool | None = None


def heif_available() -> bool:
    """pillow-heif 是否可用（HEIC/AVIF 依赖它，属于可选依赖）。"""
    global _heif_ready
    if _heif_ready is None:
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
            _heif_ready = True
        except Exception:
            _heif_ready = False
    return _heif_ready


class PillowEngine:
    """图片引擎：依赖 Pillow，但领域层不知道。"""

    def available(self) -> bool:
        try:
            import PIL  # noqa: F401
            return True
        except ImportError:
            return False

    def run(self, job: Job, preset: dict, output: object) -> Result:
        """执行图片转换。output 为已规划好的输出路径（避免领域层碰存储）。"""
        try:
            from PIL import Image, ImageOps, ImageSequence
        except ImportError:
            return Result.failure("Pillow 未安装")

        src = job.primary_source
        target_ext = job.target_format.ext.lower()
        quality = preset.get("quality", 85)

        max_edge, edge_err = self._parse_max_edge(preset.get("max_edge"))
        if edge_err:
            return Result.failure(edge_err)

        if target_ext == "pdf":
            return self._save_pdf(job, output)

        if target_ext in _HEIF_EXTS and not heif_available():
            return Result.failure(
                "HEIC/AVIF 需要 pillow-heif：pip install pillow-heif 后重试。"
            )
        if src.suffix.lower().lstrip(".") in _HEIF_EXTS and not heif_available():
            return Result.failure(
                "读取 HEIC/AVIF 需要 pillow-heif：pip install pillow-heif 后重试。"
            )

        try:
            with Image.open(src) as opened:
                # 1) 动图：多帧且目标支持动画时逐帧写出（必须在 exif_transpose 之前判断，
                #    transpose 返回的是当前帧的副本，会把 n_frames 丢掉）
                frames = getattr(opened, "n_frames", 1) or 1
                if frames > 1 and target_ext in _ANIMATED_TARGETS:
                    return self._save_animated(
                        opened, ImageSequence, output, target_ext, quality, max_edge
                    )

                # 2) EXIF 方向转正（手机竖拍照片不处理会躺倒）
                try:
                    img = ImageOps.exif_transpose(opened) or opened
                except Exception:
                    img = opened

                # 2.5) 指定长边时等比缩放（小图不放大，避免插值糊化）
                img = self._resize_long_edge(img, max_edge)

                # 2.6) ICO 图标：居中放进透明正方形画布，再写多尺寸
                if target_ext == "ico":
                    return self._save_ico(img, output)

                # 3) 单帧：透明底转 JPEG / PCX / PPM / PGM 需要铺白底
                if target_ext in ("jpg", "jpeg", "pcx", "ppm", "pgm") and img.mode in ("RGBA", "P", "LA"):
                    background = Image.new("RGB", img.size, (255, 255, 255))
                    if img.mode == "P":
                        img = img.convert("RGBA")
                    mask = img.getchannel("A") if "A" in img.getbands() else None
                    background.paste(img, mask=mask)
                    img = background
                elif img.mode == "P" and target_ext != "gif":
                    img = img.convert("RGB")

                # PGM 只接受灰度；PPM 写 RGB 三通道
                if target_ext == "pgm" and img.mode != "L":
                    img = img.convert("L")

                save_kwargs: dict = {}
                if target_ext in ("webp", "jpg", "jpeg", "heic", "heif", "avif"):
                    save_kwargs["quality"] = quality
                if target_ext in ("jpg", "jpeg"):
                    save_kwargs["optimize"] = True

                # GIF 需要调色板
                if target_ext == "gif" and img.mode not in ("P", "L"):
                    img = img.convert("P", palette=Image.ADAPTIVE)

                # 4) 保留 EXIF（方向已转正，把标记复位成 1，避免二次旋转）
                exif_bytes = self._exif_bytes(img, target_ext)
                if exif_bytes:
                    save_kwargs["exif"] = exif_bytes

                img.save(output, **save_kwargs)
        except Exception as exc:
            return Result.failure(f"Pillow 转换出错：{exc}")

        return Result.success(output)

    # ------------------------------------------------------------------ 内部
    @staticmethod
    def _save_ico(img, output: object) -> Result:
        """写 ICO：透明正方形画布居中，包含 16/32/48/256 中不超过原图的尺寸。"""
        from PIL import Image

        rgba = img.convert("RGBA")
        side = max(rgba.size)
        canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        canvas.paste(rgba, ((side - rgba.width) // 2, (side - rgba.height) // 2), rgba)
        try:
            sizes = [(s, s) for s in (16, 32, 48, 256) if s <= side]
            if not sizes:
                sizes = [(max(1, side), max(1, side))]
            canvas.save(output, format="ICO", sizes=sizes)
        finally:
            canvas.close()
            if rgba is not img:
                rgba.close()
        return Result.success(output)

    @staticmethod
    def _parse_max_edge(raw) -> tuple[int | None, str | None]:
        """解析「长边像素」：留空表示不缩放，范围 16–10000。"""
        if raw in (None, ""):
            return None, None
        try:
            value = int(float(raw))
        except (TypeError, ValueError):
            return None, "长边像素必须是数字（例如 1920）。"
        if not 16 <= value <= 10000:
            return None, "长边像素需在 16–10000 之间。"
        return value, None

    @staticmethod
    def _resize_long_edge(img, max_edge: int | None):
        """按长边等比缩放；原图比目标还小则原样返回。"""
        if not max_edge:
            return img
        from PIL import Image

        width, height = img.size
        longest = max(width, height)
        if longest <= max_edge:
            return img
        ratio = max_edge / longest
        size = (max(1, round(width * ratio)), max(1, round(height * ratio)))
        return img.resize(size, Image.LANCZOS)

    @staticmethod
    def _save_pdf(job: Job, output: object) -> Result:
        """一张或多张图片合成 PDF：按 150 DPI 落页，透明区域铺白底。"""
        from PIL import Image, ImageOps

        sources = list(getattr(job, "sources", None) or [job.primary_source])
        if any(Path(p).suffix.lower().lstrip(".") in _HEIF_EXTS for p in sources):
            if not heif_available():
                return Result.failure(
                    "读取 HEIC/AVIF 需要 pillow-heif：pip install pillow-heif 后重试。"
                )
        pages = []
        try:
            for path in sources:
                with Image.open(path) as opened:
                    try:
                        img = ImageOps.exif_transpose(opened) or opened
                    except Exception:
                        img = opened
                    if img.mode in ("RGBA", "P", "LA"):
                        background = Image.new("RGB", img.size, (255, 255, 255))
                        if img.mode == "P":
                            img = img.convert("RGBA")
                        mask = img.getchannel("A") if "A" in img.getbands() else None
                        background.paste(img, mask=mask)
                        img = background
                    elif img.mode not in ("RGB", "L"):
                        img = img.convert("RGB")
                    pages.append(img.copy())
        except Exception as exc:
            return Result.failure(f"读取图片失败：{exc}")

        if not pages:
            return Result.failure("没有可写入 PDF 的图片。")

        try:
            pages[0].save(output, "PDF", save_all=True, append_images=pages[1:],
                          resolution=150)
        except Exception as exc:
            return Result.failure(f"生成 PDF 失败：{exc}")
        finally:
            for page in pages:
                page.close()
        return Result.success(output)

    @staticmethod
    def _save_animated(img, ImageSequence, output, target_ext: str,
                       quality: int, max_edge: int | None = None) -> Result:
        """多帧写出：GIF 用调色板，WebP 用 RGB(A)；保留帧间隔与循环次数。"""
        from PIL import Image

        frames = []
        for frame in ImageSequence.Iterator(img):
            frame = PillowEngine._resize_long_edge(frame, max_edge)
            if target_ext == "gif":
                frames.append(frame.convert("P", palette=Image.ADAPTIVE)
                              if frame.mode not in ("P", "L") else frame.copy())
            else:
                frames.append(frame.convert("RGBA") if "A" in frame.getbands()
                              else frame.convert("RGB"))

        duration = img.info.get("duration", 100) or 100
        save_kwargs: dict = {
            "save_all": True,
            "append_images": frames[1:],
            "duration": duration,
            "loop": img.info.get("loop", 0),
        }
        if target_ext == "webp":
            save_kwargs["quality"] = quality
        frames[0].save(output, **save_kwargs)
        return Result.success(output)

    @staticmethod
    def _exif_bytes(img, target_ext: str) -> bytes | None:
        """取出 EXIF 并复位方向标记；不支持 EXIF 的目标返回 None。"""
        if target_ext not in _EXIF_TARGETS:
            return None
        try:
            exif = img.getexif()
            if not exif:
                return None
            exif[274] = 1  # Orientation = 正常
            return exif.tobytes()
        except Exception:
            return None

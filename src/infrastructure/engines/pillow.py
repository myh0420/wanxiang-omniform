"""Pillow 引擎适配器：图片转换。

把 Pillow 的函数调用统一成 Engine 协议的 run()。
两个易被忽略但用户一眼能看出来的细节在这里收口：
- EXIF 方向：手机竖拍照片带 Orientation 标记，不转正就会躺倒；
- 动图：GIF/WebP 多帧，直接 save 只留第一帧，需要 save_all 逐帧写出。
"""
from __future__ import annotations

import json
import re
import shutil
from contextlib import ExitStack
from pathlib import Path

from domain.model import Job, Result

# 支持多帧保存的目标格式
_ANIMATED_TARGETS = ("gif", "webp")
# 可以携带 EXIF 的目标格式
_EXIF_TARGETS = ("jpg", "jpeg", "webp", "tiff", "jxl")
# 需要专用读写器的高动态范围图片
# 目标体积（target_kb）支持的目标：能调质量或能减色/缩边的位图格式
_SIZE_TARGETS = {"jpg", "jpeg", "webp", "png", "avif", "heic", "jxl"}
_SIZE_FORMATS = {
    "jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "webp": "WEBP",
    "avif": "AVIF", "heic": "HEIF", "jxl": "JXL",
}

_HDR_EXTS = ("exr", "hdr")
# 需要 pillow-heif 注册读写器的格式
_HEIF_EXTS = ("heic", "heif", "avif")
_heif_ready: bool | None = None
_jxl_ready: bool | None = None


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


def jxl_available() -> bool:
    """pillow-jxl-plugin 是否可用（JXL 依赖它，属于可选依赖）。"""
    global _jxl_ready
    if _jxl_ready is None:
        try:
            from .jxl import available

            _jxl_ready = available()
        except Exception:
            _jxl_ready = False
    return _jxl_ready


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
        src_ext = src.suffix.lower().lstrip(".")
        quality = preset.get("quality", 85)

        max_edge, edge_err = self._parse_max_edge(preset.get("max_edge"))
        if edge_err:
            return Result.failure(edge_err)

        target_kb, target_err = self._parse_target_kb(preset.get("target_kb"))
        if target_err:
            return Result.failure(target_err)
        if target_kb and target_ext not in _SIZE_TARGETS:
            return Result.failure(
                "目标体积只对 jpg / jpeg / webp / png / avif / heic / jxl 有效，"
                f"当前目标 {target_ext}。"
            )

        if target_ext in _HDR_EXTS or src_ext in _HDR_EXTS:
            from .hdr import available as hdr_available

            for ext in (target_ext, src_ext):
                if ext in _HDR_EXTS and not hdr_available(ext):
                    label = "OpenEXR" if ext == "exr" else "OpenCV"
                    return Result.failure(
                        f"{ext.upper()} 需要 {label}：请安装完整依赖后重试。"
                    )

        # 同格式 HDR/EXR 且不缩放时直接复制：重新编码会把高动态范围压成 8 位。
        if src_ext == target_ext and src_ext in _HDR_EXTS and not max_edge:
            try:
                shutil.copyfile(src, output)
            except OSError as exc:
                return Result.failure(f"复制 {src_ext.upper()} 失败：{exc}")
            return Result.success(output)

        if target_ext == "pdf":
            return self._save_pdf(job, output)
        if target_ext == "image-grid":
            return self._grid(job, output, preset)
        if target_ext == "image-ocr":
            return self._ocr_image(job, output, preset)
        if target_ext == "psd-layers":
            return self._save_psd_layers(job, src, Path(output))

        if target_ext in _HEIF_EXTS and not heif_available():
            return Result.failure(
                "HEIC/AVIF 需要 pillow-heif：pip install pillow-heif 后重试。"
            )
        if src.suffix.lower().lstrip(".") in _HEIF_EXTS and not heif_available():
            return Result.failure(
                "读取 HEIC/AVIF 需要 pillow-heif：pip install pillow-heif 后重试。"
            )
        if target_ext == "jxl" and not jxl_available():
            from .jxl import hint

            return Result.failure(hint())
        if src.suffix.lower().lstrip(".") == "jxl" and not jxl_available():
            from .jxl import hint

            return Result.failure(hint())

        try:
            with ExitStack() as stack:
                if src_ext in _HDR_EXTS:
                    from .hdr import load_image

                    try:
                        img = load_image(src)
                    except Exception as exc:
                        return Result.failure(f"{src_ext.upper()} 读取失败：{exc}")
                    stack.callback(img.close)
                else:
                    opened = stack.enter_context(Image.open(src))
                    # 1) 动图：多帧且目标支持动画时逐帧写出（必须在 exif_transpose 之前判断，
                    #    transpose 返回的是当前帧的副本，会把 n_frames 丢掉）
                    frames = getattr(opened, "n_frames", 1) or 1
                    if frames > 1 and target_ext in _ANIMATED_TARGETS:
                        if target_kb:
                            return Result.failure(
                                "动图（GIF / 动态 WebP）不支持目标体积："
                                "压小会丢帧，请先转静态图或逐帧处理。"
                            )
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

                # 2.55) HDR / EXR 目标：转换器自己写，不走 Pillow
                if target_ext in _HDR_EXTS:
                    from .hdr import save_image

                    try:
                        save_image(img, output, target_ext)
                    except Exception as exc:
                        return Result.failure(f"{target_ext.upper()} 写出失败：{exc}")
                    return Result.success(output)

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

                # JPEG XL 只接受 RGB/RGBA/L/LA/I;16/F，CMYK 等先转普通模式
                if target_ext == "jxl" and img.mode not in (
                    "RGB", "RGBA", "L", "LA", "I;16", "F"
                ):
                    img = img.convert("RGBA" if "A" in img.getbands() else "RGB")

                save_kwargs: dict = {}
                if target_ext in ("webp", "jpg", "jpeg", "heic", "heif", "avif", "jxl"):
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

                if target_kb:
                    return self._save_under_target(
                        img, output, target_ext, quality, save_kwargs, target_kb
                    )
                img.save(output, **save_kwargs)
        except Exception as exc:
            return Result.failure(f"Pillow 转换出错：{exc}")

        return Result.success(output)

    # ------------------------------------------------------------------ 内部
    @staticmethod
    def _parse_target_kb(raw) -> tuple[int | None, str | None]:
        """目标体积：6 KB - 200 MB。小于 6 KB 连 JPEG 文件头都塞不下。"""
        if raw in (None, ""):
            return None, None
        try:
            value = int(str(raw).strip())
        except ValueError:
            return None, f"目标体积必须是整数（KB），当前：{raw}"
        if value < 6 or value > 204800:
            return None, "目标体积需在 6-204800 KB 之间。"
        return value, None

    def _save_under_target(self, img, output, target_ext: str, quality: int,
                           save_kwargs: dict, target_kb: int) -> Result:
        """把图片压进目标体积：先降质量，质量到底再缩边。

        每次尝试都写进内存，只有达标的那一次才落盘，不留半成品。
        """
        import io

        from PIL import Image

        limit = target_kb * 1024
        base = {k: v for k, v in save_kwargs.items() if k != "quality"}
        fmt = _SIZE_FORMATS[target_ext]
        lossy = target_ext not in ("png",)
        scales = (1.0, 0.85, 0.72, 0.6, 0.5, 0.42, 0.35, 0.28, 0.22)
        ladder = ([min(99, max(30, int(quality))), 80, 70, 60, 50, 40, 30]
                  if lossy else [None])
        palettes = [256, 192, 128, 96, 64, 48, 32, 16]
        best: tuple[int, int, int | None, float, tuple[int, int]] | None = None

        for scale in scales:
            if scale == 1.0:
                frame = img
            else:
                size = (max(1, round(img.width * scale)),
                        max(1, round(img.height * scale)))
                if size[0] < 32 or size[1] < 32:
                    break
                frame = img.resize(size, Image.LANCZOS)
            try:
                if lossy:
                    for level in ladder:
                        buf = io.BytesIO()
                        frame.save(buf, format=fmt, quality=level, **base)
                        data = buf.getvalue()
                        if best is None or len(data) < best[0]:
                            best = (len(data), level, scale, frame.size)
                        if len(data) <= limit:
                            Path(output).write_bytes(data)
                            return Result.success(output)
                else:
                    for colors in palettes:
                        if len(frame.getbands()) > 3 or "A" in frame.getbands():
                            small = frame.quantize(colors=colors,
                                                   method=Image.FASTOCTREE)
                        else:
                            small = frame.quantize(colors=colors,
                                                   method=Image.MEDIANCUT)
                        buf = io.BytesIO()
                        small.save(buf, format=fmt, optimize=True)
                        small.close()
                        data = buf.getvalue()
                        if best is None or len(data) < best[0]:
                            best = (len(data), colors, scale, frame.size)
                        if len(data) <= limit:
                            Path(output).write_bytes(data)
                            return Result.success(output)
            finally:
                if frame is not img:
                    frame.close()

        if best is None:
            return Result.failure("没有可用的压缩方案，请换目标格式后重试。")
        achieved = best[0] / 1024
        detail = (f"质量 {best[1]}" if lossy else f"{best[1]} 色")
        return Result.failure(
            f"压到 {target_kb} KB 做不到：最小只能到 {achieved:.0f} KB"
            f"（长边 {best[3][0]}×{best[3][1]}，{detail}）。"
            "可改目标 WebP，或先用「长边」缩小再压。"
        )

    @staticmethod
    def _save_psd_layers(job: Job, src: Path, output: Path) -> Result:
        """PSD 分层导出：每层一张透明 PNG，并写 layers.json 清单。

        PSD 的图层顺序、组层级、可见性、透明度和混合模式都在清单里保留；
        文本/矢量/调整层没有可直接读取的像素时只记清单，不硬造图片。
        """
        try:
            from psd_tools import PSDImage
        except ImportError:
            return Result.failure(
                "PSD 分层导出需要 psd-tools：pip install psd-tools 后重试。"
            )

        try:
            psd = PSDImage.open(str(src))
        except Exception as exc:
            return Result.failure(f"PSD 解析失败：{exc}")

        def safe_name(raw: str) -> str:
            name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(raw or "图层"))
            name = name.strip(" .")[:48].strip(" .")
            return name or "图层"

        try:
            width, height = psd.size
            output.mkdir(parents=True, exist_ok=True)
            layers = list(psd.descendants())
            entries: list[dict] = []
            exported = 0
            total = max(len(layers), 1)
            for index, layer in enumerate(layers, 1):
                name = str(layer.name or f"图层{index}")
                kind = str(getattr(layer.kind, "name", layer.kind) or "unknown").lower()
                blend = getattr(layer.blend_mode, "name", layer.blend_mode)
                blend = str(blend or "normal").lower()
                parent = layer.parent
                groups: list[str] = []
                while parent is not None and parent is not psd:
                    groups.append(str(parent.name or ""))
                    parent = parent.parent
                bbox = tuple(int(v) for v in (layer.bbox or (0, 0, 0, 0)))
                entry = {
                    "index": index,
                    "name": name,
                    "group_path": "/".join(reversed([g for g in groups if g])),
                    "kind": kind,
                    "visible": bool(layer.visible),
                    "opacity": round(float(layer.opacity or 0) / 255.0, 3),
                    "blend_mode": blend,
                    "bbox": list(bbox),
                    "file": None,
                    "empty": True,
                }
                if kind == "group" or bool(getattr(layer, "is_group", lambda: False)()):
                    entry["group"] = True
                    entries.append(entry)
                    job.progress = index / total
                    continue

                img = None
                if bool(getattr(layer, "has_pixels", lambda: False)()):
                    try:
                        img = layer.topil()
                    except Exception:
                        img = None
                if img is None:
                    entry["note"] = "无像素（文本/矢量/调整层或空层）"
                    entries.append(entry)
                    job.progress = index / total
                    continue

                filename = f"{index:02d}_{safe_name(name)}.png"
                try:
                    img.save(output / filename, format="PNG")
                except Exception as exc:
                    entry["note"] = f"保存图层失败：{exc}"
                else:
                    entry["file"] = filename
                    entry["empty"] = False
                    exported += 1
                finally:
                    if hasattr(img, "close"):
                        img.close()
                entries.append(entry)
                job.progress = index / total

            # 合并预览：psd-tools 的 topil 优先使用 PSD 自带的合成图；没有就现算
            preview_error = ""
            try:
                preview = psd.topil()
                if preview is None:
                    preview = psd.composite()
                if preview is not None:
                    preview.save(output / "preview.png", format="PNG")
                    preview.close()
            except Exception as exc:
                preview_error = str(exc)

            manifest = {
                "source": src.name,
                "width": int(width),
                "height": int(height),
                "color_mode": str(getattr(psd, "color_mode", "")),
                "depth": int(getattr(psd, "depth", 0) or 0),
                "layer_count": len(entries),
                "exported_count": exported,
                "layers": entries,
            }
            if preview_error:
                manifest["preview_error"] = preview_error
            (output / "layers.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        finally:
            close = getattr(psd, "close", None)
            if callable(close):
                close()
        job.progress = 1.0
        return Result.success(output)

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
                ext = Path(path).suffix.lower().lstrip(".")
                if ext in _HDR_EXTS:
                    from .hdr import load_image

                    img = load_image(path)
                    try:
                        if img.mode in ("RGBA", "LA"):
                            background = Image.new("RGB", img.size, (255, 255, 255))
                            mask = img.getchannel("A") if "A" in img.getbands() else None
                            background.paste(img, mask=mask)
                            img = background
                        elif img.mode != "RGB":
                            img = img.convert("RGB")
                        pages.append(img.copy())
                    finally:
                        img.close()
                    continue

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

    def _ocr_image(self, job: Job, output: object, preset: dict) -> Result:
        """单张图片 → OCR 文本（.txt）。后端与 PDF OCR 共用一套回退链。"""
        from PIL import Image, ImageOps

        from . import ocr

        lang = str(preset.get("ocr_lang") or "auto").strip().lower()
        if lang not in ("auto", "ch", "en", "chi_sim", "eng"):
            return Result.failure(
                f"识别语言只能是 auto / ch / en，当前：{lang}"
            )
        if ocr.available() is None:
            return Result.failure(ocr.hint())

        src = job.primary_source
        try:
            img, needs_close = self._open_any(src, Image, ImageOps)
        except Exception as exc:
            return Result.failure(f"读取图片失败：{exc}")
        try:
            lines, _kind, err = ocr.recognize(img, lang)
        finally:
            if needs_close:
                try:
                    img.close()
                except Exception:
                    pass
        if err:
            return Result.failure(f"识别失败：{err}")
        text = "\n".join(ln.text for ln in lines if ln.text.strip())
        if not text.strip():
            return Result.failure(
                "这张图没有识别到文字（太模糊或本就没有文字）。"
            )
        try:
            Path(output).write_text(text + "\n", encoding="utf-8")
        except OSError as exc:
            return Result.failure(f"写入文本失败：{exc}")
        job.progress = 1.0
        return Result.success(output)

    # ------------------------------------------------------------ 宫格拼图
    _GRID_BG = {"white": (255, 255, 255), "black": (0, 0, 0),
                "transparent": None}

    def _open_any(self, path: Path, Image, ImageOps):
        """按扩展名取图（HEIC / HDR 走各自读写器），统一 EXIF 转正。"""
        ext = path.suffix.lower().lstrip(".")
        if ext in _HDR_EXTS:
            from .hdr import load_image

            return load_image(path), False
        img = Image.open(path)
        if ext in _HEIF_EXTS and not heif_available():
            img.close()
            raise RuntimeError("读取 HEIC/AVIF 需要 pillow-heif")
        frames = getattr(img, "n_frames", 1) or 1
        if frames > 1:
            img.seek(0)                 # 动图只取首帧拼版，避免整屏乱帧
        try:
            out = ImageOps.exif_transpose(img) or img
        except Exception:
            out = img
        return out, True

    def _grid(self, job: Job, output: object, preset: dict) -> Result:
        """多张图拼成联系表 / 九宫格。

        参数：grid_cols(1-10，默认 3)、grid_cell(64-4096，默认 512)、
        grid_gap(0-200，默认 8)、grid_bg(white/black/transparent)、
        grid_fit(contain 完整显示 / cover 居中裁切)、grid_label(画文件名)。
        """
        from PIL import Image, ImageDraw, ImageFont, ImageOps

        sources = [Path(p) for p in
                   (getattr(job, "sources", None) or [job.primary_source])]
        if len(sources) < 2:
            return Result.failure("宫格拼图至少需要 2 张图片，当前只有 1 张。")

        def _int(name: str, label: str, default: int, low: int, high: int):
            raw = preset.get(name)
            if raw in (None, ""):
                return default, None
            try:
                value = int(str(raw).strip())
            except ValueError:
                return None, f"{label}必须是整数，当前：{raw}"
            if value < low or value > high:
                return None, f"{label}需在 {low}-{high} 之间。"
            return value, None

        cols, err = _int("grid_cols", "列数", 3, 1, 10)
        if err:
            return Result.failure(err)
        cell, err = _int("grid_cell", "单格尺寸", 512, 64, 4096)
        if err:
            return Result.failure(err)
        gap, err = _int("grid_gap", "间距", 8, 0, 200)
        if err:
            return Result.failure(err)

        bg_key = str(preset.get("grid_bg") or "white").strip().lower()
        if bg_key not in self._GRID_BG:
            return Result.failure(
                f"底色只能是 white / black / transparent，当前：{bg_key}"
            )
        fit = str(preset.get("grid_fit") or "contain").strip().lower()
        if fit not in ("contain", "cover"):
            return Result.failure(
                f"填充方式只能是 contain（完整显示）/ cover（居中裁切），"
                f"当前：{fit}"
            )
        label_on = bool(preset.get("grid_label"))

        rows = -(-len(sources) // cols)
        label_h = max(18, cell // 9) if label_on else 0
        width = cols * cell + (cols + 1) * gap
        height = rows * (cell + label_h) + (rows + 1) * gap
        if width > 20000 or height > 20000:
            return Result.failure(
                f"拼图尺寸 {width}×{height} 超出 20000 像素上限，"
                "请减少列数或调小单格。"
            )

        bg = self._GRID_BG[bg_key]
        canvas = Image.new("RGBA" if bg is None else "RGB",
                           (width, height),
                           None if bg is None else bg)
        draw = ImageDraw.Draw(canvas)

        font = None
        if label_on:
            try:
                from .document import DocumentEngine

                path = DocumentEngine._cjk_font_path()
                font = (ImageFont.truetype(str(path), max(12, label_h - 6))
                        if path else ImageFont.load_default())
            except Exception:
                font = ImageFont.load_default()

        opened = []
        try:
            for index, path in enumerate(sources):
                try:
                    img, needs_close = self._open_any(path, Image, ImageOps)
                except Exception as exc:
                    return Result.failure(f"第 {index + 1} 张读取失败：{exc}")
                if needs_close:
                    opened.append(img)
                row, col = divmod(index, cols)
                x = gap + col * (cell + gap)
                y = gap + row * (cell + label_h + gap)
                thumb = img.convert("RGBA") if img.mode in ("P", "LA", "RGBA") \
                    else img.convert("RGB")
                if fit == "cover":
                    thumb = ImageOps.fit(thumb, (cell, cell), Image.LANCZOS,
                                         centering=(0.5, 0.5))
                else:
                    inner = cell - 2 * max(2, cell // 64)   # 单格内留一圈细边
                    thumb.thumbnail((inner, inner), Image.LANCZOS)
                tw, th = thumb.size
                canvas.paste(thumb,
                             (x + (cell - tw) // 2, y + (cell - th) // 2),
                             thumb if thumb.mode == "RGBA" else None)
                if label_on:
                    text = path.name
                    limit = max(6, int(cell / max(6, label_h * 0.55)))
                    if len(text) > limit:
                        text = text[:limit - 1] + "…"
                    ty = y + cell + 2
                    draw.text((x + 4, ty), text,
                              fill=(40, 40, 40) if bg != (0, 0, 0)
                              else (235, 235, 235), font=font)
                job.progress = 0.05 + 0.9 * (index + 1) / len(sources)
        finally:
            for img in opened:
                try:
                    img.close()
                except Exception:
                    pass

        try:
            if bg is None:
                canvas.save(str(output), format="PNG", optimize=True)
            else:
                canvas.convert("RGB").save(str(output), format="PNG",
                                           optimize=True)
        except OSError as exc:
            return Result.failure(f"拼图写出失败：{exc}")
        job.progress = 1.0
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

"""Radiance HDR / OpenEXR 高动态范围图片读写。

Pillow 没有 HDR / EXR 读写器，这里单独收口：
- Radiance HDR（.hdr）用项目已带的 OpenCV（pdf2docx 的传递依赖）读写；
- OpenEXR（.exr）用轻量的 OpenEXR 官方 wheel 读写，只增加约 1MB。

两种格式都按“线性光”处理：写成 HDR / EXR 前把 sRGB 反伽马成线性，
读出来再按 99.5% 亮度分位做自动曝光、软肩压缩，最后编码回 sRGB。
不做多帧、不做图层、不保留 EXR 多 part；只取第一组 RGB(A) 通道。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

_EXR_EXT = "exr"
_HDR_EXT = "hdr"
_exr_ready: bool | None = None
_hdr_ready: bool | None = None


def _openexr():
    """延迟导入 OpenEXR；必须先导 numpy，wheel 的 pyd 依赖它的符号。"""
    import OpenEXR  # noqa: F401

    return OpenEXR


def _cv2():
    import cv2

    return cv2


def available(ext: str | None = None) -> bool:
    """指定格式的读写器是否就位；不传则任一可用即返回 True。"""
    global _exr_ready, _hdr_ready
    ext = (ext or "").lower().lstrip(".")
    if ext == _EXR_EXT:
        if _exr_ready is None:
            try:
                _openexr()
                _exr_ready = True
            except Exception:
                _exr_ready = False
        return _exr_ready
    if ext == _HDR_EXT:
        if _hdr_ready is None:
            try:
                _cv2()
                _hdr_ready = True
            except Exception:
                _hdr_ready = False
        return _hdr_ready
    return available(_EXR_EXT) or available(_HDR_EXT)


def load_image(path: Path | str):
    """把 EXR / HDR 读成 8 位 sRGB 的 Pillow 图片（RGBA 或 RGB）。"""
    from PIL import Image

    path = Path(path)
    ext = path.suffix.lower().lstrip(".")
    if ext == _EXR_EXT:
        rgb, alpha = _read_exr(path)
    elif ext == _HDR_EXT:
        rgb, alpha = _read_hdr(path)
    else:
        raise ValueError(f"不支持的 HDR 源格式：.{ext}")

    rgb8 = _to_srgb8(rgb)
    if alpha is None:
        return Image.fromarray(rgb8, "RGB")
    alpha8 = np.round(np.clip(alpha, 0.0, 1.0) * 255).astype(np.uint8)
    rgba = np.dstack([rgb8, alpha8])
    return Image.fromarray(rgba, "RGBA")


def save_image(img, output: Path | str, ext: str) -> None:
    """把 Pillow 图片写成 EXR / HDR；透明通道在 HDR 上铺黑底。"""
    output = Path(output)
    ext = ext.lower().lstrip(".")
    rgb, alpha = _to_linear_rgb(img)
    if ext == _EXR_EXT:
        _write_exr(rgb, alpha, output)
    elif ext == _HDR_EXT:
        _write_hdr(rgb, alpha, output)
    else:
        raise ValueError(f"不支持的 HDR 目标格式：.{ext}")


# --------------------------------------------------------------------- 读
def _read_exr(path: Path) -> tuple[np.ndarray, np.ndarray | None]:
    OpenEXR = _openexr()
    try:
        with OpenEXR.File(str(path)) as handle:
            planes = _collect_exr_planes(handle.channels())
    except Exception as exc:
        raise ValueError(f"EXR 解析失败：{exc}") from exc

    rgb = _planes_to_rgb(planes)
    alpha = planes.get("A")
    if alpha is not None:
        alpha = np.asarray(alpha, dtype=np.float32)
        if alpha.shape != rgb.shape[:2]:
            alpha = None
    return rgb, alpha


def _collect_exr_planes(channels: dict) -> dict[str, np.ndarray]:
    """把 OpenEXR 的通道对象摊平成 R/G/B/A/Y 平面。

    高层面 API 会把同尺寸同类型的通道合并成 ``RGB`` / ``RGBA``，
    也可能逐通道返回 ``R``、``G``、``B``；两种布局都要接住。
    """
    planes: dict[str, np.ndarray] = {}
    for key, channel in channels.items():
        pixels = np.asarray(channel.pixels)
        name = str(getattr(channel, "name", key) or key)
        if pixels.ndim == 3:
            labels = _group_labels(pixels.shape[2])
            for index, label in enumerate(labels):
                planes.setdefault(label, pixels[..., index])
        elif pixels.ndim == 2:
            label = _plane_label(name)
            if label:
                planes.setdefault(label, pixels)
    return planes


def _group_labels(count: int) -> list[str]:
    if count >= 4:
        return ["R", "G", "B", "A"]
    if count == 3:
        return ["R", "G", "B"]
    if count == 2:
        return ["Y", "A"]
    return ["Y"]


def _plane_label(name: str) -> str | None:
    tail = name.rsplit(".", 1)[-1].strip().upper()
    aliases = {
        "RED": "R", "GREEN": "G", "BLUE": "B", "ALPHA": "A",
        "LUMINANCE": "Y", "LUMA": "Y",
    }
    tail = aliases.get(tail, tail)
    return tail if tail in ("R", "G", "B", "A", "Y") else None


def _planes_to_rgb(planes: dict[str, np.ndarray]) -> np.ndarray:
    if all(key in planes for key in ("R", "G", "B")):
        rgb = np.dstack([planes["R"], planes["G"], planes["B"]])
    elif "Y" in planes:
        grey = np.asarray(planes["Y"])
        rgb = np.dstack([grey, grey, grey])
    else:
        # 只有非常规通道名时才走到这里：按 R/G/B 顺序取前三个平面。
        ordered = [planes[key] for key in sorted(planes)][:3]
        if len(ordered) < 3:
            raise ValueError("EXR 里没有可用的 RGB 或 Y 通道")
        rgb = np.dstack(ordered)

    rgb = np.asarray(rgb, dtype=np.float32)
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError(f"EXR 通道尺寸不匹配：{rgb.shape}")
    return rgb


def _read_hdr(path: Path) -> tuple[np.ndarray, np.ndarray | None]:
    cv2 = _cv2()
    image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if image is None:
        raise ValueError("OpenCV 无法解码 Radiance HDR")
    image = np.asarray(image)
    if image.ndim == 2:
        rgb = np.dstack([image, image, image])
    elif image.ndim == 3 and image.shape[2] >= 3:
        rgb = image[..., 2::-1]  # OpenCV 是 BGR
    else:
        raise ValueError(f"不支持的 HDR 像素布局：{image.shape}")
    if image.dtype == np.uint8:
        rgb = rgb.astype(np.float32) / 255.0
    else:
        rgb = rgb.astype(np.float32)
    return rgb, None


# --------------------------------------------------------------------- 写
def _to_linear_rgb(img) -> tuple[np.ndarray, np.ndarray | None]:
    has_alpha = "A" in img.getbands() or img.mode in ("RGBA", "LA")
    if has_alpha:
        rgba = img.convert("RGBA")
        data = np.asarray(rgba, dtype=np.float32) / 255.0
        rgb = data[..., :3]
        alpha = data[..., 3]
    else:
        rgb_img = img.convert("RGB") if img.mode != "RGB" else img
        rgb = np.asarray(rgb_img, dtype=np.float32) / 255.0
        alpha = None
        if rgb_img is not img:
            rgb_img.close()
    rgb = np.ascontiguousarray(_srgb_to_linear(np.clip(rgb, 0.0, 1.0)))
    if alpha is not None:
        alpha = np.ascontiguousarray(np.clip(alpha, 0.0, 1.0))
    return rgb, alpha


def _write_exr(rgb: np.ndarray, alpha: np.ndarray | None, output: Path) -> None:
    OpenEXR = _openexr()
    channels = {
        "R": np.ascontiguousarray(rgb[..., 0]),
        "G": np.ascontiguousarray(rgb[..., 1]),
        "B": np.ascontiguousarray(rgb[..., 2]),
    }
    if alpha is not None:
        channels["A"] = np.ascontiguousarray(alpha)
    header = {
        "compression": OpenEXR.ZIP_COMPRESSION,
        "type": OpenEXR.scanlineimage,
    }
    try:
        with OpenEXR.File(header, channels) as handle:
            handle.write(str(output))
    except Exception as exc:
        raise ValueError(f"EXR 写出失败：{exc}") from exc
    if not output.is_file() or output.stat().st_size == 0:
        raise ValueError("EXR 写出失败：文件为空")


def _write_hdr(rgb: np.ndarray, alpha: np.ndarray | None, output: Path) -> None:
    cv2 = _cv2()
    data = rgb
    if alpha is not None:
        # Radiance HDR 没有透明通道，按黑底合成。
        data = rgb * alpha[..., None]
    bgr = np.ascontiguousarray(data[..., ::-1].astype(np.float32))
    ok = cv2.imwrite(str(output), bgr)
    if not ok or not output.is_file() or output.stat().st_size == 0:
        raise ValueError("OpenCV 无法写出 Radiance HDR")


# ----------------------------------------------------------------- 色彩处理
def _to_srgb8(rgb: np.ndarray) -> np.ndarray:
    """线性 HDR → 自动曝光 + 软肩压缩 → sRGB 8 位。"""
    data = np.nan_to_num(
        np.asarray(rgb, dtype=np.float32), nan=0.0, posinf=65504.0, neginf=0.0
    )
    data = np.maximum(data, 0.0)

    luminance = (0.2126 * data[..., 0] + 0.7152 * data[..., 1]
                 + 0.0722 * data[..., 2])
    reference = float(np.percentile(luminance, 99.5))
    if reference > 1.0:
        data = data / reference
        # 高光软肩：0.8 以下保持线性，之上用 tanh 压到 1。
        over = data > 0.8
        data = np.where(over, 0.8 + 0.2 * np.tanh((data - 0.8) / 0.2), data)

    data = np.clip(data, 0.0, 1.0)
    return np.round(_linear_to_srgb(data) * 255.0).astype(np.uint8)


def _linear_to_srgb(data: np.ndarray) -> np.ndarray:
    return np.where(
        data <= 0.0031308,
        data * 12.92,
        1.055 * np.power(data, 1.0 / 2.4) - 0.055,
    )


def _srgb_to_linear(data: np.ndarray) -> np.ndarray:
    return np.where(
        data <= 0.04045,
        data / 12.92,
        np.power((data + 0.055) / 1.055, 2.4),
    )

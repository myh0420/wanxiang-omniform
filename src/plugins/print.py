"""打印插件：把 PDF / Word / PPT / Excel / 图片直接送到打印机。

它不是「转换格式」，产出物是纸（或虚拟打印机吐出的那份 PDF），所以
`produces_output = False`：队列那层的产物抽检会跳过它，任务照样标完成，
历史里靠 note 说明「已发送到打印机 X：N 页 × M 份」。

路径统一成一条：先把源排成 PDF（Office 交给 LibreOffice，图片交给 Pillow，
PDF 自己就是），再把每页渲染成位图交给系统打印驱动（见 infrastructure.printing）。
只有一条路径意味着「预览里看到的就是打出来的」。
"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from domain.converter import BaseConverter
from domain.model import DOCUMENT, IMAGE, Format, Job, Result
from infrastructure import printing
from paths import BASE_ROOT

PRINT_EXT = "print"

# Office 排版（LibreOffice 无头）的超时：普通转换是 180 秒，但打印这条链更长——
# 冷启动实测能到 176 秒，正好卡在 180 秒线上，第一次打必然超时失败一次、靠重试才成。
# 这里放到 300 秒：让「第一次」也能一口气打完，而不是先吃一次失败。
LAYOUT_TIMEOUT = 300.0

# 能直接排成纸的源：PDF、位图、Office 文档、纯文本与 HTML
_PRINTABLE_EXTS = {
    "pdf",
    # 位图
    "jpg", "jpeg", "png", "webp", "bmp", "gif", "tif", "tiff", "heic", "heif",
    "avif", "jxl", "jp2", "ppm", "pgm", "ico",
    # Office / OpenDocument / RTF / 纯文本
    "docx", "doc", "pptx", "ppt", "xlsx", "xls", "rtf",
    "odt", "ods", "odp", "txt", "html", "htm",
}


def _copies(raw) -> int:
    """份数：没填就是 1，填了 0 要报错而不是偷偷改成 1。

    `raw or 1` 会把 0 当成「没填」，用户在界面上写 0 份会静默变成 1 份——打印
    份数错一次的代价是白纸，不值得省这几行。
    """
    if raw in (None, ""):
        return 1
    return int(raw)


def _stage(job: Job, code: str, percent: float, **params) -> None:
    """写一条阶段提示并推进进度（界面按 code 本地化，这里不拼句子）。"""
    job.stage_code = code
    job.stage_params = {key: value for key, value in params.items()
                        if isinstance(value, (str, int, float, bool))}
    job.progress = max(float(job.progress or 0.0), float(percent))


class PrintConverter(BaseConverter):
    """打印域插件：目标只有一个伪格式 print。"""

    # 打印不产生产物文件，队列的产物抽检必须跳过（见 BaseConverter.convert 第 5 步）
    produces_output = False

    def __init__(self, detector, engine, storage=None) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return DOCUMENT

    def supported_targets(self, src: Format) -> list[Format]:
        if src.ext not in _PRINTABLE_EXTS:
            return []
        if not printing.available():
            # 没有打印通道（不是 Windows、缺 PowerShell、脚本没随包）就别把它挂上墙：
            # 挂上去只会在点了以后得到一句「没有可用的打印通道」，等于假承诺
            return []
        # 类别跟随源：图片的「打印」出现在图片组里，PDF/Word 的出现在文档组里
        return [Format(PRINT_EXT, src.category if src.category else DOCUMENT)]

    def supports(self, src: Format, dst: Format) -> bool:
        # 目标是伪格式，不能靠 category 相等来匹配
        return dst.ext == PRINT_EXT and dst in self.supported_targets(src)

    def precheck(self, job: Job) -> Result | None:
        preset = job.preset or {}
        if not printing.available():
            # 明确说是「没有打印通道」而不是「不支持这种转换」：Linux/macOS 上
            # 这条走的是 Windows 系统打印驱动，用户需要知道换台机器才有用
            return Result.failure(
                "这台机器上没有可用的打印通道：直接打印走 Windows 系统打印驱动，"
                "需要 Windows 与 PowerShell；其它平台请先转成 PDF 再打",
                code="print.no_channel")
        printer = str(preset.get("printer") or "").strip()
        if printer:
            names = {row["name"] for row in printing.list_printers()}
            if names and printer not in names:
                return Result.failure(
                    f"找不到打印机「{printer}」，可能已离线或被删除",
                    code="print.printer_missing",
                    params={"printer": printer},
                )
        try:
            copies = _copies(preset.get("copies"))
        except (TypeError, ValueError):
            return Result.failure("份数要填 1–99 的整数",
                                  code="print.copies_invalid")
        if not 1 <= copies <= 99:
            return Result.failure("份数要填 1–99 的整数",
                                  code="print.copies_invalid")
        return None

    def do_convert(self, job: Job, engine, src: Format) -> Result:
        preset = job.preset or {}
        printer = str(preset.get("printer") or "").strip()
        if not printer:
            printer = printing.default_printer()
        if not printer:
            return Result.failure("这台机器上没有可用的打印机",
                                  code="print.no_printer")
        copies = max(1, min(99, _copies(preset.get("copies"))))
        duplex = str(preset.get("duplex") or "default")
        try:
            dpi = int(preset.get("print_dpi") or 200)
        except (TypeError, ValueError):
            dpi = 200

        work = Path(tempfile.mkdtemp(prefix="print-",
                                     dir=str(BASE_ROOT / ".runtime" / "temp")))
        try:
            # 打印是几十秒级的动作（Word 首次甚至要 47 秒），全程 0% 会让任务卡
            # 看起来像死掉。这里按三段填出真实进度：排版 → 渲染页面 → 送打印机。
            _stage(job, "print.stage.prepare", 3, ext=src.ext)
            pdf = self._to_pdf(job, src, work)
            if isinstance(pdf, Result):
                return pdf
            _stage(job, "print.stage.render", 55, ext=src.ext)

            def _tick(done: int, total: int) -> None:
                # 渲染占 55%→80%：页数多的时候界面能一页一页往上走
                job.progress = 55.0 + 25.0 * done / max(1, total)
                job.stage_code = "print.stage.render_pages"
                job.stage_params = {"done": done, "pages": total}

            pages = printing.render_pages(pdf, work / "pages", dpi=dpi,
                                          on_progress=_tick)
            if not pages:
                return Result.failure("这份文件没有可打印的页面",
                                      code="print.no_pages")
            _stage(job, "print.stage.send", 82, printer=printer,
                   pages=len(pages))
            # 虚拟打印机可以直接落文件（用于校验与「打印成 PDF」）
            to_file = str(preset.get("print_to_file") or "").strip()
            got = printing.print_pages(pages, printer=printer, copies=copies,
                                       duplex=duplex, to_file=to_file)
            if not got.get("ok"):
                return Result.failure(got.get("error") or "打印失败",
                                      code="print.failed",
                                      params={"detail": got.get("error") or ""})
            return Result(
                output=None, ok=True,
                note_code="print.sent",
                note_params={
                    "printer": printer,
                    "pages": len(pages),
                    "copies": copies,
                    "dpi": dpi,
                },
            )
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _to_pdf(self, job: Job, src: Format, work: Path) -> Path | Result:
        """把源排成一份临时 PDF：PDF 直接用，图片装页，Office 交给 LibreOffice。"""
        source = Path(job.primary_source)
        if src.ext == "pdf":
            return source
        if src.category == IMAGE or src.ext in {
                "jpg", "jpeg", "png", "webp", "bmp", "gif", "tif", "tiff",
                "heic", "heif", "avif", "jxl", "jp2", "ppm", "pgm", "ico"}:
            return self._image_to_pdf(source, work / "image.pdf")
        # Office 走 LibreOffice 无头排版：第一次调用要几十秒（预热后 31 秒），
        # 先把「在排版」说出来，比让用户盯着一动不动的卡片强
        _stage(job, "print.stage.layout", 12, ext=src.ext)
        return self._office_to_pdf(job, source, work / "office.pdf")

    def _image_to_pdf(self, source: Path, target: Path) -> Path | Result:
        """单张图片按 96 dpi 装成一页 PDF，页面尺寸就是图片的物理尺寸。

        这样打印机拿到的是「原图那么大」的页，缩放到纸面时只等比缩放一次；
        先按 A4 裁一刀反而会把长截图切成两半。
        """
        try:
            from PIL import Image, ImageOps

            with Image.open(source) as img:
                frame = ImageOps.exif_transpose(img)
                if frame.mode not in ("RGB", "L"):
                    frame = frame.convert("RGB")
                elif frame.mode == "L":
                    frame = frame.convert("RGB")
                frame.save(str(target), "PDF", resolution=96.0)
            return target
        except Exception as exc:               # noqa: BLE001 - 图片库报错很杂
            return Result.failure(f"图片装不进纸面：{exc}",
                                 code="print.image_failed",
                                 params={"detail": exc})

    def _office_to_pdf(self, job: Job, source: Path,
                       target: Path) -> Path | Result:
        """Word/PPT/Excel/RTF/HTML/TXT 先让 LibreOffice 导出 PDF。

        这是项目里已有的那条 LibreOffice 无头转换（带跨进程锁与超时），
        不再自己拼 soffice 命令行。
        """
        from infrastructure.engines.document import DocumentEngine

        sub = Job(sources=[source], target_format=Format("pdf", DOCUMENT),
                  preset=dict(job.preset or {}), language=job.language)
        result = DocumentEngine().convert_office_to(sub, source, target, "pdf",
                                                    timeout=LAYOUT_TIMEOUT)
        if not result.ok:
            return Result.failure(result.error or "转成可打印的 PDF 失败",
                                 code=result.error_code or "print.pdf_failed",
                                 params=dict(result.error_params or {}))
        if not target.exists():
            return Result.failure("转成可打印的 PDF 失败：没有产出",
                                 code="print.pdf_failed")
        return target

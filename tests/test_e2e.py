"""P0 端到端验收：JPG→WebP + 各层职责验证。"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _suite_paths  # noqa: E402,F401  产物落 .runtime/temp/suite_out，不写用户目录
from PIL import Image  # noqa: E402

from application.events import Events  # noqa: E402
from bootstrap import build_service  # noqa: E402
from domain.model import IMAGE, Format, Formats  # noqa: E402
from infrastructure.detector import HeaderDetector  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test"
TMP.mkdir(parents=True, exist_ok=True)

passed = 0
failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [通过] {name}")
    else:
        failed += 1
        print(f"  [失败] {name} {detail}")


print("\n=== 1. 探测器：魔数识别真实格式（不信任扩展名）===")
detector = HeaderDetector()
# 造一个真 PNG 但扩展名写成 .jpg
fake = TMP / "fake.jpg"
Image.new("RGB", (10, 10), (255, 0, 0)).save(fake, format="PNG")
fmt = detector.detect(fake)
check("伪装成 .jpg 的 PNG 被识别为 png", fmt.ext == "png", f"实际 {fmt.ext}")

# 真 JPG
real = TMP / "real.jpg"
Image.new("RGB", (20, 20), (0, 128, 255)).save(real, format="JPEG")
fmt2 = detector.detect(real)
check("真 JPG 被识别为 jpg", fmt2.ext == "jpg", f"实际 {fmt2.ext}")

print("\n=== 2. 智能过滤：targets_for 只返回可转格式 ===")
svc = build_service()
targets = svc.targets_for(real)
exts = [t.ext for t in targets]
check("jpg 可转 webp", "webp" in exts, str(exts))
check("jpg 同格式可重新压缩", "jpg" in exts, str(exts))
check("图片域不混入音视频", not any(e in ("mp4", "mp3") for e in exts), str(exts))

# 同格式也能真正执行：长边缩放到 16px，产物仍是 JPG
same_jid = svc.convert_one(real, Formats.JPG, preset={"quality": 80, "max_edge": 16})
svc.wait_all()
same_job = svc.status(same_jid)
check("JPG → JPG 同格式转换完成",
      same_job is not None and same_job.status == "done",
      same_job.error if same_job else "no job")
if same_job and same_job.output and same_job.output.exists():
    with Image.open(same_job.output) as img:
        check("同格式缩放生效（长边 16）", max(img.size) == 16, str(img.size))

print("\n=== 3. 核心转换：JPG → WebP ===")
events_done = []
svc.subscribe(Events.DONE, lambda job_id, job, result: events_done.append(result))
jid = svc.convert_one(real, Formats.WEBP, preset={"quality": 90})
svc.wait_all()
job = svc.status(jid)
check("任务状态为 done", job is not None and job.status == "done",
      job.status if job else "no job")
check("收到完成事件", len(events_done) == 1, f"{len(events_done)} 个")
out = job.output if job else None
check("输出文件存在", out is not None and out.exists(), str(out))
if out and out.exists():
    with Image.open(out) as img:
        check("产物确为 WebP", img.format == "WEBP", img.format or "none")
        check("尺寸保持 20x20", img.size == (20, 20), str(img.size))
    check("产物非空", out.stat().st_size > 0)

print("\n=== 4. 命名冲突：同名自动改名不覆盖 ===")
from infrastructure.storage import OutputStorage  # noqa: E402

storage = OutputStorage(TMP / "namecheck")
storage.default_dir.mkdir(parents=True, exist_ok=True)
# 每次跑前清空该用例目录，保证可重复运行
for stale in storage.default_dir.glob("namecheck_source*"):
    stale.unlink()
# 用一个全新文件名，避免与其他用例产物冲突
name_src = TMP / "namecheck_source.jpg"
name_src.write_bytes(b"\xff\xd8\xff\xe0")
plan1 = storage.plan_output(name_src, "webp")
check("首次输出用原名", plan1.name == "namecheck_source.webp", plan1.name)
plan1.write_bytes(b"fake")  # 模拟第一次转换已落盘
plan2 = storage.plan_output(name_src, "webp")
check("二次输出加 -1", plan2.name == "namecheck_source-1.webp", plan2.name)
plan2.write_bytes(b"fake")
plan3 = storage.plan_output(name_src, "webp")
check("三次输出加 -2", plan3.name == "namecheck_source-2.webp", plan3.name)

print("\n=== 5. 失败路径：不支持的格式对给出可读原因 ===")

fake_mp4 = TMP / "notsupport.mp4"
fake_mp4.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 40)
jid2 = svc.convert_one(fake_mp4, Formats.WEBP)
svc.wait_all()
job2 = svc.status(jid2)
check("mp4→webp 被拒绝", job2 is not None and job2.status == "failed",
      job2.status if job2 else "no job")
if job2 and job2.error:
    check("错误信息可读（含\"不支持\"）", "不支持" in job2.error, job2.error)

print("\n=== 6. 扩展：Format.codec 字段（音视频预留）===")
codec_fmt = Formats.of("mp4", "media", "h264+aac")
check("codec 字段可表达编码组合", codec_fmt.codec == "h264+aac", str(codec_fmt))
check("字符串表示含编码", "[h264+aac]" in str(codec_fmt), str(codec_fmt))

print("\n=== 7. 文档域：PDF → docx ===")
doc_svc = build_service()
pdf_src = TMP / "doc_test.pdf"
if not pdf_src.exists():
    # 自己造一页空白 PDF：以前这里读 .runtime/temp/test.pdf，靠别的套件先跑，
    # 清理过 .runtime 或单跑本文件就直接 FileNotFoundError。
    from pypdf import PdfWriter  # noqa: E402
    _writer = PdfWriter()
    _writer.add_blank_page(width=595, height=842)
    with open(pdf_src, "wb") as _handle:
        _writer.write(_handle)
# 注册表中应有 PDF→docx
pdf_fmt = Formats.of("pdf", "document")
docx_fmt = Formats.of("docx", "document")
check("注册表支持 pdf→docx", doc_svc.registry.find(pdf_fmt, docx_fmt) is not None)
check("pdf 的目标含 docx", "docx" in [t.ext for t in doc_svc.targets_for(pdf_src)])

doc_events = []
doc_svc.subscribe(Events.DONE, lambda job_id, job, result: doc_events.append(result))
doc_svc.subscribe(Events.FAILED, lambda job_id, job, error: print(f"    [诊断] 失败: {error}"))
djid = doc_svc.convert_one(pdf_src, docx_fmt)
doc_svc.wait_all()
djob = doc_svc.status(djid)
check("PDF→docx 任务完成", djob is not None and djob.status == "done",
      djob.status if djob else "no job")
if djob and djob.output and djob.output.exists():
    check("docx 产物非空", djob.output.stat().st_size > 0)
    check("docx 是有效 ZIP 包", djob.output.read_bytes()[:2] == b"PK")

print("\n=== 8. 压缩域：文件夹 → ZIP → 解压还原 ===")
import zipfile  # noqa: E402

arch_svc = build_service()
arch_states = {}
arch_svc.subscribe(Events.DONE, lambda job_id, job, result:
                   arch_states.__setitem__(job_id, ("done", result.output)))
arch_svc.subscribe(Events.FAILED, lambda job_id, job, error:
                   arch_states.__setitem__(job_id, ("failed", error)))

arch_tmp = TMP / "arch"
shutil.rmtree(arch_tmp, ignore_errors=True)
src_dir = arch_tmp / "测试文件夹"
(src_dir / "子目录").mkdir(parents=True)
(src_dir / "中文名.txt").write_text("你好", encoding="utf-8")
(src_dir / "子目录" / "b.txt").write_text("b", encoding="utf-8")

folder_targets = [t.ext for t in arch_svc.targets_for(src_dir)]
check("文件夹可压缩目标含 zip/tar 系列",
      all(e in folder_targets for e in ("zip", "tar", "tar.gz", "tar.xz")),
      str(folder_targets))

jid = arch_svc.convert([src_dir], Formats.ZIP)
arch_svc.wait_all()
st = arch_states.get(jid)
check("文件夹压缩为 ZIP 完成", st is not None and st[0] == "done", str(st))
zip_path = st[1] if st and st[0] == "done" else None
check("ZIP 产物存在", zip_path is not None and zip_path.exists())
if zip_path and zip_path.exists():
    with zipfile.ZipFile(zip_path) as zf:
        infos = zf.infolist()
    names = [i.filename for i in infos]
    non_ascii = [i for i in infos if not i.filename.isascii()]
    check("中文条目置位 UTF-8 标记(bit 11)",
          bool(non_ascii) and all(i.flag_bits & 0x800 for i in non_ascii))
    check("ZIP 保留顶层文件夹结构", "测试文件夹/中文名.txt" in names, str(names))

    jid = arch_svc.convert([zip_path], Formats.UNZIP)
    arch_svc.wait_all()
    st = arch_states.get(jid)
    check("ZIP 解压完成", st is not None and st[0] == "done", str(st))
    un_dir = st[1] if st and st[0] == "done" else None
    check("解压产物是目录", un_dir is not None and un_dir.is_dir())
    if un_dir and un_dir.is_dir():
        check("中文内容还原", (un_dir / "中文名.txt").read_text(encoding="utf-8") == "你好")
        check("子目录结构还原", (un_dir / "子目录" / "b.txt").exists())
        check("无 同名/同名 双层嵌套", not (un_dir / "测试文件夹").exists())

print("\n=== 9. 跨平台：老 Windows GBK 无标记 ZIP 解压不乱码 ===")
gbk_zip = arch_tmp / "legacy_gbk.zip"
gbk_bytes = "旧包中文名.txt".encode("gbk")
placeholder = b"a" * (len(gbk_bytes) - 4) + b".txt"
with zipfile.ZipFile(gbk_zip, "w") as zf:
    zf.writestr(placeholder.decode(), "legacy")
raw = gbk_zip.read_bytes()
gbk_zip.write_bytes(raw.replace(placeholder, gbk_bytes))
jid = arch_svc.convert([gbk_zip], Formats.UNZIP)
arch_svc.wait_all()
st = arch_states.get(jid)
check("GBK 老包解压完成", st is not None and st[0] == "done", str(st))
if st and st[0] == "done":
    found = [p.name for p in st[1].rglob("*") if p.is_file()]
    check("中文文件名正确还原（无乱码）", found == ["旧包中文名.txt"], str(found))

print("\n=== 10. 安全：Zip Slip 路径穿越被拦截 ===")
slip = arch_tmp / "slip.zip"
with zipfile.ZipFile(slip, "w") as zf:
    zf.writestr("../evil.txt", "evil")
    zf.writestr("safe.txt", "ok")
jid = arch_svc.convert([slip], Formats.UNZIP)
arch_svc.wait_all()
st = arch_states.get(jid)
check("Zip Slip 包仍可解出安全条目", st is not None and st[0] == "done", str(st))
if st and st[0] == "done":
    check("逃逸文件未落盘", not (st[1].parent / "evil.txt").exists())
    check("安全条目正常解出", (st[1] / "safe.txt").exists())

print("\n=== 11. Mac 元数据剥离 ===")
mac_zip = arch_tmp / "mac_meta.zip"
with zipfile.ZipFile(mac_zip, "w") as zf:
    zf.writestr("__MACOSX/x", "x")
    zf.writestr(".DS_Store", "x")
    zf.writestr("._doc.txt", "x")
    zf.writestr("doc.txt", "real")
jid = arch_svc.convert([mac_zip], Formats.UNZIP)
arch_svc.wait_all()
st = arch_states.get(jid)
if st and st[0] == "done":
    files = sorted(p.name for p in st[1].rglob("*") if p.is_file())
    check("Mac 元数据被剥离，仅留真实文件", files == ["doc.txt"], str(files))
else:
    check("Mac 元数据剥离用例可执行", False, str(st))

print("\n=== 12. TAR.GZ：压缩与解压互通 ===")
jid = arch_svc.convert([src_dir], Formats.TAR_GZ)
arch_svc.wait_all()
st = arch_states.get(jid)
check("文件夹压缩为 tar.gz 完成", st is not None and st[0] == "done", str(st))
tar_path = st[1] if st and st[0] == "done" else None
check("tar.gz 产物存在", tar_path is not None and tar_path.exists())
if tar_path and tar_path.exists():
    jid = arch_svc.convert([tar_path], Formats.UNZIP)
    arch_svc.wait_all()
    st = arch_states.get(jid)
    check("tar.gz 解压完成", st is not None and st[0] == "done", str(st))
    if st and st[0] == "done":
        check("tar.gz 中文内容还原",
              (st[1] / "中文名.txt").read_text(encoding="utf-8") == "你好")

print("\n=== 13. 多文件压缩 ===")
f1 = arch_tmp / "one.txt"
f2 = arch_tmp / "two.txt"
f1.write_text("one", encoding="utf-8")
f2.write_text("two", encoding="utf-8")
jid = arch_svc.convert([f1, f2], Formats.ZIP)
arch_svc.wait_all()
st = arch_states.get(jid)
check("多文件压缩完成", st is not None and st[0] == "done", str(st))
if st and st[0] == "done":
    with zipfile.ZipFile(st[1]) as zf:
        names = sorted(zf.namelist())
    check("多文件各自成条目", names == ["one.txt", "two.txt"], str(names))

print("\n=== 14. 图片细节：动图保帧 / EXIF 方向 / jpeg 别名 ===")
gif_frames = [Image.new("RGB", (16, 16), c).convert("P", palette=Image.ADAPTIVE)
              for c in ((255, 0, 0), (0, 255, 0), (0, 0, 255))]
gif_src = TMP / "anim3.gif"
gif_frames[0].save(gif_src, save_all=True, append_images=gif_frames[1:],
                   duration=100, loop=0, disposal=2)
jid = svc.convert_one(gif_src, Formats.WEBP)
svc.wait_all()
job = svc.status(jid)
frames_out = (Image.open(job.output).n_frames
              if job and job.status == "done" and job.output else 0)
check("GIF 动图转 WebP 保留全部帧", frames_out == 3,
      f"{getattr(job, 'status', None)} 帧数 {frames_out}")

rot = Image.new("RGB", (40, 20), (200, 30, 30))
rot_exif = rot.getexif()
rot_exif[274] = 6   # Orientation：顺时针 90°
rot_src = TMP / "rotated.jpg"
rot.save(rot_src, format="JPEG", exif=rot_exif.tobytes())
jid = svc.convert_one(rot_src, Formats.PNG)
svc.wait_all()
job = svc.status(jid)
rot_size = Image.open(job.output).size if job and job.output and job.output.exists() else None
check("EXIF Orientation=6 的竖拍照片被转正", rot_size == (20, 40), str(rot_size))

jid = svc.convert_one(real, Formats.JPEG)
svc.wait_all()
job = svc.status(jid)
check("jpg → jpeg 换扩展名可转换",
      job is not None and job.status == "done"
      and job.output is not None and job.output.suffix == ".jpeg",
      f"{getattr(job, 'status', None)} {getattr(job, 'error', None)}")

print("\n=== 15. 单文件流压缩（不带 tar 的 gz / xz / bz2）===")
import bz2  # noqa: E402
import gzip  # noqa: E402
import lzma  # noqa: E402

for kind, opener in (("gz", gzip.open), ("xz", lzma.open), ("bz2", bz2.open)):
    stream_src = arch_tmp / f"stream.txt.{kind}"
    with opener(stream_src, "wb") as fh:
        fh.write("流压缩内容\n".encode())
    jid = arch_svc.convert([stream_src], Formats.UNZIP)
    arch_svc.wait_all()
    st = arch_states.get(jid)
    got = st[1] / "stream.txt" if st and st[0] == "done" else None
    check(f".{kind} 单文件解压内容一致",
          got is not None and got.exists()
          and got.read_text(encoding="utf-8") == "流压缩内容\n",
          str(st))

jid = arch_svc.convert([src_dir], Formats.ZIP)
arch_svc.wait_all()
job = arch_svc.status(jid)
check("ZIP 压缩结束时进度已推进（不再是 0）",
      job is not None and job.status == "done" and (job.progress or 0) >= 0.9,
      f"progress={getattr(job, 'progress', None)}")

print("\n=== 16. 公式注入防护与解压炸弹上限 ===")
inject_csv = TMP / "inject.csv"
inject_csv.write_text('name,val\nx,=1+1\ny,-5\n', encoding="utf-8")
jid = svc.convert_one(inject_csv, Formats.TSV)
svc.wait_all()
job = svc.status(jid)
tsv_text = job.output.read_text(encoding="utf-8-sig") if job and job.output else ""
check("CSV → TSV 时公式前缀被转义",
      "=1+1" in tsv_text and "'=1+1" in tsv_text, repr(tsv_text))
check("负数保持数字形态，不被加引号", "-5" in tsv_text and "'-5" not in tsv_text,
      repr(tsv_text))

import infrastructure.engines.archive as archive_engine  # noqa: E402

bomb_src = arch_tmp / "bomb.txt"
bomb_src.write_bytes(b"\0" * (2 * 1024 * 1024))   # 2MB 全零，压缩后极小
jid = arch_svc.convert([bomb_src], Formats.ZIP)
arch_svc.wait_all()
prov = arch_states.get(jid)[1]
old_limit = archive_engine.MAX_EXTRACT_BYTES
archive_engine.MAX_EXTRACT_BYTES = 4096           # 人为调小，模拟超限
try:
    jid = arch_svc.convert([prov], Formats.UNZIP)
    arch_svc.wait_all()
    st = arch_states.get(jid) or ("failed", "")
    check("解压体积超限时给出可读原因并中止",
          st[0] == "failed" and "压缩炸弹" in str(st[1]), str(st))
finally:
    archive_engine.MAX_EXTRACT_BYTES = old_limit

print("\n=== 17. HEIC / AVIF（pillow-heif）===")
try:
    import pillow_heif  # noqa: F401
    has_heif = True
except ImportError:
    has_heif = False
check("pillow-heif 可选依赖已安装", has_heif, "pip install pillow-heif")

if has_heif:
    heif_src = TMP / "heif_src.png"
    Image.new("RGB", (48, 32), (20, 130, 200)).save(heif_src)
    image_targets = {t.ext for t in svc.targets_for(heif_src)}
    check("图片源提供 heic / avif 目标",
          {"heic", "avif"} <= image_targets, str(image_targets))

    detector = HeaderDetector()
    for ext in ("heic", "avif"):
        jid = svc.convert_one(heif_src, Formats.HEIC if ext == "heic" else Formats.AVIF)
        svc.wait_all()
        job = svc.status(jid)
        check(f"PNG → {ext.upper()} 成功",
              job is not None and job.status == "done"
              and job.output is not None and job.output.suffix == f".{ext}",
              f"{getattr(job, 'status', None)} {getattr(job, 'error', None)}")
        if job is None or job.status != "done" or job.output is None:
            continue
        detected = detector.detect(job.output)
        check(f"{ext.upper()} 按 ftyp 品牌识别为图片（不是 mp4）",
              detected.ext == ext and detected.category == "image", str(detected))
        with Image.open(job.output) as im:
            check(f"{ext.upper()} 可读且尺寸正确", im.size == (48, 32), str(im.size))

        jid = svc.convert_one(job.output, Formats.PNG)
        svc.wait_all()
        back = svc.status(jid)
        check(f"{ext.upper()} → PNG 回转成功",
              back is not None and back.status == "done"
              and back.output is not None and back.output.exists(),
              f"{getattr(back, 'status', None)} {getattr(back, 'error', None)}")
        if back and back.output and back.output.exists():
            with Image.open(back.output) as im:
                check(f"{ext.upper()} 回转尺寸一致", im.size == (48, 32), str(im.size))

print("\n=== 18. 图片合成 PDF（单张 / 多张）===")
from domain.model import DOCUMENT  # noqa: E402

pdf_imgs = []
for i, color in enumerate(((210, 40, 40), (40, 170, 90), (50, 90, 210))):
    p = TMP / f"topdf_{i + 1}.png"
    Image.new("RGB", (120, 90), color).save(p)
    pdf_imgs.append(p)
image_targets = {t.ext for t in svc.targets_for(pdf_imgs[0])}
check("图片目标含 pdf", "pdf" in image_targets, str(image_targets))

jid = svc.convert(pdf_imgs, Format("pdf", DOCUMENT), preset={"quality": 85})
svc.wait_all()
job = svc.status(jid)
check("3 张图片合成 PDF 成功",
      job is not None and job.status == "done" and job.output is not None
      and job.output.suffix == ".pdf",
      f"{getattr(job, 'status', None)} {getattr(job, 'error', None)}")
if job and job.status == "done" and job.output and job.output.exists():
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz  # type: ignore
    doc = fitz.open(str(job.output))
    pages = doc.page_count
    width = doc[0].rect.width
    doc.close()
    check("合成 PDF 共 3 页", pages == 3, str(pages))
    check("页面尺寸有效（120px / 150DPI ≈ 57.6pt）",
          55 <= width <= 60, str(width))

jid = svc.convert_one(pdf_imgs[0], Format("pdf", DOCUMENT))
svc.wait_all()
one = svc.status(jid)
check("单张图片也能转单页 PDF",
      one is not None and one.status == "done" and one.output is not None,
      f"{getattr(one, 'status', None)} {getattr(one, 'error', None)}")
if one and one.status == "done" and one.output and one.output.exists():
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz  # type: ignore
    doc = fitz.open(str(one.output))
    pages = doc.page_count
    doc.close()
    check("单张图片 PDF 为 1 页", pages == 1, str(pages))

print("\n=== 19. 图片长边缩放 ===")
resize_src = TMP / "resize_big.png"
Image.new("RGB", (800, 600), (30, 120, 200)).save(resize_src)

jid = svc.convert_one(resize_src, Formats.JPEG, preset={"quality": 85, "max_edge": 400})
svc.wait_all()
job = svc.status(jid)
size = Image.open(job.output).size if job and job.status == "done" and job.output else None
check("长边 400 等比缩放到 400×300", size == (400, 300), str(size))

jid = svc.convert_one(resize_src, Formats.JPEG, preset={"quality": 85, "max_edge": 1000})
svc.wait_all()
job = svc.status(jid)
size = Image.open(job.output).size if job and job.status == "done" and job.output else None
check("目标比原图大时不放大", size == (800, 600), str(size))

resize_gif = TMP / "resize_anim.gif"
resize_frames = [Image.new("RGB", (64, 64), c).convert("P", palette=Image.ADAPTIVE)
                 for c in ((255, 0, 0), (0, 255, 0), (0, 0, 255))]
resize_frames[0].save(resize_gif, save_all=True, append_images=resize_frames[1:],
                      duration=100, loop=0)
jid = svc.convert_one(resize_gif, Formats.WEBP, preset={"max_edge": 32})
svc.wait_all()
job = svc.status(jid)
if job and job.status == "done" and job.output:
    with Image.open(job.output) as im:
        frames, size = im.n_frames, im.size
    check("动图缩放后保留全部帧", frames == 3, str(frames))
    check("动图逐帧等比缩放（64×64 → 32×32）", size == (32, 32), str(size))
else:
    check("动图缩放后保留全部帧", False, str(job.error if job else "no job"))
    check("动图逐帧等比缩放（64×64 → 32×32）", False, "")

jid = svc.convert_one(resize_src, Formats.JPEG, preset={"max_edge": 0})
svc.wait_all()
job = svc.status(jid)
check("非法长边给出可读拒绝",
      job is not None and job.status == "failed"
      and "16–10000" in (job.error or ""), str(job.error if job else ""))

print("\n=== 20. 图片转 ICO 图标 ===")
ico_src = TMP / "icon_src.png"
Image.new("RGBA", (300, 200), (30, 120, 200, 180)).save(ico_src)
ico_targets = [t.ext for t in svc.targets_for(ico_src)]
check("图片目标含 ico", "ico" in ico_targets, str(ico_targets))

jid = svc.convert_one(ico_src, Format("ico", IMAGE))
svc.wait_all()
job = svc.status(jid)
ico_out = job.output if job and job.status == "done" else None
check("PNG → ICO 完成", ico_out is not None and ico_out.suffix == ".ico",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
if ico_out and ico_out.is_file():
    with Image.open(ico_out) as im:
        fmt, size = im.format, im.size
        sizes = set(im.info.get("sizes", []))
        mode = im.mode
    check("产物是多尺寸 ICO（16/32/48/256）",
          fmt == "ICO" and size == (256, 256) and mode == "RGBA"
          and {(16, 16), (32, 32), (48, 48), (256, 256)} <= sizes,
          f"{fmt} {size} {mode} {sorted(sizes)}")

small_src = TMP / "icon_small.png"
Image.new("RGBA", (12, 8), (200, 50, 50, 255)).save(small_src)
jid = svc.convert_one(small_src, Format("ico", IMAGE))
svc.wait_all()
job = svc.status(jid)
small_ico = job.output if job and job.status == "done" else None
if small_ico and small_ico.is_file():
    with Image.open(small_ico) as im:
        small_size, small_sizes = im.size, set(im.info.get("sizes", []))
    check("小图不做无意义放大，只保留不超过原图的尺寸",
          small_size == (12, 12) and small_sizes == {(12, 12)},
          f"{small_size} {sorted(small_sizes)}")
else:
    check("小图不做无意义放大，只保留不超过原图的尺寸", False,
          str(job.error if job else "no job"))

renamed = TMP / "icon_renamed.dat"
shutil.copyfile(ico_out, renamed) if ico_out and ico_out.is_file() else None
check("ICO 魔数探测（改名 .dat 仍识别）",
      ico_out is not None and detector.detect(renamed).ext == "ico",
      detector.detect(renamed).ext if ico_out else "无产物")

if ico_out and ico_out.is_file():
    ico_targets2 = [t.ext for t in svc.targets_for(ico_out)]
    check("ICO 可作为源再转其他图片", "png" in ico_targets2 and "ico" in ico_targets2,
          str(ico_targets2))
    jid = svc.convert_one(ico_out, Formats.PNG)
    svc.wait_all()
    job = svc.status(jid)
    if job and job.status == "done" and job.output:
        with Image.open(job.output) as im:
            check("ICO → PNG 可读且尺寸正确",
                  im.format == "PNG" and im.size == (256, 256), f"{im.format} {im.size}")
    else:
        check("ICO → PNG 可读且尺寸正确", False, str(job.error if job else "no job"))

print(f"\n=== 结果：{passed} 通过 / {failed} 失败 ===")
sys.exit(1 if failed else 0)

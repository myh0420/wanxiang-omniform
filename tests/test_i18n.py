"""国际化底座验收：语言注册、别名归一化、回退链、内置/外部语言包。"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from infrastructure.locale_packs import (  # noqa: E402
    LocalePackError,
    build_pack,
    install_pack,
    read_pack,
    uninstall_pack,
    verify_pack,
)
from infrastructure.locale_release import release_locales  # noqa: E402
from infrastructure.locale_store import (  # noqa: E402
    LocaleStoreError,
    apply_updates,
    catalog_status,
    check_url,
    compare_versions,
    entry_status,
    generate_keypair,
    install_entry,
    load_catalog,
    load_trusted_keys,
    sign_data,
    update_entries,
    verify_signature,
)
from infrastructure.locales import LocaleService  # noqa: E402
from infrastructure.output_naming import output_label, output_suffix  # noqa: E402
from infrastructure.pseudo_locale import (  # noqa: E402
    pseudo_text,
    write_pseudo_locale,
)

FAILED = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global FAILED
    if condition:
        print(f"[ok] {name}")
    else:
        FAILED += 1
        print(f"[FAIL] {name} {detail}")


service = LocaleService()
check("默认语言为 zh-CN", service.default == "zh-CN", service.default)
check("注册表包含中、英、阿三种语言",
      {item.code for item in service.languages} == {"zh-CN", "en", "ar"},
      str([item.code for item in service.languages]))
production_keys = load_trusted_keys(ROOT / "locales" / "trusted_keys.json")
check("生产语言包公钥已内置",
      set(production_keys) == {"omniform-locale-2026"}
      and len(production_keys["omniform-locale-2026"]) == 32,
      str(sorted(production_keys)))
web_api_text = (ROOT / "src" / "interfaces" / "web_api.py").read_text(
    encoding="utf-8")
check("默认语言包目录指向 GitHub 发布仓库",
      "wanxiang-omniform-locales/" in web_api_text
      and "releases/latest/download/catalog.json" in web_api_text)
check("zh 归一化到 zh-CN", service.normalize("zh") == "zh-CN", str(service.normalize("zh")))
check("en-US 归一化到 en", service.normalize("en-US") == "en", str(service.normalize("en-US")))
check("ar-EG 归一化到 ar", service.normalize("ar-EG") == "ar",
      str(service.normalize("ar-EG")))
check("阿拉伯语方向为 RTL",
      service.get("ar") is not None and service.get("ar").direction == "rtl",
      str(service.get("ar")))
check("zh_Hans 归一化到 zh-CN",
      service.normalize("zh_Hans") == "zh-CN", str(service.normalize("zh_Hans")))
check("未注册语言返回 None", service.normalize("fr-CA") is None,
      str(service.normalize("fr-CA")))
check("auto 仅在允许时保留", service.normalize("auto", allow_auto=True) == "auto"
      and service.normalize("auto") == "zh-CN")
check("英文回退链包含中文",
      service.fallback_chain("en")[:2] == ["en", "zh-CN"],
      str(service.fallback_chain("en")))

zh_ui = service.ui("zh-CN")
en_ui = service.ui("en")
check("中英语言包 key 数量一致", len(zh_ui) == len(en_ui),
      f"zh={len(zh_ui)} en={len(en_ui)}")
check("中英语言包 key 集合一致", set(zh_ui) == set(en_ui))
check("UI 词条可读取", zh_ui.get("meta.title", "").startswith("万象"),
      zh_ui.get("meta.title", ""))
ar_ui = service.ui("ar")
ar_msg = service.messages("ar")
ar_audit = service.audit("ar")
check("阿拉伯语 UI 与默认语言 key 集合一致", set(ar_ui) == set(zh_ui),
      f"ar={len(ar_ui)} zh={len(zh_ui)}")
check("阿拉伯语消息与默认语言 key 集合一致",
      set(ar_msg) == set(service.messages("zh-CN")),
      f"ar={len(ar_msg)} zh={len(service.messages('zh-CN'))}")
check("阿拉伯语语言包覆盖率 100%",
      ar_audit["coverage"]["overall"] == 1.0
      and not ar_audit["ui"]["placeholder_mismatches"]
      and not ar_audit["messages"]["placeholder_mismatches"],
      str(ar_audit["coverage"]))
check("阿拉伯语词条可读取并带 RTL 文案",
      ar_ui.get("nav.home") == "الرئيسية"
      and service.translate("ar", "http.upload_too_large", {"limit": 20})
      == "يتجاوز الرفع الحد 20 ميغابايت",
      f"{ar_ui.get('nav.home')} / "
      f"{service.translate('ar', 'http.upload_too_large', {'limit': 20})}")
check("阿拉伯语复数六个分类齐全",
      all(f"ui.files.count.{name}" in ar_ui
          for name in ("zero", "one", "two", "few", "many", "other")),
      str([k for k in ar_ui if k.startswith("ui.files.count.")]))
check("阿拉伯语复数分类词条可渲染",
      service.translate("ar", "ui.files.count.two", {"count": 2})
      == "2 ملفان"
      and service.translate("ar", "ui.files.count.many", {"count": 11})
      == "11 ملفًا",
      f"{service.translate('ar', 'ui.files.count.two', {'count': 2})} / "
      f"{service.translate('ar', 'ui.files.count.many', {'count': 11})}")
check("三语消息词条数一致且不低于基线 524 个",
      len(zh_msg := service.messages("zh-CN")) >= 524
      and len(service.messages("en")) == len(zh_msg)
      and len(ar_msg) == len(zh_msg),
      f"zh={len(zh_msg)} en={len(service.messages('en'))} ar={len(ar_msg)}")
check("三语 UI 词条键集合一致",
      set(service.ui("zh-CN")) == set(service.ui("en")) == set(ar_ui)
      and len(service.ui("zh-CN")) > 600,
      f"zh={len(service.ui('zh-CN'))} en={len(service.ui('en'))} "
      f"ar={len(ar_ui)}")
check("CLI 提示词条三语齐全",
      all(all(key in service.messages(code)
              for key in ("cli.done", "cli.failed", "cli.missing",
                          "cli.unsupported_language", "cli.watch_to",
                          "cli.watch_source", "cli.rules", "cli.watch_hint",
                          "cli.plan", "cli.giveup", "cli.retry",
                          "cli.file_failed", "cli.watch_stopped"))
          for code in ("zh-CN", "en", "ar"))
      and service.translate("en", "cli.done", {"path": "a.pdf"}) == "[Done] a.pdf"
      and service.translate("ar", "cli.failed", {"error": "سبب"}) == "[فشل] سبب",
      str(sorted(k for k in service.messages("en") if k.startswith("cli."))))
check("伪语言保留占位符并制造长度压力",
      (pseudo := pseudo_text("Hello {name}, 2 files"))
      and "{name}" in pseudo and "⟦" in pseudo and "⟧" in pseudo
      and len(pseudo) > len("Hello {name}, 2 files")
      and pseudo_text("") == "",
      pseudo)

with tempfile.TemporaryDirectory() as tmp:
    pseudo_root = Path(tmp)
    result = write_pseudo_locale(pseudo_root, service, source="en")
    pseudo_service = LocaleService(
        builtin_root=ROOT / "locales", external_root=pseudo_root)
    pseudo_info = pseudo_service.get("qps")
    pseudo_audit = pseudo_service.audit("qps")
    check("伪语言写入外部目录并可被注册表加载",
          result["ui"] == len(service.ui("en"))
          and result["messages"] == len(service.messages("zh-CN"))
          and pseudo_info is not None
          and pseudo_info.status == "experimental"
          and pseudo_info.direction == "ltr",
          f"{result} / {pseudo_info}")
    check("伪语言 key 集合与占位符完整",
          set(pseudo_service.ui("qps")) == set(service.ui("en"))
          and set(pseudo_service.messages("qps")) == set(service.messages("en"))
          and pseudo_audit["coverage"]["overall"] == 1.0
          and not pseudo_audit["ui"]["placeholder_mismatches"]
          and not pseudo_audit["messages"]["placeholder_mismatches"],
          str(pseudo_audit["coverage"]))
    check("伪语言可用于渲染 CLI 词条",
          "[Done] a.pdf" not in pseudo_service.translate(
              "qps", "cli.done", {"path": "a.pdf"})
          and "a.pdf" in pseudo_service.translate(
              "qps", "cli.done", {"path": "a.pdf"}),
          pseudo_service.translate("qps", "cli.done", {"path": "a.pdf"}))

    proc = subprocess.run(
        [str(sys.executable), str(ROOT / "scripts" / "locales_tool.py"),
         "pseudo", "--source", "en", "--out", str(pseudo_root / "tool")],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    check("locales_tool pseudo 可生成语言包",
          proc.returncode == 0
          and (pseudo_root / "tool" / "qps" / "ui.json").exists()
          and (pseudo_root / "tool" / "registry.json").exists(),
          (proc.stdout or "") + (proc.stderr or ""))

    proc = subprocess.run(
        [str(sys.executable), str(ROOT / "src" / "interfaces" / "cli.py"),
         "locales", "pseudo", "--source", "en",
         "--out", str(pseudo_root / "app")],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    check("应用 CLI locales pseudo 可生成语言包",
          proc.returncode == 0
          and (pseudo_root / "app" / "qps" / "messages.json").exists()
          and (pseudo_root / "app" / "registry.json").exists(),
          (proc.stdout or "") + (proc.stderr or ""))

check("数字样式词条三语齐全",
      all(all(f"settings.numerals{suffix}" in service.ui(code)
              for suffix in ("", "Default", "Latn", "Arab", "Hint"))
          for code in ("zh-CN", "en", "ar")),
      str([key for key in ar_ui if key.startswith("settings.numerals")]))
check("阿拉伯语字体栈与数字样式入口已落地",
      "--font-ui-ar" in (ROOT / "web" / "app.css").read_text(encoding="utf-8")
      and "Noto Naskh Arabic" in (ROOT / "web" / "app.css").read_text(encoding="utf-8")
      and "omniform.numerals" in (ROOT / "web" / "i18n.js").read_text(encoding="utf-8")
      and "numeralsSelect" in (ROOT / "web" / "index.html").read_text(encoding="utf-8"),
      "缺少字体或数字样式入口")
check("产物后缀中文保持旧命名",
      output_suffix("zh-CN", "compress", "压缩") == "-压缩"
      and output_suffix("zh-CN", "merge", "合并") == "-合并",
      output_suffix("zh-CN", "compress", "压缩"))
check("产物后缀跟随英文",
      output_suffix("en", "compress", "压缩") == "-compressed"
      and output_suffix("en", "merge", "合并") == "-merged",
      output_suffix("en", "compress", "压缩"))
check("产物后缀跟随阿拉伯语",
      output_suffix("ar", "compress", "压缩") == "-ضغط"
      and output_label("ar", "archive_bundle", "压缩包") == "أرشيف",
      f"{output_suffix('ar', 'compress', '压缩')} / "
      f"{output_label('ar', 'archive_bundle', '压缩包')}")
check("未知语言产物后缀回退中文",
      output_suffix("fr-CA", "merge", "合并") == "-合并",
      output_suffix("fr-CA", "merge", "合并"))
check("后端翻译带占位符替换",
      service.translate("en", "ui.files.count.one", {"count": 1}) == "1 file",
      service.translate("en", "ui.files.count.one", {"count": 1}))
check("未知 key 返回 fallback",
      service.translate("zh-CN", "missing.key", fallback="兜底") == "兜底")
check("消息词条可读取",
      service.translate("zh-CN", "common.canceled") == "已取消",
      service.translate("zh-CN", "common.canceled"))
zh_msg = service.messages("zh-CN")
en_msg = service.messages("en")
check("中英消息词条 key 集合一致", set(zh_msg) == set(en_msg),
      f"zh={len(zh_msg)} en={len(en_msg)}")
check("后端错误词条可本地化",
      service.translate("en", "job.source_unreadable", {"detail": "x"})
      == "Cannot read the source file: x",
      service.translate("en", "job.source_unreadable", {"detail": "x"}))
check("路由错误词条保留参数替换",
      "no conversion path was found" in service.translate(
          "en", "route.no_path",
          {"src": "pdf", "dst": "ico", "limit": 3}),
      service.translate("en", "route.no_path",
                        {"src": "pdf", "dst": "ico", "limit": 3}))
audit = service.audit("en")
check("内置英文覆盖率由实际词条计算为 100%",
      audit["coverage"]["overall"] == 1.0 and audit["coverage"]["missing"] == 0,
      str(audit["coverage"]))
check("审计结果包含无缺词的 UI 与消息包",
      not audit["ui"]["missing"] and not audit["messages"]["missing"])
check("审计能发现占位符不一致",
      service._audit_bundle({"k": "a {x}"}, {"k": "b {y}"}
                            )["placeholder_mismatches"][0]["key"] == "k")

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "fr").mkdir()
    (root / "registry.json").write_text(json.dumps({
        "languages": [{
            "code": "fr",
            "nativeName": "Français",
            "shortName": "FR",
            "aliases": ["fr-FR"],
        }],
    }, ensure_ascii=False), encoding="utf-8")
    (root / "fr" / "ui.json").write_text(json.dumps({
        "meta.title": "OmniForm · Tous les formats",
    }, ensure_ascii=False), encoding="utf-8")
    external = LocaleService(external_root=root)
    check("外部语言包可合并", external.normalize("fr-FR") == "fr",
          str(external.normalize("fr-FR")))
    check("外部语言包词条可读取",
          external.translate("fr", "meta.title") == "OmniForm · Tous les formats",
          external.translate("fr", "meta.title"))
    check("外部语言包缺词条时回退默认语言",
          external.translate("fr", "ui.target.pdf") == "PDF",
          external.translate("fr", "ui.target.pdf"))
    fr_audit = external.audit("fr")
    check("外部语言包覆盖率按实际词条计算，不谎报 100%",
          0 < fr_audit["coverage"]["overall"] < 1
          and "ui.target.pdf" in fr_audit["ui"]["missing"],
          str(fr_audit["coverage"]))

py_exe = ROOT / ".venv" / "Scripts" / "python.exe"
if not py_exe.exists():
    py_exe = Path(sys.executable)
tool = ROOT / "scripts" / "locales_tool.py"
proc = subprocess.run([str(py_exe), str(tool), "check"],
                      cwd=ROOT, capture_output=True, text=True,
                      encoding="utf-8")
check("语言包工具 check 通过", proc.returncode == 0,
      (proc.stdout or "") + (proc.stderr or ""))
proc = subprocess.run(
    [str(py_exe), str(ROOT / "src" / "interfaces" / "cli.py"),
     "locales", "check"],
    cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
check("应用 CLI locales check 可用",
      proc.returncode == 0 and "100.0%" in (proc.stdout or ""),
      (proc.stdout or "") + (proc.stderr or ""))

# CLI --language 必须一路传到 Job，不能只改提示语而产物名还是中文。
with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    try:
        import pymupdf as fitz  # PyMuPDF 新版入口
    except ImportError:  # pragma: no cover - 旧版 PyMuPDF
        import fitz  # type: ignore
    src = base / "sample.pdf"
    doc = fitz.open()
    doc.new_page(width=120, height=120)
    doc.save(str(src))
    doc.close()
    out = base / "out"
    proc = subprocess.run(
        [str(py_exe), str(ROOT / "src" / "interfaces" / "cli.py"),
         "convert", str(src), "pdf-compress", "--language", "en",
         "--output", str(out)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    outputs = list(out.glob("*.pdf"))
    check("CLI --language 让产物后缀跟随英文",
          proc.returncode == 0 and any(p.name.endswith("-compressed.pdf")
                                       for p in outputs),
          f"{[p.name for p in outputs]} {proc.stdout} {proc.stderr}")
    check("CLI --language 让完成提示跟随英文",
          "[Done]" in (proc.stdout or ""),
          (proc.stdout or "") + (proc.stderr or ""))

    proc = subprocess.run(
        [str(py_exe), str(ROOT / "src" / "interfaces" / "cli.py"),
         "convert", str(src), "pdf-compress", "--language", "fr-CA"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    invalid = (proc.stdout or "") + (proc.stderr or "")
    check("CLI 拒绝未注册语言而不是静默退回中文",
          proc.returncode != 0
          and "不支持的语言" in invalid
          and "Traceback" not in invalid,
          invalid)

    watch_dir = base / "watch"
    watch_dir.mkdir()
    (watch_dir / "sample.pdf").write_bytes(src.read_bytes())
    proc = subprocess.run(
        [str(py_exe), str(ROOT / "src" / "interfaces" / "cli.py"),
         "watch", str(watch_dir), "--target", "txt", "--dry-run", "--once",
         "--include-existing", "--language", "en"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    watch_out = (proc.stdout or "") + (proc.stderr or "")
    check("CLI watch 生命周期日志跟随英文",
          proc.returncode == 0
          and "Watching:" in watch_out
          and "Rules:" in watch_out
          and "Press Ctrl+C to stop." in watch_out
          and "[Plan]" in watch_out,
          watch_out)

with tempfile.TemporaryDirectory() as tmp:
    out = Path(tmp) / "en.csv"
    proc = subprocess.run(
        [str(py_exe), str(tool), "export", "--code", "en", "--out", str(out)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    rows = out.read_text(encoding="utf-8-sig").splitlines() if out.is_file() else []
    check("语言包工具可导出全部词条",
          proc.returncode == 0
          and len(rows) == 1 + len(zh_ui) + len(zh_msg),
          f"rows={len(rows)} {proc.stderr}")
    proc = subprocess.run(
        [str(py_exe), str(tool), "import", "--code", "en", "--input", str(out)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    check("语言包工具导入默认只校验不写文件",
          proc.returncode == 0 and "未写入" in (proc.stdout or ""),
          (proc.stdout or "") + (proc.stderr or ""))

    bad = Path(tmp) / "bad.csv"
    bad.write_text("bundle,key,source,target\n"
                   "ui,meta.title,万象,Hello {foo}\n",
                   encoding="utf-8-sig")
    proc = subprocess.run(
        [str(py_exe), str(tool), "import", "--code", "en",
         "--input", str(bad)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    check("语言包工具拒绝占位符不一致的导入",
          proc.returncode == 2 and "占位符不一致" in (proc.stderr or ""),
          (proc.stdout or "") + (proc.stderr or ""))

    pack_zip = Path(tmp) / "en.zip"
    proc = subprocess.run(
        [str(py_exe), str(tool), "pack", "--code", "en",
         "--out", str(pack_zip), "--version", "2.0.0"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    check("语言包工具 pack 可生成安装包",
          proc.returncode == 0 and pack_zip.is_file(), proc.stderr)
    proc = subprocess.run(
        [str(py_exe), str(tool), "verify", "--zip", str(pack_zip)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    check("语言包工具 verify 可校验安装包",
          proc.returncode == 0 and "校验通过" in (proc.stdout or ""),
          (proc.stdout or "") + (proc.stderr or ""))
    installed_root = Path(tmp) / "cli-installed"
    proc = subprocess.run(
        [str(py_exe), str(tool), "install", "--zip", str(pack_zip),
         "--root", str(installed_root)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    check("语言包工具 install 可写入外部目录",
          proc.returncode == 0
          and (installed_root / "en" / "ui.json").is_file()
          and (installed_root / "registry.json").is_file(),
          (proc.stdout or "") + (proc.stderr or ""))

pack = build_pack("en", en_ui, en_msg, service.get("en").as_dict(),
                  version="9.9.9", author="test")
parsed = verify_pack(pack, service)
check("语言包可打包并通过结构/占位符校验",
      parsed["manifest"]["version"] == "9.9.9"
      and len(parsed["ui"]) == len(en_ui)
      and len(parsed["messages"]) == len(en_msg),
      str(parsed["manifest"]))

with zipfile.ZipFile(io.BytesIO(pack)) as zf:
    files = {name: zf.read(name) for name in zf.namelist()}
files["ui.json"] = b'{"meta.title": "tampered"}'
tampered = io.BytesIO()
with zipfile.ZipFile(tampered, "w", zipfile.ZIP_DEFLATED) as zf:
    for name, data in files.items():
        zf.writestr(name, data)
try:
    read_pack(tampered.getvalue())
except LocalePackError as exc:
    check("语言包拒绝校验和不匹配的篡改", "校验和不匹配" in str(exc), str(exc))
else:
    check("语言包拒绝校验和不匹配的篡改", False, "未报错")

extra = io.BytesIO()
with zipfile.ZipFile(extra, "w", zipfile.ZIP_DEFLATED) as zf:
    for name, data in files.items():
        zf.writestr(name, data)
    zf.writestr("../evil.txt", b"x")
try:
    read_pack(extra.getvalue())
except LocalePackError as exc:
    check("语言包拒绝未声明文件与路径穿越", "只能包含" in str(exc), str(exc))
else:
    check("语言包拒绝未声明文件与路径穿越", False, "未报错")

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp) / "locales"
    result = install_pack(pack, root)
    installed = LocaleService(external_root=root)
    check("语言包可安装并被运行时识别",
          result["code"] == "en"
          and installed.ui("en").get("meta.title") == en_ui["meta.title"]
          and installed.get("en").version == "9.9.9"
          and installed.audit("en")["coverage"]["overall"] == 1.0,
          str(result))
    try:
        install_pack(pack, root)
    except LocalePackError as exc:
        check("同 code 重复安装默认拒绝覆盖", "已存在" in str(exc), str(exc))
    else:
        check("同 code 重复安装默认拒绝覆盖", False, "未报错")
    install_pack(pack, root, force=True)
    check("加 force 后可覆盖安装", True)

if compare_versions("1.0.0", "1.0.0") != 0 or \
        compare_versions("1.0.1", "1.0.0") <= 0 or \
        compare_versions("1.0.0-beta", "1.0.0") >= 0:
    check("SemVer 比较能区分补丁与预发布", False)
else:
    check("SemVer 比较能区分补丁与预发布", True)

try:
    check_url("http://example.com/catalog.json")
except LocaleStoreError as exc:
    check("远程目录拒绝明文 HTTP", exc.code == "locale.url_insecure", str(exc))
else:
    check("远程目录拒绝明文 HTTP", False)

private, public = generate_keypair()
trusted = {"test-key": base64.b64decode(public)}
signature = {"keyId": "test-key", **sign_data(pack, private)}
try:
    verify_signature(pack, signature, trusted, required=True)
    check("Ed25519 分离签名可通过校验", True)
except LocaleStoreError as exc:
    check("Ed25519 分离签名可通过校验", False, str(exc))

bad_signature = {"keyId": "test-key", "value":
                 base64.b64encode(b"\x00" * 64).decode("ascii")}
try:
    verify_signature(pack, bad_signature, trusted, required=True)
except LocaleStoreError as exc:
    check("篡改签名被拒绝", exc.code == "locale.signature_invalid", str(exc))
else:
    check("篡改签名被拒绝", False)

try:
    verify_signature(pack, signature, {}, required=True)
except LocaleStoreError as exc:
    check("未知签名公钥被拒绝",
          exc.code == "locale.signature_key_unknown", str(exc))
else:
    check("未知签名公钥被拒绝", False)

try:
    verify_signature(pack, None, trusted, required=True)
except LocaleStoreError as exc:
    check("强制签名时未签名包被拒绝",
          exc.code == "locale.signature_required", str(exc))
else:
    check("强制签名时未签名包被拒绝", False)


class _LocaleHandler(BaseHTTPRequestHandler):
    payloads: dict[str, bytes] = {}

    def do_GET(self) -> None:
        data = self.payloads.get(self.path)
        if data is None:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args) -> None:
        pass


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp) / "remote-locales"
    digest = hashlib.sha256(pack).hexdigest()
    catalog = {
        "schema": 1,
        "name": "test",
        "requireSignature": True,
        "locales": [{
            "code": "en",
            "version": "9.9.9",
            "url": "en.omniform-locale.zip",
            "sha256": digest,
            "size": len(pack),
            "signature": signature,
        }],
    }
    _LocaleHandler.payloads = {
        "/catalog.json": json.dumps(catalog).encode("utf-8"),
        "/en.omniform-locale.zip": pack,
    }
    catalog_server = ThreadingHTTPServer(("127.0.0.1", 0), _LocaleHandler)
    port = catalog_server.server_address[1]
    threading.Thread(target=catalog_server.serve_forever, daemon=True).start()
    try:
        loaded = load_catalog(f"http://127.0.0.1:{port}/catalog.json")
        entry = loaded["locales"][0]
        check("在线目录相对地址按目录 URL 解析",
              entry["url"] == f"http://127.0.0.1:{port}/en.omniform-locale.zip",
              entry["url"])
        try:
            install_entry(entry, root, trusted=trusted,
                          require_signature=True,
                          builtin_root=ROOT / "locales")
        except LocaleStoreError as exc:
            check("内置语言不能被远程包覆盖",
                  exc.code == "locale.builtin_readonly", str(exc))
        else:
            check("内置语言不能被远程包覆盖", False)
        result = install_entry(entry, root, trusted=trusted,
                               require_signature=True)
        installed_service = LocaleService(external_root=root)
        status = entry_status(entry, installed_service, root,
                              ROOT / "locales", trusted)
        check("在线语言包安装并按目录显示状态",
              result["signed"] and result["key_id"] == "test-key"
              and status["external"] and status["installed"]
              and not status["updateAvailable"],
              str(status))
        newer = dict(entry)
        newer["version"] = "10.0.0"
        check("已安装外部语言包可识别版本更新",
              len(update_entries({"locales": [newer]}, installed_service,
                                 root)) == 1)
        catalog_status({"locales": [newer]}, installed_service, root,
                       ROOT / "locales", trusted)
        removed = uninstall_pack("en", root)
        check("外部语言包可卸载并清理 registry",
              removed["code"] == "en" and not (root / "en").exists()
              and json.loads((root / "registry.json").read_text(
                  encoding="utf-8"))["languages"] == [])
        try:
            uninstall_pack("zh-CN", root)
        except LocalePackError as exc:
            check("内置语言包不能当作外部包卸载",
                  "不是已安装" in str(exc), str(exc))
        else:
            check("内置语言包不能当作外部包卸载", False)
    finally:
        catalog_server.shutdown()
        catalog_server.server_close()

with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)
    qps_root = base / "qps-locales"
    write_pseudo_locale(qps_root, service, source="en")
    qps_service = LocaleService(external_root=qps_root)
    private, public = generate_keypair()
    key_path = base / "release.key"
    key_path.write_text(private + "\n", encoding="ascii")

    release_one = base / "release-1"
    result_one = release_locales(
        release_one, qps_service, ["qps"], version="1.0.0",
        key_id="release-test", private_key=private,
        author="OmniForm", name="测试语言包目录")
    catalog_one = json.loads(
        (release_one / "catalog.json").read_text(encoding="utf-8"))
    entry_one = catalog_one["locales"][0]
    pack_one = (release_one / "qps-1.0.0.omniform-locale.zip").read_bytes()
    trusted_one = load_trusted_keys(release_one / "trusted_keys.json")
    check("发布流水线生成签名目录与可信公钥",
          result_one["key_id"] == "release-test"
          and catalog_one["requireSignature"] is True
          and catalog_one["locales"][0]["code"] == "qps"
          and entry_one["signature"]["keyId"] == "release-test"
          and public in (release_one / "trusted_keys.json").read_text(
              encoding="utf-8"),
          str(result_one["entries"]))
    check("发布包哈希、体积与签名可验证",
          entry_one["sha256"] == hashlib.sha256(pack_one).hexdigest()
          and entry_one["size"] == len(pack_one)
          and read_pack(pack_one)["manifest"]["version"] == "1.0.0"
          and verify_signature(
              pack_one, entry_one["signature"], trusted_one,
              required=True) == "release-test",
          f"{entry_one['sha256']} / {len(pack_one)}")

    try:
        release_locales(
            base / "release-builtin", qps_service, ["en"],
            version="1.0.0", key_id="release-test", private_key=private)
        builtin_rejected = False
    except ValueError as exc:
        builtin_rejected = "内置" in str(exc)
    check("发布流水线拒绝把内置语言写成远程包", builtin_rejected)

    proc = subprocess.run(
        [str(sys.executable), str(ROOT / "scripts" / "locales_tool.py"),
         "release", "--out", str(base / "release-cli"),
         "--code", "qps", "--version", "2.0.0", "--key", str(key_path),
         "--key-id", "release-test", "--root", str(qps_root),
         "--base-url", "http://127.0.0.1:9/"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    cli_catalog = json.loads(
        (base / "release-cli" / "catalog.json").read_text(encoding="utf-8")
    ) if (base / "release-cli" / "catalog.json").exists() else {}
    check("locales_tool release 可生成签名目录",
          proc.returncode == 0
          and cli_catalog.get("locales", [{}])[0].get("version") == "2.0.0"
          and cli_catalog["locales"][0]["url"].startswith(
              "http://127.0.0.1:9/"),
          (proc.stdout or "") + (proc.stderr or ""))

    proc = subprocess.run(
        [str(sys.executable), str(ROOT / "src" / "interfaces" / "cli.py"),
         "locales", "release", "--out", str(base / "release-app"),
         "--code", "qps", "--version", "3.0.0", "--key", str(key_path),
         "--key-id", "release-test", "--root", str(qps_root)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
    )
    app_catalog = json.loads(
        (base / "release-app" / "catalog.json").read_text(encoding="utf-8")
    ) if (base / "release-app" / "catalog.json").exists() else {}
    check("应用 CLI locales release 可生成签名目录",
          proc.returncode == 0
          and app_catalog.get("locales", [{}])[0].get("version") == "3.0.0"
          and app_catalog["locales"][0]["signature"]["keyId"] == "release-test",
          (proc.stdout or "") + (proc.stderr or ""))

    _LocaleHandler.payloads = {}
    catalog_server = ThreadingHTTPServer(("127.0.0.1", 0), _LocaleHandler)
    port = catalog_server.server_address[1]
    threading.Thread(target=catalog_server.serve_forever, daemon=True).start()
    try:
        base_url = f"http://127.0.0.1:{port}/"
        rel_one = base / "release-remote-1"
        rel_ten = base / "release-remote-10"
        release_locales(
            rel_one, qps_service, ["qps"], version="1.0.0",
            key_id="release-test", private_key=private,
            base_url=base_url)
        release_locales(
            rel_ten, qps_service, ["qps"], version="10.0.0",
            key_id="release-test", private_key=private,
            base_url=base_url)
        _LocaleHandler.payloads = {
            "/catalog-1.json": (rel_one / "catalog.json").read_bytes(),
            "/qps-1.0.0.omniform-locale.zip":
                (rel_one / "qps-1.0.0.omniform-locale.zip").read_bytes(),
            "/catalog-10.json": (rel_ten / "catalog.json").read_bytes(),
            "/qps-10.0.0.omniform-locale.zip":
                (rel_ten / "qps-10.0.0.omniform-locale.zip").read_bytes(),
        }
        install_root = base / "installed"
        trusted = load_trusted_keys(rel_one / "trusted_keys.json")
        loaded_one = load_catalog(f"{base_url}catalog-1.json")
        installed = install_entry(
            loaded_one["locales"][0], install_root, trusted=trusted,
            require_signature=True)
        installed_service = LocaleService(external_root=install_root)
        check("发布目录可被远程安装并验签",
              installed["signed"] and installed["key_id"] == "release-test"
              and installed_service.normalize("qps") == "qps",
              str(installed))

        loaded_ten = load_catalog(f"{base_url}catalog-10.json")
        updated = apply_updates(
            loaded_ten, installed_service, install_root,
            trusted=trusted, require_signature=True)
        installed_service.reload()
        info = installed_service.get("qps")
        check("发布目录可被批量更新到新版本",
              updated["updated"] == 1 and info is not None
              and info.version == "10.0.0",
              str(updated))

        removed = uninstall_pack("qps", install_root)
        check("发布目录安装后可卸载并清理注册表",
              removed["code"] == "qps"
              and not (install_root / "qps").exists()
              and json.loads((install_root / "registry.json").read_text(
                  encoding="utf-8"))["languages"] == [],
              str(removed))
    finally:
        catalog_server.shutdown()
        catalog_server.server_close()

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp) / "rtl-locales"
    for code, _direction in (("ar", "rtl"), ("xx", "diagonal")):
        folder = root / code
        folder.mkdir(parents=True)
        (folder / "ui.json").write_text('{"meta.title": "test"}', encoding="utf-8")
        (folder / "messages.json").write_text("{}", encoding="utf-8")
    (root / "registry.json").write_text(json.dumps({
        "schema": 1,
        "default": "zh-CN",
        "fallback": ["en", "zh-CN"],
        "languages": [
            {"code": "ar", "nativeName": "العربية", "englishName": "Arabic",
             "shortName": "AR", "dir": "rtl"},
            {"code": "xx", "nativeName": "Test", "englishName": "Test",
             "shortName": "XX", "dir": "diagonal"},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    rtl_service = LocaleService(external_root=root)
    ar = rtl_service.get("ar")
    xx = rtl_service.get("xx")
    check("RTL 语言方向被识别",
          ar is not None and ar.direction == "rtl",
          str(ar.as_dict() if ar else None))
    check("非法语言方向回退 ltr",
          xx is not None and xx.direction == "ltr",
          str(xx.as_dict() if xx else None))

if FAILED:
    print(f"\n{FAILED} 项失败")
    raise SystemExit(1)
print("\n国际化底座测试全部通过")

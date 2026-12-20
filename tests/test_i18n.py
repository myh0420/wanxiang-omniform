"""国际化底座验收：语言注册、别名归一化、回退链、内置/外部语言包。"""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from infrastructure.locale_packs import (  # noqa: E402
    LocalePackError,
    build_pack,
    install_pack,
    read_pack,
    verify_pack,
)
from infrastructure.locales import LocaleService  # noqa: E402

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
check("注册表包含中英两种语言",
      {item.code for item in service.languages} == {"zh-CN", "en"},
      str([item.code for item in service.languages]))
check("zh 归一化到 zh-CN", service.normalize("zh") == "zh-CN", str(service.normalize("zh")))
check("en-US 归一化到 en", service.normalize("en-US") == "en", str(service.normalize("en-US")))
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

if FAILED:
    print(f"\n{FAILED} 项失败")
    raise SystemExit(1)
print("\n国际化底座测试全部通过")

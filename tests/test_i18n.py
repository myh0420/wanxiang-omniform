"""国际化底座验收：语言注册、别名归一化、回退链、内置/外部语言包。"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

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

if FAILED:
    print(f"\n{FAILED} 项失败")
    raise SystemExit(1)
print("\n国际化底座测试全部通过")

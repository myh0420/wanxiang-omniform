"""字体闸门：族名归一、缺失判定、白名单边界、决策落盘。

这批用例盯的是「用户会被误导」的地方，而不是函数覆盖率：

1. **假阴性**：本机明明装了微软雅黑，PDF 里写 ``MicrosoftYaHei``，不能被判成
   缺失 —— 那会让用户去下载一个自己已经有的字体。
2. **探测不可靠时不能报缺失**：macOS 拿不到族名、Linux 没装 fontconfig 时只能
   说「不确定」，说成「没装」同样是骗人。
3. **版权边界**：白名单之外的字体（苹方、微软雅黑这类商业字体）必须没有任何
   下载路径；伪装成字体的 HTML 错误页必须在校验关被拦下，绝不装进系统。
4. **选择要生效**：用户选了「用宋体」，产物里就得是宋体；没勾「记住」时至少
   这一次要生效，勾了才落盘。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from infrastructure import fonts as font_module  # noqa: E402
from infrastructure.engines import fontpack  # noqa: E402

# 真实样本 PDF 不入库（含个人文档内容）：需要时用环境变量指过去，没设就跳过。
# 以前这里写死了某台机器桌面上的绝对路径，等于把用户名和一份具体文档名带进仓库。
_PDF_ENV = os.environ.get("OMNIFORM_TEST_PDF", "").strip()
PDF_SAMPLE = Path(_PDF_ENV) if _PDF_ENV else None
NOTO_CACHE = ROOT / "data" / "fonts" / "cache" / "NotoSansSC-VF.ttf"
ON_WINDOWS = sys.platform == "win32"


# ------------------------------------------------------------------ 族名归一


def test_norm_key_keeps_chinese():
    """中文族名必须留下字，不能折成空串。

    早先只保留 ``[0-9a-z]`` 的写法会把「宋体」折成 ``""``，集合里混进一个空
    键，任何中文字体名都能「撞」上它，于是没装的字体被报成已装。
    """
    assert font_module.norm_key("微软雅黑") == "微软雅黑"
    assert font_module.norm_key("宋体") == "宋体"
    assert font_module.norm_key("") == ""
    assert font_module.norm_key("Microsoft YaHei") == "microsoftyahei"


def test_canonical_folds_bilingual_family_names():
    """同一字体的中英文名、PostScript 名要折到同一个代表名。"""
    pairs = [
        ("MicrosoftYaHei", "微软雅黑"),
        ("Microsoft YaHei UI", "微软雅黑"),
        ("TimesNewRomanPSMT", "Times New Roman"),
        ("ArialMT", "Arial"),
        ("PingFangSC-Regular", "苹方-简"),
        ("STSong", "宋体"),
        ("Noto Sans SC", "思源黑体 SC"),
    ]
    for a, b in pairs:
        assert font_module.canonical_key(a) == font_module.canonical_key(b), (a, b)


def test_clean_font_name_strips_subset_and_style():
    """PDF 的 ``ABCDEF+Family-Style,Bold`` 要能还原成家族名。"""
    assert font_module.clean_font_name("ABCDEF+STSong-Light,Bold") == "STSong"
    assert font_module.clean_font_name("PingFangSC-Regular") == "PingFangSC"
    assert font_module.clean_font_name("TimesNewRomanPSMT Italic") == "TimesNewRomanPSMT"
    assert font_module.clean_font_name("STSong_Light") == "STSong"


def test_substitute_never_returns_commercial_source_font():
    """替代建议只能是免费/系统自带的那一类，不能把商业字体写回文档。"""
    subs = font_module.substitute_for("PingFangSC-Regular")
    assert "微软雅黑" in subs
    # 苹方自己是商业字体，绝不能作为「替代方案」出现（那等于让 Word 去找它）
    assert all("苹方" not in s for s in subs)


# ------------------------------------------------------------------ 本机探测


@pytest.mark.skipif(not ON_WINDOWS, reason="注册表探测只在 Windows 生效")
def test_installed_font_keys_reads_windows_registry():
    """Windows 上必须读得出中文字体，且拆分合并值名。"""
    keys, reliable = font_module.installed_font_keys()
    assert reliable is True
    assert len(keys) > 50, "注册表读到的字体数量明显偏少"
    # 「Microsoft YaHei & Microsoft YaHei UI (TrueType)」这类合并值名必须拆开
    assert font_module.canonical_key("宋体") in {font_module.canonical_key(k) for k in keys}
    assert font_module.canonical_key("Arial") in {font_module.canonical_key(k) for k in keys}


def test_preflight_never_reports_missing_when_probe_unreliable(monkeypatch, tmp_path):
    """探测不可靠时只报清单，不判缺失 —— 「不知道」不能当「没装」。"""
    docx = _make_docx(tmp_path / "probe.docx", {"Whatever Font": "测试文字"})
    monkeypatch.setattr(font_module, "installed_font_keys", lambda: (set(), False))

    report = font_module.preflight(docx)

    assert report["detected"] is True
    assert report["reliable"] is False
    assert report["missing"] == []
    assert report["needs_decision"] is False
    assert report["fonts"][0]["installed"] is False


# ------------------------------------------------------------------ 预检报告


def test_preflight_flags_missing_font_with_substitutes(monkeypatch, tmp_path):
    """本机确实没有的字体要判缺失，并给出替代与可下载项。"""
    docx = _make_docx(tmp_path / "missing.docx",
                      {"PingFangSC-Regular": "缺字测试", "Arial": "latin"})
    monkeypatch.setattr(
        font_module, "installed_font_keys",
        lambda: ({"arial"}, True))          # 只装 Arial，苹方没装

    catalog = fontpack.catalog_view()
    report = font_module.preflight(docx, catalog=catalog)

    assert report["needs_decision"] is True
    # 报告里的 name 是剥掉样式后缀的家族名，raw 保留 PDF 里的原始写法
    missing = {row["raw"]: row for row in report["missing"]}
    assert "PingFangSC-Regular" in missing
    row = missing["PingFangSC-Regular"]
    assert row["name"] == "PingFangSC"
    assert row["key"] == "pingfangsc"
    assert row["installed"] is False
    assert "微软雅黑" in row["substitutes"]
    # 只有白名单里的开源字体才会给出下载入口
    assert row["downloadable"]["id"] == "noto-sans-sc"
    assert "arial" not in {k.lower() for k in missing}


def test_preflight_carries_remembered_decision(monkeypatch, tmp_path):
    """记住过的选择要回填到预检结果，前端才不会反复问同一个字体。"""
    docx = _make_docx(tmp_path / "decided.docx", {"PingFangSC-Regular": "重复询问"})
    monkeypatch.setattr(font_module, "installed_font_keys", lambda: (set(), True))

    report = font_module.preflight(docx, decisions={"pingfangsc": "宋体"})

    assert report["fonts"][0]["decision"] == "宋体"


def test_preflight_says_whether_substitutes_are_installed(monkeypatch, tmp_path):
    """替代字体自己装没装，必须分开报。

    只说「缺苹方，将用微软雅黑」时，用户没法判断转换到底会不会真的换上可用
    字体；如果微软雅黑也没有，产物还是回退字体，而他打开 docx 才发现。
    """
    docx = _make_docx(tmp_path / "subs.docx", {"PingFangSC-Regular": "替代是否就绪"})
    # 本机只装了微软雅黑
    monkeypatch.setattr(
        font_module, "installed_font_keys",
        lambda: ({font_module.norm_key("微软雅黑")}, True))

    row = font_module.preflight(docx)["fonts"][0]

    assert "微软雅黑" in row["substitutes_ready"]
    assert "思源黑体 SC" in row["substitutes_missing"]
    assert not set(row["substitutes_ready"]) & set(row["substitutes_missing"])


def test_preflight_reports_no_ready_substitute_when_none_installed(monkeypatch, tmp_path):
    """一个替代都没有时不能假装就绪（界面要提示「替代也没有」）。"""
    docx = _make_docx(tmp_path / "nosub.docx", {"PingFangSC-Regular": "全缺"})
    monkeypatch.setattr(font_module, "installed_font_keys", lambda: (set(), True))

    row = font_module.preflight(docx)["fonts"][0]

    assert row["substitutes_ready"] == []
    assert row["substitutes_missing"], "替代列表不该为空"


@pytest.mark.skipif(
    PDF_SAMPLE is None or not PDF_SAMPLE.is_file(),
    reason="需要一份真实 PDF 样本：设 OMNIFORM_TEST_PDF 指过去")
def test_preflight_on_real_pdf_separates_installed_and_missing():
    """真实样本：苹方判缺失、Times 判已装（本机 Office 自带）。"""
    report = font_module.preflight(PDF_SAMPLE)

    assert report["detected"] is True
    rows = {row["name"]: row for row in report["fonts"]}
    assert "PingFangSC" in rows
    assert rows["PingFangSC"]["chars"] > 1000
    assert rows["TimesNewRomanPSMT"]["installed"] is True


# ------------------------------------------------------------------ 版权边界


def test_fontpack_rejects_any_id_outside_whitelist():
    """白名单之外没有任何下载路径 —— 这是版权边界，不是参数校验。"""
    for font_id in ("pingfang", "microsoft-yahei", "simsun", "../../etc/passwd"):
        with pytest.raises(fontpack.FontPackError) as info:
            fontpack.install(font_id)
        assert info.value.code == "font.not_allowed"


def test_fontpack_rejects_html_disguised_as_font(tmp_path):
    """下到错误页/HTML 时必须拦在安装之前（魔数这一关）。"""
    fake = tmp_path / "NotoSansSC-VF.ttf"
    fake.write_bytes(b"<html><body>" + b"404 Not Found " * 500 + b"</body></html>")
    with pytest.raises(fontpack.FontPackError) as info:
        fontpack.validate_font_file(fake, "Noto Sans SC")
    assert info.value.code == "font.download_invalid"


def test_fontpack_rejects_font_with_wrong_family(monkeypatch, tmp_path):
    """族名对不上就拒装：装进去之后 Word 依然找不到，界面却会说「已安装」。"""
    pytest.importorskip("fontTools")
    if not NOTO_CACHE.is_file():
        pytest.skip("缓存里没有思源黑体，跳过族名校验")
    with pytest.raises(fontpack.FontPackError) as info:
        fontpack.validate_font_file(NOTO_CACHE, "宋体")
    assert info.value.code == "font.download_invalid"


@pytest.mark.skipif(not NOTO_CACHE.is_file(), reason="缓存里没有思源黑体")
def test_fontpack_accepts_real_noto_sans():
    """真字体要过全部三关，并报出可变字体与字形数。"""
    info = fontpack.validate_font_file(NOTO_CACHE, "Noto Sans SC")
    assert info["checked"] == "full"
    assert info["variable"] is True
    assert info["glyphs"] > 1000


def test_fontpack_catalog_hides_oversized_serif():
    """25MB 的思源宋体不进下载候选，但目录本身仍可查（include_hidden）。"""
    visible = fontpack.catalog_view()
    assert "noto-sans-sc" in visible
    assert "noto-serif-sc" not in visible
    assert "noto-serif-sc" in fontpack.catalog_view(include_hidden=True)
    # 界面上不该看到镜像地址
    assert all("url" not in meta for meta in visible.values())


# ------------------------------------------------------------------ 决策生效


def test_font_overrides_reach_document_engine():
    """前端选的替代字体必须真的改写 pdf2docx 写入的字体名。"""
    from infrastructure.engines.document import (
        DocumentEngine,
        set_font_overrides,
    )

    try:
        set_font_overrides({})
        assert DocumentEngine._clean_font_name("PingFangSC-Regular") == "微软雅黑"

        set_font_overrides({"pingfangsc": "宋体"})
        assert DocumentEngine._clean_font_name("PingFangSC-Regular") == "宋体"

        # 英文族名同样要命中同一条覆盖（PDF 里两种写法都可能出现）
        assert DocumentEngine._clean_font_name("PingFangSC-Semibold") == "宋体"
    finally:
        set_font_overrides({})


def test_remembered_decision_persists_and_can_be_forgotten(tmp_path, monkeypatch):
    """勾了「记住」就落盘；下次启动仍生效；想重问一次能忘掉。"""
    from infrastructure.config import ConfigStore
    from interfaces import web_api

    store = ConfigStore(tmp_path / "config.json")
    monkeypatch.setattr(web_api, "_config_store", store)
    monkeypatch.setattr(web_api, "FONT_SESSION_DECISIONS", {})

    applied = web_api.remember_font_decision("PingFangSC-Regular", "宋体")
    assert applied.get("pingfangsc") == "宋体"
    assert store.get("font_decisions") == {"pingfangsc": "宋体"}

    web_api.forget_font_decision("PingFangSC-Regular")
    assert store.get("font_decisions") == {}
    assert web_api.effective_font_decisions() == {}


def test_session_only_decision_applies_without_writing_config(tmp_path, monkeypatch):
    """没勾「记住」时这次也要生效，但配置里不能留下痕迹。"""
    from infrastructure.config import ConfigStore
    from interfaces import web_api

    store = ConfigStore(tmp_path / "config.json")
    monkeypatch.setattr(web_api, "_config_store", store)
    monkeypatch.setattr(web_api, "FONT_SESSION_DECISIONS", {})

    web_api.remember_font_decision("PingFangSC-Regular", "思源黑体 SC",
                                   persist=False)

    assert store.get("font_decisions") is None
    assert web_api.effective_font_decisions().get("pingfangsc") == "思源黑体 SC"
    assert web_api.font_decisions() == {}


def test_decision_rejects_empty_input(tmp_path, monkeypatch):
    """空字体名/空替代名不能写进配置，否则会出现一个谁都命中不了的键。"""
    from infrastructure.config import ConfigStore
    from interfaces import web_api

    store = ConfigStore(tmp_path / "config.json")
    monkeypatch.setattr(web_api, "_config_store", store)
    monkeypatch.setattr(web_api, "FONT_SESSION_DECISIONS", {})

    assert web_api.remember_font_decision("", "宋体") == {}
    assert web_api.remember_font_decision("PingFangSC", "   ") == {}
    assert store.get("font_decisions") is None


# ------------------------------------------------------------------ 辅助


def _make_docx(path: Path, runs: dict[str, str]) -> Path:
    """造一份指定字体名的 docx：``{字体名: 文字}``，每个字体名一个段落。"""
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Pt

    document = Document()
    for family, text in runs.items():
        para = document.add_paragraph()
        run = para.add_run(text)
        run.font.size = Pt(12)
        rf = run._element.get_or_add_rPr().get_or_add_rFonts()
        rf.set(qn("w:eastAsia"), family)
        rf.set(qn("w:ascii"), family)
    document.save(str(path))
    return path

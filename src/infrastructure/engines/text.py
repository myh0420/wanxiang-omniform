"""文本/Markdown/HTML 引擎：轻量、纯 Python，不依赖 LibreOffice。

- Markdown → HTML：python-markdown（表格、围栏代码、有序/无序列表）
- HTML → Markdown：markdownify（标题、链接、列表、表格）
- HTML/Markdown → TXT：BeautifulSoup 提取可读文本，表格按行展开
- TXT → Markdown：保留原文，只统一换行与结尾

Markdown/HTML → PDF/DOCX 不在这里硬做，交给多跳路由：
md → html → pdf/docx，复用现有 LibreOffice 引擎。
"""
from __future__ import annotations

import html as _html
import re
from pathlib import Path

from domain.model import Job, Result
from infrastructure.textio import read_text, write_text

_MD_EXTENSIONS = ("tables", "fenced_code", "sane_lists")


class TextEngine:
    """文本型转换引擎。"""

    def available(self) -> bool:
        try:
            import bs4  # noqa: F401
            import markdown  # noqa: F401
            import markdownify  # noqa: F401
            return True
        except ImportError:
            return False

    def run(self, job: Job, preset: dict, output: object) -> Result:
        try:
            import markdown
            from bs4 import BeautifulSoup, NavigableString
            from markdownify import markdownify
        except ImportError:
            return Result.failure(
                "Markdown/HTML 转换需要 markdown、markdownify、beautifulsoup4："
                "请先运行安装依赖脚本。"
            )

        src = Path(job.primary_source)
        target = job.target_format.ext.lower()
        src_ext = str(preset.get("src_ext") or src.suffix.lstrip(".")).lower()

        try:
            text = read_text(src)
            if src_ext in ("html", "htm"):
                html = text
            elif src_ext in ("md", "markdown"):
                html = self._markdown_html(markdown, text)
            elif src_ext == "txt":
                html = ""
            else:
                return Result.failure(f"不支持的文本源格式：{src_ext or '未知'}")

            output = Path(output)
            if target == "html":
                if src_ext not in ("md", "markdown"):
                    return Result.failure("只有 Markdown 可以直接转换为 HTML。")
                write_text(output, self._html_document(html, src.stem))
            elif target == "md":
                if src_ext in ("html", "htm"):
                    body = markdownify(html, heading_style="ATX", bullets="-")
                elif src_ext == "txt":
                    body = text
                else:
                    return Result.failure("只有 HTML / TXT 可以直接转换为 Markdown。")
                write_text(output, self._clean_markdown(body))
            elif target == "txt":
                if src_ext == "txt":
                    body = text
                else:
                    body = self._html_text(BeautifulSoup, NavigableString, html)
                write_text(output, self._clean_text(body))
            else:
                return Result.failure(f"不支持的文本目标格式：{target}")
        except (OSError, UnicodeError) as exc:
            return Result.failure(f"读取文本失败：{exc}")
        except Exception as exc:
            return Result.failure(f"文本转换失败：{type(exc).__name__}: {exc}")

        job.progress = 1.0
        return Result.success(output)

    # ---------------------------------------------------------------- 内部
    @staticmethod
    def _markdown_html(markdown, text: str) -> str:
        return markdown.markdown(text, extensions=list(_MD_EXTENSIONS))

    @staticmethod
    def _html_document(body: str, title: str) -> str:
        safe_title = _html.escape(title or "文档")
        return (
            "<!doctype html>\n<html lang=\"zh-CN\">\n<head>\n"
            "<meta charset=\"utf-8\">\n"
            f"<title>{safe_title}</title>\n"
            "<style>body{max-width:860px;margin:2rem auto;padding:0 1rem;"
            "font-family:system-ui,-apple-system,'Segoe UI',sans-serif;"
            "line-height:1.75;color:#1f2328}"
            "pre{background:#f6f8fa;padding:1rem;overflow:auto;border-radius:6px}"
            "code{font-family:ui-monospace,SFMono-Regular,Consolas,monospace}"
            "table{border-collapse:collapse}td,th{border:1px solid #d0d7de;"
            "padding:.4rem .7rem}blockquote{border-left:4px solid #d0d7de;"
            "margin-left:0;padding-left:1rem;color:#57606a}</style>\n"
            "</head>\n<body>\n"
            f"{body}\n"
            "</body>\n</html>\n"
        )

    @staticmethod
    def _html_text(BeautifulSoup, NavigableString, html: str) -> str:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript", "template"]):
            tag.decompose()
        for br in soup.find_all("br"):
            br.replace_with(NavigableString("\n"))
        for hr in soup.find_all("hr"):
            hr.replace_with(NavigableString("\n---\n"))

        # 表格按行展开，单元格用制表符分隔，粘进 Excel 仍可用
        for table in soup.find_all("table"):
            lines: list[str] = []
            for row in table.find_all("tr"):
                cells = [c.get_text(" ", strip=True) for c in row.find_all(["th", "td"])]
                if cells:
                    lines.append("\t".join(cells))
            table.replace_with(NavigableString("\n" + "\n".join(lines) + "\n"))

        text = soup.get_text("\n")
        return text

    @staticmethod
    def _clean_markdown(text: str) -> str:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        return text + "\n"

    @staticmethod
    def _clean_text(text: str) -> str:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = [line.rstrip() for line in text.split("\n")]
        text = "\n".join(lines)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        return text + "\n"

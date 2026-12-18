"""邮件引擎：EML / MSG → HTML / TXT / PDF。

EML 用标准库 email 解析，MSG 用 extract-msg 读取 Outlook 复合文档。
邮件正文里的 cid: 内嵌图片会转成 data URI，附件不落盘，只在正文末尾列出
文件名、类型和大小；这样转换结果始终是一个文件，不产生附属目录。
"""
from __future__ import annotations

import base64
import html
import mimetypes
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from email import policy
from email.header import decode_header, make_header
from email.message import Message
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import unquote

from domain.model import Job, Result

from .document import DocumentEngine


@dataclass
class Attachment:
    name: str
    content_type: str = ""
    size: int = 0
    cid: str = ""
    data: bytes = b""


@dataclass
class MailData:
    subject: str = ""
    sender: str = ""
    to: str = ""
    cc: str = ""
    date: str = ""
    text: str = ""
    html: str = ""
    attachments: list[Attachment] = field(default_factory=list)


def _header(value: object) -> str:
    """解码 RFC 2047 邮件头；坏数据不让整封邮件失败。"""
    raw = str(value or "")
    if not raw:
        return ""
    try:
        return str(make_header(decode_header(raw))).strip()
    except Exception:
        return raw.strip()


def _decode_bytes(data: bytes, charset: str = "") -> str:
    for enc in (charset, "utf-8", "utf-16", "gb18030", "latin-1"):
        if not enc:
            continue
        try:
            return data.decode(enc, errors="strict")
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace")


def _part_text(part: Message) -> str:
    payload = part.get_payload(decode=True)
    if payload is None:
        raw = part.get_payload()
        return raw if isinstance(raw, str) else str(raw or "")
    if isinstance(payload, str):
        return payload
    return _decode_bytes(payload, part.get_content_charset() or "")


def _part_bytes(part: Message) -> bytes:
    payload = part.get_payload(decode=True)
    if isinstance(payload, bytes):
        return payload
    if isinstance(payload, str):
        return payload.encode("utf-8", errors="replace")
    return b""


def _attachment_name(part: Message) -> str:
    name = part.get_filename()
    if name:
        return _header(name)
    cid = (part.get("Content-ID") or "").strip("<>").strip()
    if cid:
        return f"内嵌图片-{cid[:18]}"
    return "未命名附件"


def _parse_eml(src: Path) -> MailData:
    msg = BytesParser(policy=policy.default).parsebytes(src.read_bytes())
    data = MailData(
        subject=_header(msg.get("Subject")),
        sender=_header(msg.get("From")),
        to=_header(msg.get("To")),
        cc=_header(msg.get("Cc")),
        date=_header(msg.get("Date")),
    )

    html_body = ""
    text_body = ""
    inline: dict[str, tuple[bytes, str]] = {}
    try:
        part = msg.get_body(preferencelist=("html",))
        if part is not None:
            html_body = _part_text(part)
        part = msg.get_body(preferencelist=("plain",))
        if part is not None:
            text_body = _part_text(part)
    except Exception:
        html_body = text_body = ""

    # get_body 在部分畸形邮件上会返回 None；退回手工遍历，保证正文不丢
    if not html_body and not text_body:
        for part in msg.walk():
            if part.get_content_maintype() == "multipart":
                continue
            ctype = part.get_content_type()
            if ctype == "text/html" and not html_body:
                html_body = _part_text(part)
            elif ctype == "text/plain" and not text_body:
                text_body = _part_text(part)

    for part in msg.walk():
        if part.get_content_maintype() == "multipart":
            continue
        ctype = part.get_content_type()
        cid = (part.get("Content-ID") or "").strip("<>").strip()
        filename = part.get_filename()
        disposition = (part.get_content_disposition() or "").lower()
        is_image = ctype.startswith("image/")
        if cid and is_image:
            # 有 Content-ID 的图片就是正文内嵌图，即使带了 filename 也不该
            # 再列进附件清单；文件名只用于附件情形。
            inline[cid] = (_part_bytes(part), ctype)
            continue
        if not filename and disposition != "attachment":
            continue
        payload = _part_bytes(part)
        data.attachments.append(Attachment(
            name=_attachment_name(part),
            content_type=ctype,
            size=len(payload),
            cid=cid,
            data=payload if is_image and cid else b"",
        ))

    if html_body:
        html_body = _replace_cid(html_body, inline)
    data.html = html_body
    data.text = text_body
    return data


def _parse_msg(src: Path) -> MailData:
    try:
        import extract_msg
    except ImportError as exc:
        raise RuntimeError(
            "读取 MSG 需要可选依赖 extract-msg（GPL-3.0）。主包默认不含它，"
            "请执行：python -m pip install extract-msg==0.55.0"
        ) from exc

    msg = None
    try:
        msg = extract_msg.Message(str(src))
        html_body = msg.htmlBody or b""
        if isinstance(html_body, bytes):
            html_body = _decode_bytes(html_body)
        text_body = msg.body or ""
        if isinstance(text_body, bytes):
            text_body = _decode_bytes(text_body)
        data = MailData(
            subject=_header(getattr(msg, "subject", "")),
            sender=_header(getattr(msg, "sender", "")),
            to=_header(getattr(msg, "to", "")),
            cc=_header(getattr(msg, "cc", "")),
            date=_header(getattr(msg, "date", "")),
            text=str(text_body or ""),
            html=str(html_body or ""),
        )
        for att in getattr(msg, "attachments", []) or []:
            name = (getattr(att, "longFilename", None)
                    or getattr(att, "shortFilename", None)
                    or getattr(att, "name", None) or "未命名附件")
            payload = getattr(att, "data", b"") or b""
            if isinstance(payload, str):
                payload = payload.encode("utf-8", errors="replace")
            ctype = getattr(att, "mimetype", "") or ""
            if not ctype:
                ctype = mimetypes.guess_type(str(name))[0] or "application/octet-stream"
            cid = (getattr(att, "cid", "") or "").strip("<>").strip()
            data.attachments.append(Attachment(
                name=str(name), content_type=str(ctype), size=len(payload),
                cid=cid, data=payload if ctype.startswith("image/") and cid else b"",
            ))
        return data
    finally:
        if msg is not None:
            msg.close()


def _replace_cid(body: str, inline: dict[str, tuple[bytes, str]]) -> str:
    if not inline:
        return body

    def repl(match: re.Match[str]) -> str:
        cid = unquote(match.group(1)).strip("<>")
        payload = inline.get(cid)
        if payload is None:
            return match.group(0)
        raw, ctype = payload
        encoded = base64.b64encode(raw).decode("ascii")
        return f"data:{ctype or 'image/png'};base64,{encoded}"

    return re.sub(r"cid:([^\"'\s>)]+)", repl, body, flags=re.IGNORECASE)


def _sanitize_html(body: str) -> str:
    """删掉邮件 HTML 里的脚本/表单/事件属性，避免本地打开时执行活动内容。"""
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return body
    soup = BeautifulSoup(body, "html.parser")
    for tag in soup(["script", "iframe", "object", "embed", "form", "meta", "link"]):
        tag.decompose()
    for tag in soup.find_all(True):
        for attr in list(tag.attrs):
            lower = attr.lower()
            value = tag.attrs.get(attr)
            if lower.startswith("on"):
                del tag.attrs[attr]
            elif lower in ("href", "src") and isinstance(value, str):
                if value.strip().lower().startswith("javascript:"):
                    del tag.attrs[attr]
    return str(soup)


def _plain_to_html(text: str) -> str:
    return ("<pre style=\"white-space:pre-wrap;font-family:inherit;margin:0\">"
            + html.escape(text) + "</pre>")


def _text_from_html(body: str) -> str:
    try:
        from bs4 import BeautifulSoup
        return BeautifulSoup(body, "html.parser").get_text("\n")
    except ImportError:
        return re.sub(r"<[^>]+>", "", body)


def _document(data: MailData) -> str:
    rows = [
        ("主题", data.subject),
        ("发件人", data.sender),
        ("收件人", data.to),
        ("抄送", data.cc),
        ("日期", data.date),
    ]
    header = "".join(
        f"<tr><th>{html.escape(k)}</th><td>{html.escape(v or '')}</td></tr>"
        for k, v in rows if v
    )
    body = data.html.strip() or _plain_to_html(data.text)
    body = _sanitize_html(body)

    attachment = ""
    if data.attachments:
        items = "".join(
            "<li>" + html.escape(a.name)
            + (f"（{html.escape(a.content_type)}，{a.size} 字节）" if a.content_type else "")
            + "</li>"
            for a in data.attachments
        )
        attachment = f"<h2>附件（{len(data.attachments)}）</h2><ul>{items}</ul>"

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>{html.escape(data.subject or '邮件')}</title>
<style>
body {{ font-family: "Microsoft YaHei", "PingFang SC", Arial, sans-serif; color:#1f2328;
       margin: 32px auto; max-width: 920px; line-height: 1.7; padding: 0 24px; }}
table.mail-head {{ border-collapse: collapse; width: 100%; margin-bottom: 24px; }}
table.mail-head th {{ text-align: left; width: 76px; color:#57606a; font-weight: 500;
                      padding: 5px 10px 5px 0; vertical-align: top; }}
table.mail-head td {{ padding: 5px 0; }}
h2 {{ font-size: 18px; margin-top: 28px; border-bottom: 1px solid #d0d7de; padding-bottom: 6px; }}
img {{ max-width: 100%; height: auto; }}
</style></head><body>
<table class="mail-head">{header}</table>
{body}
{attachment}
</body></html>
"""


def _text_document(data: MailData) -> str:
    lines = []
    for key, value in (("主题", data.subject), ("发件人", data.sender),
                       ("收件人", data.to), ("抄送", data.cc), ("日期", data.date)):
        if value:
            lines.append(f"{key}：{value}")
    if lines:
        lines.append("")
    text = data.text.strip()
    if not text and data.html:
        text = _text_from_html(_sanitize_html(data.html)).strip()
    lines.append(text or "（邮件没有可提取的正文）")
    if data.attachments:
        lines.append("")
        lines.append(f"附件（{len(data.attachments)}）：")
        for att in data.attachments:
            detail = f"（{att.content_type}，{att.size} 字节）" if att.content_type else ""
            lines.append(f"- {att.name}{detail}")
    return "\n".join(lines).rstrip() + "\n"


class MailEngine:
    """邮件格式引擎适配器；PDF 复用 DocumentEngine 的 LibreOffice 导出。"""

    def available(self) -> bool:
        # EML 只依赖标准库；MSG 缺少可选依赖时由 run() 给出具体安装提示，
        # 这里返回 False 会被 BaseConverter 改写成笼统的“引擎未就绪”。
        return True

    def run(self, job: Job, preset: dict, output: object) -> Result:
        src = Path(job.primary_source)
        target = job.target_format.ext.lower()
        try:
            with open(src, "rb") as fh:
                head = fh.read(8)
            # 探测器已经确认是 MSG 时才进本引擎；这里再按 OLE 魔数兜底，
            # 避免用户把 .msg 改名成 .dat 后被误当成 EML 解析。
            is_msg = src.suffix.lower() == ".msg" or head == (
                b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
            )
            data = _parse_msg(src) if is_msg else _parse_eml(src)
            job.progress = 0.35
            if target == "html":
                Path(output).write_text(_document(data), encoding="utf-8")
                return Result.success(Path(output))
            if target == "txt":
                Path(output).write_text(_text_document(data), encoding="utf-8")
                return Result.success(Path(output))
            if target == "pdf":
                return self._to_pdf(job, data, Path(output))
            return Result.failure(f"邮件暂不支持输出为 {target}")
        except Exception as exc:
            return Result.failure(f"邮件转换出错：{exc}")

    def _to_pdf(self, job: Job, data: MailData, output: Path) -> Result:
        from paths import BASE_ROOT

        tmp_root = BASE_ROOT / ".runtime" / "temp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="omniform_mail_", dir=str(tmp_root)))
        html_path = workdir / "邮件.html"
        try:
            html_path.write_text(_document(data), encoding="utf-8")
            job.progress = 0.5
            return DocumentEngine().convert_office_to(job, html_path, output, "pdf")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

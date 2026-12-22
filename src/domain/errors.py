"""失败文案到错误码的兜底归纳（纯函数，不依赖任何库）。

有些引擎把中文直接写进 `Result.failure()`：`document.py` 一处就有 614 个失败点，
逐处加 `code=` 不现实。这里只归纳“整句可翻译”的家族——加密、无可处理页面、
页码越界、表单缺失等；**带具体值或字段名的校验文案故意不归码**，因为翻译外壳
后 `{detail}` 仍是中文，混排比不翻译更糟，等参数结构化成字段后再做。

规则按顺序匹配，先具体后宽泛；认不出返回 `(None, {})`，接口层照旧显示原文。
"""

from __future__ import annotations

import re

# (文案特征, 错误码)
_FAILURE_RULES: tuple[tuple[str, str], ...] = (
    ("已加密", "pdf.encrypted"),
    ("需要密码", "pdf.encrypted"),
    ("没有 AcroForm", "pdf.no_form"),
    ("页码超出", "pdf.page_out_of_range"),
    ("上限 5000 页", "pdf.too_many_pages"),
    ("不能删除全部页面", "pdf.keep_one_page"),
    ("没有可", "pdf.no_pages"),
    ("没有页面", "pdf.no_pages"),
    ("解析失败", "document.parse_failed"),
    ("不是有效的", "document.invalid_source"),
)

_PAGE_LIMIT_RE = re.compile(r"上限 (\d+) 页")


def classify_failure(message: str) -> tuple[str | None, dict]:
    """按中文文案归出 (错误码, 参数)；认不出返回 (None, {})。"""
    text = str(message or "")
    for needle, code in _FAILURE_RULES:
        if needle not in text:
            continue
        params: dict = {}
        if code == "pdf.too_many_pages":
            found = _PAGE_LIMIT_RE.search(text)
            if found:
                params["limit"] = found.group(1)
        return code, params
    return None, {}

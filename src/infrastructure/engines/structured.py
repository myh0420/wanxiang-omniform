"""结构化配置引擎：XML / YAML / TOML / INI / properties ↔ JSON。

设计原则：先把源文件解析成 Python 对象，再按目标格式序列化；不做字符串
替换。嵌套结构保留在 YAML / TOML / XML 中；INI 和 properties 天然是平铺
键值，超出表达能力时给出明确中文原因，而不是悄悄丢字段。

XML 采用常见约定：
- 属性写成 ``@name``；
- 纯文本节点写 ``#text``；
- 同名子元素聚成数组；
- 根元素保留为顶层单键。

这个约定可逆，JSON → XML → JSON 能回到同一结构（键顺序除外）。
"""
from __future__ import annotations

import configparser
import json
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, time
from pathlib import Path

try:                       # Python 3.11+
    import tomllib
except ImportError:        # Python 3.10：同一 API 的 backport
    import tomli as tomllib

from domain.model import Job, Result

# 只接受数字、true/false/null，避免把 "0012"、"1e999" 这类文本误判
_SCALAR_RE = re.compile(
    r"^(?:-?(?:0|[1-9]\d{0,14})(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null)$"
)


def _coerce(text: str) -> object:
    """保守还原标量类型：数字/布尔/null 之外一律保持字符串。"""
    s = text.strip()
    if not s:
        return ""
    if _SCALAR_RE.match(s):
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            return text
    return text


def _coerce_loose(text: str) -> object:
    """INI/properties 用：在标量之外，还允许 JSON 文本还原对象/数组。"""
    s = text.strip()
    if s[:1] in ("{", "["):
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            return text
    return _coerce(text)


def _json_default(value: object) -> str:
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return str(value)


def _read_text(path: Path) -> str:
    from infrastructure.textio import decode_text
    return decode_text(path.read_bytes())


# --------------------------------------------------------------------------
# YAML
# --------------------------------------------------------------------------
_YAML_DOCS_KEY = "$documents"


def _read_yaml(text: str) -> object:
    """单个文档照旧返回该文档；多个 --- 文档收进 {"$documents": [...]}。

    以前用 safe_load 只读第一个文档，后面的静默丢掉：配置文件里一份文件
    放多个环境（k8s、docker-compose 扩展）很常见，丢文档比报错更难发现。
    """
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("未安装 PyYAML，无法读写 YAML（请先运行 安装依赖）") from exc
    try:
        documents = list(yaml.safe_load_all(text))
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"（第 {mark.line + 1} 行第 {mark.column + 1} 列）" if mark else ""
        problem = getattr(exc, "problem", None) or str(exc)
        raise ValueError(f"YAML 解析失败{where}：{problem}") from exc
    # 全空的流（--- 之间没有内容）按空文档处理，避免返回 [[]]
    if not any(doc is not None for doc in documents):
        return None
    if len(documents) == 1:
        return documents[0]
    return {_YAML_DOCS_KEY: documents}


def _write_yaml(obj: object, output: Path) -> None:
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("未安装 PyYAML，无法写出 YAML（请先运行 安装依赖）") from exc
    if isinstance(obj, dict) and list(obj) == [_YAML_DOCS_KEY] \
            and isinstance(obj[_YAML_DOCS_KEY], list):
        # 多文档：写出真正的 --- 分隔流，而不是一个数组
        text = yaml.safe_dump_all(
            obj[_YAML_DOCS_KEY], allow_unicode=True, sort_keys=False,
            default_flow_style=False, width=1000, explicit_start=True,
        )
    else:
        text = yaml.safe_dump(
            obj, allow_unicode=True, sort_keys=False, default_flow_style=False,
            width=1000,
        )
    output.write_text(text, encoding="utf-8", newline="\n")


# --------------------------------------------------------------------------
# TOML
# --------------------------------------------------------------------------
def _read_toml(text: str) -> object:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"TOML 解析失败：{exc}") from exc


def _toml_key(key: object) -> str:
    text = str(key)
    if re.fullmatch(r"[A-Za-z0-9_-]+", text):
        return text
    return json.dumps(text, ensure_ascii=False)


def _toml_scalar(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (value != value or value in (
                float("inf"), float("-inf"))):
            raise ValueError("TOML 不支持 NaN / Infinity")
        return repr(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        if any(isinstance(v, dict) for v in value):
            raise ValueError("TOML 数组里不能直接混放对象，请改用表数组")
        return "[" + ", ".join(_toml_scalar(v) for v in value) + "]"
    if value is None:
        raise ValueError("TOML 没有 null，无法写入空值")
    raise ValueError(f"TOML 不支持的类型：{type(value).__name__}")


def _emit_toml_table(obj: dict, path: list[str], lines: list[str],
                     header: bool = True) -> None:
    if header:
        if lines and lines[-1] != "":
            lines.append("")
        lines.append("[" + ".".join(_toml_key(p) for p in path) + "]")

    # 先写本层标量与标量数组，再写子表，保证 TOML 的“键必须在表头之前”语义
    for key, value in obj.items():
        if isinstance(value, dict):
            continue
        if isinstance(value, list) and value and all(
                isinstance(v, dict) for v in value):
            continue
        lines.append(f"{_toml_key(key)} = {_toml_scalar(value)}")

    for key, value in obj.items():
        if isinstance(value, dict):
            _emit_toml_table(value, [*path, str(key)], lines)
        elif isinstance(value, list) and value and all(
                isinstance(v, dict) for v in value):
            for item in value:
                if lines and lines[-1] != "":
                    lines.append("")
                lines.append("[[" + ".".join(
                    _toml_key(p) for p in [*path, str(key)]) + "]]")
                _emit_toml_table(item, [*path, str(key)], lines, header=False)


def _write_toml(obj: object, output: Path) -> None:
    if not isinstance(obj, dict):
        raise ValueError("TOML 顶层必须是对象（键值表），当前是数组或标量")
    lines: list[str] = []
    _emit_toml_table(obj, [], lines, header=False)
    output.write_text("\n".join(lines).strip() + "\n",
                      encoding="utf-8", newline="\n")


# --------------------------------------------------------------------------
# INI / properties
# --------------------------------------------------------------------------
def _read_ini(text: str) -> dict:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    try:
        parser.read_string(text)
    except configparser.Error as exc:
        raise ValueError(f"INI 解析失败：{exc}") from exc
    data: dict[str, object] = {}
    defaults = dict(parser.defaults())
    if defaults:
        data["DEFAULT"] = {k: _coerce_loose(v) for k, v in defaults.items()}
    for section in parser.sections():
        data[section] = {k: _coerce_loose(v) for k, v in parser.items(section)}
    if not data:
        raise ValueError("INI 文件为空，没有可转换的配置节")
    return data


def _ini_value(value: object) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=_json_default)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if value is None:
        return ""
    return str(value)


def _write_ini(obj: object, output: Path) -> None:
    if not isinstance(obj, dict):
        raise ValueError("INI 顶层必须是对象；数组或标量无法表示配置节")
    sections: dict[str, dict] = {}
    top_scalars: dict[str, object] = {}
    for key, value in obj.items():
        if isinstance(value, dict):
            sections[str(key)] = value
        else:
            top_scalars[str(key)] = value
    if top_scalars:
        # 顶层标量没有天然的节可放；统一挂到 main，避免直接丢掉
        main = sections.setdefault("main", {})
        clash = set(main) & set(top_scalars)
        if clash:
            raise ValueError(
                f"INI 节 main 里已有同名键：{', '.join(sorted(clash))}；"
                "请先给顶层标量换名或包进别的节"
            )
        main.update(top_scalars)

    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    for section, values in sections.items():
        if not isinstance(values, dict):
            raise ValueError(f"INI 配置节 {section!r} 必须是对象")
        if section == "DEFAULT":
            for key, value in values.items():
                parser.defaults()[str(key)] = _ini_value(value)
            continue
        parser.add_section(section)
        for key, value in values.items():
            parser.set(section, str(key), _ini_value(value))
    with open(output, "w", encoding="utf-8", newline="\n") as f:
        parser.write(f)


def _read_properties(text: str) -> dict:
    pairs: list[tuple[str, object]] = []
    pending = ""
    for raw in text.splitlines():
        line = raw.strip()
        if pending:
            line = pending + line
            pending = ""
        if not line or line.startswith(("#", "!")):
            continue
        if line.endswith("\\") and not line.endswith("\\\\"):
            pending = line[:-1]
            continue
        match = re.match(r"^([^=:]+?)\s*[=:]\s*(.*)$", line)
        if not match:
            raise ValueError(f"properties 行缺少 = 或 :：{raw.strip()}")
        key = match.group(1).strip()
        value = _unescape_properties(match.group(2))
        if not key:
            raise ValueError(f"properties 键为空：{raw.strip()}")
        pairs.append((key, _coerce_loose(value)))
    if pending:
        raise ValueError("properties 文件以续行符 \\ 结尾，内容不完整")
    if not pairs:
        raise ValueError("properties 文件为空，没有可转换的键值")
    return _unflatten_properties(pairs)


def _unflatten_properties(pairs: list[tuple[str, object]]) -> dict:
    """点号路径还原成嵌套对象；路径冲突时明确报错，不静默覆盖。"""
    root: dict[str, object] = {}
    for key, value in pairs:
        parts = [p for p in key.split(".") if p]
        if not parts:
            raise ValueError(f"properties 键不合法：{key!r}")
        cur = root
        for part in parts[:-1]:
            existing = cur.get(part)
            if existing is None:
                child: dict[str, object] = {}
                cur[part] = child
                cur = child
            elif isinstance(existing, dict):
                cur = existing
            else:
                raise ValueError(
                    f"properties 键路径冲突：{key!r} 与已存在的标量 {part!r} 重名"
                )
        last = parts[-1]
        if last in cur and isinstance(cur[last], dict):
            raise ValueError(f"properties 键路径冲突：{key!r} 已是对象")
        cur[last] = value
    return root


def _unescape_properties(value: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            if (nxt == "u" and i + 5 < len(value)
                    and re.fullmatch(r"[0-9A-Fa-f]{4}", value[i + 2:i + 6])):
                out.append(chr(int(value[i + 2:i + 6], 16)))
                i += 6
                continue
            out.append({"n": "\n", "t": "\t", "r": "\r",
                        "\\": "\\", ":": ":", "=": "=", " ": " "}.get(nxt, nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _flatten_properties(obj: object, prefix: str = "") -> list[tuple[str, object]]:
    items: list[tuple[str, object]] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            name = f"{prefix}.{key}" if prefix else str(key)
            items.extend(_flatten_properties(value, name))
    elif isinstance(obj, list) and any(isinstance(v, dict) for v in obj):
        # 对象数组没有可读的平铺表达，直接保留 JSON 文本
        items.append((prefix, obj))
    else:
        items.append((prefix, obj))
    return items


def _write_properties(obj: object, output: Path) -> None:
    if not isinstance(obj, dict):
        raise ValueError("properties 顶层必须是对象；数组或标量无法表示键值")
    lines: list[str] = []
    for key, value in _flatten_properties(obj):
        if not key:
            raise ValueError("properties 顶层键为空，无法写出")
        text = _ini_value(value).replace("\\", "\\\\")
        text = text.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
        lines.append(f"{key}={text}")
    output.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


# --------------------------------------------------------------------------
# XML
# --------------------------------------------------------------------------
_XMLNS_RE = re.compile(
    r"""xmlns(?::([A-Za-z_][\w.-]*))?\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_XML_NAME_RE = re.compile(r"[A-Za-z_][\w.-]*(?::[A-Za-z_][\w.-]*)?")

# 注释：元素内部的 <!-- ... --> 收进 "$comments"（数组，顺序保留）。
# 写回时统一挂在该元素的第一个子节点之前——位置只能还原到这个粒度，
# 因为 JSON 对象没有"第几个子节点之前"这种位置表达。
_XML_COMMENTS_KEY = "$comments"

# CDATA：ElementTree 把 <![CDATA[x]]> 与普通文本读成同一个字符串，结构里
# 分不出来。所以读的时候把原文里出现过的 CDATA 文本记下来，凡是"纯文本子元素
# 且文本就是某段 CDATA"的，把它的键名记到父元素的 "$cdata" 数组里；写回时
# 这些键的文本重新包成 CDATA。
#
# 必须落进结构（而不是只在一次转换内传递）：XML→JSON→XML 是两次独立运行，
# 中间只有 JSON 文件，进程内集合活不过去。$cdata 与 $comments 同族，都是 $ 前缀
# 保留键，写回时不会被当成子元素标签。
_XML_CDATA_KEY = "$cdata"
_XML_CDATA_RE = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.DOTALL)
_XML_CDATA_OPEN = "\ue000cdata\ue000"
_XML_CDATA_CLOSE = "\ue001"
_XML_CDATA_EMIT_RE = re.compile(r"\ue000cdata\ue000(.*?)\ue001", re.DOTALL)

_XML_BUILTIN_NS = "http://www.w3.org/XML/1998/namespace"


class _Array(list):
    """读 XML 时用来标记"这里确实是数组"，避免单元素数组退化成标量。"""


class _XmlNs:
    """一份 XML 文本里声明的命名空间，以及 uri ↔ prefix 的往来换算。"""

    def __init__(self, text: str) -> None:
        self.declared: dict[str, str] = {}
        # xml 前缀是 XML 规范内置的，不会出现在 xmlns 声明里
        self.uri2prefix: dict[str, str] = {_XML_BUILTIN_NS: "xml"}
        for match in _XMLNS_RE.finditer(text):
            prefix = match.group(1) or ""
            uri = match.group(2) if match.group(2) is not None else match.group(3)
            self.declared.setdefault(prefix, uri or "")
            self.uri2prefix.setdefault(uri or "", prefix)
        self.extra: list[tuple[str, str]] = []

    def prefix_for(self, uri: str) -> str:
        prefix = self.uri2prefix.get(uri)
        if prefix is not None:
            return prefix
        # 元素自带的 xmlns 可能藏在子树里；给一个稳定前缀并在根上补声明。
        # 不能用 ns0/ns1：ElementTree 把 ns+数字 保留给内部生成，注册会报错。
        prefix = f"x{len(self.extra)}"
        while prefix in self.declared or any(p == prefix for p, _ in self.extra):
            prefix += "x"
        self.uri2prefix[uri] = prefix
        self.extra.append((prefix, uri))
        return prefix

    def key(self, tag: str) -> str:
        """{uri}local → prefix:local；默认命名空间仍是裸 local。"""
        if not tag.startswith("{"):
            return tag
        uri, local = tag[1:].split("}", 1)
        prefix = self.prefix_for(uri)
        return f"{prefix}:{local}" if prefix else local


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _xml_element(el: ET.Element, ns: _XmlNs,
                 cdata: set[str] | None = None) -> object:
    # 注释节点的 tag 是 ET.Comment（一个函数），不是字符串——先按类型分流，
    # 否则命名空间查表会在一堆函数对象上炸掉。
    children = [c for c in el if isinstance(c.tag, str)]
    # 注释两端的缩进空白是排版，不是内容，去掉；多行注释的内部换行保留
    comments = [(c.text or "").strip() for c in el if not isinstance(c.tag, str)]
    comments = [note for note in comments if note]
    attrs: dict[str, object] = {}
    marked_array = False
    for key, raw in el.attrib.items():
        name = ns.key(key) if key.startswith("{") else key
        if name == "array" and str(raw).strip().lower() in ("true", "1"):
            # 单元素数组标记：不带进输出，只用来把标量还原成数组
            marked_array = True
            continue
        attrs[f"@{name}"] = _coerce(raw)
    text = (el.text or "").strip()

    if not children:
        if attrs or comments:
            inner: object = dict(attrs)
            if comments:
                inner[_XML_COMMENTS_KEY] = comments
            if text:
                inner["#text"] = _coerce(text)
        else:
            inner = _coerce(text)
        return _Array([inner]) if marked_array else inner

    data: dict[str, object] = dict(attrs)
    if comments:
        data[_XML_COMMENTS_KEY] = comments
    cdata_keys: list[str] = []
    for child in children:
        key = ns.key(child.tag)
        value = _xml_element(child, ns, cdata)
        if _xml_child_is_cdata(child, cdata):
            cdata_keys.append(key)
        if key in data:
            existing = data[key]
            if isinstance(existing, list):
                if isinstance(value, _Array):
                    existing.extend(value)
                else:
                    existing.append(value)
            elif isinstance(value, _Array):
                data[key] = [existing, *value]
            else:
                data[key] = [existing, value]
        else:
            data[key] = value
    if cdata_keys:
        # 同名元素里只要有一个是 CDATA，同名兄弟也按 CDATA 出——结构里
        # 没有"第几个同名子元素"的位置信息，这点界限写在文档里
        data[_XML_CDATA_KEY] = cdata_keys
    if text:
        data["#text"] = _coerce(text)
    if marked_array:
        return _Array([data])
    return data


def _xml_child_is_cdata(child: ET.Element, cdata: set[str] | None) -> bool:
    """子元素是不是「整段就是一个 CDATA」：无属性、无子元素、文本命中原文记录。

    比较用 strip 后的文本：`<script>\\n  <![CDATA[...]]>\\n</script>` 里
    child.text 会混进标签外的缩进空白，和 CDATA 原文不完全相等。

    `<a>前<![CDATA[x]]>后</a>` 这种混排不标记——结构里表达不出来，宁可退回
    普通转义，也不能声称保真。
    """
    if not cdata or len(child) or child.attrib:
        return False
    return (child.text or "").strip() in cdata


def _plain_arrays(value: object) -> object:
    """把 _Array 还原成普通 list，YAML/TOML 序列化器不认 list 子类。"""
    if isinstance(value, dict):
        return {k: _plain_arrays(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain_arrays(v) for v in value]
    return value


def _read_xml(text: str) -> dict:
    # 拒绝 DTD / 实体声明：配置文件不需要它们，解析外部或递归实体是常见攻击面
    lowered = text.lower()
    if "<!doctype" in lowered or "<!entity" in lowered:
        raise ValueError("XML 含 DTD / 实体声明，出于安全考虑不解析")
    # 先把原文里的 CDATA 文本记下来：ElementTree 读进来只剩字符串，
    # 之后再也分不出哪段原本是 CDATA，只有原文这一处知道。
    cdata_values = {match.group(1).strip()
                    for match in _XML_CDATA_RE.finditer(text)}
    try:
        # insert_comments=True 才不丢 <!-- -->；默认解析器直接把注释扔掉
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        root = ET.fromstring(text, parser=parser)
    except ET.ParseError as exc:
        raise ValueError(f"XML 解析失败：{exc}") from exc
    ns = _XmlNs(text)
    root_key = ns.key(root.tag)
    body = _xml_element(root, ns, cdata_values)
    if isinstance(body, dict):
        # 根元素的命名空间声明保留成属性，否则 JSON 里看不出该用哪个前缀
        decls: dict[str, object] = {}
        for prefix, uri in ns.declared.items():
            if uri:
                decls[f"@xmlns:{prefix}" if prefix else "@xmlns"] = uri
        for prefix, uri in ns.extra:
            decls[f"@xmlns:{prefix}"] = uri
        if decls:
            body = {**decls, **{k: v for k, v in body.items()
                                if not str(k).startswith("@xmlns")}}
    return {root_key: _plain_arrays(body)}


def _xml_tag(key: object) -> str:
    tag = str(key)
    if not _XML_NAME_RE.fullmatch(tag):
        raise ValueError(
            f"键 {tag!r} 不能直接作为 XML 标签；请改用合法标签名"
        )
    return tag


def _xml_scalar(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    return str(value)


def _xml_qname(name: str, nsmap: dict[str, str]) -> str:
    """prefix:local → {uri}local；没声明过前缀就明确报错，不静默丢前缀。"""
    if ":" in name:
        prefix, local = name.split(":", 1)
        if prefix == "xml":
            # xml:lang / xml:space 是规范内置前缀，不写声明
            return f"{{{_XML_BUILTIN_NS}}}{local}"
        uri = nsmap.get(prefix)
        if not uri:
            raise ValueError(
                f"XML 键 {name!r} 用了未声明的命名空间前缀 {prefix!r}；"
                f"请在根上加 @xmlns:{prefix}"
            )
        return f"{{{uri}}}{local}"
    if "" in nsmap:
        return f"{{{nsmap['']}}}{name}"
    return name


def _xml_comment_text(raw: object) -> str:
    """注释文本的合法化：XML 不允许 `--` 与结尾的 `-`，替换掉而不是交出坏文件。"""
    text = str(raw)
    while "--" in text:
        text = text.replace("--", "- -")
    if text.endswith("-"):
        text = text + " "
    return text


def _fill_xml(el: ET.Element, value: object,
              nsmap: dict[str, str], array_marker: bool = False,
              mark: bool = False, as_cdata: bool = False) -> None:
    if isinstance(value, dict):
        text = value.get("#text")
        if text is not None and not isinstance(text, (dict, list)):
            el.text = _xml_cdata_text(_xml_scalar(text), as_cdata)
        # 注释挂在第一个子节点之前（JSON 里没法表达「第几个子节点之间」）
        for note in value.get(_XML_COMMENTS_KEY) or []:
            if isinstance(note, (dict, list)):
                continue
            try:
                # 两侧补空格：`<!--说明-->` 合法但难读，输出统一成 `<!-- 说明 -->`
                el.append(ET.Comment(f" {_xml_comment_text(note)} "))
            except Exception:
                continue
        # 本层哪些子元素键原本是 CDATA（读的时候记下来的）
        declared = value.get(_XML_CDATA_KEY)
        cdata_keys = {str(item) for item in declared} if isinstance(
            declared, list) else set()
        for key, child_value in value.items():
            if str(key).startswith(("@", "$")) or key == "#text":
                continue
            item_cdata = str(key) in cdata_keys
            if isinstance(child_value, list):
                single = len(child_value) == 1
                for item in child_value:
                    child = ET.SubElement(el, _xml_qname(_xml_tag(key), nsmap))
                    _fill_xml(child, item, nsmap, array_marker,
                              mark=array_marker and single, as_cdata=item_cdata)
            else:
                child = ET.SubElement(el, _xml_qname(_xml_tag(key), nsmap))
                _fill_xml(child, child_value, nsmap, array_marker,
                          as_cdata=item_cdata)
        for key, attr_value in value.items():
            if not str(key).startswith("@"):
                continue
            name = str(key)[1:]
            if name == "xmlns" or name.startswith("xmlns:"):
                continue          # 声明交给 ET.register_namespace 处理
            el.set(_xml_qname(_xml_tag(name), nsmap), _xml_scalar(attr_value))
    elif isinstance(value, list):
        for item in value:
            child = ET.SubElement(el, "item")
            _fill_xml(child, item, nsmap, array_marker, as_cdata=as_cdata)
    elif value is not None:
        el.text = _xml_cdata_text(_xml_scalar(value), as_cdata)
    if mark:
        el.set("array", "true")


def _xml_cdata_text(text: str, as_cdata: bool) -> str:
    """原本是 CDATA 的文本包上占位符，序列化后再换成真 CDATA。

    ElementTree 没有 CDATA 节点，只能序列化完再改字符串。占位符用私用区
    字符而不是 \\x00：NUL 在 XML 里非法，tostring 会直接抛 ValueError。
    """
    if not as_cdata:
        return text
    return f"{_XML_CDATA_OPEN}{text}{_XML_CDATA_CLOSE}"


def _xml_unescape(text: str) -> str:
    """把 tostring 转义过的文本还原（只用于 CDATA 段，顺序敏感）。"""
    for entity, char in (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'),
                         ("&apos;", "'"), ("&amp;", "&")):
        text = text.replace(entity, char)
    return text


def _xml_emit_cdata(body: str) -> str:
    """把占位符描出的区段换成 <![CDATA[...]]>。"""
    def swap(match: re.Match) -> str:
        return "<![CDATA[" + _xml_unescape(match.group(1)) + "]]>"

    return _XML_CDATA_EMIT_RE.sub(swap, body)


def _xml_nsmap(container: object) -> dict[str, str]:
    """从根字典的 @xmlns / @xmlns:prefix 取前缀表并注册给 ElementTree。"""
    if not isinstance(container, dict):
        return {}
    nsmap: dict[str, str] = {}
    for key, uri in container.items():
        name = str(key)
        if name == "@xmlns":
            nsmap[""] = str(uri)
        elif name.startswith("@xmlns:"):
            nsmap[name.split(":", 1)[1]] = str(uri)
    for prefix, uri in nsmap.items():
        try:
            ET.register_namespace(prefix, uri)
        except ValueError as exc:  # 非法前缀
            raise ValueError(f"XML 命名空间前缀 {prefix!r} 不合法：{exc}") from exc
    return nsmap


def _write_xml(obj: object, output: Path,
               array_marker: bool = False) -> None:
    if isinstance(obj, dict) and len(obj) == 1:
        root_tag, root_value = next(iter(obj.items()))
    else:
        root_tag, root_value = "root", obj
    nsmap = _xml_nsmap(root_value)
    root = ET.Element(_xml_qname(_xml_tag(root_tag), nsmap))
    _fill_xml(root, root_value, nsmap, array_marker=array_marker)
    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode", short_empty_elements=True)
    body = _xml_emit_cdata(body)
    output.write_text('<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n",
                      encoding="utf-8", newline="\n")


# --------------------------------------------------------------------------
# 引擎适配器
# --------------------------------------------------------------------------
_READERS = {
    "yaml": _read_yaml,
    "yml": _read_yaml,
    "toml": _read_toml,
    "ini": _read_ini,
    "cfg": _read_ini,
    "properties": _read_properties,
    "xml": _read_xml,
}
_WRITERS = {
    "yaml": _write_yaml,
    "yml": _write_yaml,
    "toml": _write_toml,
    "ini": _write_ini,
    "cfg": _write_ini,
    "properties": _write_properties,
    "xml": _write_xml,
}


class StructuredEngine:
    """JSON 与常见配置文件格式之间的双向转换。"""

    def available(self) -> bool:
        try:
            import yaml  # noqa: F401
        except ImportError:  # pragma: no cover
            return False
        return True

    def run(self, job: Job, preset: dict, output) -> Result:
        src_ext = str(
            preset.get("src_ext") or job.primary_source.suffix.lstrip(".")
        ).lower()
        target_ext = job.target_format.ext.lower()
        try:
            if src_ext == "json":
                obj = json.loads(_read_text(job.primary_source))
            elif src_ext == "xml":
                obj = _read_xml(_read_text(job.primary_source))
            elif src_ext in _READERS:
                obj = _READERS[src_ext](_read_text(job.primary_source))
            else:
                raise ValueError(f"不支持读取 .{src_ext} 文件")
            job.progress = 50.0
            if target_ext == "json":
                _write_json(obj, Path(output))
            elif target_ext == "xml":
                # 单元素数组默认不加 array="true"（会污染对方的 schema 校验），
                # 需要严格往返时用 preset["xml_array_marker"]=true 打开
                marker = str(preset.get("xml_array_marker") or "").strip().lower()
                _write_xml(obj, Path(output),
                           array_marker=marker in ("1", "true", "yes", "on"))
            elif target_ext in _WRITERS:
                _WRITERS[target_ext](obj, Path(output))
            else:
                raise ValueError(f"不支持写出 .{target_ext} 文件")
        except Exception as exc:
            return Result.failure(f"结构化转换出错：{exc}")
        return Result.success(Path(output))


def _write_json(obj: object, output: Path) -> None:
    with open(output, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2,
                  default=_json_default)
        f.write("\n")

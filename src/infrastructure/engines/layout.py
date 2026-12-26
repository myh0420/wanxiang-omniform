"""版面阅读顺序：把双栏/多栏页面的文字按人眼阅读顺序排好。

PDF 里文字的先后是「内容流顺序」，跟人看到的顺序不一定一致。双栏排版的
论文、报纸最典型：内容流常常是「左栏第 1 段 → 右栏第 1 段 → 左栏第 2 段」，
位置都对、读起来是乱的。这个模块只做一件事——判断一页是不是多栏，是的话
给出正确的行顺序；单栏页面返回 None，调用方保持原样（不引入任何行为变化）。

为什么按「行」而不是按「块」：PyMuPDF 会把同一基线上的左右两栏行合并进
同一个 block（bbox 横跨两栏、块内两行）。按块排等于没排，必须拆到行。

刻意不依赖 PyMuPDF 的类型：传进来的就是 `get_text("dict")` 里的 block 字典，
判断只看 bbox 与文字，方便单测直接造数据。
"""

from __future__ import annotations

MIN_GAP_PT = 10.0        # 栏缝至少这么宽；再窄多半是字距而不是栏距
MAX_CROSS_RATIO = 0.34   # 跨过候选缝的行占比超过这个数，它就不是栏缝
MAX_CROSS_HEIGHT = 0.55  # 跨缝行的纵向覆盖率超过这个数，同样不是栏缝
FULL_WIDTH_RATIO = 0.55  # 宽度超过页面这个比例的行视为通栏行


def span_text(spans: list[dict] | None) -> str:
    return "".join(str(span.get("text") or "") for span in (spans or [])).strip()


def block_text(block: dict) -> str:
    """把一个 block 里的所有行按原顺序拼起来。"""
    lines = [span_text(line.get("spans")) for line in (block.get("lines") or [])]
    return "\n".join(text for text in lines if text)


def line_text(line: dict) -> str:
    return span_text(line.get("spans"))


def _box(item: dict) -> tuple[float, float, float, float] | None:
    bbox = item.get("bbox") or ()
    if len(bbox) != 4:
        return None
    try:
        return (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    except (TypeError, ValueError):
        return None


def _union_coverage(intervals: list[tuple[float, float]]) -> float:
    """若干纵向区间的并集长度（用于判断跨缝行是否铺满了整页）。"""
    if not intervals:
        return 0.0
    spans = sorted(intervals)
    total = 0.0
    cur_top, cur_bottom = spans[0]
    for top, bottom in spans[1:]:
        if top <= cur_bottom:
            cur_bottom = max(cur_bottom, bottom)
        else:
            total += cur_bottom - cur_top
            cur_top, cur_bottom = top, bottom
    return total + (cur_bottom - cur_top)


def column_gaps(boxes: list[tuple[float, float, float, float]],
                min_gap: float = MIN_GAP_PT) -> list[tuple[float, float]]:
    """找出竖着的栏缝，返回 [(left, right)]；空列表表示单栏。

    判定一条竖带是不是栏缝，看两件事：跨过它的行多不多、这些行在纵向上占多高。
    通栏标题只占一小段高度、行数也少，所以双栏页照样能认出栏缝；而单栏页里
    被段尾长度差异「切」出来的假缝，是由几乎每一行都跨过去的，两条都会超限。
    """
    if len(boxes) < 2:
        return []
    edges = sorted({round(b[0], 2) for b in boxes} | {round(b[2], 2) for b in boxes})
    top = min(b[1] for b in boxes)
    bottom = max(b[3] for b in boxes)
    content_height = max(bottom - top, 1.0)
    gaps: list[tuple[float, float]] = []
    for left, right in zip(edges, edges[1:], strict=False):
        if right - left < min_gap:
            continue
        middle = (left + right) / 2
        crossing = [b for b in boxes if b[0] + 0.5 < middle < b[2] - 0.5]
        if len(crossing) / len(boxes) > MAX_CROSS_RATIO:
            continue
        if crossing and (
            _union_coverage([(b[1], b[3]) for b in crossing]) / content_height
            > MAX_CROSS_HEIGHT
        ):
            continue
        left_side = [b for b in boxes if b[2] <= left + 0.5]
        right_side = [b for b in boxes if b[0] >= right - 0.5]
        if not left_side or not right_side:
            continue
        gaps.append((left, right))
    if not gaps:
        return []
    # 相邻缝隙间隔太小的合并成一条（栏间可能被个别短行切碎）
    merged: list[tuple[float, float]] = [gaps[0]]
    for left, right in gaps[1:]:
        prev_left, prev_right = merged[-1]
        if left - prev_right < min_gap * 2:
            merged[-1] = (prev_left, right)
        else:
            merged.append((left, right))
    return merged


def _column_index(x: float, gaps: list[tuple[float, float]]) -> int:
    index = 0
    for left, right in gaps:
        if x > (left + right) / 2:
            index += 1
    return index


def _order_atoms(atoms: list[tuple[dict, dict, tuple]], gaps: list[tuple[float, float]],
                 page_width: float) -> list[tuple[dict, dict]] | None:
    """按「通栏行切带 → 带内先左后右 → 栏内自上而下」给原子排序。"""
    full: list[tuple[dict, dict, tuple]] = []
    in_column: list[tuple[dict, dict, tuple]] = []
    for block, line, box in atoms:
        middle_hit = any(
            box[0] + 0.5 < (left + right) / 2 < box[2] - 0.5 for left, right in gaps
        )
        wide = (box[2] - box[0]) > page_width * FULL_WIDTH_RATIO
        (full if (middle_hit or wide) else in_column).append((block, line, box))

    full.sort(key=lambda item: (item[2][1], item[2][0]))

    bands: list[tuple[float, float, tuple | None]] = []
    previous_bottom = float("-inf")
    for item in full:
        box = item[2]
        bands.append((previous_bottom, box[1], None))
        bands.append((box[1], box[3], item))
        previous_bottom = box[3]
    bands.append((previous_bottom, float("inf"), None))

    ordered: list[tuple[dict, dict]] = []
    used = 0
    for top, bottom, marker in bands:
        if marker is not None:
            ordered.append((marker[0], marker[1]))
            used += 1
            continue
        inside = [
            item for item in in_column
            if top <= (item[2][1] + item[2][3]) / 2 < bottom
        ]
        inside.sort(key=lambda item: (
            _column_index((item[2][0] + item[2][2]) / 2, gaps),
            item[2][1],
            item[2][0],
        ))
        ordered.extend((item[0], item[1]) for item in inside)
        used += len(inside)

    if used != len(atoms) or len(ordered) != len(atoms):
        # 有行没被分到任何带里（页面结构太怪）：宁可不动，也不丢内容
        return None
    return ordered


def order_lines(blocks: list[dict], page_width: float) -> list[tuple[dict, dict]] | None:
    """多栏页面返回按阅读顺序排好的 `(block, line)` 序列；单栏返回 None。"""
    atoms: list[tuple[dict, dict, tuple]] = []
    for block in blocks:
        for line in block.get("lines") or []:
            if not line_text(line):
                continue
            box = _box(line) or _box(block)
            if box is None or box[2] <= box[0] or box[3] <= box[1]:
                continue
            atoms.append((block, line, box))
    if len(atoms) < 2:
        return None
    gaps = column_gaps([atom[2] for atom in atoms])
    if not gaps:
        return None
    return _order_atoms(atoms, gaps, page_width)


def page_text(blocks: list[dict], page_width: float) -> str | None:
    """多栏页面的纯文本（按阅读顺序逐行）；单栏返回 None 交给调用方原样处理。"""
    ordered = order_lines(blocks, page_width)
    if ordered is None:
        return None
    pieces: list[str] = []
    previous_block: dict | None = None
    for block, line in ordered:
        if previous_block is not None and block is not previous_block:
            # 换块留一行空行，跟 get_text("text") 的段间空行保持一致
            pieces.append("")
        pieces.append(line_text(line))
        previous_block = block
    return "\n".join(pieces)

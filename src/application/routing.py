"""多跳路由：把多个转换器串成一条链。

背景：插件只声明"我能把 A 转成 B"这一条边，真实需求里经常需要
A → B → C（例如 PDF → docx → Markdown）。这里用宽度优先搜索找最短
路径，默认最多 3 跳（可由配置/CLI 调整 1–8）；直连永远优先，找不到直连才考虑中转。
"""
from __future__ import annotations

import shutil
from collections import deque
from dataclasses import dataclass

from domain.model import ARCHIVE, Format, Job, Result
from domain.ports import Converter

from .registry import ConverterRegistry

# 这些是"伪目标"：产物是目录或需要特殊参数，不能作为中转站
_PSEUDO = {
    "unzip", "pdf-split", "pdf-pages", "pdf-merge", "pdf-insert",
    "pdf-range", "pdf-rotate", "pdf-images", "pdf-compress",
    "pdf-delete", "pdf-reorder",
    "pdf-decrypt", "pdf-crop", "pdf-watermark",
    "pdf-fields", "pdf-forms", "zip-split", "7z-split",
    "image-grid", "pdf-ocr", "pdf-ocr-text", "image-ocr",
}
_ALIASES = {"jpeg": "jpg", "heif": "heic", "tif": "tiff"}
_PSEUDO_LABELS = {
    "unzip": "解压到文件夹",
    "pdf-split": "每页拆分 PDF",
    "pdf-pages": "每页转 PNG",
    "pdf-merge": "合并 PDF",
    "pdf-insert": "插入 PDF 页面",
    "pdf-range": "提取页码范围",
    "pdf-delete": "删除指定页",
    "pdf-reorder": "按新页序重排",
    "pdf-decrypt": "解除密码保护",
    "pdf-crop": "按边距裁剪",
    "pdf-watermark": "添加文字水印",
    "pdf-rotate": "旋转 PDF",
    "pdf-images": "提取内嵌图片",
    "pdf-compress": "压缩 PDF",
    "pdf-a": "PDF/A 归档",
    "pdf-fields": "列出 PDF 表单字段",
    "pdf-forms": "填写 PDF 表单",
    "zip-split": "ZIP 分卷压缩",
    "7z-split": "7Z 分卷压缩",
    "image-grid": "图片宫格拼图",
    "pdf-ocr": "扫描 PDF 加文字层",
    "pdf-ocr-text": "扫描 PDF 识别文本",
    "image-ocr": "图片识别文字",
}


def _canon(ext: str) -> str:
    return _ALIASES.get(ext.lower(), ext.lower())


def _key(fmt: Format) -> tuple[str, str, str]:
    # codec 也是格式身份的一部分：mp4[h264+aac] 与 mp4[hevc+aac] 不能混为一谈
    return (_canon(fmt.ext), fmt.category, fmt.codec or "")


@dataclass(frozen=True)
class RouteStep:
    converter: Converter
    src: Format
    dst: Format


@dataclass(frozen=True)
class Route:
    steps: tuple[RouteStep, ...]

    def __len__(self) -> int:
        return len(self.steps)

    def __iter__(self):
        return iter(self.steps)

    @property
    def target(self) -> Format:
        return self.steps[-1].dst

    def describe(self) -> str:
        return " → ".join([self.steps[0].src.ext] +
                          [s.dst.ext for s in self.steps])


class RoutePlanner:
    """在转换器声明的格式边上找最短路。"""

    def __init__(self, registry: ConverterRegistry, max_hops: int = 3) -> None:
        self.registry = registry
        self.max_hops = max_hops

    def _usable(self, fmt: Format) -> bool:
        return fmt.category != ARCHIVE and fmt.ext.lower() not in _PSEUDO

    def _search(self, src: Format, target: Format,
                limit: int) -> Route | None:
        """直连优先；否则在 limit 跳内做 BFS。"""
        direct = self.registry.find(src, target)
        if direct is not None:
            return Route((RouteStep(direct, src, target),))

        if limit < 2 or _key(src) == _key(target):
            return None

        queue: deque[tuple[Format, tuple[RouteStep, ...]]] = deque([(src, ())])
        best: dict[tuple[str, str, str], int] = {_key(src): 0}
        while queue:
            node, path = queue.popleft()
            if len(path) >= limit:
                continue
            for converter in self.registry.converters():
                for dst in converter.supported_targets(node):
                    if not self._usable(dst):
                        continue
                    if _key(dst) == _key(src):
                        continue
                    if not converter.supports(node, dst):
                        continue
                    new_path = path + (RouteStep(converter, node, dst),)
                    if _key(dst) == _key(target):
                        return Route(new_path)
                    if len(new_path) < limit and best.get(_key(dst), 99) > len(new_path):
                        best[_key(dst)] = len(new_path)
                        queue.append((dst, new_path))
        return None

    def plan(self, src: Format, target: Format,
             max_hops: int | None = None) -> Route | None:
        """返回从 src 到 target 的最短路由；直连优先。"""
        return self._search(src, target, max_hops or self.max_hops)

    def explain(self, src: Format, target: Format,
                max_hops: int | None = None) -> str:
        """目标不可达时给出可执行的中文原因，而不是只报一句“不支持”。"""
        return self.explain_parts(src, target, max_hops)[0]

    def explain_parts(self, src: Format, target: Format,
                      max_hops: int | None = None) -> tuple[str, str, dict]:
        """返回 (兜底文案, 错误码, 参数)，供 Web/CLI 按语言渲染。"""
        limit = max_hops or self.max_hops
        prefix = f"不支持 {src.ext} → {target.ext}："
        common = {"src": src.ext, "dst": target.ext}

        direct = self.registry.find(src, target)
        if direct is not None:
            return (f"{src.ext} → {target.ext} 可直接转换",
                    "route.direct", common)

        if _key(src) == _key(target):
            return (prefix + "源格式与目标格式相同，无需转换。",
                    "route.same_format", common)

        if target.ext.lower() in _PSEUDO:
            label = _PSEUDO_LABELS.get(target.ext.lower(), target.ext)
            return (prefix + f"「{label}」需要特定源格式或额外参数，"
                    "不能作为当前文件的普通转换目标。",
                    "route.pseudo_target", {**common, "label": label})

        longer = self._search(src, target, max(limit + 3, 6))
        if longer is not None:
            path = longer.describe()
            first = longer.steps[0].dst.ext
            return (prefix + f"至少需要 {len(longer)} 跳（{path}），"
                    f"超过当前最多 {limit} 跳；请先转换为 {first}，再继续转换为 "
                    f"{target.ext}。",
                    "route.too_many_hops",
                    {**common, "hops": len(longer), "path": path,
                     "first": first, "limit": limit})

        return (prefix + f"没有可用转换路径（已检查最多 {limit} 跳）；"
                "当前转换图缺少可串联的中间格式，或目标格式还没有对应转换器。",
                "route.no_path", {**common, "limit": limit})

    def extra_targets(self, src: Format,
                      direct: list[Format]) -> list[Format]:
        """列出"需要中转、但终点与源同域"的目标，避免把界面塞满怪路由。

        界面只展示两跳目标；max_hops=1 时连两跳也不展示。
        """
        if self.max_hops < 2:
            return []
        seen = {_key(f) for f in direct}
        seen.add(_key(src))
        out: list[Format] = []
        queue: deque[tuple[Format, int]] = deque([(src, 0)])
        visited: dict[tuple[str, str, str], int] = {_key(src): 0}
        while queue:
            node, depth = queue.popleft()
            if depth >= 2:
                continue
            for converter in self.registry.converters():
                for dst in converter.supported_targets(node):
                    if not self._usable(dst) or _key(dst) == _key(src):
                        continue
                    if not converter.supports(node, dst):
                        continue
                    key = _key(dst)
                    if key not in seen and depth + 1 == 2 and dst.category == src.category:
                        seen.add(key)
                        out.append(dst)
                    if key not in visited:
                        visited[key] = depth + 1
                        queue.append((dst, depth + 1))
        return out


class RouteConverter:
    """把一条路由执行成一个普通转换器，供任务队列调用。"""

    def __init__(self, route: Route, storage) -> None:
        self.route = route
        self.storage = storage

    def target_category(self) -> str:
        return self.route.target.category

    def supports(self, src: Format, dst: Format) -> bool:
        return _key(dst) == _key(self.route.target)

    def convert(self, job: Job) -> Result:
        work = self.storage.create_work_dir()
        try:
            current = job.primary_source
            total = len(self.route)
            for index, step in enumerate(self.route, start=1):
                sub = Job(
                    sources=[current],
                    target_format=step.dst,
                    preset=dict(job.preset),
                    language=job.language,
                )
                # 每一步都落在临时目录，最后由 RouteConverter 统一搬到输出目录
                with self.storage.use_output_dir(work):
                    result = step.converter.convert(sub)
                    # 中转产物马上会被下一步消费，释放名字不影响后续任务
                    if result.output is not None:
                        self.storage.release_reservation(result.output)
                if not result.ok or result.output is None:
                    detail = result.error or "未产出文件"
                    return Result.failure(
                        f"第 {index} 步 {step.src.ext} → {step.dst.ext} 失败："
                        f"{detail}",
                        code="job.route_step_failed",
                        params={"index": index, "src": step.src.ext,
                                "dst": step.dst.ext, "detail": detail},
                    )
                current = result.output
                job.progress = max(job.progress, index / total * 0.99)

            final = self.storage.plan_output(
                job.primary_source, job.target_format.ext
            )
            try:
                final.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(current), str(final))
            finally:
                self.storage.release_reservation(final)
            job.progress = 1.0
            return Result.success(final)
        except Exception as exc:
            return Result.failure(f"多跳转换失败：{type(exc).__name__}: {exc}",
                                  code="job.route_failed",
                                  params={"detail": f"{type(exc).__name__}: {exc}"})
        finally:
            shutil.rmtree(work, ignore_errors=True)
            # 临时目录的父目录空了就一并收掉，不在输出目录留 .route-tmp
            try:
                work.parent.rmdir()
            except OSError:
                pass

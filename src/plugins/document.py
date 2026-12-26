"""文档域插件：PDF → docx（pdf2docx）与 docx → PDF（LibreOffice）。

与图片域同构：策略声明格式对，差异步骤只有调引擎 + 规划输出。
"""
from __future__ import annotations

from domain.converter import BaseConverter
from domain.model import DOCUMENT, Format, Job, Result
from domain.ports import Engine
from infrastructure.output_naming import output_suffix


class DocumentConverter(BaseConverter):
    def __init__(self, detector, engine: Engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return DOCUMENT

    def supported_targets(self, src: Format) -> list[Format]:
        if src.category != DOCUMENT:
            return []
        # PDF ↔ Word 双向；其他文档格式按能力逐步开放
        if src.ext == "pdf":
            return [Format("docx", DOCUMENT),
                    Format("pdf-split", DOCUMENT),   # 每页拆成独立 PDF
                    Format("pdf-pages", DOCUMENT),   # 每页导出 PNG
                    Format("pdf-merge", DOCUMENT),   # 多份 PDF 合并为一份
                    Format("pdf-insert", DOCUMENT),  # 把后续 PDF 页面插入底稿
                    Format("pdf-range", DOCUMENT),   # 提取指定页码为新 PDF
                    Format("pdf-delete", DOCUMENT),  # 删除指定页码
                    Format("pdf-reorder", DOCUMENT), # 按新页序重排
                    Format("pdf-decrypt", DOCUMENT), # 解除密码保护
                    Format("pdf-crop", DOCUMENT),    # 按毫米边距裁剪
                    Format("pdf-watermark", DOCUMENT), # 中央文字水印
                    Format("pdf-rotate", DOCUMENT),  # 整份 PDF 旋转
                    Format("pdf-images", DOCUMENT),  # 提取页面内嵌图片
                    Format("pdf-compress", DOCUMENT),  # 无损重写、清理冗余对象
                    Format("pdf-fields", DOCUMENT),  # 列出 AcroForm 字段
                    Format("pdf-form-create", DOCUMENT), # 新建 AcroForm 字段
                    Format("pdf-forms", DOCUMENT),   # 填写 AcroForm 字段
                    Format("pdf-info", DOCUMENT),    # 结构概览 JSON
                    Format("pdf-metadata", DOCUMENT), # 写入元数据
                    Format("pdf-stamp", DOCUMENT),   # 签名图片/文字盖章
                    Format("pdf-ocr", DOCUMENT),     # 扫描页叠不可见文字层
                    Format("pdf-ocr-text", DOCUMENT),  # 扫描页 OCR 出文本
                    Format("pdf-pagenum", DOCUMENT), # 加页码
                    Format("pdf-toc", DOCUMENT),     # 写入书签目录
                    Format("pdf-encrypt", DOCUMENT), # AES-256 加密与权限
                    Format("pdf-nup", DOCUMENT),     # 每版 2/4/6/9 页拼版
                    Format("pdf-booklet", DOCUMENT), # 骑马订小册子
                    Format("pdf-split-toc", DOCUMENT), # 按书签拆分（输出目录）
                    Format("pdf-flatten", DOCUMENT), # 压平批注与表单
                    Format("pdf-shrink", DOCUMENT),  # 图片降采样瘦身
                    Format("pdf-a", DOCUMENT),       # PDF/A 归档（需 Ghostscript）
                    Format("pdf-split-parts", DOCUMENT), # 按份数/每份页数分卷
                    Format("pdf-resize", DOCUMENT),  # 统一纸张尺寸
                    Format("pdf-autocrop", DOCUMENT), # 自动裁白边
                    Format("pdf-attachments", DOCUMENT), # 导出内嵌附件
                    Format("pdf-cropbox-reset", DOCUMENT), # 还原 CropBox
                    Format("pdf-page-labels", DOCUMENT), # 写页码标签
                    Format("pdf-link-report", DOCUMENT), # 链接与书签清单
                    Format("pdf-outline-shift", DOCUMENT), # 平移书签页码
                    Format("pdf-check", DOCUMENT), # 交付前体检报告
                    Format("pdf-redact", DOCUMENT), # 关键词涂黑（真删文字）
                    Format("pdf-forms-export", DOCUMENT), # 表单值导出 CSV
                    Format("pdf-clean-blank", DOCUMENT), # 删除空白页
                    Format("pdf-metadata-strip", DOCUMENT), # 清除元数据
                    Format("pdf-outline-generate", DOCUMENT), # 按字号自动生成书签
                    Format("pdf-watermark-tile", DOCUMENT), # 斜向平铺水印
                    Format("pdf-annots-export", DOCUMENT), # 批注清单导出
                    Format("pdf-annot-summary", DOCUMENT), # 批注统计
                    Format("pdf-outline-number", DOCUMENT), # 书签自动编号
                    Format("pdf-text-find", DOCUMENT), # 关键词检索清单
                    Format("pdf-compare", DOCUMENT), # 两版差异对比
                    Format("pdf-forms-import", DOCUMENT), # CSV 回填表单
                    Format("pdf-font-report", DOCUMENT), # 字体清单
                    Format("pdf-attach-add", DOCUMENT), # 添加内嵌附件
                    Format("pdf-bates-number", DOCUMENT), # 卷宗编号
                    Format("pdf-outline-export", DOCUMENT), # 书签导出
                    Format("pdf-outline-import", DOCUMENT), # 书签回填
                    Format("pdf-bookmark-copy", DOCUMENT), # 书签移植
                    Format("pdf-rasterize", DOCUMENT), # 纯图 PDF（摆脱字体依赖）
                    Format("pdf-longimage", DOCUMENT), # 多页拼长图
                    Format("pdf-margin", DOCUMENT), # 四周加白边 / 装订边
                    Format("pdf-to-tiff", DOCUMENT), # 多页 TIFF（印厂/档案）
                    Format("pdf-thumbnails", DOCUMENT), # 缩略图总览
                    Format("pdf-crop-marks", DOCUMENT), # 出血与裁切标记
                    Format("pdf-signature", DOCUMENT), # 按印张拆分
                    Format("pdf-bleed-add", DOCUMENT), # 加出血并写 TrimBox
                    Format("pdf-fold-marks", DOCUMENT), # 折页标记
                    Format("pdf-registration-marks", DOCUMENT), # 套准与色标
                    Format("pdf-print-check", DOCUMENT), # 印前体检
                    Format("pdf-color-report", DOCUMENT), # 颜色清单
                    Format("pdf-tile-poster", DOCUMENT), # 大幅面分块打印
                    Format("pdf-tile-guide", DOCUMENT),  # 拼贴示意
                    Format("pdf-bleed-mirror", DOCUMENT), # 镜像出血
                    Format("pdf-binding-marks", DOCUMENT), # 装订标记
                    Format("pdf-gutter-add", DOCUMENT), # 加订口
                    Format("pdf-spine", DOCUMENT),   # 书脊条
                    Format("html", DOCUMENT),        # 直接还原为单文件 HTML
                    Format("pptx", DOCUMENT),        # 每页作为一页幻灯片（页面图像）
                    Format("pptx-editable", DOCUMENT), # 文字层还原成可编辑文本框
                    Format("xlsx", DOCUMENT),        # 提取页面中的表格
                    Format("epub", DOCUMENT),        # 还原为可重排电子书
                    Format("txt", DOCUMENT)]         # 提取文本层
        if src.ext == "docx":
            return [Format("pdf", DOCUMENT),
                    Format("txt", DOCUMENT),         # 提取段落与表格文本
                    Format("md", DOCUMENT),          # 标题/列表/表格转 Markdown
                    Format("html", DOCUMENT)]        # 单文件 HTML（样式/图片内联）
        if src.ext == "epub":
            return [Format("html", DOCUMENT),        # 合并章节为单文件 HTML
                    Format("md", DOCUMENT),          # 标题/列表/表格转 Markdown
                    Format("txt", DOCUMENT),         # 纯文本
                    Format("pdf", DOCUMENT),         # 经 HTML 交给 LibreOffice
                    Format("docx", DOCUMENT)]        # 经 HTML 交给 LibreOffice
        return []

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        target_ext = job.target_format.ext
        stem = job.primary_source.stem

        def name(key: str, fallback: str) -> str:
            return f"{stem}{output_suffix(job.language, key, fallback)}"

        if target_ext in ("pdf-split", "pdf-pages", "pdf-images", "pdf-split-toc",
                          "pdf-split-parts", "pdf-attachments",
                          "pdf-signature"):
            suffix_key = {"pdf-split": ("split", "split"),
                          "pdf-pages": ("pages", "pages"),
                          "pdf-images": ("images", "图片"),
                          "pdf-split-toc": ("split_toc", "书签拆分"),
                          "pdf-split-parts": ("split_parts", "分卷"),
                          "pdf-attachments": ("attachments", "附件"),
                          "pdf-signature": ("signature", "折手")}[target_ext]
            output = self.storage.plan_output_dir(
                job.primary_source,
                suffix=output_suffix(job.language, *suffix_key),
            )
        elif target_ext == "pdf-ocr":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("ocr", "OCR"))
        elif target_ext == "pdf-ocr-text":
            output = self.storage.plan_output(
                job.primary_source, "txt", name=name("ocr", "OCR"))
        elif target_ext == "pdf-merge":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("merge", "合并"))
        elif target_ext == "pdf-insert":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("insert", "插入"))
        elif target_ext == "pdf-range":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("range", "提取"))
        elif target_ext == "pdf-delete":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("delete", "删页"))
        elif target_ext == "pdf-reorder":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("reorder", "重排"))
        elif target_ext == "pdf-decrypt":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("decrypt", "解密"))
        elif target_ext == "pdf-crop":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("crop", "裁剪"))
        elif target_ext == "pdf-watermark":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("watermark", "水印"))
        elif target_ext == "pdf-rotate":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("rotate", "旋转"))
        elif target_ext == "pdf-compress":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("compress", "压缩"))
        elif target_ext == "pdf-fields":
            output = self.storage.plan_output(
                job.primary_source, "json", name=name("fields", "表单字段"))
        elif target_ext == "pdf-form-create":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("form_create", "新建表单"))
        elif target_ext == "pdf-forms":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("forms", "表单"))
        elif target_ext == "pdf-info":
            output = self.storage.plan_output(
                job.primary_source, "json", name=name("info", "PDF信息"))
        elif target_ext == "pdf-metadata":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("metadata", "元数据"))
        elif target_ext == "pdf-stamp":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("stamp", "盖章"))
        elif target_ext == "pdf-pagenum":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("pagenum", "页码"))
        elif target_ext == "pdf-toc":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("toc", "书签"))
        elif target_ext == "pdf-encrypt":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("encrypt", "加密"))
        elif target_ext == "pdf-nup":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("nup", "拼版"))
        elif target_ext == "pdf-booklet":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("booklet", "小册子"))
        elif target_ext == "pdf-flatten":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("flatten", "压平"))
        elif target_ext == "pdf-shrink":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("shrink", "瘦身"))
        elif target_ext == "pdf-resize":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("resize", "改纸张"))
        elif target_ext == "pdf-autocrop":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("autocrop", "自动裁边"))
        elif target_ext == "pdf-cropbox-reset":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("cropbox_reset", "还原裁边"))
        elif target_ext == "pdf-page-labels":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("page_labels", "页码标签"))
        elif target_ext == "pdf-link-report":
            output = self.storage.plan_output(
                job.primary_source, "csv", name=name("link_report", "链接清单"))
        elif target_ext == "pdf-outline-shift":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("outline_shift", "书签校准"))
        elif target_ext == "pdf-check":
            output = self.storage.plan_output(
                job.primary_source, "json", name=name("check_report", "体检报告"))
        elif target_ext == "pdf-redact":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("redact", "涂黑"))
        elif target_ext == "pdf-forms-export":
            output = self.storage.plan_output(
                job.primary_source, "csv", name=name("form_values", "表单值"))
        elif target_ext == "pdf-clean-blank":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("clean_blank", "去空白页"))
        elif target_ext == "pdf-metadata-strip":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("strip_meta", "清元数据"))
        elif target_ext == "pdf-outline-generate":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("outline_generate", "自动书签"))
        elif target_ext == "pdf-watermark-tile":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("watermark_tile", "平铺水印"))
        elif target_ext == "pdf-annots-export":
            annots_style = str(
                job.preset.get("annots_format") or "csv").strip().lower()
            output = self.storage.plan_output(
                job.primary_source, "json" if annots_style == "json" else "csv",
                name=name("annots", "批注"))
        elif target_ext == "pdf-annot-summary":
            output = self.storage.plan_output(
                job.primary_source, "json", name=name("annots_summary", "批注统计"))
        elif target_ext == "pdf-outline-number":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("outline_number", "书签编号"))
        elif target_ext == "pdf-text-find":
            find_style = str(
                job.preset.get("find_format") or "csv").strip().lower()
            output = self.storage.plan_output(
                job.primary_source, "json" if find_style == "json" else "csv",
                name=name("find", "检索"))
        elif target_ext == "pdf-compare":
            output = self.storage.plan_output(
                job.primary_source, "json", name=name("compare", "对比报告"))
        elif target_ext == "pdf-forms-import":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("forms_import", "表单回填"))
        elif target_ext == "pdf-font-report":
            font_style = str(
                job.preset.get("font_format") or "csv").strip().lower()
            output = self.storage.plan_output(
                job.primary_source, "json" if font_style == "json" else "csv",
                name=name("font", "字体清单"))
        elif target_ext == "pdf-attach-add":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("attach_add", "加附件"))
        elif target_ext == "pdf-bates-number":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("bates", "卷宗编号"))
        elif target_ext == "pdf-outline-export":
            outline_style = str(
                job.preset.get("outline_format") or "csv").strip().lower()
            output = self.storage.plan_output(
                job.primary_source,
                "json" if outline_style == "json" else "csv",
                name=name("outline", "书签清单"))
        elif target_ext == "pdf-outline-import":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("outline_import", "书签回填"))
        elif target_ext == "pdf-bookmark-copy":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("bookmark_copy", "书签移植"))
        elif target_ext == "pdf-rasterize":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("raster", "纯图"))
        elif target_ext == "pdf-longimage":
            output = self.storage.plan_output(
                job.primary_source, "png", name=name("long", "长图"))
        elif target_ext == "pdf-margin":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("margin", "加边"))
        elif target_ext == "pdf-to-tiff":
            output = self.storage.plan_output(
                job.primary_source, "tiff", name=name("tiff", "多页"))
        elif target_ext == "pdf-thumbnails":
            output = self.storage.plan_output(
                job.primary_source, "png", name=name("thumbs", "缩略图"))
        elif target_ext == "pdf-crop-marks":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("crop_marks", "裁切标记"))
        elif target_ext == "pdf-bleed-add":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("bleed", "出血"))
        elif target_ext == "pdf-fold-marks":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("fold", "折页标记"))
        elif target_ext == "pdf-registration-marks":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("registration", "套准标记"))
        elif target_ext == "pdf-print-check":
            output = self.storage.plan_output(
                job.primary_source, "json", name=name("print_check", "印前体检"))
        elif target_ext == "pdf-tile-poster":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("tile", "分块打印"))
        elif target_ext == "pdf-tile-guide":
            output = self.storage.plan_output(
                job.primary_source, "png", name=name("tile_guide", "拼贴示意"))
        elif target_ext == "pdf-bleed-mirror":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("mirror_bleed", "镜像出血"))
        elif target_ext == "pdf-binding-marks":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("binding", "装订标记"))
        elif target_ext == "pdf-gutter-add":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("gutter", "加订口"))
        elif target_ext == "pdf-spine":
            output = self.storage.plan_output(
                job.primary_source, "pdf", name=name("spine", "书脊"))
        elif target_ext == "pdf-color-report":
            colour_ext = str(job.preset.get("color_format") or "csv").strip().lower()
            if colour_ext not in ("csv", "json"):
                colour_ext = "csv"
            output = self.storage.plan_output(
                job.primary_source, colour_ext, name=name("color_report", "颜色清单"))
        elif target_ext == "pptx-editable":
            output = self.storage.plan_output(
                job.primary_source, "pptx", name=name("pptx_editable", "可编辑"))
        else:
            output = self.storage.plan_output(
                job.primary_source, job.target_format.ext
            )
        try:
            result = engine.run(job, job.preset, output)
            # 失败不残留半成品/空文件
            if not result.ok:
                try:
                    if output.is_dir():
                        import shutil
                        shutil.rmtree(output, ignore_errors=True)
                    elif output.is_file():
                        output.unlink()
                except OSError:
                    pass
            return result
        finally:
            self.storage.release_reservation(output)

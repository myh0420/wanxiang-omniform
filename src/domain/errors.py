"""失败文案到错误码的兜底归纳（纯函数，不依赖任何库）。

有些引擎把中文直接写进 `Result.failure()`：`document.py` 一处就有 614 个失败点，
逐处加 `code=` 不现实。这里只归纳“整句可翻译”的家族——加密、无可处理页面、
页码越界、表单缺失、音视频参数校验等；**带具体值或字段名的校验文案故意不归码**，
因为翻译外壳后 `{detail}` 仍是中文，混排比不翻译更糟，等参数结构化成字段后再做。

三层匹配，先精确后模糊：

1. `_EXACT`：整句等值命中，音视频参数校验这种固定句式最多；
2. `_PATTERNS`：带数字/路径的句式，用命名分组直接变成 `params`；
3. `_NEEDLES`：老家族的关键词组合（全部命中才算），兜底文档/PDF 域。

认不出返回 `(None, {})`，接口层照旧显示引擎原文。
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------- 1. 整句等值
_EXACT: dict[str, str] = {
    # LibreOffice 互斥锁 / 占用：不带变量，整句等值就够
    "等待 LibreOffice 空闲超时": "engine.soffice_busy",
    "LibreOffice 正被其他任务占用，等待超时，请稍后重试。": "engine.soffice_busy",
    # 音视频重编码参数（_media_plan）
    "抽帧目标不重编码整段视频，不能用画面或音轨参数。": "media.param.frame_target",
    "「极速换容器」不重新编码，改不了分辨率、帧率、码率、采样率、声道或音量；"
    "请改用「通用兼容」或「轻量压缩」预设。": "media.param.fastcopy",
    "音频目标没有画面，不能用「分辨率」。": "media.param.size_on_audio",
    "分辨率要写成 1280x720，或 1080p / 720p / 480p / 360p。": "media.param.size_invalid",
    "分辨率范围 16–16384 像素。": "media.param.size_range",
    "H.264 要求宽高都是偶数，请改成偶数分辨率。": "media.param.size_odd",
    "音频目标没有画面，不能用「帧率」。": "media.param.fps_on_audio",
    "帧率要填数字，如 24 / 25 / 30 / 60。": "media.param.fps_invalid",
    "帧率要在 1–120 之间。": "media.param.fps_range",
    "MXF 标准要求 25fps，不能改成其他帧率。": "media.param.fps_mxf",
    "音频目标没有画面，不能用「视频码率」。": "media.param.vbitrate_on_audio",
    "GIF / 动图 WebP 不使用视频码率，请调分辨率、帧率或质量。":
        "media.param.vbitrate_on_animation",
    "视频码率要填数字（kbps），如 2500。": "media.param.vbitrate_invalid",
    "视频码率要在 100–100000 kbps 之间。": "media.param.vbitrate_range",
    "无损目标不设音频码率，请改用采样率或声道。": "media.param.abitrate_lossless",
    "GIF / 动图 WebP 不保留音轨，不能用「音频码率」。":
        "media.param.abitrate_on_animation",
    "音频码率要填数字（kbps），如 128。": "media.param.abitrate_invalid",
    "音频码率要在 16–512 kbps 之间。": "media.param.abitrate_range",
    "采样率要填数字（Hz），如 44100 或 48000。": "media.param.arate_invalid",
    "采样率要在 8000–192000 Hz 之间。": "media.param.arate_range",
    "AMR-NB 固定 8kHz，不能改采样率。": "media.param.arate_amr",
    "MXF 要求 48kHz 音频，不能改采样率。": "media.param.arate_mxf",
    "声道只能填 1（单声道）或 2（立体声）。": "media.param.channels_invalid",
    "AMR-NB 固定单声道，不能改声道。": "media.param.channels_amr",
    "音量要填 dB 数值，如 3 或 -6。": "media.param.volume_invalid",
    "音量增益要在 -30–30 dB 之间。": "media.param.volume_range",
    "音频目标本身就是纯音频，不能用「去掉音轨」。": "media.param.no_audio_on_audio",
    "「去掉音轨」和「音量」互相矛盾，只能留一个。": "media.param.no_audio_vs_volume",
    "「去掉音轨」和「音频码率」互相矛盾，只能留一个。":
        "media.param.no_audio_vs_abitrate",
    # 抽帧与拼版
    "帧数量与每行帧数必须是整数。": "media.frame_count_invalid",
    "帧数量需在 1–120 之间。": "media.frame_count_range",
    "每行帧数需在 1–10 之间。": "media.frame_columns_range",
    "抽帧时间格式无效，请填秒数（如 12.5）或 HH:MM:SS。": "media.frame_time_invalid",
    "抽帧时间必须是有限数字。": "media.frame_time_not_finite",
    "没有抽取到可用于拼版的帧。": "media.storyboard_no_frames",
    # 字幕烧录
    "字幕烧录仅支持 SRT / WebVTT / ASS / SSA；其他字幕请先转换为这几种格式。":
        "media.subtitle_ext",
    "字幕文件是空的，无法烧录。": "media.subtitle_empty",
    # 截取片段
    "截取时间不能为负数。": "media.trim_negative",
    "截取终点必须大于起点。": "media.trim_end_order",
    "截取时间必须是数字（单位：秒）。": "media.trim_invalid",
    # 淡入淡出
    "淡入淡出时长必须是有限数字（单位：秒）。": "media.fade_not_finite",
    "淡入淡出时长必须大于 0 秒。": "media.fade_not_positive",
    "淡入淡出时长过长，请控制在 30 秒以内。": "media.fade_too_long",
    "无法读取音频时长，暂不能添加淡入淡出。": "media.fade_no_duration",
    "淡入淡出时长必须是数字（单位：秒）。": "media.fade_invalid",
    # 音量增益与峰值限制
    "音量增益必须是有限数字（单位：dB）。": "media.level_gain_not_finite",
    "音量增益请在 -30 到 +30 dB 之间。": "media.level_gain_range",
    "音量增益必须是数字（单位：dB）。": "media.level_gain_invalid",
    "峰值限制必须是有限数字（单位：dB）。": "media.level_limit_not_finite",
    "峰值限制请在 -20 到 0 dB 之间。": "media.level_limit_range",
    "峰值限制必须是数字（单位：dB）。": "media.level_limit_invalid",
    # FFmpeg 能力缺口
    "当前 FFmpeg 未编译 libass，无法烧录字幕；请更换完整版本的 FFmpeg。":
        "media.ffmpeg_no_libass",
    "当前 FFmpeg 缺少所需编码器，请更换完整版本的 FFmpeg。":
        "media.ffmpeg_missing_encoder",
    # 表单规格（JSON 结构错误）
    "表单规格必须是 JSON 对象。": "document.form_spec_not_object",
    "表单规格根节点必须是 JSON 对象，不能是数组。":
        "document.form_spec_root_array",
    "表单规格缺少非空的 fields 数组。": "document.form_spec_no_fields",
    # PDF 书签与页序
    "第一条书签必须是 1 级（PDF 目录树不允许直接以子级开头）。":
        "pdf.first_bookmark_level",
}

# ---------------------------------------------------------------- 2. 带值句式
# (正则, 错误码)；命名分组直接成为 params 的键。
_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^(?P<ext>[^，。]{1,12}) 不是音视频目标，这些参数用不上。$"),
     "media.param.not_media_target"),
    (re.compile(r"^字幕文件不存在：(?P<detail>.+)$"), "media.subtitle_missing"),
    (re.compile(r"^无法读取字幕文件：(?P<detail>.+)$"), "media.subtitle_stat_failed"),
    (re.compile(r"^生成缩略图拼版失败：(?P<detail>.+)$"), "media.storyboard_failed"),
    (re.compile(r"^抽取第 (?P<index>\d+) 帧失败：(?P<detail>.*)$"),
     "media.grab_frame_failed"),
    (re.compile(r"^抽取视频帧失败：(?P<detail>.*)$"), "media.grab_failed"),
    (re.compile(r"^未抽取到第 (?P<index>\d+) 帧，请检查源视频是否可解码。$"),
     "media.grab_empty_at"),
    (re.compile(r"^未抽取到视频帧，请检查源视频是否可解码。$"), "media.grab_empty"),
    (re.compile(r"^截取起点超出时长（源仅 (?P<duration>[\d.]+) 秒）。$"),
     "media.trim_start_beyond"),
    (re.compile(r"^淡入淡出各 (?P<fade>[\d.]+) 秒，超过音频总时长 "
                r"(?P<total>[\d.]+) 秒的一半。$"), "media.fade_exceeds"),
    (re.compile(r"^抽帧时间超出视频时长（源仅 (?P<duration>[\d.]+) 秒）。$"),
     "media.frame_beyond_duration"),
    (re.compile(r"^页数过多（上限 (?P<limit>\d+) 页）"), "pdf.too_many_pages"),
    (re.compile(r"^新页序必须恰好包含全部 (?P<total>\d+) 页、每页一次"),
     "pdf.new_page_order"),
    (re.compile(r"^压到 (?P<target>[\d.]+) KB 做不到：最小只能到 "
                r"(?P<floor>[\d.]+) KB"), "pdf.target_size_floor"),
    # 书签清单（写入目录 / 导出后回读）逐条校验
    (re.compile(r"^第 (?P<index>\d+) 条书签格式不对，应为 \[层级, 标题, 页码\]。$"),
     "pdf.bookmark_shape"),
    (re.compile(r"^第 (?P<index>\d+) 条书签的层级或页码不是整数。$"),
     "pdf.bookmark_not_integer"),
    (re.compile(r"^第 (?P<index>\d+) 条书签的层级不是数字：(?P<value>.*)$"),
     "pdf.bookmark_level_not_number"),
    (re.compile(r"^第 (?P<index>\d+) 条书签的页码不是数字：(?P<value>.*)$"),
     "pdf.bookmark_page_not_number"),
    (re.compile(r"^第 (?P<index>\d+) 条书签层级需在 1-6，当前：(?P<value>.*?)。?$"),
     "pdf.bookmark_level_range_value"),
    (re.compile(r"^第 (?P<index>\d+) 条书签层级需在 1-6 之间。$"),
     "pdf.bookmark_level_range"),
    (re.compile(r"^第 (?P<index>\d+) 条书签(?:标题为空|没有标题)。$"),
     "pdf.bookmark_title_missing"),
    (re.compile(r"^第 (?P<index>\d+) 条书签标题过长（上限 (?P<limit>\d+) 字）。$"),
     "pdf.bookmark_title_too_long"),
    (re.compile(r"^第 (?P<index>\d+) 条书签页码超出范围：(?P<page>\d+)"
                r"（源共 (?P<total>\d+) 页）。$"),
     "pdf.bookmark_page_out_of_range"),
    (re.compile(r"^第 (?P<index>\d+) 条书签页码 (?P<page>\d+) 超出范围"
                r"（1-(?P<total>\d+)）。$"),
     "pdf.bookmark_page_out_of_range"),
    (re.compile(r"^第 (?P<index>\d+) 条书签层级跳级了（上一级是 (?P<previous>\d+)）。$"),
     "pdf.bookmark_level_skip"),
    (re.compile(r"^第 (?P<index>\d+) 条书签从 (?P<from>\d+) 级跳到 "
                r"(?P<to>\d+) 级；层级只能逐级加深。$"),
     "pdf.bookmark_level_jump"),
    # 表单规格（JSON 里逐字段的校验）
    (re.compile(r"^第 (?P<index>\d+) 个字段必须是 JSON 对象。$"),
     "document.form_field_not_object"),
    (re.compile(r"^第 (?P<index>\d+) 个字段缺少 name。$"),
     "document.form_field_no_name"),
    (re.compile(r"^字段「(?P<name>[^」]*)」的 page 必须是整数。$"),
     "document.form_field_page_not_integer"),
    (re.compile(r"^字段「(?P<name>[^」]*)」的页码 (?P<page>\d+) 超出范围 "
                r"1-(?P<total>\d+)。$"), "document.form_field_page_out_of_range"),
    (re.compile(r"^字段「(?P<name>[^」]*)」的 rect 必须是 \[左, 上, 宽, 高\]。$"),
     "document.form_field_rect"),
    (re.compile(r"^字段「(?P<name>[^」]*)」的宽高至少为 (?P<min>\d+) pt。$"),
     "document.form_field_size_min"),
    (re.compile(r"^字段「(?P<name>[^」]*)」超出第 (?P<page>\d+) 页范围 "
                r"\((?P<width>[\d.]+)×(?P<height>[\d.]+) pt\)。$"),
     "document.form_field_outside_page"),
    (re.compile(r"^字段「(?P<name>[^」]*)」的 type 不支持：(?P<value>[^；]*?)；"
                r"可用 (?P<allowed>[^。]*?)。$"),
     "document.form_field_type_unsupported"),
    (re.compile(r"^字段「(?P<name>[^」]*)」的 font_size 需在 "
                r"(?P<low>[\d.]+)-(?P<high>[\d.]+) 之间。$"),
     "document.form_field_font_size"),
    (re.compile(r"^字段「(?P<name>[^」]*)」需要非空的 options 数组。$"),
     "document.form_field_options_required"),
    (re.compile(r"^字段「(?P<name>[^」]*)」的选项为空或重复：(?P<value>.*)$"),
     "document.form_field_options_empty"),
    (re.compile(r"^字段「(?P<name>[^」]*)」的选项最多 (?P<limit>\d+) 个。$"),
     "document.form_field_options_too_many"),
    (re.compile(r"^字段「(?P<name>[^」]*)」的值 (?P<value>.*?) 不在 options 里。$"),
     "document.form_field_value_not_in_options"),
    # ---- 批次 81：LibreOffice 引擎族、文档转换失败族 ----
    (re.compile(r"^(?P<label>[^：]{1,24} → [^：]{1,24}) 转换失败：(?P<detail>.*)$",
                re.S), "engine.soffice_convert_failed"),
    (re.compile(r"^LibreOffice 正被其他任务占用"), "engine.soffice_busy"),
    (re.compile(r"^文档转换出错：(?P<detail>.+)$", re.S), "convert.failed"),
    (re.compile(r"^docx 转 HTML 失败：(?P<detail>.*)$", re.S),
     "document.docx_to_html_failed"),
    # ---- 批次 82：PDF/A 归档 ----
    (re.compile(r"^PDF/A 分部只支持 1 / 2 / 3，当前：(?P<value>.*)$"),
     "pdfa.part_unsupported"),
    (re.compile(r"^Ghostscript 归档超时（超过 (?P<seconds>\d+) 秒）"),
     "pdfa.timeout"),
    (re.compile(r"^Ghostscript 归档失败：(?P<detail>.*)$", re.S), "pdfa.failed"),
    (re.compile(r"^已生成 PDF，但自检未通过：(?P<items>.+?)。"), "pdfa.selfcheck_failed"),
    (re.compile(r"^PDF 已生成，但自检读不了它：(?P<detail>.*)$", re.S),
     "pdfa.inspect_failed"),
    # ---- 批次 80：归档上限、分卷、未实现组合、位置/权限/元数据 ----
    # 与引擎层 archive._CODE_RULES 对齐：同一条文案只认一个码。
    (re.compile(r"^解压体积超过上限 (?P<limit>\d+) MB"), "archive.too_large"),
    (re.compile(r"^压缩包条目超过上限 (?P<limit>\d+) 个"),
     "archive.too_many_entries"),
    (re.compile(r"^这是分卷包的第 (?P<index>\d+) 卷，请选择第一卷"
                r"（(?P<name>[^）]*)）"), "archive.volume_not_first"),
    (re.compile(r"^文档转换 (?P<source>.+?) → (?P<target>.+?) 暂未实现"),
     "convert.unsupported_pair"),
    (re.compile(r"^暂不支持从 (?P<source>.+?) 提取文本"),
     "convert.text_extract_unsupported"),
    (re.compile(r"^不支持逐页导出为 (?P<target>[^\s。]+)。?$"),
     "convert.page_export_unsupported"),
    (re.compile(r"^页码位置不支持：(?P<value>[^；]+?)(?:；可用：(?P<allowed>.+?))?。?$"),
     "document.page_number_position_unsupported"),
    (re.compile(r"^编号位置不支持：(?P<value>[^；]+?)(?:；可用：(?P<allowed>.+?))?。?$"),
     "document.page_label_position_unsupported"),
    (re.compile(r"^不认识的权限：(?P<value>.+?)；可用：(?P<allowed>.+?)，或 all。?$"),
     "pdf.encrypt_permission_unknown"),
    (re.compile(r"^找不到表单字段：(?P<name>.+?)；可用字段：(?P<allowed>.+)$"),
     "document.form_field_not_found"),
    (re.compile(r"^表单值格式应为 字段名=值：(?P<value>.+)$"),
     "document.form_value_shape"),
    (re.compile(r"^表单字段名不能为空：(?P<value>.+)$"),
     "document.form_field_name_empty"),
    (re.compile(r"^PDF 里已有同名字段：(?P<name>.+)$"), "pdf.form_field_duplicate"),
    (re.compile(r"^元数据「(?P<key>[^」]*)」过长，请控制在 (?P<limit>\d+) 字以内。$"),
     "metadata.too_long"),
    (re.compile(r"^元数据「(?P<key>[^」]*)」不能包含换行或控制字符。$"),
     "metadata.control_chars"),
    (re.compile(r"^找不到(?P<kind>附件文件|签名图片|书签清单文件)：(?P<path>.+)$"),
     "file.not_found"),
    (re.compile(r"^书签清单不是合法 JSON：(?P<error>.+)$"), "json.invalid"),
    (re.compile(r"^没有 (?P<level>[^\s。]{1,6}) 级书签，无法按该层级拆分。?$"),
     "pdf.no_bookmark_at_level"),
    (re.compile(r"^.+?已有 (?P<count>\d+) 条书签，确认替换请加"),
     "pdf.bookmark_exists"),
    (re.compile(r"^打开 (?P<path>.+?) 失败：(?P<error>.+)$"), "io.open_failed"),
    (re.compile(r"^读取 (?P<path>.+?) 失败：(?P<error>.+)$"),
     "io.file_read_failed"),
    (re.compile(r"^无法启动 (?P<engine>LibreOffice|FFmpeg)：(?P<error>.+)$"),
     "io.engine_start_failed"),
    (re.compile(r"^(?P<field>[^。：，]{1,24}?) 必须是数字：(?P<value>[^。]*)。?$"),
     "param.not_number_value"),
    (re.compile(r"^(?P<field>[^。：，]{1,24}?) 必须是数字。$"),
     "param.not_number_plain"),
    (re.compile(r"^(?P<field>[^。：，]{1,24}?) 必须是有限数字。$"),
     "param.not_finite"),
    # ---- 表单单选组与字段名 ----
    (re.compile(r"^单选组「(?P<name>[^」]*)」至少需要两个选项。$"),
     "document.form_radio_too_few"),
    (re.compile(r"^单选组「(?P<name>[^」]*)」的 rect 太窄：宽度 (?P<width>[\d.]+) pt "
                r"分给 (?P<count>\d+) 个选项后每项不足 24 pt，圆点和文字会重叠；"
                r"请把宽度设为至少 (?P<min>[\d.]+) pt（rect 指整组区域，"
                r"不是单个圆点）。$"), "document.form_radio_too_narrow"),
    (re.compile(r"^字段名过长或含非法字符：(?P<name>.+)$"),
     "document.form_field_name_invalid"),
    (re.compile(r"^字段名重复：(?P<name>.+)$"),
     "document.form_field_name_duplicate"),
    (re.compile(r"^找不到表单规格文件：(?P<path>.+)$"),
     "document.form_spec_file_missing"),
    (re.compile(r"^(?P<path>.+?) 里没有可回填的字段行。$"),
     "document.no_fillable_rows"),
    # ---- 印前 / 拼版 / 长图的一次性提示 ----
    (re.compile(r"^推算书脊厚度 (?P<value>[\d.]+) 毫米超出 1-60 范围，"
                r"请直接用「书脊厚度」指定。$"), "document.spine_out_of_range"),
    (re.compile(r"^按 (?P<paper>.+?) 会切成 (?P<rows>\d+) 行 × (?P<cols>\d+) 列 "
                r"= (?P<total>\d+) 块，数量过多，请改用更大的纸张。$"),
     "document.grid_too_many_blocks"),
    (re.compile(r"^会切成 (?P<rows>\d+) 行 × (?P<cols>\d+) 列，"
                r"数量过多，请改用更大的纸张。$"),
     "document.grid_too_many_cells"),
    (re.compile(r"^预计占用约 (?P<mb>\d+) MB 内存，超出安全上限。"
                r"请降低精度，或用 --pages 分几批导出。$"),
     "document.memory_budget_exceeded"),
    (re.compile(r"^总览图 (?P<width>\d+)x(?P<height>\d+) 过大，"
                r"请调小缩略图宽度或分页处理。$"),
     "document.storyboard_too_large"),
    (re.compile(r"^示意图 (?P<width>\d+)x(?P<height>\d+) 过大，"
                r"请调小每块宽度。$"), "document.sketch_too_large"),
    (re.compile(r"^长图高度 (?P<height>[\d.]+) 像素过大，"
                r"请降低精度或调小最大高度。$"),
     "document.long_image_too_tall"),
    (re.compile(r"^插入位置超出范围：(?P<value>-?\d+)（底稿共 (?P<total>\d+) 页，"
                r"可填 0–(?P<max>\d+)）。?$"),
     "document.insert_position_out_of_range"),
    (re.compile(r"^第 (?P<page>\d+) 页裁剪边距过大，"
                r"裁剪后页面没有有效内容。$"),
     "document.crop_removes_content"),
    (re.compile(r"^盖章位置不是数字：(?P<value>.+)$"),
     "document.stamp_position_not_number"),
    # ---- 自动识别「已经做过 / 没东西可做」的提示 ----
    (re.compile(r"^这份 PDF 已含文字层（(?P<pages>\d+) 页达标，"
                r"阈值 (?P<threshold>\d+) 字符）"), "document.text_layer_present"),
    (re.compile(r"^没有发现接近纯白的页面（阈值 (?P<threshold>\d+)），"
                r"未生成文件。$"), "document.no_whiteness_pages"),
    (re.compile(r"^没有识别出标题：正文字号约 (?P<size>[\d.]+)pt，"
                r"阈值 (?P<threshold>[\d.]+)pt。可调低 --outline-ratio。$"),
     "document.no_heading_detected"),
    (re.compile(r"^CSV 里的字段在 PDF 中都不存在（如 (?P<fields>.+?)），"
                r"未生成文件。$"), "document.csv_fields_absent"),
    (re.compile(r"^图片分辨率都不高于 (?P<dpi>\d+) DPI，无需瘦身。$"),
     "document.image_dpi_already_low"),
    # ---- 引擎可用性 ----
    (re.compile(r"^LibreOffice 转换超时（(?P<source>.+?) 超过 "
                r"(?P<seconds>\d+) 秒），请检查文档是否过大或损坏。$"),
     "document.libreoffice_timeout"),
    (re.compile(r"^未找到 LibreOffice（(?P<feature>.+?) 需要它）："),
     "document.libreoffice_missing"),
    # ---- 归档收尾 ----
    (re.compile(r"^分卷包合计 (?P<size>\d+) MB，超过解压输入上限 "
                r"(?P<limit>\d+) MB，已中止。$"), "archive.split_total_over"),
    (re.compile(r"^分卷包缺少第 (?P<index>\d+) 卷（(?P<name>[^）]*)），"
                r"请补全后再解压。$"), "archive.volume_missing"),
    (re.compile(r"^这只是一个分卷包的第 1 卷：同目录下没有 \.002 及之后的卷，"
                r"无法还原完整归档。若是分卷包请补全后续卷；若这份文件本就是"
                r"完整归档，请检查它是否被截断或重命名过。$"),
     "archive.volume_incomplete"),
    (re.compile(r"^不支持输出为 (?P<format>.+?) 的压缩格式$"),
     "archive.output_unsupported"),
    # ---- 字体域 ----
    (re.compile(r"^不支持的字体目标：(?P<target>[a-z0-9]+)$"),
     "font.target_unsupported"),
    (re.compile(r"^输出 WOFF2 需要 brotli 压缩库，当前环境缺少，"
                r"请先运行安装依赖。$"), "font.woff2_unsupported"),
    (re.compile(r"^未安装 fonttools，无法转换字体，请先运行安装依赖。$"),
     "font.engine_missing"),
    (re.compile(r"^无法读取字体文件：(?P<detail>.+)$"), "font.unreadable"),
    (re.compile(r"^这份文件里既没有 TrueType 轮廓也没有 PostScript 轮廓，"
                r"可能不是字体文件。$"), "font.outline_unknown"),
    (re.compile(r"^这份字体是 (?P<outline>[^，]+?) 轮廓，只能转成 "
                r"(?P<allowed>[a-z0-9、]+?)；转 (?P<target>[a-z0-9]+) "
                r"需要重建轮廓曲线，本版不做（会改变字形细节）。"
                r"需要另一种轮廓时请改用 (?P<other>[a-z0-9]+) 源，"
                r"或用专业字体工具另行转换。$"), "font.outline_mismatch"),
    (re.compile(r"^字体写出后是空文件，已中止。$"), "font.empty_output"),
    (re.compile(r"^看不懂要保留的码位区间：(?P<token>[^（]+?)"
                r"（示例：4E00-9FFF 或 U\+4E00）$"), "font.subset_invalid"),
    (re.compile(r"^码位区间起点比终点大：(?P<token>.+)$"), "font.subset_invalid"),
    (re.compile(r"^码位超出 Unicode 范围：(?P<token>.+)$"), "font.subset_invalid"),
    (re.compile(r"^看不懂要保留的码位：(?P<token>[^（]+?)"
                r"（十六进制，如 4E00）$"), "font.subset_invalid"),
    (re.compile(r"^没有解析出任何要保留的码位。$"), "font.subset_invalid"),
    (re.compile(r"^要保留的字符在这份字体里一个都没有（可能是别的语言/字形的码位），"
                r"子集化会产出空字库，已中止。$"), "font.subset_empty"),
    (re.compile(r"^字体转换出错：(?P<detail>.+)$"), "font.failed"),
    # ---- 表格写出 ----
    (re.compile(r"^xls 单表最多 (?P<max>\d+) 列（这张表有 (?P<cols>\d+) 列），"
                r"请改用 xlsx，或先删掉不用的列再转"),
     "tabular.xls_too_many_columns"),
    # ---- 字幕与邮件 ----
    (re.compile(r"^无法识别的时间码：(?P<value>.+)$"),
     "subtitle.timecode_invalid"),
    (re.compile(r"^不支持的字幕目标格式：(?P<format>.+)$"),
     "subtitle.target_unsupported"),
    (re.compile(r"^邮件暂不支持输出为 (?P<format>.+)$"),
     "mail.output_unsupported"),
    # ---- 动态前缀：文件名/标签在句首，归类后仍能整句翻译 ----
    (re.compile(r"^(?P<name>.+?) 里没有书签条目。$"),
     "pdf.bookmark_table_empty"),
    (re.compile(r"^(?P<name>.+?) 没有书签，先用 pdf-outline-generate 生成一份。$"),
     "pdf.no_bookmarks_in_file"),
    (re.compile(r"^(?P<field>[^。，]{1,20}?)过长，请控制在 (?P<limit>\d+) 字以内。$"),
     "document.text_too_long"),
    (re.compile(r"^(?P<field>[^。，]{1,20}?)不能包含换行或控制字符。$"),
     "document.text_control_chars"),
    (re.compile(r"^(?P<name>.+?) 不是 PDF，版本对比只接受两个 PDF。$"),
     "pdf.diff_needs_pdf"),
    (re.compile(r"^(?P<name>.+?) 没有可填写的表单字段。$"),
     "pdf.no_form_fields"),
)

# ---------------------------------------------------------------- 3. 参数校验
# 字段中文名 → 词条 key。引擎侧只写中文标签，这里翻译成 key 塞进 params，
# 渲染时按当前语言取 field.* 词条；表里没有的字段宁可留原文也不给半截译文。
_FIELD_KEYS: dict[str, str] = {
    "上下文字数": "field.context_chars",
    "书签层级": "field.bookmark_level",
    "书签页码偏移量": "field.bookmark_page_offset",
    "书脊厚度": "field.spine_width",
    "书脊出血": "field.spine_bleed",
    "出血": "field.bleed",
    "出血宽度": "field.bleed_width",
    "分卷份数": "field.volume_count",
    "裁剪边距": "field.crop_margin",
    "插入位置": "field.insert_position",
    "盖章宽度": "field.stamp_width",
    "不透明度": "field.opacity",
    "压缩方式": "field.compression",
    "图像精度下限": "field.image_dpi_min",
    "图片 DPI 阈值": "field.image_dpi_threshold",
    "图片质量": "field.image_quality",
    "孔径": "field.hole_diameter",
    "孔距": "field.hole_spacing",
    "对位标记": "field.registration_mark",
    "差异阈值": "field.diff_threshold",
    "总页数": "field.total_pages",
    "新页序": "field.new_page_order",
    "最大高度": "field.max_height",
    "最小出血": "field.min_bleed",
    "最小边长": "field.min_edge",
    "标记样式": "field.mark_style",
    "标记长度": "field.mark_length",
    "标题倍率": "field.heading_scale",
    "每个印张页数": "field.pages_per_sheet",
    "每份页数": "field.pages_per_copy",
    "每块宽度": "field.block_width",
    "每版页数": "field.pages_per_view",
    "每行列数": "field.columns_per_row",
    "渲染精度": "field.render_dpi",
    "白度阈值": "field.whiteness_threshold",
    "白边": "field.white_margin",
    "预留白边": "field.white_margin",
    "四周边距": "field.margin",
    "目标 DPI": "field.target_dpi",
    "目标体积": "field.target_size",
    "PDF 目标体积": "field.target_size",
    "精度": "field.dpi",
    "纸张克重": "field.paper_weight",
    "编号位数": "field.number_digits",
    "编号字号": "field.number_font_size",
    "编号起始页": "field.number_start_page",
    "缩略图宽度": "field.thumbnail_width",
    "色彩模式": "field.color_mode",
    "色标选项": "field.color_bar",
    "补齐方式": "field.pad_mode",
    "裁切标记": "field.crop_marks",
    "装订边": "field.gutter_side",
    "订口宽度": "field.gutter_width",
    "订口方向": "field.gutter_direction",
    "订口线": "field.gutter_line",
    "订口距离": "field.gutter_distance",
    "识别语言": "field.ocr_language",
    "起始编号": "field.start_number",
    "起始页码": "field.start_page",
    "输出格式": "field.output_format",
    "导出格式": "field.output_format",
    "字体清单格式": "field.font_list_format",
    "书签导出格式": "field.bookmark_export_format",
    "边距": "field.margin",
    "重叠宽度": "field.overlap",
    "钻孔数量": "field.hole_count",
    "间距": "field.spacing",
    "页码字号": "field.page_number_size",
    "页间距": "field.page_gap",
}

# 单位后缀 → unit.* 词条。中文侧带前导空格（「5-300 毫米」），
# 百分比反过来用全角括号包住，跟引擎原文逐字一致。
_UNITS: dict[str, str] = {
    "毫米": "unit.mm",
    "页": "unit.page",
    "像素": "unit.px",
    "DPI": "unit.dpi",
    "KB": "unit.kb",
    "g/m²": "unit.gsm",
    "百分比": "unit.percent",
}

# 「第 3 条书签层级」这类带序号标签：序号不是字段名的一部分。
_FIELD_INDEX = re.compile(r"^第 \d+ (?:条|个)")

# 范围校验统一骨架：负下界、`到` 连接、括号里写单位、尾部括注都能吃。
_RANGE_SHAPE = re.compile(
    r"^(?P<field>[^，。]{1,20}?)需在 (?P<low>-?\d+(?:\.\d+)?)"
    r"(?: ?-| 到 )(?P<high>-?\d+(?:\.\d+)?)"
    r"(?:（(?P<punit>[^）]{1,6})）)?"
    r"(?P<unit> 毫米| 页| 像素| DPI| KB| g/m²)?"
    r"(?: ?之间)?"
    r"(?:（[^）]*）)?"
    r"(?:，当前：(?P<value>.*?))?"
    r"。?$"
)

# 参数校验的句式骨架；`field` 与 `value` 由分组取出，字段名再换成 field.*
_PARAM_SHAPES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^(?P<field>[^，。]{1,16}?)必须是整数，当前：(?P<value>.*)$"),
     "param.not_integer"),
    (re.compile(r"^(?P<field>[^，。]{1,16}?)必须是整数（KB），当前：(?P<value>.*)$"),
     "param.not_integer_kb"),
    (re.compile(r"^(?P<field>[^，。]{1,16}?)必须是数字（毫米），当前：(?P<value>.*)$"),
     "param.not_number_mm"),
    (re.compile(r"^(?P<field>[^，。]{1,16}?)必须是数字，当前：(?P<value>.*)$"),
     "param.not_number"),
    (re.compile(r"^(?P<field>[^，。]{1,16}?)只能是 (?P<allowed>[^，。]+?)，"
                r"当前：(?P<value>.*)$"), "param.not_allowed"),
    (re.compile(r"^(?P<field>[^，。]{1,16}?)必须是 (?P<base>\d+) 的倍数"
                r"(?:（[^）]*）)?。$"), "param.not_multiple"),
    (re.compile(r"^(?P<field>[^，。]{1,16}?)必须大于 0(?:，[^，。]*)?。$"),
     "param.must_be_positive"),
    (re.compile(r"^(?P<field>[^，。]{1,16}?)必须是整数：?[^。]*。$"),
     "param.not_integer_plain"),
    (re.compile(r"^(?P<field>[^，。]{1,16}?)必须是数字（单位毫米），"
                r"例如 (?P<example>[^。]*)。$"), "param.not_number_mm_example"),
    (re.compile(r"^(?P<field>[^，。]{1,16}?)只支持 (?P<allowed>[^，。]+?)，"
                r"当前：(?P<value>[^。]*)。?$"), "param.only_allowed"),
    (re.compile(r"^(?P<field>[^，。]{1,16}?)只支持 (?P<allowed>[^，。]+?)。$"),
     "param.only_allowed_plain"),
)

# 动态字段名（`自定义边距必须是数字（毫米）`）查不到 field.* 表，
# 只能把标签原样带进 params。这两条**必须排在 _PARAM_SHAPES 之后**，
# 否则已知标签（`页间距`）会被它们抢走，丢掉已翻译的字段名。
_PARAM_RAW: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^(?P<field>[^。：，]{1,24}?)必须是数字（毫米），"
                r"当前：(?P<value>[^。]*)。?$"), "param.not_number_mm_raw"),
    (re.compile(r"^(?P<field>[^。：，]{1,24}?)必须是数字，"
                r"当前：(?P<value>[^。]*)。?$"), "param.not_number_raw"),
)


# ---------------------------------------------------------------- 4. 关键词兜底
# (必须全部出现的片段, 错误码)；「没有可」这类宽前缀必须配「页面」，
# 否则「没有抽取到可用于拼版的帧」会被误判成 pdf.no_pages。
_NEEDLES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("已加密",), "pdf.encrypted"),
    (("需要密码",), "pdf.encrypted"),
    (("没有 AcroForm",), "pdf.no_form"),
    (("页码超出",), "pdf.page_out_of_range"),
    (("不能删除全部页面",), "pdf.keep_one_page"),
    (("没有可", "页面"), "pdf.no_pages"),
    (("没有页面",), "pdf.no_pages"),
    (("解析失败",), "document.parse_failed"),
    (("不是有效的",), "document.invalid_source"),
)

# ------------------------------------------------- 5. IO / 引擎失败（最后兜底）
# 「X失败：{原因}」是全仓最常见的失败句式，逐条写正则不可能穷尽。
# 这里把 X 当作**动作**，配 io_action.* 别名表翻译；表里没有的动作回退成
# 中文原文，译文里会夹一小段中文，但不会丢信息。
_IO_ACTIONS: dict[str, str] = {
    "转换": "io_action.convert",
    "多跳转换": "io_action.convert_chain",
    "文档转换": "io_action.convert_document",
    "音视频转换": "io_action.convert_media",
    "表格转换": "io_action.convert_table",
    "文本转换": "io_action.convert_text",
    "结构化转换": "io_action.convert_structured",
    "字幕转换": "io_action.convert_subtitle",
    "邮件转换": "io_action.convert_mail",
    "Pillow 转换": "io_action.convert_image",
    "OCR 识别": "io_action.ocr",
    "识别": "io_action.ocr",
    "Windows 内置 OCR": "io_action.ocr_windows",
    "Tesseract 识别": "io_action.ocr_tesseract",
    "ZIP 解压": "io_action.zip_extract",
    "ZIP 压缩": "io_action.zip_create",
    "7Z 解压": "io_action.7z_extract",
    "7Z 压缩": "io_action.7z_create",
    "RAR 解压": "io_action.rar_extract",
    "压缩操作": "io_action.archive_write",
    "抽取视频帧": "io_action.grab_frames",
    "生成缩略图拼版": "io_action.storyboard",
    "读取 PDF 表单字段": "io_action.read_form",
    "填写 PDF 表单": "io_action.fill_form",
    "新建 PDF 表单": "io_action.create_form",
    "读取表单规格": "io_action.read_form_spec",
    "写出可搜索 PDF": "io_action.write_searchable_pdf",
    "读取源文件大小": "io_action.stat_source",
    "复制原文件": "io_action.copy_original",
    "渲染页面": "io_action.render_page",
    "打开 PDF": "io_action.open_pdf",
    "docx 转 HTML": "io_action.docx_to_html",
    "读取 PDF 还原出的 HTML": "io_action.read_pdf_html",
    "写入 EPUB": "io_action.write_epub",
    "EXR 解析": "io_action.parse_exr",
    "EXR 写出": "io_action.write_exr",
    "PSD 解析": "io_action.parse_psd",
    "保存图层": "io_action.save_layer",
    "生成 PDF": "io_action.create_pdf",
    "拼图写出": "io_action.write_grid",
    "TOML 解析": "io_action.parse_toml",
    "INI 解析": "io_action.parse_ini",
    "XML 解析": "io_action.parse_xml",
    "TTML 解析": "io_action.parse_ttml",
    "字幕解析": "io_action.parse_subtitle",
    "字幕文件读取/写入": "io_action.subtitle_io",
    "ODS 内容解析": "io_action.parse_ods",
    "写出 ODS": "io_action.write_ods",
    "读取文本": "io_action.read_text",
    "写入文本": "io_action.write_text",
    "读取图片": "io_action.read_image",
}

# 动作里带变量（`读取 report.pdf 失败`）时 action 不是固定词，只能原样回退。
_IO_FAILURE = re.compile(
    r"^(?P<action>[^：:]{1,40}?)(?:失败|出错)：\s*(?P<error>.+)$", re.S)


def _classify_io_failure(message: str) -> tuple[str, dict] | None:
    found = _IO_FAILURE.match(message)
    if not found:
        return None
    action = found.group("action").strip()
    error = found.group("error").strip()
    key = _IO_ACTIONS.get(action)
    return "io.operation_failed", {
        "action": f"@{key}|{action}" if key else action,
        "error": error,
    }


def _unit_text(unit: str) -> str:
    """词条里单位是「带分隔的样子」：中文前导空格，百分比用全角括号。"""
    return f"（{unit}）" if unit == "百分比" else f" {unit}"


def _clean_field(label: str) -> str:
    return _FIELD_INDEX.sub("", label.strip())


def _classify_range(message: str) -> tuple[str, dict] | None:
    found = _RANGE_SHAPE.match(message)
    if not found:
        return None
    groups = {k: v for k, v in found.groupdict().items() if v is not None}
    label = _clean_field(groups.pop("field", ""))
    key = _FIELD_KEYS.get(label)
    if not key:
        return None
    params: dict[str, str] = {
        "field": f"@{key}|{label}",
        "low": groups["low"],
        "high": groups["high"],
    }
    if groups.get("value") is not None:
        params["value"] = groups["value"]
        return "param.out_of_range_value", params
    unit = (groups.get("punit") or groups.get("unit") or "").strip()
    unit_key = _UNITS.get(unit)
    if unit_key:
        params["unit"] = f"@{unit_key}|{_unit_text(unit)}"
        return "param.out_of_range_unit", params
    return "param.out_of_range", params


def classify_failure(message: str) -> tuple[str | None, dict]:
    """按中文文案归出 (错误码, 参数)；认不出返回 (None, {})。"""
    text = str(message or "")
    code = _EXACT.get(text)
    if code:
        return code, {}
    for pattern, code in _PATTERNS:
        found = pattern.match(text)
        if found:
            return code, {k: v for k, v in found.groupdict().items() if v is not None}
    for pattern, code in _PARAM_SHAPES:
        found = pattern.match(text)
        if not found:
            continue
        groups = {k: v for k, v in found.groupdict().items() if v is not None}
        label = _clean_field(groups.pop("field", ""))
        key = _FIELD_KEYS.get(label)
        if not key:
            continue
        groups["field"] = f"@{key}|{label}"
        groups.pop("unit", None)
        return code, groups
    ranged = _classify_range(text)
    if ranged:
        return ranged
    for pattern, code in _PARAM_RAW:
        found = pattern.match(text)
        if found:
            return code, {k: v for k, v in found.groupdict().items() if v}
    for needles, code in _NEEDLES:
        if all(needle in text for needle in needles):
            return code, {}
    io = _classify_io_failure(text)
    if io:
        return io
    return None, {}


# ------------------------------------------------------------------ 失败类别
# 码回答「是什么错」，类别回答「该由谁处理」：用户改参数、还是装引擎、
# 还是查磁盘/权限。前端据此给不同提示与按钮，不必把 500 多个码逐个映射。
KIND_CANCELED = "canceled"
KIND_INPUT = "input"        # 参数、页码、表单规格、源文件本身不合规
KIND_ENGINE = "engine"      # 缺引擎/缺依赖/启动失败/超时
KIND_IO = "io"              # 读写、路径、权限、磁盘、损坏的中间文件
KIND_FORMAT = "format"      # 这种格式组合本来就不支持
KIND_UNKNOWN = "unknown"

_KIND_EXACT: dict[str, str] = {
    "common.canceled": KIND_CANCELED,
    "archive.lib_missing": KIND_ENGINE,
    "archive.zstd_unsupported": KIND_ENGINE,
    "json.invalid": KIND_IO,
    "io.engine_start_failed": KIND_ENGINE,
    "document.libreoffice_missing": KIND_ENGINE,
    "document.libreoffice_timeout": KIND_ENGINE,
    "document.docx_to_html_failed": KIND_ENGINE,
    "convert.failed": KIND_ENGINE,
    "pdfa.part_unsupported": KIND_INPUT,
    "pdfa.timeout": KIND_ENGINE,
    "pdfa.failed": KIND_ENGINE,
    "pdfa.selfcheck_failed": KIND_FORMAT,
    "pdfa.inspect_failed": KIND_IO,
    "engine.soffice_convert_failed": KIND_ENGINE,
    "engine.soffice_busy": KIND_ENGINE,
    "convert.unsupported_pair": KIND_FORMAT,
    "convert.text_extract_unsupported": KIND_FORMAT,
    "convert.page_export_unsupported": KIND_FORMAT,
    "archive.output_unsupported": KIND_FORMAT,
    "font.target_unsupported": KIND_FORMAT,
    "font.outline_mismatch": KIND_FORMAT,
    "font.woff2_unsupported": KIND_ENGINE,
    "font.engine_missing": KIND_ENGINE,
    "font.unreadable": KIND_IO,
    "font.empty_output": KIND_IO,
    "font.outline_unknown": KIND_INPUT,
    "font.subset_invalid": KIND_INPUT,
    "font.subset_empty": KIND_INPUT,
    "font.failed": KIND_UNKNOWN,
    "subtitle.target_unsupported": KIND_FORMAT,
    "mail.output_unsupported": KIND_FORMAT,
    "http.unsupported_target": KIND_FORMAT,
    "media.ffmpeg_missing_encoder": KIND_ENGINE,
    "media.ffmpeg_no_libass": KIND_ENGINE,
    "media.grab_failed": KIND_ENGINE,
    "media.grab_frame_failed": KIND_ENGINE,
    "media.storyboard_failed": KIND_ENGINE,
    "media.subtitle_stat_failed": KIND_IO,
}

_KIND_PREFIX: tuple[tuple[str, str], ...] = (
    ("engine.", KIND_ENGINE),
    ("io.", KIND_IO),
    ("file.", KIND_IO),
    ("http.", KIND_IO),
    ("param.", KIND_INPUT),
    ("unit.", KIND_INPUT),
    ("field.", KIND_INPUT),
    ("document.", KIND_INPUT),
    ("pdf.", KIND_INPUT),
    ("media.", KIND_INPUT),
    ("subtitle.", KIND_INPUT),
    ("mail.", KIND_INPUT),
    ("archive.", KIND_INPUT),
    ("tabular.", KIND_INPUT),
    ("structured.", KIND_INPUT),
    ("font.", KIND_INPUT),
)


# 类别 → 词条 key。服务端按请求语言渲染成 error_kind_text 直接给前端，
# 前端不必知道 key 的命名规则，也不会漏翻。
KIND_MESSAGE_KEY: dict[str, str] = {
    KIND_INPUT: "error_kind.input",
    KIND_ENGINE: "error_kind.engine",
    KIND_IO: "error_kind.io",
    KIND_FORMAT: "error_kind.format",
    KIND_UNKNOWN: "error_kind.unknown",
}


# 能一步到位修好的类别，给一个「动作」：目标页 + 一句动词。
# key 同样写成完整字面量，静态审计才看得见。
KIND_ACTION: dict[str, tuple[str, str]] = {
    KIND_ENGINE: ("settings", "error_action.engine"),
    KIND_FORMAT: ("home", "error_action.format"),
}


def kind_action(kind: str | None) -> tuple[str, str] | None:
    """类别对应的动作（目标页, 词条 key）；没有动作返回 None。"""
    return KIND_ACTION.get(kind or "")


def kind_message_key(kind: str | None) -> str | None:
    """类别对应的词条 key；认不出返回 None。"""
    return KIND_MESSAGE_KEY.get(kind or "")


# 统计用的短标签：卡片上那句提示适合解释原因，历史页要的是「引擎 3」这种
# 两字标签，所以另开一张表，不跟 KIND_MESSAGE_KEY 混用。
KIND_LABEL_KEY: dict[str, str] = {
    KIND_INPUT: "history.kind.input",
    KIND_ENGINE: "history.kind.engine",
    KIND_FORMAT: "history.kind.format",
    KIND_IO: "history.kind.io",
    KIND_CANCELED: "history.kind.canceled",
    KIND_UNKNOWN: "history.kind.unknown",
}


def kind_label_key(kind: str | None) -> str | None:
    """类别对应的短标签 key；认不出返回 None。"""
    return KIND_LABEL_KEY.get(kind or "")


def failure_kind(code: str | None) -> str:
    """把错误码归类成失败类别；认不出返回 unknown（前端就不额外提示）。"""
    if not code:
        return KIND_UNKNOWN
    exact = _KIND_EXACT.get(code)
    if exact:
        return exact
    for prefix, kind in _KIND_PREFIX:
        if code.startswith(prefix):
            return kind
    return KIND_UNKNOWN

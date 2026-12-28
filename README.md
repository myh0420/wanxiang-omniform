<p align="center">
  <img src="src/resources/brand/logo-lockup-horizontal.png" alt="万象 OmniForm" width="440">
</p>

# 万象 OmniForm

万般格式，一键万象。

**简体中文** ｜ [English](README.en.md)

跨平台文件格式转换器，本地运行、不上传文件。当前已可用：图片域互转（含 HEIC / AVIF / TGA / PPM / PGM / PCX / JP2 / JPEG XL / HDR / EXR / DDS、PSD 只读与分层导出、动图保帧、EXIF 方向转正、按长边批量缩放、多尺寸 ICO 图标、SVG → PNG/PDF）、音视频互转与提取音轨（保留多音轨与字幕、字幕烧录进画面、响度标准化、截取片段、视频转动图、视频按时间点抽帧、视频均匀抽帧 PNG 序列与缩略图拼版，视频容器含 AVI/WMV/FLV/TS/MPG/3GP/M4V/OGV/VOB/ASF/MXF/M2TS/3G2，音频含 AAC/Opus/WMA/AIFF/MKA/AMR/AC3/EAC3/DTS/WV，APE / DSF 只读源，ALAC 无损输出）、文档 PDF ↔ docx 双向互转、Office/ODF/RTF/TXT/HTML/MD → PDF、PDF 拆分/逐页转图/合并/删页/页面重排/插入其他 PDF 页面/解密/裁剪/文字水印/无损压缩/表单字段列出/填写/新建/直接转单文件 HTML/PDF → PPTX 幻灯片、XLSX 表格、EPUB 电子书、EPUB → 单文件 HTML/Markdown/TXT/PDF/docx、PPT/PPTX/ODP 逐页转 PNG/JPG、PDF / docx / EPUB 提取纯文本、PDF 内嵌图片与整页旋转、docx → 单文件 HTML（样式与图片内联）、Markdown/HTML/TXT 互转（Markdown 可经 HTML 多跳转 PDF/docx）、邮件 EML/MSG → HTML/TXT/PDF、字幕 SRT/WebVTT/ASS/TTML/SBV/SAMI/LRC 互转、数据表格互转（CSV / TSV / JSON / JSONL / XLSX / XLS / ODS / Avro 双向，Parquet / ORC 双向但需可选 PyArrow；DBF / SQLite 只读，可转其余表格与 Markdown）、日历 ICS 与名片 VCF → CSV/JSON/表格、结构化配置互转（JSON ↔ YAML / TOML / INI / properties / XML）、跨平台压缩/解压（ZIP / 7Z / TAR / TAR.BZ2 / TAR.ZST 系列，RAR 只读解压，单文件 GZ / XZ / BZ2 / ZST / BR / LZ4 压缩与解压；ZIP/7Z 分卷创建与拼接解压；加密 ZIP/7Z 创建，加密包支持密码）。

依赖：Pillow + pillow-heif（图片，后者负责 HEIC / AVIF）、pillow-jxl-plugin（可选：JPEG XL 读写）、OpenEXR（EXR 高动态范围图片读写，约 1.3MB，要求 Python 3.11+；Radiance HDR 复用 pdf2docx 已带的 OpenCV，3.10 下也可用）、psd-tools（PSD 分层导出）、pywebview（桌面壳）、pdf2docx（PDF→docx）、pypdf（PDF 表单字段与填写）、fontTools（新建 PDF 表单时嵌入中文字体子集）、python-pptx（PDF → PPTX）、extract-msg（可选：Outlook .msg 读取，GPL-3.0，主包默认不安装不打包）、markdown + markdownify + beautifulsoup4（Markdown/HTML/TXT 互转）、openpyxl + xlrd + xlwt（表格 xlsx/xls 读写；xls 写出为 BIFF8；ODS 直接解析/生成 content.xml，不需要额外库）、PyYAML（YAML 配置）、py7zr + Brotli + lz4（7Z 与现代压缩）、rarfile + cryptography + pyzipper（RAR 解压、RAR 加密头、AES ZIP 创建/解压）、olefile（旧版 Office 识别）、FFmpeg（音视频）、LibreOffice（Office/SVG → PDF、PPT 逐页转图、docx → HTML、Markdown/HTML → docx）。Python 包全部固定在 `requirements.txt`，由 `安装依赖.bat` 自动装到工程内 `.venv`；pdf2docx 的传递依赖（PyMuPDF/numpy/opencv 等约 130MB）首次安装较慢。FFmpeg 是独立可执行文件，Windows 版已内置于 `tools/ffmpeg/`（ffmpeg.exe + ffprobe.exe，约 161MB），无需安装；1.43.11 起 Linux 分发包也内置静态构建，解压/安装完即可用；macOS 用 `brew install ffmpeg` 装到 `PATH` 后自动识别（1.2.3 起），源码运行时也可以手动放进 `tools/ffmpeg/`。RAR 解压另需 UnRAR 后端：Windows 版已内置 `tools/unrar/UnRAR.exe`（官方 UnRAR 7.30，freeware 许可允许随软件分发，license.txt 同目录）；Linux 分发包内置 rarlab 的 `unrar`（7.1.2，许可证同目录）；macOS 请把系统 `unrar` 或 `unar` 加入 PATH，或用环境变量 `UNRAR_PATH` 指定。Office / SVG 转 PDF/PNG 用 LibreOffice 无头模式：Windows 设置页提供「下载安装」，按需下载官方 26.8.3 MSI（约 359MB，MPL-2.0），校验 SHA-256 后解包到 `tools/libreoffice/`；Linux x86-64 同样是「下载安装」，下的是官方 deb 打包（42 个 `.deb`，约 211MB），用 `dpkg-deb -x` 免 root 解到同一棵树；两条路都在装完真跑一次 `soffice --version`，起不来就判失败、不动已有的可用安装。macOS 请 `brew install --cask libreoffice`，或设置环境变量 `SOFFICE_PATH`。

## 下载

当前版本 **1.58.3**。1.58.3 把字体问题挪到转换之前解决：选定文件后立刻探测这份 PDF / Word 用了哪些本机没有的字体、每个字体压着多少字，再由你决定——下载开源替代（只放行 OFL 授权字体的白名单，下完校验文件头、字体表与 cmap 字符覆盖，不合格直接拒装）、用本机已装的字体顶上、或按原样转换。决定会记住并和写进产物的字体名对上，下次不再问；替代字体没装好与「一个都不可用」也分开报，不再混成一句。这一版还顺手修了三处：Times New Roman 被剥成 Times New 之后误判成缺失、点「重新检查」成功后按钮文案不归位（看着像卡死，实测后端 0.6 秒就返回了）、字体名匹配过严把正常字体也算成缺失。上一版（1.58.2 修的是「字号明明全篇一样、Word 里却有字大」这个最隐蔽的来源：pdf2docx 解析不出 PDF 的字体名时（子集字体 ABCDEF+SimSun、厂商私有名 FZShuSong-Z01），会把 ascii、hAnsi、eastAsia 三个字体属性写成空串。空串不是「没写」——它显式切断了对 docDefaults 主题字体的继承，Word 只能回退到内置默认，于是数字和标点走西文字体、汉字走宋体，同一个 9pt 下数字只有汉字七成高，句子里的「1.」看着就小一号。现在先按字符数统计 PDF 里中文与西文各自最常用的真实字体（数字常由同一个中文字体排，两者自然相同），把名字收干净后只补空值、不覆盖已有字体的 run；厂商私有字体不硬填，交给兜底宋体。实测一份 217 段、708 个 run 的产物，2337 次属性补齐后残留空字体名 0 个。这一轮也纠正了验证方法：上一版用 LibreOffice 渲染做对照看不出差异（它对空字体名的回退恰好是一套中文字体），改用本机 Word 导出 PDF 才照出「1.」小而细的原样。1.58.1 修的是 PDF 转 Word 里中文列表编号比正文小一圈、编号后面还空一截：编号在 PDF 里常被写成比正文小半档到一档（正文 10.5pt、编号 9pt），1.58.0 那条「差 0.5pt 以内才归一」正好放过它；编号与正文之间的排版留白又被 pdf2docx 翻成制表符，它照样留得下来，因为「1.」的末字是 ASCII 句点、不算中文。现在段内识别 `1.`、`（1）`、`①`、`a.`、`一、` 这类编号 run，字号小于主字号且差在 3pt 内就抬齐，西文字体一并统一到段内的中文字体（Times 的数字只有汉字七成高，同字号也不同高），紧随其后的纯空白 run 删掉；制表符和汉字挤在同一个 run 里（「、\t赓续」）时按字符剥，拉丁文本里的制表符保留。只对汉字占比过半的段落动手，英文列表不动。`tests/test_pdf_run_size.py` 扩到 28 项。1.58.0 修的是 PDF 转 Word 里同一句话字号不一致：PDF 常把一行切成多个 span（字体子集不同、字重不同，或者生成器把字号写成 10.5 与 10.48 这种抖动值），pdf2docx 按每个 span 各自量化到 0.5pt 再写 run，于是 10.0 与 10.5 落成两档，Word 里就有几个字明显比周围大；它还会在 run 之间插制表符去补 span 之间的水平间距，中文正文里就多出莫名的宽空隙。现在写盘后按段落归一：以字符数加权取主字号，差 0.5pt 以内的 run 统一、顺带清掉字符缩放补偿，只删「两侧都是中文」的补位制表符，行内小标题与上下标不动；PDF 转 HTML 复用同一条管线，一并受益。新增 `tests/test_pdf_run_size.py`（19 项），真机对照里同一句修复前是 10pt 与 10.5pt 交替、带一个 制表符，修复后整句一个字号。1.57.1 修的是 1.57.0 自己留下的一个界面缺陷：参数区新加的两行，标签显示成 `label.fontSubset`、`label.advancedOptions` 这样的裸键名。原因不在文案写错，而在前端词条有两份管道——`web/i18n.js` 的 `applyAttributes()` 只读 `locales/<code>/ui.json`（682 条，界面自己的话），后端错误与任务备注走 `locales/<code>/messages.json`（555 条）。1.57.0 把这四条文案只写进了后者，审计也只认后者，于是「无缺词条」一路绿灯，页面上却是键名。现在三语 `ui.json` 补齐（686 条），并给审计加了两条硬检查：`index.html` 里每个 `data-i18n` 键三语 ui.json 都必须有；同一个键若两处都写，值必须逐字相同。另加 `tests/test_ui_locale.py`（22 项）从界面侧复核：三语词条数相等、316 个标签键与 102 个占位符键全覆盖、占位符示例必须是真键名 `max_edge`。界面本身也真跑了一遍：无头 Edge 连 CDP，构造 `File` 塞进文件框、点 `woff2` 触发展开、截整页截图、再切阿语确认 `dir=rtl` 与阿语标签——这条验证路径的脚本留在 `.runtime/cdp_shot.py`，不用 Playwright 也能跑。顺带修掉发版链上的一个坑：`pytest-timeout>=2.5` 在 PyPI 上已被 yank，首次发布因此失败，下限降到 `>=2.4` 后三平台一次出齐。1.57.0 补的是三处「程序做对了、却没告诉人」的地方，外加一次把回归本身变快的整顿。最直接的是任务备注：7 万行 CSV 转 xls 会自动拆成 `数据`、`数据_2` 两张表，可界面上一个字都没有，用户打开文件看到多出来一张表，只会以为点错了什么。现在成功结果和错误结果一样有「码 + 参数」通道（`note_code` / `note_params`），引擎知道拆了几张、各叫什么，就把这句话一路带到任务卡片和历史上，按界面语言渲染：「行数超过 xls 单表上限（65535 行），已自动拆成 2 张工作表：数据, 数据_2」，切英文、阿语各说各自的话；没拆表就一句都不多说。字体子集化 1.56.0 只在命令行能用，这一版把入口接到界面：参数区多一行「保留字符」，只在目标是 ttf / otf / woff / woff2 时出现，切走就清空（拿拉丁字体裁出的 `latin` 段落去套图片目标没有意义），格式预设也能一起存。另一头给「界面做不全的」开了口子：表单多一个「高级参数」JSON 框，等价命令行 `--option`，合并顺序是先 JSON、后显式控件（界面刚设的值优先），只收标量、拒绝内部键（`cancel_event` / `upload_dir` / `relative_paths` / `output_name` / `src_ext` / `target_ext`），坏 JSON 与内部键分别回 `http.options_invalid` 与 `http.options_key_forbidden`，预设保存时也先验一遍，不把坏 JSON 存进配置里等下次才炸。这里的坑是照出来的：placeholder 一开始写的是 `{"image_max_side": 1600}`，可图片引擎真读的键叫 `max_edge`——单测传的是内部 preset、抓不到这种错，只有真走一遍表单才暴露，是演练里「产物长边没变」那条断言把它揪出来的。回归这条线没有追求更快，而是认清了它快不了：4 路并行跑一轮 17.6 分钟，比串行没省，还多出三个假失败（看见别的 worker 的上传目录、看见别人的 LibreOffice 临时目录），这些断言的前提本就是独占整台机器；于是改成按档跑，`OMNIFORM_SUITE_SET=fast` 只跑 12 个跟改动面、基础设施相关的套件，100 秒用例时间、4 分 10 秒整轮、0 失败，压缩 / 图片 / Office / 音视频留给全量档（236 项）。每个套件另有硬超时（默认 600 秒，`test_rar_password` 只给 240 秒），超时与断言失败分开报——「挂了」和「错了」不是一回事。另外两处顺手定的口径：ODS 表名照 Excel 的 31 字符与非法字符规则裁（产物常要再进 Excel / LibreOffice / WPS，能交换比符合 ODF 上限更要紧，真要长表名需另开参数，目前没需求）；错误码审计补上扫界面的 `data-i18n` / `t('x')`，只给界面用的词条不再被判成孤儿码。1.56.0 补的是三处「撞上格式或外部服务的硬边界时，程序自己想办法」的地方。BIFF8 的 xls 一张工作表最多 65536 行，这是写死的；以前 7 万行的 CSV 转 xls 只能报错让人自己拆，而切口处的表头、序号连不连续全凭手稳。现在写到第 65535 行就自动翻页，第二张叫 `数据_2`、第三张 `数据_3`，每张都带表头，行不丢不重，进度按真正要写的表数算；跨切口的合并区丢弃（一张工作表里没法表达跨段的合并）。列超 256 仍然报错——列不能翻页，一张表被竖着切开就不再是对照得起来的表——但报错现在带错误码 `tabular.xls_too_many_columns`，写明上限与「这张表有 300 列」，中英阿三语都有译文。字体这边加了子集化：`font_subset`（也认 `subset`），规格可写 `4E00-9FFF`、`U+4E00`、单点或逗号空格混排，另有 `latin`、`cjk` 两个别名。它只裁字形、不重建轮廓：保留全部布局特性、字体名、缺字方框、hinting 与字形名，关掉包围盒重算与时间戳；裁完复核码位，交集为空（拿拉丁字体裁中文这种）直接报 `font.subset_empty` 中止，不给你一个空字库。实测 Arial 只留 latin，码位从 3,506 降到 344，`A` 的轮廓点逐点一致，字体名仍是 Arial，woff2 不到原 TTF 的一半。第三处是发版本身：GitHub 托管池偶尔会「多次尝试仍没有 Runner 领取」把作业判成取消，1.55.0 的 macOS 就这么红过一次。新加的 `scripts/rerun_release.py` 只对这类抢占重跑：真失败（`conclusion=failure`）直接返回 2 交人工，只重跑失败的作业、不重跑已成功的，最多 3 轮、用满返回 3，带 `--dry-run` 只看判定不发请求。1.55.0 补的是三处「能转，但拿原工具打开验不过」的地方。老格式 XLS 一直只写活动表：带两张表的报价单转成 xls 发给财务，名单那张整张消失；这版把逐表填充抽成独立函数，整簿写出，表名按 Excel 的 31 字符上限清洗、重名自动加 `_2`，带 `--sheet` 仍只留一张。ODS 的定位一直是「表格交换格式」，却只写一张 `table`、丢合并区、没有任何数字样式——现在多表、合并锚点与 `covered-table-cell`、`number:` 数字/百分比/日期样式都写，读侧也整簿化，`xlsx` / `xls` / `ods` 三者之间六向整簿互通（给 `--sheet` 就统一只留一张）；数字格式只认得出确切形状的几种（`#,##0.00`、`0.0`、`0.00%`、两种日期），货币与会计格式一律退回通用数字，宁可不写也不猜。新加的字体域做的是「同一份轮廓换容器」：TTF / OTF / WOFF / WOFF2 互转，glyf 只能落 ttf/woff/woff2，CFF 只能落 otf/woff/woff2；`ttf ↔ otf` 要把二次曲线重采样成三次、会改变字形细节，明确拒绝并告诉你该改用哪种源。转换只换包装，不动 `head.modified` 与包围盒——实测 Arial 4,651 个字形、3,506 个字符逐点一致，Noto Sans SC 30,900 个 CFF 字形的 charstring 一条不差。字体这边 8 条错误码带中英阿三语译文。1.54.0 修的是三处「数据在手上、转完却没了」的地方。表格这边，合并单元格以前被当成样式丢掉了：值只存在左上角那一格，其余格子读进来是空，导出 xlsx 更是彻底平铺，用户打开只看得到一片空格子。这一版不用 openpyxl 读合并区——只读模式根本不解析 `merged_cells`，关掉只读又会把几十万行的表整张载进内存——改成自己开 zip 直读工作表 XML 里的 `mergeCell` 声明，再按读入时记下的保留行号把 A1 记法映射回数据行下标；写出侧 xls 用 `write_merge` 把合并写进 BIFF8，xlsx 走整簿重存时连多工作表一起带走（以前只读活动表，别的表整张消失），带 `--sheet` 就只留那一张，因为用户明确要的就是一张表。文档这边，Word 的目录域一直是个坑，而且坑在依赖上：LibreOffice 无头转 PDF 会刷新 REF、PAGE 这类字段（交叉引用本来就准），却**不刷新目录索引**——目录从没在 Word 里更新过，PDF 的目录区就是一块空白；更新过，印出来的是 Word 里那串旧页码。所以这一版自己造目录：扫标题层级（`Heading N`、带 `outlineLvl` 的自定义样式、段落级 `outlineLvl`），把域整段换成静态目录（点线制表位、页码、书签内链可点击），页码靠「转 PDF → 抽标题所在页 → 回填 → 再转」迭代收敛，最多三轮。这里踩了两个坑：目录页自己印着所有标题，文本搜索时每个标题都命中第 1 页，得靠「连续点线」认出目录页并排除；改写也不能走 ElementTree 重序列化，它会把 `w:` 前缀改成 `ns0:`，所以改成在原始 XML 文本上做字符串手术。压缩这边，分卷的切片算法没问题，问题在「成功」的定义：以前只要循环跑完就报完成，磁盘写满、被占用、中途取消都可能留下一组缺卷或短卷，用户拿去解压只看到「压缩包损坏」。现在切完先自检卷数、每卷字节、命名连续性，任一项不符就删掉半成品报错；整包不足一卷时不再吐一个孤零零的 `.001`，直接给完整归档；只有一卷的包也能解（别人手工改名的完整归档），卷号识别放宽到 1–6 位。跨平台能不能直接打开、怎么合并校验，写进了 `docs/分卷压缩跨平台校验清单.md`，其中 7-Zip 与 WinRAR 两行依据官方文档、本机没装未实测，文档里标明了。目录重建默认开启，`--option toc=keep` 保留原来的直出行为。1.53.0 补的是三处「看起来没坏、其实一直在丢东西」的地方。表格里的公式以前读不出来：`openpyxl` 的 `data_only` 是二选一开关，打开只能看见公式算完的值，关掉才能看见 `=B2*C2`，以前只开了一半，公式就静默消失；现在读 xlsx 走两遍——第一遍拿公式原文与每格数字格式（`General` 不算格式），确有公式时才开第二遍取缓存结果回填，读不到缓存值就留空、绝不伪造成 0（手工造的文件、被清过计算值的文件，公式格本来就是空）。公式与格式放在 `rows` 之外的旁路字段里，纯数据目标（CSV/JSON/Markdown/PDF 排版）照旧只认值，不会被污染。数据域因此第一次允许同格式：`xlsx → xlsx` 是「重存一遍」，公式与数字格式原样带回，顺手去掉空行、补表头样式；这是唯一能保住公式的组合——xls 写不出带缓存值的公式，硬写会让单元格在别的查看器里变成空白，所以 `xlsx → xls` 只搬数字格式、公式落成结果值；ODS 的公式语法要按 ODF 坐标重排，这一版不做，边界写在文档里而不是留在想象里。写 xlsx 时公式格要绕过防注入分支，依据是「来自源文件」而不是「长得像式子」——用户自己打进来的 `=1+1` 仍然按文本走。TTML 那边补的是最常见的引用写法：`<style xml:id="s1">` 定义样式、`<p style="s1">` 引用，`<region xml:id="r1">` 定义位置、`<p region="r1">` 引用，还有 `style="a b"` 多引用与样式链继承，以前一个都不认、整份字幕的样式与位置全丢；现在先建索引再按引用递归展开，元素自身属性最后覆盖（自己写的永远优先），`a→b→a` 这种环用 `id()` 记已展开对象直接停，引用不存在的 id 就忽略、不报错。PDF 转 Word 的表格与图片这次不是新做，而是先实测再钉住：带线表格、只靠对齐的无边框表格都成表（流式表格解析），内嵌图片进包，PDF 大纲回填 Word 标题样式，纯扫描页不崩也不造假表格，五条写成 20 项回归。顺手修掉一个真缺陷：拿非 PDF 文件去转，转换器构造就抛异常、文件句柄没关、临时目录清理报「另一个程序正在使用此文件」，用户只看到「未知错误」；现在构造与转换分别兜底，给出「文件可能损坏、加密或不是 PDF」这类能照着改的话，`close()` 放进 `finally` 保证一定执行。1.52.0 把"看得见的"和"能改的"分开处理，三处以前明明有内容、转完却不见了的地方一起补齐：PDF 转「可编辑 PPTX」以前只搬文字层，页面上所有位图、色块、插图、图表线条整层消失，转出来是「只剩字的幻灯片」；这一版按「底层先铺」补上图形——PowerPoint 的叠放顺序就是创建顺序，位图与矢量先生成，后建的表格与文本框自然压在上面，不用调 z-order。位图按 xref 取原始字节原样嵌入，JPEG 不重编码（重编一次掉一次画质），带软掩膜的先合成 alpha 再转 PNG；单条闭合矩形还原成真正的 `RECTANGLE` 形状，填充色、线色、线宽都能在 PowerPoint里继续改；其余路径（曲线、折线、复合图形）按 6×8 网格聚类——相邻格用并查集合并，否则一张插画会被切成九块、接缝处露白——裁剪渲染成透明 PNG 贴回原位，视觉保住了、像素不可改，这是诚实的降级；落在表格区域里的线直接跳过，那里已经用真表格画过，再贴一层会把格子线描粗一遍。裁剪用的是「抹字留图」的副本：复制单页、对每个文字块做 redaction，`PDF_REDACT_IMAGE_NONE` 与 `PDF_REDACT_LINE_ART_NONE` 保住图片和线稿，否则贴图会把文字再画一遍、和真文本框重影；抹不掉就退回原页，宁可重影也不丢图形。XML 那边把注释与 CDATA 也接上了：解析改用 `TreeBuilder(insert_comments=True)`，注释收进 `$comments` 数组、写回时挂到宿主元素的第一个子节点之前（JSON 对象没有「第几个子节点之间」这种表达，这一条边界写在文档里而不是假装保真），并把 XML不允许的 `--` 净化掉；CDATA 一开始想只在一次转换内按值匹配，结果 XML→JSON→XML是两次独立运行，进程里的集合活不过去，第二跳一个都恢复不出来——测试直接把这个漏洞照出来了，改成把标记落进结构：整段是 CDATA 的纯文本子元素，把键名记进父元素的 `$cdata` 数组，写回时重新包成 `<![CDATA[...]]>`，跨两跳仍然生效（判定用 strip 后的文本比较，因为 `<script>\n <![CDATA[...]]>\n</script>` 里文本会混进标签外的缩进空白）。顺带修掉一个「自己写、自己读不回来」的错：SRT 里的 `{\an9}` 这类定位标签，写出时由我们产生，解析时却被当成正文字符——往返一圈位置丢了、正文还被污染（播放器会把它当指令执行，字幕跳到别处）；现在 `_parse_srt` 把精确的 `{\an1}`–`{\an9}` 读成 `\an` 对齐并从正文剥掉，`{\an9\pos(960,60)}` 这类复合块不动。TTML 字幕以前是唯一没接进内部样式约定的一种：读出只取纯文本，写出直接 `html:escape`，`<c.rrggbb>` 会被转义成明文垃圾。现在 `tts:color` / `tts:fontWeight` / `tts:fontStyle` / `tts:textDecoration` 双向转成 `<c.rrggbb>` 与 `<b><i><u>`，`tts:textAlign` + `tts:displayAlign` 与 `\an1-9` 互换（水平 left/start→1、center→2、right/end→3，垂直 after→底、center→中、before→顶，两者相加即 1–9），写出时补 `xmlns:tts` 声明，白色视作无色、`rgb()` 不猜、底部居中不写属性。顺带修掉一个既有缺陷：带线表格的框线容差原来是固定 2.0pt，某整列没文字时 PyMuPDF 会把该列连同外框线裁掉、框线落在bbox 外 3–10pt，真表格被误判成无框线；改成按表格尺寸缩放的 `max(3.0, 0.06 × 边长)`。1.51.0 把"静默丢弃"改成"能带得走"，四处以前写着支持、实际会少东西的地方一起补齐：多文档 YAML（`---` 分隔）以前只读第一个文档，其余静默丢掉，现在收进 `{"$documents": [...]}`，写回时还按真正的多文档流输出，`kubectl apply -f` 这类工具不会再把它当成一个对象；XML 命名空间以前被整层抹平，现在 `xmlns` / `xmlns:prefix` 声明保留在根上（`@xmlns`、`@xmlns:prefix`），`dc:creator`、`dc:id`、`xml:lang` 这类带前缀的名字原样进 JSON、也原样写回；单元素数组的可逆性交给开关（preset `xml_array_marker=true` 才写 `array="true"`，默认不写，避免拿 XSD 校验的服务端拒收），带标记的文件读回来仍然是数组。ASS 字幕以前解析时把 `{...}` 覆盖标签整段删掉，粗体、颜色、`\an` 位置全丢，转 SRT 就剩一行白字；现在先读 `[V4+ Styles]` 的基线样式再叠加行内覆盖标签，转 SRT 出 `<b><i><u>` 与 `{\anN}`、转 VTT 出 `<c.rrggbb>` 类加 STYLE 块与 cue settings（`line:0% align:center`），回写 ASS 时还原成 `{\b1}`、`{\c&HBBGGRR&}`、`{\anN}`；SRT 本身没有颜色表达，颜色只在 ASS↔VTT 之间保真，这一条写在文档里不糊弄。另有两处摘掉了 LibreOffice 这条硬依赖：SVG 转 PNG/PDF 在没装 LO 时改用 PyMuPDF 内置的 SVG 解释器（LO 在仍优先用，两条都失败会同时报出两边原因）；CSV/TSV/JSON 转 PDF 从 `→ XLSX → LibreOffice` 两跳改成 PyMuPDF 直接排版——表头每页重复、长单元格折行、隔行底色、自动分页，A4 纵向默认，`pdf_landscape` 切横向、`pdf_font_size` 调 5–20，中文字体用内置 `china-s`。1.50.0 先读懂版面再动手：双栏/多栏排版（论文、报纸、说明书）的文字在 PDF 里按「内容流」存放，顺序常常是「左栏第一段 → 右栏第一段 → 左栏第二段」，直接提取出来读不通。这版加了行级版面分析——把所有文字行投到横轴上找栏缝，认出多栏后按「通栏标题切带、带内先左后右、栏内自上而下」重排：转纯文本按人眼顺序出，转「可编辑 PPTX」时左右两栏不再塞进同一个文本框，同一段的多行按原行距归并成一个框、一行一段。单栏文档一字未变（转出的文本与 PyMuPDF 原生提取逐字节一致）。顺手修掉一个连带缺陷：PyMuPDF 的表格识别会把「左栏文字 + 栏缝 + 右栏文字」当成一张无框线表格，把整页文字都塞进单元格——现在要求表格区域里真有横竖网格线才认。1.49.0 把「可编辑 PPTX」里的表格从一堆散乱文本框改成真正的 PowerPoint 表格：带框线的表格识别行列后还原成 `add_table`，列宽取 PDF 里单元格的真实边界（不是把表格宽度平均切），首行按表头加粗，表格区域里的文字不再重复画一遍；无框线的表仍然退回文本框，超过 4000 格的大表也不硬画——那会把版面撑爆。1.48.0 给 PDF 加了一条把文字层还原成真文本框的出口：新目标「可编辑 PPTX」（`pptx-editable`）按 PDF 的文字块逐个建文本框，画布用页面 pt 精确换算而不是套 4:3/16:9 模板，字号、颜色、粗斜体都取 PDF 真值，块内中英混排拆成 run；原来的「PPTX 幻灯片」按页面图像保真，一个字都改不了，两个目标并列——保版面的选前者，要改字的选后者。扫描件没有文字层时直接失败并提示先用 PDF OCR，绝不交出一份打开是空白的幻灯片。同时这一版三平台打包 job 全绿，macOS 包重新有了。1.47.1 让发版不再被单个平台拖垮：引擎包下载器拿到空响应会在落盘当场判失败（以前要等后面解包才报「不是 gzip 文件」，看不出真因），并按 2 秒、4 秒退避重试三次；主源之外还能自动切到 BtbN 的 GPL 静态包，两家目录层数不同也照样挑得出 ffmpeg/ffprobe 与许可证。发版侧同理：某个平台的打包 job 被打包机抢占或外部源拖死时，其余平台的包照发，清单只写成功的平台键，老客户端遇到缺键会提示「当前平台暂未提供自动更新包，请到发布页手动下载」。1.47.0 把引擎安装包的下载做成断点续传并让 Linux 也能一键装 LibreOffice：断线重试从已下字节接着下，服务器不认 `Range` 时老老实实从头重下，绝不把两个版本拼成一个坏文件；Linux 官方只发 42 个 `.deb` 的打包，用 `dpkg-deb -x` 免 root 解到 `tools/libreoffice/`，装完带独立 profile 真跑一次 `soffice --version` 才报成功。1.46.0 新增 PDF/A 归档（`pdf-a`，PDF/A-1/2/3）：走 Ghostscript 真转，转完自检 XMP `pdfaid` 声明、`OutputIntent` 输出意图、字体是否全部嵌入三项；哪项不达标就把任务判失败并写清缺哪项，产物仍留在输出目录，绝不自称合规。没装 Ghostscript 时报 `engine.ghostscript_missing` 并给出各平台安装命令（`winget install ArtifexSoftware.GhostScript` / `brew install ghostscript` / `apt install ghostscript`）。发版流水线进了 CI：Windows / Linux / macOS 一次并行出包，由 Windows runner 汇总上传并生成签名清单（按实际产出的平台登记，某平台没出包就不写那一格）；Windows 与 Linux 包都内置 FFmpeg 与 UnRAR，装上就能转音视频、解 RAR，不用自己装引擎。1.44.0 让 Linux AppImage 能在应用里直接升级：备份旧镜像、同目录暂存新镜像、原子替换、启动新版本做存活检测，失败自动回滚；deb 仍需手动 `sudo dpkg -i`。1.45.0 给文档引擎的失败补上了错误码——LibreOffice 启动失败 / 转换失败 / 转换超时 / 被占用、docx→HTML 失败各有专属码与中英阿三语译文；同时把参数预检提到了引擎检查之前，没装 ffmpeg 的机器也能先看到「音频目标没有画面，不能用分辨率」这种能照着改的错，而不是笼统的「转换引擎未就绪」。macOS 仍按 `brew install ffmpeg unrar` 走 PATH 回退）。

- Windows：[`OmniForm-Setup-1.58.3.exe`](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.58.3/OmniForm-Setup-1.58.3.exe)，208,027,775 字节，sha256 `cfd61e2f7c6d78a8028e9de286dd2b8aa3609df064ce57aa7619ea9332358b0a`，未签名，内置 FFmpeg / UnRAR；LibreOffice 与 OCR 包在设置页按需下载（下载支持断点续传）；PDF/A 归档需另装 Ghostscript
- Linux：[`AppImage`](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.58.3/OmniForm-1.58.3-linux-x86_64.AppImage) 289,020,408 字节（sha256 `ce539edd4a05547d34c32510f058e98e0b8e5bec55377ca698f5f4d722cf7aa9`，**可在应用内升级**） / [`deb`](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.58.3/OmniForm-1.58.3-linux-amd64.deb) 250,224,544 字节（`820ff1efdf266777b002cba3d87ead3cfe1438e65cc8182204dbe96e3f515a54`） / [`tar.gz`](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.58.3/OmniForm-1.58.3-linux-x86_64.tar.gz) 311,984,981 字节（`ec43f93effb4b689b677c9dd2a4654e2d446756869508541b690d860e3ac7db7`），均未签名，**已内置静态 FFmpeg 与 unrar**（LibreOffice 可在设置页一键装，免 root，支持断点续传）；PDF/A 归档可用 `apt install ghostscript`
- macOS（Apple 芯片 arm64）：[`dmg`](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.58.3/OmniForm-1.58.3-macos-arm64.dmg) 167,455,090 字节（sha256 `db6e146f3902ce0fe6ae30dd24262294a650a2bd4c32f0be9eb07b28fd48057f`） / [`zip`](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.58.3/OmniForm-1.58.3-macos-arm64.zip) 157,081,729 字节（`5c7546d2abb69caf294425fbf81c5081fb91b5c4a5e76d3bfd08cdc15fe201ef`），未签名、未公证，首次打开需右键 → 打开绕过 Gatekeeper。**不含引擎**：先 `brew install ffmpeg unrar`；PDF/A 归档再 `brew install ghostscript`。这次三平台一次全绿，三键清单齐全

更新清单：<https://github.com/myh0420/wanxiang-omniform-releases/releases/latest/download/update.json>（Ed25519 签名，key id `CF8A45C1A8EB6FFF`，按平台分键：`windows-x64` / `linux-x64` / `macos-arm64`，只登记本次真正产出的平台——1.58.3 三个平台都出包了，三键齐全；万一某平台没产出，清单就不写那一格，该平台客户端会明确提示去发布页手动下载）。

安装包没有代码签名，Windows 会提示「未知发布者」。应用内升级不再需要手动开开关：清单 Ed25519 验签通过、且安装包与清单里的 SHA-256 完全一致时，未签名包会被视为可安装（证明的是「谁发的、发的是不是这个包」，缺的只是操作系统的代码签名证书）。只有清单本身也没签名（本地或自建源）时，才需要在设置页勾「允许安装未签名版本（Beta）」。macOS / Linux 包同样未签名。Linux 包内置引擎；macOS 需自备 FFmpeg / UnRAR（`brew install ffmpeg unrar`）。macOS 首次要手动装一次（1.43.4 的 mac 客户端还不认识 `macos-arm64`），之后即可在应用内升级。

## 快速开始（Windows）

1. 双击 `安装依赖.bat`（首次运行，按 `requirements.txt` 装全部依赖到工程内 `.venv`，并自动验证）。
2. 三种用法任选：
   - **网页版**：双击 `启动-网页版.bat`。脚本会先用 `.venv` 里的解释器起服务，**端口就绪后才自动开浏览器**（不会出现白页 / `Failed to fetch`）；8766 被占用时自动顺延到 8767、8768，实际地址打印在窗口里。
   - **桌面版**：双击 `启动-桌面版.bat`，弹出原生窗口。
   - **命令行**：
     ```
     .venv\Scripts\python.exe src\interfaces\cli.py convert 图片.jpg webp -q 85
     .venv\Scripts\python.exe src\interfaces\cli.py targets 图片.jpg
     ```

输出默认在 `data/output/`，可用 `-o/--output` 指定输出目录；同名文件自动加 `-1`、`-2`，不覆盖原文件。网页版与桌面版里，任务卡和历史记录会直接给出产物的**绝对路径**，旁边的「打开所在目录」会调系统文件管理器定位到目标（Windows `explorer /select,`、macOS `open -R`、Linux `xdg-open`）；只允许打开当前输出目录或内置默认目录下的路径，其余一律拒绝。设置页可点「选择…」弹系统目录框改输出目录（选完自动保存），也可点「打开所在目录」核对正在用的目录。

常用新增示例：

```
.venv\Scripts\python.exe src\interfaces\cli.py convert 汇报.pptx pdf
.venv\Scripts\python.exe src\interfaces\cli.py convert 字幕.srt vtt
.venv\Scripts\python.exe src\interfaces\cli.py convert 图标.svg png
.venv\Scripts\python.exe src\interfaces\cli.py convert 日志.txt gz
.venv\Scripts\python.exe src\interfaces\cli.py convert 素材.mkv flv
.venv\Scripts\python.exe src\interfaces\cli.py convert 素材.mp4 frame --frame-at 3.5
.venv\Scripts\python.exe src\interfaces\cli.py convert 大目录 zip-split --volume-size 100
.venv\Scripts\python.exe src\interfaces\cli.py convert 报名表.pdf pdf-forms --form 姓名=张三 --form 日期=2026-12-19
.venv\Scripts\python.exe src\interfaces\cli.py convert 空白.pdf pdf-form-create --form-spec 表单.json
.venv\Scripts\python.exe src\interfaces\cli.py convert 合同.pdf pdf-info
.venv\Scripts\python.exe src\interfaces\cli.py convert 合同.pdf pdf-metadata --meta title=季度报告 --meta author=张三
.venv\Scripts\python.exe src\interfaces\cli.py convert 合同.pdf pdf-stamp --stamp-text 已审阅 --stamp-at 120,240
.venv\Scripts\python.exe src\interfaces\cli.py convert 书稿.pdf pdf-pagenum --pagenum-at bottom-center
.venv\Scripts\python.exe src\interfaces\cli.py convert 书稿.pdf pdf-toc --toc "[[1,\"第一章\",1]]"
.venv\Scripts\python.exe src\interfaces\cli.py convert 合同.pdf pdf-encrypt --pdf-user-password 打开密码
.venv\Scripts\python.exe src\interfaces\cli.py convert 讲义.pdf pdf-nup --nup 4
# 通用透传引擎参数：--option 键=值，可重复（同名以 --option 为准）
.venv\Scripts\python.exe src\interfaces\cli.py convert 配置.json xml --option xml_array_marker=true
.venv\Scripts\python.exe src\interfaces\cli.py convert 报名表.csv pdf --option pdf_landscape=true --option pdf_font_size=9
.venv\Scripts\python.exe src\interfaces\cli.py convert 会议邀请.ics csv
# 产物命名与完成/失败提示跟随英文（zh-CN / en / ar，支持 en-US 等别名）
.venv\Scripts\python.exe src\interfaces\cli.py convert 报告.pdf pdf-compress --language en -o D:\out
# 生成伪语言 qps，重启后在语言菜单选择，用于检查按钮/表格/任务卡的截断与溢出
.venv\Scripts\python.exe scripts\locales_tool.py pseudo --source en --out data/locales
```

`--option 键=值` 是通用透传口：引擎层的 preset 参数不必逐个变成命令行选项，只要写成 `--option 键=值` 就能传进去，可重复且后写的覆盖先写的。值按字面量还原：`true/false/yes/no/on/off` 是布尔，纯整数与小数是数字，其余是字符串（带单位的写 `12pt` 不会被当成数字）；写成不带 `=` 的形式会直接报错退出，不会静默忽略。当前常用的几个：`xml_array_marker=true`（XML 写出时给单元素数组加 `array="true"`，默认不加）、`pdf_landscape=true`（表格直出 PDF 走横向）、`pdf_font_size=9`（表格直出 PDF 字号 5–20）。

分卷产物是一个目录（如 `大目录-volumes/`），里面是 `大目录.zip.001`、`.002`…；把第一卷拖回工具选「解压」即可自动拼接，7-Zip / WinRAR 也能直接打开第一卷。

`pdf-form-create` 的规格是一个 JSON：`{"page":1,"fields":[{"name":"姓名","type":"text","rect":[72,120,200,24],"label":"姓名","value":"张三"}]}`。`rect` 为 `[左, 上, 宽, 高]`，单位 pt，以页面左上角为原点；`type` 可用 `text` / `checkbox` / `radio` / `dropdown` / `listbox`。单选组的 `rect` 指整组区域，选项从左到右均分宽度，每个选项至少要 24 pt，不够会直接报错而不是画出重叠的圆点和文字。

`pdf-forms` 填空时既能填本工具新建的 `/0`、`/1` 单选组，也能填历史 PDF 里状态名直接是中文（如 `/男`、被写成 `/#E7#94#B7`）的单选组：程序会先把状态名还原成文本再比对，不再出现“填了值但所有圆点都变空”。

`pdf-info` 输出一份 JSON（`<文件名>-PDF信息.json`）：页数、首页 pt/mm 尺寸、首页旋转角、是否加密、文档元数据、书签数与书签标题（最多 20 条）、内嵌附件名、是否有 AcroForm（`has_form`）、是否有文字层（`has_text`，抽样前 5 页判断，扫描件因此会显示 `false`）。

`pdf-metadata` 写文档元数据（`<文件名>-元数据.pdf`），`--meta 键=值` 可重复，键只开放 `title` / `author` / `subject` / `keywords` / `creator` / `producer`；未指定的键保留原值，单个值上限 500 字且不允许换行等控制字符，遇到未知键会整体拒绝而不是只写一半。

`pdf-stamp` 做视觉盖章（`<文件名>-盖章.pdf`），**不是数字签名**：`--stamp-image` 放签名/印章图片（PNG/JPG/WebP/BMP），`--stamp-text` 放文字（≤100 字），`--stamp-at "左,上"` 指定毫米坐标（默认右下角、留 15 mm 边距，越界自动向内钳制），`--stamp-width` 为宽度毫米（默认 40，范围 5–300，图片按原比例缩高），`--stamp-opacity` 为不透明度 1–100。图片透明度是先用 Pillow 把 alpha 乘下去再插入，文字则用 `insert_textbox` 逐档缩字号直到放得下，因此再长的文字也不会糊出页面。

图片目标可加 `--max-edge 1920`（界面「长边像素」同效）：按长边等比缩放，比目标小则保持原尺寸，动图逐帧处理。选 `ico` 会生成含 16/32/48/256 多尺寸的网站图标，原图小于某档时不放大；`.ico` 也能作为源再转 PNG/JPG 等格式。`.exr` / `.hdr` 可作为源或目标：读写按线性光处理，读入时自动曝光并把高光软肩压回 sRGB，EXR 保留透明通道，HDR 没有透明通道、透明区域按黑底合成；同格式 EXR/HDR 且不缩放时直接复制，避免把高动态范围压成 8 位。

拖入 `.psd` 还可选「PSD 分层导出」：产物在 `data/output/<文件名>-图层/`，每层一张透明 PNG（按层级编号），`layers.json` 记录层名、组路径、类型、可见性、透明度、混合模式与 bbox，另附 `preview.png` 合并预览。文本/矢量/调整层没有可直接读取的像素时只在清单中标注，不硬造图片。

按目标体积压图：`--target-kb 200`（界面「目标体积」同效）把图压到 200 KB 以内，专治报名系统、邮件附件、公众号上传的大小限制。支持的目标是 jpg / jpeg / webp / png / avif / heic / jxl；策略是先降质量、质量到底再按比例缩边（每次尝试都写内存，只有达标的那一次才落盘），可与 `--max-edge` 同时用。**做不到时不会硬塞**：错误里直接给出「最小只能到多少 KB、长边多少、质量多少」，并提示改 WebP 或先缩长边。动图（GIF / 动态 WebP）会被拒绝——压小就要丢帧，不属于「压体积」。非图片目标收到这个参数会明确报错，不会静默忽略。

同格式也可以重新处理：`convert a.jpg jpg --max-edge 1280` 会重新压缩并缩放，`convert a.mp3 mp3 --gain 3` 会重新编码并调整音量；网页端目标列表会把当前格式标成「JPG（重新压缩）」「MP4（重新编码）」。这不绕开扩展名检查，只是把质量、缩放、响度、增益、截取等参数应用到同容器/同格式产物。

网页/桌面版的任务是异步执行的：点「开始转换」后文件立刻入队并返回任务号，任务卡进度条实时更新（视频转码按已处理时长推进）；批量文件同时入队，由后端线程池并发转换。运行中的长任务（音视频转码）可点「取消任务」中止，半成品会被清理；失败的任务卡会保留原始文件和参数，可点「重试」重新提交；瞬时错误（文件锁、引擎占用、超时）由服务端自动重试一次，默认退避 0.5 秒，任务卡会显示「自动重试中 1/2」。失败任务的上传副本会移入重试缓存保留 1 小时，页面刷新后仍可在「转换历史」里重试；成功和取消任务的临时副本立即删除。服务接口：`POST /api/convert` 返回 `job_id`，`GET /api/job?id=` 查实时进度，`POST /api/cancel?id=` 取消，`POST /api/retry?id=` 重跑失败任务。

按目标体积压 PDF：`pdf-shrink --target-kb 2000` 把整份 PDF 压到 2 MB 以内（10–512000 KB）。做法是「DPI × 质量」28 档阶梯（300/250/200/150/120/96/72 DPI × 75/60/45/30）逐级试，达标即停；每档先写临时文件，只有达标那次才落到正式产物，失败不留半成品。源文件本来就更小时直接原样复制，不做无意义的再压。压不到时如实报「最小只能到 N KB（哪一档达成）」——纯文本或矢量 PDF 会明确说明「没有可降采样的图片」，并建议改用「PDF 压缩」做结构化瘦身。

多图拼一张联系表：`image-grid`（界面「图片」页选多张）把一批图拼成九宫格/联系表，产物是 PNG。`--grid-cols` 每行几张（1-10，默认 3）、`--grid-cell` 单格边长（64-4096px，默认 512）、`--grid-gap` 间距（默认 8）、`--grid-bg white|black|transparent`、`--grid-fit contain|cover`（完整显示 / 居中裁切）、`--grid-label` 在每格下方标注文件名。至少两张，画布任一边超过 20000 像素会提前拒绝。

扫描件识别（OCR）：`pdf-ocr` 给扫描 PDF 叠一层**不可见文字层**，产出可搜索、可复制的 PDF，外观完全不变；`pdf-ocr-text` 只出 .txt；`image-ocr` 对单张图片出 .txt。`--ocr-dpi`（100-400，默认 200，模糊扫描件调 300）、`--ocr-lang auto|ch|en`、`--ocr-min-chars`（已有文字达到该字符数就跳过该页，默认 30，填 0 强制全部重做）、`--ocr-pages 1-5,8` 只识别指定页。后端自动回退：RapidOCR（`pip install rapidocr_onnxruntime`，中英混排最准）→ Windows 内置 OCR（无需安装，打包版默认）→ Tesseract；一个都没有时给出中文安装指引，不会假装成功。混合稿里已有文字层的前几页会被跳过，不会叠两层文字。

OCR 附加包（按需下载）：OCR 默认用 Windows 内置识别引擎（无需安装，中文会把字间加空格、偶发丢标点）。想要更高准确率，去「设置 → 引擎」点 **RapidOCR** 那一行的「安装」：会依次下载 rapidocr_onnxruntime / onnxruntime / protobuf / shapely / pyclipper / flatbuffers / six 七个官方 wheel（合计约 31 MB，解包约 200 MB），逐个校验 SHA-256 后解到 `数据目录/tools/ocr`，装完自动优先使用，转换参数不用改。numpy、cv2、PyYAML 已在主包里，不重复下载。安装失败不会破坏已有引擎；macOS / Linux 用 `pip install "wanxiang-omniform[ocr]"`。

### 界面：主页 / 格式预设 / 转换历史 / 设置

- **格式预设**：把常用的目标格式、质量、编码预设存成命名预设（落 `data/config.json`），下次在主页选好文件即可一键套用。
- **转换历史**：列出最近完成与失败的任务（源文件、目标格式、时间、产物），成功的可直接下载；失败且源临时文件还在的会显示「重试」，页面刷新后也能用。只保留已结束任务，不显示进行中的。
- **设置**：改输出目录（会做真实写入校验，不可写直接报错并保留原目录）、开关「手机访问」（见下节）、切换界面语言（内置简体中文 / English / العربية，支持运行时加载 `data/locales` 中的语言包，无需刷新）、切换数字样式（跟随语言 / 西式 / 阿拉伯-印度）、在线语言包目录与安装/更新/卸载、查看 FFmpeg / UnRAR / LibreOffice 就位状态、按需下载安装 LibreOffice、查看单次上传上限。语言选择同时写入浏览器和 `data/config.json`；数字样式只写入浏览器。

#### 界面语言与语言包

界面语言不再写死中英两套分支，而是“一套代码 + 语言包”。内置 `locales/registry.json`、`locales/zh-CN/`、`locales/en/`、`locales/ar/`（阿拉伯语，RTL）；把同结构的语言包放到 `data/locales/<code>/`，并在 `data/locales/registry.json` 注册，即可在语言菜单里出现。语言代码支持别名（如 `zh`、`zh-Hans`、`en-US`、`ar-EG`）归一化；未知代码不会被拼进文件路径。切换语言只重载词条，不刷新页面，也不影响正在运行的任务。

优先级：URL `?lang=<code>` > 浏览器 `localStorage` > 服务端设置 > 浏览器语言 > 默认语言。没有词条时按注册表回退链显示，不自动翻译。后端错误同样按请求语言渲染：接口返回 `error`、`error_code`、`error_params`，前端所有请求自动带 `Accept-Language`，切换语言后失败任务原因会重新拉取并更新。当前覆盖前端 UI、动态数量/复数、54 个目标格式标签、HTTP/上传/设置/更新接口与任务生命周期错误；引擎内部的格式细节错误仍保留中文兜底，需要逐引擎补码。`/api/locales` 返回按实际词条计算的覆盖率与缺词数，`scripts/locales_tool.py check/export/import/pack/verify/install/release/pseudo` 可审计、批量维护、安装语言包、生成伪语言，并可用 `release` 打包签名、生成官方目录与可信公钥。远程安装走 `locales` 子命令：`remote-install`、`update`、`uninstall`，设置页也能直接操作。历史时间与下载体积用所选语言的 `Intl` 格式化；语言包 `dir` 会同步到 `<html dir>`，RTL 下侧栏、任务栏、菜单和表单已镜像，英文回退文案与句末标点不会错位。内置阿拉伯语包 271 个 UI key、120 个消息 key 全部翻译，`audit("ar")` 覆盖率 100%，`ui.files.count` 已覆盖 zero / one / two / few / many / other 六类。PDF 操作、PSD 分层、幻灯片、抽帧、分卷等产物后缀会跟随请求语言生成，例如英文 `-compressed.pdf`、阿拉伯语 `-ضغط.pdf`；中文仍保持原有 `-压缩.pdf`、`-split` 等命名。命令行 `convert` / `watch` 也支持 `--language en`，产物命名、完成/失败提示、watch 的监听/规则/计划/重试/放弃/停止日志同步；`convert` 可用 `-o/--output` 指定输出目录。`scripts/locales_tool.py pseudo` 可生成膨胀后的 qps 伪语言包，专门用于检查截断与溢出。阿拉伯语界面优先使用系统里的 Naskh/Arabic 字体（Noto Naskh Arabic、Noto Sans Arabic、Geeza Pro、Segoe UI、Tahoma 依次回退），行距单独放宽。数字样式可在设置页切换：跟随语言时阿拉伯语默认阿拉伯-印度数字（٢ ملفان），英文/中文默认西式数字；选择只影响数量、百分比、日期、文件大小等界面数字，文件名、格式名和版本号保持原样，偏好存 `localStorage` 的 `omniform.numerals`，也可用 `?numerals=arab|latn|default` 临时指定。

语言包维护：`python scripts/locales_tool.py check` 检查覆盖率/缺词/占位符；`export --code en --out en.csv` 导出翻译表；`import --code en --input en.csv --write` 写入 `data/locales/en/`（不加 `--write` 只校验）。分发用 `pack --code en --out en.zip` 打包，接收方 `verify --zip en.zip` 后 `install --zip en.zip`，重启应用即可选择。

在线安装：官方目录默认指向 `https://github.com/myh0420/wanxiang-omniform-locales/releases/latest/download/catalog.json`，生产签名 keyId 为 `omniform-locale-2026`，公钥已内置到 `locales/trusted_keys.json`；当前官方目录为空，首批非内置语言包发布后才会出现可安装项。设置页可改成自己的 HTTPS 目录。只接受 HTTPS（`127.0.0.1`/`localhost` 可用 HTTP），目录上限 1 MB，安装包上限 16 MB，`sha256` 必填；可选 Ed25519 分离签名，公钥放 `locales/trusted_keys.json` 或 `data/locales/trusted_keys.json`，开启“只允许已签名”后未签名包直接拒绝。更新只覆盖已安装的外部包，内置语言不能卸载。自动更新默认关闭，开启后启动时后台检查，默认 24 小时一次。

### 手机访问（同一 Wi-Fi）

电脑上「设置 → 手机访问」把开关打开，服务就同时监听本机回环和局域网地址；**文件仍然只在这台电脑上转换**，手机只是遥控器和取件窗口，不经过任何服务器。手机连同一 Wi-Fi，扫设置页的二维码（或手输 `http://<电脑内网IP>:<端口>/`），输入 6 位口令就配对成功，之后本进程内不用再输（换口令或退出程序即失效）。

- 手机上能做：选目标格式（点一下就有说明）、传文件、开始转换、取消、看进度、看历史、下载产物；任务卡上的「手机取件」会出二维码，别的手机扫了直接下这个产物。
- 产物在线预览：任务卡或历史记录上点「预览」就在浏览器里看，不用先下载再找 App。PDF 按页渲染（上一页 / 下一页、页码直达、左右滑动翻页、点一下切原始大小），多页文件带一条缩略图导航，点哪页跳哪页，桌面宽屏时它竖排在左侧（手机仍是底部横条）；Word（docx / odt / rtf）与演示文稿（pptx / ppt / odp）会先排成页面，翻页和 PDF 一样（第一次要十几秒，之后有缓存秒开）；表格（xlsx / xlsm）按行列直接摊开看，带 A/B/C 列标与行号、表头吸顶，超过 300 行 / 40 列会明说截断（xls / ods 先转 xlsx 再读）；图片直接看，Markdown 带标题/列表/表格排版（可切换看源码），纯文本与 CSV/JSON/字幕等以等宽显示，音频视频可播放并拖进度。只渲染当前页，几百页的文件也不占内存。压缩包这类仍走下载。
- 手机上不能做：改设置、开关手机访问、装引擎、装语言包、检查更新——这些一律只在本机，避免误触把电脑配置改坏。
- 安全：口令每进程随机、可一键更换；同一 IP 连续错 5 次锁 60 秒；手机侧按路由白名单放行，越权请求直接 403 拒绝。
- 找不到二维码时：输出目录下会落 `lan-access.txt` 和 `lan-access.png`（地址、口令、二维码），桌面窗口没有控制台也能照着连。

### 监听文件夹（自动转换）

把文件丢进监听目录就自动转换，不用每次打开网页手动选目标格式。命令行启动：

```
# 所有新图片转 JPG，输出保留子目录结构
.venv\Scripts\python.exe src\interfaces\cli.py watch D:\inbox --target jpg --output D:\out

# 按扩展名分别处理：PNG→WebP，docx→PDF，其余不动
.venv\Scripts\python.exe src\interfaces\cli.py watch D:\inbox ^
  --rule png=webp --rule docx=pdf --output D:\out

# 只扫一轮后退出（适合 Windows 计划任务）
.venv\Scripts\python.exe src\interfaces\cli.py watch D:\inbox --target jpg --once --include-existing

# 只看计划，不实际转换
.venv\Scripts\python.exe src\interfaces\cli.py watch D:\inbox --rule png=webp --dry-run --once

# 语言包：检查、打包、校验、安装
.venv\Scripts\python.exe src\interfaces\cli.py locales check
.venv\Scripts\python.exe src\interfaces\cli.py locales pack --code en --out en.zip
.venv\Scripts\python.exe src\interfaces\cli.py locales verify --zip en.zip
.venv\Scripts\python.exe src\interfaces\cli.py locales install --zip en.zip

# 更新检查与下载（不用开界面；带签名校验，同平台多个包会列出来）
.venv\Scripts\python.exe src\interfaces\cli.py update check
.venv\Scripts\python.exe src\interfaces\cli.py update check --platform linux-x64 --json
.venv\Scripts\python.exe src\interfaces\cli.py update download --to D:\dl
.venv\Scripts\python.exe src\interfaces\cli.py update download --asset OmniForm-1.42.0-linux-amd64.deb
# 下载完直接装（仅 Windows 安装版；会先核 SHA-256，再等本进程退出后静默安装并重启）
.venv\Scripts\python.exe src\interfaces\cli.py update download --install
.venv\Scripts\python.exe src\interfaces\cli.py update install --dry-run
.venv\Scripts\python.exe src\interfaces\cli.py update install --file D:\dl\OmniForm-Setup-1.42.0.exe

# 在线目录：安装、检查更新、更新、卸载
.venv\Scripts\python.exe src\interfaces\cli.py locales remote-install --catalog https://example.com/catalog.json --code fr
.venv\Scripts\python.exe src\interfaces\cli.py locales update --catalog https://example.com/catalog.json --dry-run
.venv\Scripts\python.exe src\interfaces\cli.py locales update --catalog https://example.com/catalog.json
.venv\Scripts\python.exe src\interfaces\cli.py locales uninstall --code fr

# 发布方：生成签名密钥、签名安装包、生成目录条目
.venv\Scripts\python.exe src\interfaces\cli.py locales keygen --id release-key --private key.pem --public pub.json
.venv\Scripts\python.exe src\interfaces\cli.py locales sign --zip fr.zip --key key.pem --key-id release-key
.venv\Scripts\python.exe src\interfaces\cli.py locales catalog --pack fr=fr.zip --url fr=fr.omniform-locale.zip --signature fr=fr.zip.sig.json
# 一步完成打包、签名、目录和可信公钥
.venv\Scripts\python.exe src\interfaces\cli.py locales release --out data/release --code fr --version 1.0.0 --key key.pem --key-id release-key --base-url https://github.com/myh0420/wanxiang-omniform-locales/releases/download/v1.0.0/
```

固定配置可写成 JSON，适合长期运行：

```json
{
  "interval": 2,
  "settle": 2,
  "watch": [
    { "dir": "D:/inbox", "output": "D:/out", "rules": { "png": "webp", "docx": "pdf" } },
    { "dir": "D:/photos", "target": "jpg", "output": "D:/out/photos", "recursive": false }
  ]
}
```

```
.venv\Scripts\python.exe src\interfaces\cli.py watch --config D:\watch.json
```

`data/config.json` 里还可写 `"job_retries": 1`（瞬时失败自动重试次数，0–5）和 `"max_hops": 3`（多跳路由上限，1–8）；CLI 的 `--job-retries`、`--max-hops` 可临时覆盖。

行为约定：

- 文件连续两次扫描的修改时间和大小一致（默认静置 2 秒）才处理，避免抓到正在复制的半个文件；`.part` / `.tmp` / `.crdownload` / 隐藏文件自动跳过。
- 默认只处理启动后新增或改动的文件，已处理记录落在 `data/watch-state.json`，重启不会把旧文件再转一遍；要补转历史文件加 `--include-existing`。
- 输出默认放源文件旁边；给了 `--output` 就保留相对子目录，`--flatten` 可全部平铺到输出根目录。同名文件仍自动加 `-1`、`-2`，不覆盖。
- 输出目录在监听目录内时会自动排除，不会出现“转完又被监听”的循环；输出到源目录时会记录产物指纹，同样不会反复转。
- 单个文件失败不会中断监听；默认最多重试 3 次，按 5/10/20… 秒指数退避（可用 `--retries`、`--retry-delay`、`--retry-max-delay` 调整），超过上限才记为已见。重试记录写入状态文件，重启后继续生效；`Ctrl+C` 停止。



### 压缩与解压

网页/桌面版：把**文件夹**直接拖进投放区（或点「选择文件夹」），选 `zip` / `7z` / `tar` / `tar.gz` / `tar.xz` / `tar.bz2` / `tar.zst` 即可压缩；单文件可选 `gz` / `xz` / `bz2` / `zst` / `br` / `lz4`；拖入 `.zip` / `.7z` / `.rar` / `.tar.gz` / `.tar.zst` / `.lz4` 等压缩包，选「解压到文件夹」。选择 `zip` / `7z` / `解压到文件夹` 时会出现密码输入框：压缩时填密码会创建加密包（ZIP 用 AES-256，7Z 同时加密文件名），解压时填密码；不加密可留空。解压产物在 `data/output/<压缩包名>/`。

单文件的 `.gz` / `.xz` / `.bz2`（不是 tar 封装，比如日志的 `app.log.gz`）同样选「解压到文件夹」，会解成同名文件放进去。

命令行：

```
# 压缩文件夹 → ZIP
.venv\Scripts\python.exe src\interfaces\cli.py convert 素材文件夹 zip
# 压缩文件夹 → 7z（压缩率更高）
.venv\Scripts\python.exe src\interfaces\cli.py convert 素材文件夹 7z
# 压缩文件夹 → tar.gz
.venv\Scripts\python.exe src\interfaces\cli.py convert 素材文件夹 tar.gz
# 创建加密包（ZIP 为 AES-256；7Z 同时加密文件名）
.venv\Scripts\python.exe src\interfaces\cli.py convert 素材文件夹 zip --password 123456
.venv\Scripts\python.exe src\interfaces\cli.py convert 素材文件夹 7z --password 123456
# 解压到文件夹（支持 ZIP / 7Z / RAR / TAR 系列）
.venv\Scripts\python.exe src\interfaces\cli.py convert 素材包.zip unzip
.venv\Scripts\python.exe src\interfaces\cli.py convert 素材包.7z unzip
.venv\Scripts\python.exe src\interfaces\cli.py convert 素材包.rar unzip
# 解压加密压缩包
.venv\Scripts\python.exe src\interfaces\cli.py convert 加密包.zip unzip --password 123456
.venv\Scripts\python.exe src\interfaces\cli.py convert 加密包.7z unzip --password 123456
```

跨平台互通：写 ZIP 统一 UTF-8 并置位标记（bit 11）；读老 Windows 的 GBK 无标记包自动探测编码，中文名不乱码；解压防路径穿越（Zip Slip）、默认剥离 `__MACOSX` / `._*` / `.DS_Store`；单顶层目录自动剥离避免双层嵌套。7Z 条目名原生 UTF-16，中文名三平台天然一致。Zstandard 用 Python 3.14+ 标准库 `compression.zstd`，`.tar.zst` 解压时先看内容是否真是 tar，改名的 `.zst` 也能正确解；Brotli 用 `Brotli` 包做单文件流式压缩；LZ4 用 `lz4.frame` 做单文件流，按 `04 22 4D 18` 魔数识别，改名的 `.lz4` 仍可解。RAR 仅支持**只读解压**（RAR 是专有格式，不提供压缩输出），与 ZIP/7Z 共用同一套安全规则与单顶层剥离；分卷 RAR 暂只支持单卷。加密包支持 ZIP（传统 ZipCrypto 与 AES）、7Z（内容加密 / 头部加密）、RAR（内容加密 / 头部加密）：缺密码或密码错误会给出明确中文原因；解压失败不会残留空目录或半成品，密码用后即从任务内存清除。创建加密 ZIP 使用 AES-256（7-Zip / WinRAR / 7-Zip 手机端可打开；Windows 资源管理器原生不支持 AES ZIP，需装 7-Zip/WinRAR）；TAR/GZ/ZST/BR/LZ4 等格式不支持加密，带密码选择时会直接拒绝并提示改用 ZIP/7Z。

### 音视频转换

网页/桌面版：拖入视频或音频文件，选择目标格式；选视频容器（MP4 / MKV / WebM / MOV）时会出现「编码预设」下拉框：

| 预设 | 编码 | 适用 |
| --- | --- | --- |
| 通用兼容 `compat` | H.264 + AAC | 手机、网页、老设备，默认 |
| 高清省空间 `compact` | H.265 + AAC | 同画质体积更小，新设备 |
| 网页优先 `web` | VP9 + Opus | WebM / 浏览器播放（选 WebM 自动切换） |
| 极速换容器 `fastcopy` | `-c copy` 不重编码 | 只换外壳，秒级完成；容器须与源编码兼容（如 MP4 ↔ MKV ↔ MOV） |

选音频目标（MP3 / WAV / FLAC / M4A / OGG）时会出现「音量标准化（-16 LUFS）」勾选框：先测量整段响度，再用实测值做第二遍线性标准化，适合播客、短视频口播统一音量。同一区域还有「淡入淡出（秒）」「音量增益（dB）」「峰值限制（dB）」：填 0.5 就是开头 0.5 秒渐入、结尾 0.5 秒渐出；增益填 3 表示整体 +3 dB、填 -6 表示整体 -6 dB；峰值限制填 -1 会把波峰压到 -1 dB，配合增益防止削波。三项留空即关闭。音视频与 GIF 目标还会出现「截取片段」起止秒输入，留空即整段。选「抽取视频帧」时改为显示「抽帧时间」，填秒数或 `HH:MM:SS`，留空取第 0 秒。选「均匀抽帧（PNG 序列）」或「缩略图拼版」时会出现「帧数量」（默认 12，可填 1–120）和「每行帧数」（默认 4，可填 1–10；序列目标忽略此项）。选视频目标时还会出现「字幕烧录」文件选择：挑一个 SRT / VTT / ASS / SSA，字幕会永久画进画面（无字幕轨、播放器关不掉），代价是必须重新编码，所以「极速换容器」预设不可用。

音视频目标还有一组「画面与音轨」输入：**分辨率**（`1280x720` 或 `720p`）、**帧率**（1–120）、**视频码率**（kbps）、**采样率**（Hz）、**声道**（单声道 / 立体声）、**音频码率**（kbps）、**音量**（dB，-30–30）和**去掉音轨**勾选框。留空即保持源参数。这些参数都需要重新编码，所以「极速换容器」预设会被拒绝；互相矛盾的组合（去音轨 + 音量、音频目标填分辨率、AMR 改采样率、MXF 改帧率、无损目标设音频码率）在动手前就给出中文原因，不会产出一个坏文件。GIF / 动图 WebP 复用同一组参数，原本写死的 480px / 12fps 变成默认值而不是硬编码。

命令行：

```
# 视频提取音频
.venv\Scripts\python.exe src\interfaces\cli.py convert 视频.mp4 mp3
# 视频转 GIF（480px / 12fps / 无声）
.venv\Scripts\python.exe src\interfaces\cli.py convert 视频.mp4 gif
# 视频转动图 WebP（480px / 12fps，体积通常远小于 GIF）
.venv\Scripts\python.exe src\interfaces\cli.py convert 视频.mp4 webp
# 抽取第 3.5 秒的一帧为 PNG（也支持 00:00:03.5）
.venv\Scripts\python.exe src\interfaces\cli.py convert 视频.mp4 frame --frame-at 3.5
# 视频转 WebM（网页优先预设）
.venv\Scripts\python.exe src\interfaces\cli.py convert 视频.mp4 webm --profile web
# 只换容器（不重编码）
.venv\Scripts\python.exe src\interfaces\cli.py convert 视频.mp4 mkv --profile fastcopy
# 音频响度标准化（-16 LUFS）
.venv\Scripts\python.exe src\interfaces\cli.py convert 录音.wav mp3 --normalize
# 只截取 12.5–28 秒
.venv\Scripts\python.exe src\interfaces\cli.py convert 视频.mp4 mkv --start 12.5 --end 28
# 音频开头/结尾各 0.5 秒淡入淡出（可与 --normalize、--start/--end 同用）
.venv\Scripts\python.exe src\interfaces\cli.py convert 录音.wav flac --fade 0.5
# 整体 +3 dB，并把峰值压到 -1 dB 防削波
.venv\Scripts\python.exe src\interfaces\cli.py convert 录音.wav mp3 --gain 3 --limit -1
# 压到 720p、24fps（只给高度时宽度按比例自动取偶数）
.venv\Scripts\python.exe src\interfaces\cli.py convert 视频.mp4 mp4 --media-size 720p --media-fps 24
# 固定 2.5 Mbps、音频 128k（会摘掉编码器默认的 CRF）
.venv\Scripts\python.exe src\interfaces\cli.py convert 视频.mp4 mp4 --media-bitrate 2500 --media-abitrate 128
# 统一成 44100Hz 立体声
.venv\Scripts\python.exe src\interfaces\cli.py convert 录音.wav m4a --media-arate 44100 --media-channels 2
# 去掉音轨做纯画面素材，并整体降 6 dB
.venv\Scripts\python.exe src\interfaces\cli.py convert 视频.mp4 mp4 --media-no-audio
.venv\Scripts\python.exe src\interfaces\cli.py convert 录音.wav flac --media-volume -6
```

- 视频容器输出：`mp4` / `mkv` / `webm` / `mov`；音频输出：`mp3` / `wav` / `flac` / `m4a` / `ogg`，另有 `alac`（ALAC 无损，封装为 `.m4a`）；视频还可导出 `gif`、动图 `webp`、单帧 `frame`（PNG；宽 480、12 fps、无声是 GIF/WebP 的参数）、均匀抽帧 `frames`（PNG 序列）或缩略图拼版 `storyboard`（单张 PNG）。
- 抽帧（`frame`，`--frame-at` 秒数或 `HH:MM:SS`）产物命名为 `<文件名>-帧.png`；时间点按输出侧精确定位，超出视频时长、负数或格式无效都给出中文原因。
- 均匀抽帧（`frames`，`--frame-count` 默认 12）产物落到 `<文件名>-frames/`，文件名 `frame-001.png` 起；缩略图拼版（`storyboard`）产物为 `<文件名>-缩略图.png`，每行帧数由 `--frame-columns` 控制（默认 4）。两者都按视频时长均匀取段首，最后一帧不贴片尾。
- 字幕烧录（`--subtitle 字幕文件`）把 SRT / VTT / ASS / SSA 画进视频画面，只对视频目标有效；会强制重新编码，输出不保留字幕轨。
- 输入兼容常见视频（mp4/mkv/webm/mov/avi/flv/wmv/m4v/ts/3gp/mpg/mpeg/m2ts）与音频（mp3/wav/flac/m4a/aac/ogg/opus/wma/aiff/mka/amr；APE / DSF 只读）。
- APE（Monkey's Audio）与 DSF（DSD）只做输入源，不提供 APE / DSF 输出。DSF 是 1bit/2.8MHz DSD，FFmpeg 默认解成 352.8kHz PCM；无损目标统一降到 88.2kHz，有损目标降到 48kHz（AMR 固定 8kHz 除外），避免 WAV/FLAC 体积翻四倍。DFF（DSDIFF）当前 FFmpeg 没有解复用器，暂不支持。
- ALAC 无损输出：目标名 `alac`，实际容器是 `.m4a`，编码为 Apple Lossless；不设码率，音质无损、体积约为 WAV 的 50–60%。容器与 AAC 的 `.m4a` 相同，Apple 生态和 VLC 等常见播放器支持，但部分老设备只认 AAC，跨设备分享前建议先确认。
- 极速换容器与源编码不兼容时会明确报错并提示改用「通用兼容」重编码，不会静默失败。
- 响度标准化只作用于音频目标：`loudnorm` 两遍（先测量、再 linear 应用），目标 -16 LUFS / 峰值 -1.5 dBTP；未勾选则原样转码。
- 截取片段（`--start` / `--end`，单位秒）对视频、音频与 GIF 都生效；用输出侧 `-ss` 逐帧定位，切点准到帧，进度按片段时长计算。终点省略即到片尾，超出源时长会钳到片尾，起点越界或终点不大于起点会直接给出中文原因。
- 淡入淡出（`--fade`，单位秒）只作用于音频目标：0.5 表示首尾各 0.5 秒；要求大于 0、不超过 30 秒，且首尾合计不超过音频总时长的一半，否则给出中文原因。与响度标准化共用一条 `-af` 滤镜链，和截取片段组合时按片段首尾计算。
- 音量增益（`--gain`，单位 dB，-30 到 +30）与峰值限制（`--limit`，单位 dB，-20 到 0）也只作用于音频目标；限制用 `alimiter` 只削峰、不自动拉回整体音量，适合先增益再防削波。它们与响度、淡入淡出一起合成单条滤镜链，顺序是响度 → 增益 → 限幅 → 淡入淡出。
- 媒体重编码参数：`--media-size`（`1280x720` 或 `720p/480p/1080p` 别名，只给高度时宽度自动补偶数）、`--media-fps`（1–120）、`--media-bitrate`（视频 kbps，100–100000）、`--media-abitrate`（音频 kbps，16–512）、`--media-arate`（采样率 8000–192000）、`--media-channels`（1/2）、`--media-volume`（-30–30 dB）、`--media-no-audio`。它们与 `--gain` 的区别是：`--gain` 只对音频目标生效，`--media-volume` 对音视频都生效且不做峰值限制。视频画面滤镜顺序是缩放 → 改帧率 → 烧字幕，保证字幕按最终画幅渲染，不会先压字再缩放糊掉。
- 容器硬约束会提前拦截：AMR 固定 8kHz 单声道、MXF 要求 25fps + 48kHz、无损目标（WAV/FLAC/AIFF/ALAC/MKA/WV/DTS）不设音频码率、GIF 与动图 WebP 不用视频码率。
- 多音轨与字幕：转换视频容器时**保留全部音轨**（双语音轨不再只剩一条）；MKV 目标保留字幕（mov_text 自动转 SRT），MP4 / MOV 把文本字幕转成 mov_text，WebM 不携带字幕。位图字幕（PGS / DVD）只能进 MKV，转 MP4 时会被丢弃。
- macOS：FFmpeg 需自备——`brew install ffmpeg`，或把 `ffmpeg`、`ffprobe` 放进 `tools/ffmpeg/`，也可用环境变量 `FFMPEG_PATH` / `FFPROBE_PATH` 指定。
- Linux：官方 AppImage / deb / tar.gz 已内置静态 FFmpeg 与 `unrar`，不需要额外安装；从源码跑时可用 `apt install ffmpeg unrar`，或 `python scripts/fetch_tools.py` 自动抓同一套静态包。

### 文档转换

| 方向 | 引擎 | 说明 |
| --- | --- | --- |
| PDF → docx | pdf2docx | 保留段落、表格、图片排版 |
| docx → PDF | LibreOffice 无头模式 | 中文、表格、分页按 Word 排版还原 |
| PDF / docx → TXT | PyMuPDF / python-docx | 只取文字：PDF 按页、docx 含段落与表格；扫描件会提示需要 OCR |
| docx → Markdown | python-docx | 保留标题层级、项目/编号列表、粗斜体与表格 |
| docx → HTML | LibreOffice 无头模式 | 标题、列表、表格、样式保留；图片与外部 CSS 内联成单个 `.html` |
| PDF 页码提取 | PyMuPDF | 按 `1-3,5` 抽页组成新 PDF，顺序按填写顺序、重复页只取一次 |
| PDF 删页 | PyMuPDF | 按 `2,5-7` 删除指定页，其余页面原序保留，不能删除全部页 |
| PDF 页面重排 | PyMuPDF | 按 `3,1,2` 重排整份 PDF，必须恰好包含每一页一次 |
| PDF 插入页面 | PyMuPDF | 第一份 PDF 作底稿，其余 PDF 的全部页面插到 `0`（最前）、第 N 页之后或末尾 |
| PDF 解密 | PyMuPDF | 验证打开密码后以无加密方式重写；未加密文件明确提示无需解密 |
| PDF 裁剪 | PyMuPDF | 按毫米边距裁掉四周，支持单值或「上,右,下,左」四个值 |
| PDF 文字水印 | PyMuPDF | 每页中央叠加半透明中文水印，自动按页宽缩放字号，不改原内容 |
| PDF 内嵌图片 | PyMuPDF | 逐页导出页面里的图片，同一图片对象只导出一份 |
| PDF 页面旋转 | PyMuPDF | 顺时针 90 / 180 / 270，在原页面旋转角上累加 |
| PDF 无损压缩 | PyMuPDF | 子集化字体、清理未引用对象与冗余结构、压缩内容流；不降图片分辨率 |

网页/桌面版：拖入 `.pdf` 选 `docx`，或拖入 `.docx` 选 `pdf`；PDF 还可选「每页拆分 PDF」（产物在 `data/output/<文件名>-split/`）、「每页转 PNG」（`<文件名>-pages/`，150 DPI）、「合并为一个 PDF」（一次选多份 PDF，产物 `<第一份文件名>-合并.pdf`）、「提取页码范围」（填 `1-3,5`，产物 `<文件名>-提取.pdf`）、「删除指定页」（填 `2,5-7`，产物 `<文件名>-删页.pdf`）、「按新页序重排」（填 `3,1,2`，产物 `<文件名>-重排.pdf`）、「插入其他 PDF 页面」（多选 PDF，第一份为底稿，填 `0` 插最前 / `N` 插第 N 页后 / 留空追加，产物 `<文件名>-插入.pdf`）、「解除密码保护」（填打开密码，产物 `<文件名>-解密.pdf`）、「按边距裁剪」（填 `10` 或 `10,5,10,5` 毫米，产物 `<文件名>-裁剪.pdf`）、「添加文字水印」（填水印文字，产物 `<文件名>-水印.pdf`）、「提取内嵌图片」（产物在 `<文件名>-图片/`）、「旋转 PDF」（选 90 / 180 / 270，产物 `<文件名>-旋转.pdf`）、「压缩 PDF」（产物 `<文件名>-压缩.pdf`）、「PPTX 幻灯片」（每页一页，页面图像保真）、「可编辑 PPTX」（把 PDF 文字层还原成真正的文本框，带线表格还原成真正的 PowerPoint 表格、列宽按 PDF 里的单元格边界，字号/颜色/粗斜体都对得上，位图与矢量图形也一并还原：色块是真形状可改色，曲线与插画裁剪成透明图贴回原位）、「XLSX 表格」（逐表写工作表）或「EPUB 电子书」，也可「提取文本 TXT」。docx 同样可选 `txt` 提取段落与表格文字、`md` 转成 Markdown（标题、列表、表格都保留）或 `html` 导出单文件网页（样式与图片内联，可直接双击打开或贴进公众号/网页）。拖入 `.epub` 可选 `html` / `md` / `txt` / `pdf` / `docx`：按 OPF spine 顺序合并章节，图片与外部 CSS 内联成单文件 HTML；导出 PDF/docx 时再交给 LibreOffice。多张图片一起选中并选 `pdf`，会按选择顺序合成一个多页 PDF。

命令行：

```
# PDF → Word
.venv\Scripts\python.exe src\interfaces\cli.py convert 文档.pdf docx
# Word → PDF
.venv\Scripts\python.exe src\interfaces\cli.py convert 报告.docx pdf
# PDF 每页拆成独立 PDF / 每页导出 PNG
.venv\Scripts\python.exe src\interfaces\cli.py convert 文档.pdf pdf-split
.venv\Scripts\python.exe src\interfaces\cli.py convert 文档.pdf pdf-pages
# 多份 PDF 合并 / 多张图片合成 PDF
.venv\Scripts\python.exe src\interfaces\cli.py convert 封面.pdf 正文.pdf 附录.pdf pdf-merge
# 提取指定页码为新 PDF（1 基，支持区间与多段）
.venv\Scripts\python.exe src\interfaces\cli.py convert 文档.pdf pdf-range --pages 1-3,5
# 删除指定页 / 按新页序重排整份 PDF
.venv\Scripts\python.exe src\interfaces\cli.py convert 文档.pdf pdf-delete --pages 2,5-7
.venv\Scripts\python.exe src\interfaces\cli.py convert 文档.pdf pdf-reorder --pages 3,1,2
# 把附页 PDF 的全部页面插到第 2 页之后（0 为最前，省略追加到末尾）
.venv\Scripts\python.exe src\interfaces\cli.py convert 底稿.pdf 附页.pdf pdf-insert --at 2
# 解除 PDF 密码 / 按毫米边距裁剪 / 加文字水印
.venv\Scripts\python.exe src\interfaces\cli.py convert 加密.pdf pdf-decrypt --password secret
.venv\Scripts\python.exe src\interfaces\cli.py convert 文档.pdf pdf-crop --crop 10,5,10,5
.venv\Scripts\python.exe src\interfaces\cli.py convert 文档.pdf pdf-watermark --watermark 内部资料
# 提取 PDF 页面里的内嵌图片
.venv\Scripts\python.exe src\interfaces\cli.py convert 图文.pdf pdf-images
# 整份 PDF 顺时针旋转 90°（可选 90 / 180 / 270）
.venv\Scripts\python.exe src\interfaces\cli.py convert 扫描件.pdf pdf-rotate --rotate 90
# 无损压缩 PDF（清冗余、子集化字体，不降图片分辨率）
.venv\Scripts\python.exe src\interfaces\cli.py convert 报告.pdf pdf-compress
.venv\Scripts\python.exe src\interfaces\cli.py convert 图1.png 图2.jpg 图3.webp pdf
# 未加密 PDF 加 AES-256 密码并限制权限（print,modify,copy,annotate,form,accessibility,assemble,print-hq）
.venv\Scripts\python.exe src\interfaces\cli.py convert 合同.pdf pdf-encrypt --pdf-user-password 打开密码 --pdf-owner-password 所有者密码 --pdf-permissions print,copy
# 加页码（位置 bottom/top × center/left/right，格式串支持 {n} {total} {page}）
.venv\Scripts\python.exe src\interfaces\cli.py convert 书稿.pdf pdf-pagenum --pagenum-at bottom-center --pagenum-format "第 {n} 页 / 共 {total} 页" --pagenum-start 1 --pages 2-
# 写书签目录（JSON 数组 [[层级,标题,页码],…]，也可传文件路径）
.venv\Scripts\python.exe src\interfaces\cli.py convert 书稿.pdf pdf-toc --toc "[[1,\"第一章\",1],[2,\"1.1 背景\",2]]"
# 多页拼版：2/4/6/9 页一版，可选 a4/a3/letter 与行/列优先
.venv\Scripts\python.exe src\interfaces\cli.py convert 讲义.pdf pdf-nup --nup 4 --nup-paper a4 --nup-gap 5 --nup-order row
# 骑马订小册子（打印后对折）/ 按书签拆成多份 / 压平批注与表单 / 图片降采样瘦身
.venv\Scripts\python.exe src\interfaces\cli.py convert 手册.pdf pdf-booklet --booklet-paper a4 --booklet-gap 5
.venv\Scripts\python.exe src\interfaces\cli.py convert 书稿.pdf pdf-split-toc --split-level 1
.venv\Scripts\python.exe src\interfaces\cli.py convert 批注稿.pdf pdf-flatten --flatten-scope all
.venv\Scripts\python.exe src\interfaces\cli.py convert 扫描图.pdf pdf-shrink --shrink-dpi 150 --shrink-quality 75
# 按份数或每份页数分卷 / 统一纸张 / 自动裁白边 / 导出内嵌附件
.venv\Scripts\python.exe src\interfaces\cli.py convert 教材.pdf pdf-split-parts --split-parts 4
.venv\Scripts\python.exe src\interfaces\cli.py convert 混排.pdf pdf-resize --resize-paper a4 --resize-mode fit
.venv\Scripts\python.exe src\interfaces\cli.py convert 扫描件.pdf pdf-autocrop --autocrop-margin 3
.venv\Scripts\python.exe src\interfaces\cli.py convert 投标文件.pdf pdf-attachments
# 救回被裁掉的页边 / 写阅读器页码标签 / 导出书签与链接清单
.venv\Scripts\python.exe src\interfaces\cli.py convert 裁坏.pdf pdf-cropbox-reset
.venv\Scripts\python.exe src\interfaces\cli.py convert 书稿.pdf pdf-page-labels --label-starts-at 3 --label-prefix A-
.venv\Scripts\python.exe src\interfaces\cli.py convert 论文.pdf pdf-link-report
# 图片按页分目录导出 / 书签页码整体平移 / 交付前体检
.venv\Scripts\python.exe src\interfaces\cli.py convert 图册.pdf pdf-images --image-per-page --image-min-size 32
.venv\Scripts\python.exe src\interfaces\cli.py convert 删过页.pdf pdf-outline-shift --toc-shift -2
.venv\Scripts\python.exe src\interfaces\cli.py convert 待交付.pdf pdf-check --check-dpi 150
# 关键词真删涂黑 / 表单值导出 / 删空白页 / 清元数据
.venv\Scripts\python.exe src\interfaces\cli.py convert 合同.pdf pdf-redact --redact-text "身份证号,13800000000"
.venv\Scripts\python.exe src\interfaces\cli.py convert 申请表.pdf pdf-forms-export
.venv\Scripts\python.exe src\interfaces\cli.py convert 打印稿.pdf pdf-clean-blank --blank-threshold 248
.venv\Scripts\python.exe src\interfaces\cli.py convert 外发版.pdf pdf-metadata-strip
# 按字号自动生成书签 / 整页平铺水印 / 批注清单导出
.venv\Scripts\python.exe src\interfaces\cli.py convert 书稿.pdf pdf-outline-generate --outline-ratio 1.15
.venv\Scripts\python.exe src\interfaces\cli.py convert 外发稿.pdf pdf-watermark-tile --tile-text 内部资料 --tile-angle 30
.venv\Scripts\python.exe src\interfaces\cli.py convert 审校稿.pdf pdf-annots-export --annots-format json
# 批注统计 / 书签自动编号 / 全文关键词检索
# 两版对比 / 表单值回填
# 字体清单 / 添加附件 / 卷宗编号
# 书签导出 / 书签回填 / 书签移植
.venv\Scripts\python.exe src\interfaces\cli.py convert 书稿.pdf pdf-outline-export --outline-format csv
.venv\Scripts\python.exe src\interfaces\cli.py convert 分册.pdf 书稿-书签清单.csv pdf-outline-import
.venv\Scripts\python.exe src\interfaces\cli.py convert 节选.pdf 书稿.pdf pdf-bookmark-copy
# 纯图 PDF / 多页拼长图 / 四周加白边
.venv\Scripts\python.exe src\interfaces\cli.py convert 合同.pdf pdf-rasterize --raster-dpi 150
.venv\Scripts\python.exe src\interfaces\cli.py convert 报告.pdf pdf-longimage --long-dpi 120 --long-gap 12
.venv\Scripts\python.exe src\interfaces\cli.py convert 标书.pdf pdf-margin --margin-size 10 --margin-gutter 8
.venv\Scripts\python.exe src\interfaces\cli.py convert 审校稿.pdf pdf-annot-summary
.venv\Scripts\python.exe src\interfaces\cli.py convert 书稿.pdf pdf-outline-number
.venv\Scripts\python.exe src\interfaces\cli.py convert 合同.pdf pdf-text-find --find-text "违约金,付款"
# 提取纯文本
.venv\Scripts\python.exe src\interfaces\cli.py convert 文档.pdf txt
.venv\Scripts\python.exe src\interfaces\cli.py convert 报告.docx txt
# docx 转 Markdown / 单文件 HTML
.venv\Scripts\python.exe src\interfaces\cli.py convert 报告.docx md
.venv\Scripts\python.exe src\interfaces\cli.py convert 报告.docx html
```

- 文件按魔数识别，不看扩展名（改名的 docx / PDF 也能正确判断真实格式）。
- PDF 拆分/逐页转图/页码提取/合并/提取文本/提取图片/旋转用 PyMuPDF（pdf2docx 已带），逐页处理并推进进度；加密 PDF 会提示先解除密码，失败不残留半成品目录；旋转会在页面原有 `rotation` 上累加，旋转后文字与链接仍在；压缩为无损重写，只清理未引用对象、子集化字体并压缩内容流，不改变页面内容与图片分辨率，体积未必每次都变小；提取图片按页面对象去重，同一张图在多页复用只导出一次，小于 16×16 的遮罩碎片会跳过；页码提取支持中英文逗号、顿号与空格分隔，区间倒序、0、越界都会给中文提示，重复页只取一次；删页保留其余页面原序，不能删光；页面重排必须恰好包含每一页一次，缺页、重复、越界都会给中文提示，失败不留半成品；插入页面以第一份 PDF 为底稿，按选择顺序把其余 PDF 的全部页面插到指定位置，底稿或附页加密都会提示先解密；解密会先验证打开密码，未加密文件明确提示无需解密；裁剪边距单位为毫米，单值表示四边相同，四个值按「上,右,下,左」生效，裁剪后页面内容与链接仍在、只是可视区域缩小；水印叠加在每页中央、半透明灰色，字号随页宽自动收缩，不修改原文字层；扫描件没有文本层时提示需要 OCR，不产出空文件。docx 提取文本按段落顺序，表格逐行用 Tab 分隔；docx 转 Markdown 会按正文顺序输出标题、列表、粗斜体与管道表格，表格内的 `|` 会转义；docx 转 HTML 由 LibreOffice 生成结构与样式，图片和外部 CSS 统一内联为 data URI，产物只有一个 `.html` 文件，不产生附属资源目录。
- `pdf-encrypt` 生成 `<文件名>-加密.pdf`：`--pdf-user-password` 是打开密码，`--pdf-owner-password` 是权限密码，只给前者时所有者密码与之相同（等于“能打开即全权”，需要真正限制权限必须两个都给且不同）；`--pdf-permissions` 用逗号分隔，留空或 `all` 表示全放行；源文件已加密会直接拒绝，避免把原密码覆盖成新密码，请先用 `pdf-decrypt` 解密。校验结果时注意：用所有者密码认证会恒显示全放行，必须以用户密码认证才能看到真实权限位。
- `pdf-pagenum` 生成 `<文件名>-页码.pdf`：`--pagenum-at` 六档（`bottom-center` 默认、`bottom-left`、`bottom-right`、`top-center`、`top-left`、`top-right`），`--pagenum-format` 必须含 `{n}`，可写 `{total}`（总页数）与 `{page}`（物理页号），`--pagenum-size` 6–36（默认 10），`--pagenum-start` 起始编号（默认 1），`--pages` 复用页范围；页码画在 10 mm 边距内、单页失败只跳过该页不影响整份，中文用内置 `china-s` 字体、纯 ASCII 用 `helv`。
- `pdf-toc` 生成 `<文件名>-书签.pdf`：`--toc` 接受 JSON 文本或以 `[` / `{` 开头之外的内容当作文件路径，格式为 `[[层级, 标题, 页码], …]` 或 `{"toc": […]}`；最多 500 条，层级 1–6 且禁止跳级（不能从 1 直接到 3），标题非空且 ≤200 字，页码必须在 1..总页数内。
- `pdf-nup` 生成 `<文件名>-拼版.pdf`：`--nup` 取 2/4/6/9，`--nup-paper` 取 `a4`（默认）/`a3`/`letter`，`--nup-gap` 页间距 0–30 mm（默认 5），`--nup-order` 为 `row`（先行后列）或 `col`；列数多于行数时自动横向出纸（2 页一版得到 842×595），每页按比例居中放入单元格，不裁切内容。
- `pdf-booklet` 生成 `<文件名>-小册子.pdf`：按 4 页一组补白（不足补空白页），第 1 面左末页右首页、第 2 面左第 2 页右倒数第 2 页，依次向内；`--booklet-paper` 取 `a4`（默认）/`a3`/`letter`，`--booklet-gap` 页间距 0–30 mm（默认 5），两页并排缩放到纸面以内、不裁切。打印时选双面翻转短边，对折后即为阅读顺序。
- `pdf-split-toc` 生成 `<文件名>-书签拆分/` 目录：`--split-level` 指定用第几级书签分节（1–6，默认 1），每节一个 `01-标题.pdf`；第一节前还有内容时补 `00-前言.pdf`。标题里的 `\ / : * ? " < > |` 会换成短横，纯空白标题回退为 `section-N`，最多 300 节。
- `pdf-flatten` 生成 `<文件名>-压平.pdf`：把批注与表单字段的外观烧进页面内容，之后不能再选中或编辑；`--flatten-scope` 取 `all`（默认）/`annots`/`forms`。没有对应内容时直接报错而不是输出一份无变化的副本。
- `pdf-shrink` 生成 `<文件名>-瘦身.pdf`：按页面上的实际显示尺寸换算有效 DPI，把高于 `--shrink-dpi`（72–600，默认 150）的图片等比缩小；彩色图重编码为 JPEG（`--shrink-quality` 1–100，默认 75），带透明通道或黑白图保留 PNG 以免透明区域变黑或文字发虚。图片本身不小则原样保留，单张失败只跳过；如果所有图片都不高于目标 DPI，会明确提示无需瘦身。这是有损处理，需要完全无损请用 `pdf-compress`。
- `pdf-split-parts` 生成 `<文件名>-分卷/`：按 `--split-parts` 份数（2–100，默认 2）尽量均分，或按 `--split-every` 每份页数（1–500，给了就忽略份数）切；文件名形如 `01-p01-04.pdf`，页码范围补零对齐总页数。份数多于总页数时按页数封顶。
- `pdf-resize` 生成 `<文件名>-改纸张.pdf`：把每页统一到 `--resize-paper`（`a3`/`a4`/`a5`/`letter`），`--resize-mode` 为 `fit`（等比缩放居中，默认）或 `stretch`（拉伸填满，会变形）；只换纸张不改页面内容，文字仍可搜索。
- `pdf-autocrop` 生成 `<文件名>-自动裁边.pdf`：以 100 DPI 渲染后找非白像素包围盒，四周留 `--autocrop-margin` 毫米白边（0–30，默认 3），写进 CropBox；`--autocrop-threshold` 为白度阈值 1–255（默认 245，调高会裁得更狠）。纯白页跳过，全部页面都没白边时明确报错；旋转页面会先换算回未旋转坐标再裁。
- `pdf-attachments` 生成 `<文件名>-附件/` 目录：把 PDF 内嵌附件全部导出，文件名冲突自动加 `-2`。PDF 里附件名按字节存储，中文常被解成 `æ\x95°...` 这类乱码，这里会自动按 UTF-8 还原一次；没有附件时明确提示。
- `pdf-cropbox-reset` 生成 `<文件名>-还原裁边.pdf`：把每页 CropBox 恢复成 MediaBox，救回被历史裁边吃掉的内容；本来没裁过会明确提示无需还原，旋转页保留原旋转角。
- `pdf-page-labels` 生成 `<文件名>-页码标签.pdf`：`--label-starts-at` 指定从第几页开始编号、`--label-start` 指定首个页码数字、`--label-style` 选 `decimal`/`roman`/`roman-upper`/`letter`/`letter-upper`、`--label-prefix` 加前缀（如 `A-`）；起始页之前的页面默认用 `--label-front roman` 编成 i、ii，也可设 `none` 不编号。这是阅读器显示的页码标签，不改页面上的文字。
- `pdf-link-report` 生成 `<文件名>-链接清单.csv`：导出书签、内部跳转、外部网址、打开文件、命名目标的来源页、目标页、页码标签、URI 和链接矩形，按 UTF-8 BOM 写，Excel 直接打开不乱码；没有任何链接时明确报错。
- `pdf-images` 生成 `<文件名>-图片/` 目录：按 xref 去重导出页面内嵌图片，文件名 `p03-img01.png`；`--image-min-size` 调最小边长像素（1–2000，默认 16，用于滤掉图标碎片），`--image-per-page` 改为每页一个子目录 `p03/`。
- `pdf-outline-shift` 生成 `<文件名>-书签校准.pdf`：把全部书签页码整体平移 `--toc-shift`（如 `-2`、`3`），配合已有删页/重排使用；平移后越界默认钳到首末页，加 `--toc-shift-drop` 则连同其子书签一起丢弃。
- `pdf-check` 生成 `<文件名>-体检报告.json`：列出页面尺寸是否混排、未嵌入字体、图片有效 DPI 低于 `--check-dpi`（30–600，默认 96）、无文字层（扫描页）、疑似空白页、旋转页；`ok` 为 `false` 表示存在需要处理的告警。标准 14 字体（Helvetica/Times/Courier 等）不嵌入属正常，不会误报。
- `pdf-redact` 生成 `<文件名>-涂黑.pdf`：`--redact-text` 填关键词（逗号或换行分隔，最多 50 个），命中区域连同文字一起从内容流删除（不是盖色块，复制粘贴也拿不到），`--redact-pages` 限定页码、`--redact-fill` 选 `black`/`white`/`gray` 覆盖底色；一页都没命中时明确报错、不产出文件。
- `pdf-forms-export` 生成 `<文件名>-表单值.csv`：导出每个 AcroForm 字段的页号、字段名、类型、当前值、备选值、是否必填/只读；不是表单 PDF 时明确报错。
- `pdf-clean-blank` 生成 `<文件名>-去空白页.pdf`：按 72 DPI 灰度渲染取最暗像素，整页都不低于 `--blank-threshold`（1–255，默认 250）就判定为空白并删除；没有空白页或全部空白时分别报错。
- `pdf-metadata-strip` 生成 `<文件名>-清元数据.pdf`：清空文档信息字典（标题/作者/主题/关键词/创建者/产出者）与 XMP，页面内容不动；本来没有元数据时明确报错。
- `pdf-outline-generate` 生成 `<文件名>-自动书签.pdf`：按字号识别标题——正文基准取「覆盖字符数最多的字号」，标题阈值 = 正文 × `--outline-ratio`（1.05–3.0，默认 1.2），字号越大层级越高，最多 `--outline-max-level` 级（1–4，默认 3）；在多数页面重复出现的文字（页眉页脚）自动剔除，首条书签固定为 1 级且层级只逐级加一（否则 PDF 目录树非法）。原文件已有书签时默认拒绝覆盖，确认重写要加 `--outline-overwrite`。
- `pdf-watermark-tile` 生成 `<文件名>-平铺水印.pdf`：整页斜向铺满半透明文字，隔行错位半格；`--tile-text` 为文字（≤100 字），`--tile-angle` 倾斜角 -90~90（默认 30），`--tile-size` 字号 8–72 pt（默认 28），`--tile-gap` 间距 20–300 pt（默认 90），`--tile-opacity` 不透明度 1–60（默认 12）。文字层照旧可搜索，只是多了一层水印文字；倾斜后复制英文时阅读器可能把整句拆成几段，中文样本不受影响。
- `pdf-annots-export` 生成 `<文件名>-批注.csv` 或 `<文件名>-批注.json`：导出每条批注的页号、类型（Text/Highlight/Underline/StrikeOut/Ink…）、作者、内容、修改时间与矩形；`--annots-format` 选 `csv`（默认，UTF-8 BOM，Excel 直接开）或 `json`（含 `count` 与 `annotations` 数组）。没有批注时明确报错。
- `pdf-annot-summary` 生成 `<文件名>-批注统计.json`：按类型、按作者（含每人各类型的明细）、按页面三个维度汇总批注数量，未署名的批注归到「（未署名）」，用于审校进度对账和“谁还没看”。没有批注时明确报错。
- `pdf-outline-number` 生成 `<文件名>-书签编号.pdf`：按层级生成 `1` / `1.1` / `1.1.1` 前缀，`--outline-number-sep` 换分隔符（默认 `.`，可填 `-`、`、`），`--outline-number-suffix` 控编号与标题之间（默认一个空格）。标题已带编号的书签默认原样保留（避免把“2026 年度报告”改坏），要整体重排加 `--outline-number-force`；已经全部编号的文件再跑会直接提示无需重排。没有书签时提示先用 `pdf-outline-generate` 或 `pdf-toc`。
- `pdf-text-find` 生成 `<文件名>-检索.csv` 或 `<文件名>-检索.json`：用 `--find-text` 给关键词（逗号分隔，最多 50 个），逐页记录命中页号与前后 `--find-context` 字（0–100，默认 30）的上下文；`--find-format` 选 `csv`（UTF-8 BOM）或 `json`（`total` / `keywords` / `hits`）。命中超过 5000 处会提示缩小范围，一处都没命中则报错不落盘。
- `pdf-compare` 生成 `<文件名>-对比报告.json`：第一份当原版、第二份当新版，逐页输出 `status`（`same` / `changed` / `added` / `removed`）、`pixel_diff_percent`（72 DPI 灰度渲染的像素差异，单像素留 8 级容差）、`text_changed` 与两侧字数，汇总里给出 `changed_pages` 便于脚本判断。`--compare-threshold` 定“改动”门槛（0.01–20，默认 0.5%）：文字改了、或文字没改但排版挪位超过阈值，都算改动。必须正好给两个 PDF。
- `pdf-forms-import` 生成 `<文件名>-表单回填.pdf`：吃 `pdf-forms-export` 导出的 CSV（表头需有「字段名」「当前值」，其余列忽略；UTF-8 BOM 与 GBK 都能读），按字段名把值写进 AcroForm，同名字段跨页全部写入；CSV 里多出的字段只跳过，一个都没命中才报错。加 `--flatten` 会把字段压平进页面（产物不再是表单），适合对外发版。
- `pdf-font-report` 生成 `<文件名>-字体清单.csv` 或 `.json`：逐页读字体字典，按字体聚合出类型、编码、是否嵌入、是否子集、页数与具体页。判断“嵌入”靠 `extract_font` 能否取到真实字体流，因此内置 CJK 字体（如 `china-s`）会如实显示“未嵌入”。`--font-format` 选 `csv`（UTF-8 BOM）或 `json`；纯图片扫描件没有文字层时明确报错。
- `pdf-attach-add` 生成 `<文件名>-加附件.pdf`：用 `--attach-files` 给要嵌入的文件（逗号分隔，最多 20 个），想改显示名写成 `名称=路径`，`--attach-desc` 给全部附件写一句描述；同名文件自动补 `-2`。单文件上限 50 MB、合计 200 MB。网页端则是多选文件：第一份当 PDF，其余作为附件一起提交。
- `pdf-bates-number` 生成 `<文件名>-卷宗编号.pdf`：固定位数连续编号，`--bates-prefix` / `--bates-suffix`（各 ≤20 字）、`--bates-start` 起始号、`--bates-digits` 位数 3–9（默认 6，即 `000123`）、`--bates-at` 位置（右下角默认）、`--bates-size` 字号 6–36。与页码互不影响，不动书签结构。
- `pdf-outline-export` 生成 `<文件名>-书签清单.csv` 或 `.json`：表头固定「层级 / 标题 / 页码」，UTF-8 BOM，Excel 双击不乱码；`--outline-format json` 给出 `{page_count, outline_count, items[]}`。产物可直接喂给回填工具。没有书签时明确报错，并提示先用 `pdf-outline-generate` 或 `pdf-toc`。
- `pdf-outline-import` 生成 `<文件名>-书签回填.pdf`：第一份是要写书签的 PDF、第二份是书签表（`.csv` / `.json` / `.txt`）。表头接受别名（层级/级别/level、标题/书签名/title、页码/页/page），UTF-8 BOM 优先、回退 GBK。校验条目 ≤2000、层级 1–6 且首条为 1 级、只能逐级加深、页码必须在 1..总页数；已有书签默认拒绝覆盖，加 `--outline-overwrite` 才替换。这里页码越界直接报错（表是给这份文件写的），要“页数不同也对齐”请用移植。
- `pdf-bookmark-copy` 生成 `<文件名>-书签移植.pdf`：第一份是目标 PDF、第二份是母版。母版没有书签时明确报错；页码越界夹到末页（`page > 总页数` → 末页，`< 1` → 首页），层级原样保留，适合“4 页母版 → 2 页节选”这类搬运。目标已有书签同样默认拒绝，加 `--outline-overwrite` 才覆盖。
- `pdf-rasterize` 生成 `<文件名>-纯图.pdf`：每页渲染成图片再装回 PDF，字体彻底不参与，适合“对方缺字体/打印店错版”的交付。`--raster-dpi` 72–600（默认 150，屏幕与普通打印够用，印刷再调到 300 以上）、`--raster-color` 取 `rgb`（默认）或 `gray`（灰度，省彩色打印成本）。纸张尺寸沿用原页、书签与元数据照搬；代价是文字不可复制、不可检索，需要保留文字层请不要用这支。
- `pdf-longimage` 生成 `<文件名>-长图.png`：把多页纵向拼成一张长图，适合公众号、聊天记录、手机阅读。`--long-dpi` 72–300（默认 120）、`--long-gap` 页间距 0–40 像素（默认 12）、`--long-max-height` 单张最大高度 2000–40000 像素（默认 20000）。超过上限自动切片，产物变成目录 `<文件名>-长图/01.png`、`02.png`；页宽不一致时统一到最宽页等比缩放，不裁切。
- `pdf-margin` 生成 `<文件名>-加边.pdf`：给每页四周加白边，页面变大、内容不缩放。`--margin-size` 四周边距 0–50 毫米（默认 10）、`--margin-gutter` 左侧额外装订边 0–50 毫米（默认 0）。文字层、链接、批注、书签全部保留；先裁边再加边只会加白，不会把裁掉的内容还原。
- `pdf-to-tiff` 生成 `<文件名>-多页.tiff`：把每页渲染成图片写进一个多页 TIFF，印厂、传真、档案系统通吃。`--tiff-dpi` 150–600（默认 300）、`--tiff-color` 取 `rgb`（默认）/ `gray` / `bw`（黑白二值，先按灰度阈值 160 再转二值，细笔画不容易糊）、`--tiff-compress` 取 `lzw` / `group4` / `none`（bw 默认 group4，其余默认 lzw，rgb 配 group4 直接报错）。可用 `--pages` 只导部分页；多页 TIFF 必须一次写盘，预计占用超过 900 MB 时拒绝执行并提示降精度或分批。
- `pdf-thumbnails` 生成 `<文件名>-缩略图.png`：每页缩略图拼成一张总览图，给客户过目、做纸质索引或钉在卷宗首页。`--thumb-cols` 每行列数 1–8（默认 4）、`--thumb-width` 单页宽度 80–600 像素（默认 220）、`--thumb-gap` 间距 4–40 像素（默认 12）。缩略图顶端对齐、右下角补齐留白，每格左上角标页序、外加一圈浅灰边框；总览画布超过 30000 像素或 2.5 亿像素时拒绝执行。
- `pdf-crop-marks` 生成 `<文件名>-裁切标记.pdf`：给印厂加出血与裁切线。`--marks-bleed` 出血 0–20 毫米（默认 3）、`--marks-length` 标记长度 0–20 毫米（默认 5，必须大于 0）、`--marks-offset` 标记与成品线的距离 0–20 毫米（默认 3）。页面四边各外扩「出血 + 距离 + 长度」，四角各画两条垂直于成品线的细线，原有 CropBox 一并外扩。
- `pdf-signature` 生成目录 `<文件名>-折手/`：按印张（折手）把整本书拆成若干份，每份正好一个印张。`--signature-size` 每帖页数 4–64 且必须是 4 的倍数（默认 16，一张全张纸最多折出 4 的倍数页），`--signature-pad` 取 `none`（默认，末帖页数不足就照实输出）或 `blank`（用空白页补满整帖，方便直接上机）。产物命名 `01-p0001-0016.pdf`，帖序与页码范围一眼可见。
- `pdf-bleed-add` 生成 `<文件名>-出血.pdf`：给印前加出血，并把原纸面登记为成品线。`--bleed-size` 四边出血 0.1–20 毫米（默认 3）。实现上把原 `MediaBox` 写成 `TrimBox`（成品线），`BleedBox` 与 `MediaBox` 一起四边外扩——印厂与 PDF/X 流程靠这两个盒子判断下刀位置；文字层、链接、书签全保留。与 `pdf-margin` 的区别：那个是“给我留白”，这个是“告诉印厂出血区在哪”。
- `pdf-fold-marks` 生成 `<文件名>-折页标记.pdf`：画折页压痕线。`--fold-cols` 纵向折数 0–8（默认 2）、`--fold-rows` 横向折数 0–8（默认 1）、`--fold-length` 标记长度 2–20 毫米（默认 5）、`--fold-style` 取 `ticks`（默认，只在页边画短线，不压正文）或 `lines`（整页灰色虚线）。折数按等分计算，两个折数都为 0 时报错。
- `pdf-registration-marks` 生成 `<文件名>-套准标记.pdf`：给印厂加套准与色标。`--reg-offset` 成品线到标记的距离 0.1–30 毫米（默认 5）、`--reg-length` 十字与圆标尺寸 0.1–30 毫米（默认 6）、`--reg-bars` 取 `cmyk`（默认，下边画 8 段 100%/50% 色标条）或 `none`。四角各画十字加圆标，纸面按「距离 + 标记」四边外扩，色标条放不下时自动省略。
- `pdf-print-check` 生成 `<文件名>-印前体检.json`：上机前自检。`--pc-dpi` 图像最低精度 72–1200（默认 300）、`--pc-bleed` 要求的最小出血 0–20 毫米（默认 3，填 0 表示不要求出血）。逐页给出尺寸、成品毫米、出血、最低图像精度、色彩空间、缺失字体，并汇总 `no_bleed` / `small_bleed` / `low_dpi` / `image_rgb` / `font_not_embedded` / `mixed_size` / `odd_pages` 等问题码——是“体检报告”，不改文件。
- `pdf-color-report` 生成 `<文件名>-颜色清单.csv`（或 `.json`）：统计填充、描边、文字、图像用到的颜色与出现次数。`--color-format` 取 `csv`（默认，UTF-8 BOM，Excel 直接打开）或 `json`。CSV 表头为「类型 / 颜色 / 出现次数 / 页数 / 页码」，页码超过 30 页时折叠为“…等 N 页”。
- `pdf-tile-poster` 生成 `<文件名>-分块打印.pdf`：把大幅面海报按家用/办公纸面切成多块，每块一页，打印后拼贴回原大。`--tile-paper` 每块纸张 `a3 / a4 / a5 / letter`（默认 a4，按“块数最少”自动选纸向）、`--tile-overlap` 相邻块重叠 0–20 毫米（默认 5，拼贴对位用）、`--tile-marks` 对位标记 `cross`（默认四角十字）/ `number`（另写 `R2C1 3x3` 行列号）/ `none`。页面比纸面小时按短边等比放大到纸面，绝不缩小（要缩小用 `pdf-resize`）。块数超过 400 直接拒绝，提示换更大的纸张。
- `pdf-tile-guide` 生成 `<文件名>-拼贴示意.png`：拼贴用的示意网格图。`--guide-paper` 每块纸张（默认 a4）、`--guide-overlap` 重叠（默认 5）、`--guide-width` 每块宽度 80–600 像素（默认 220）。图上标出几行几列、每块 `R1C1` 编号与顺序号、重叠位置，底部写着「打印选 100% 实际大小，不要选适应页面」——这条提醒比参数更容易出错。
- `pdf-bleed-mirror` 生成 `<文件名>-镜像出血.pdf`：把边缘内容镜像填进出血区，比留白更接近印厂实际工艺（底色/图片铺到边的稿子不会出现白边）。`--mirror-size` 出血 0.1–20 毫米（默认 3）、`--mirror-dpi` 边缘条带精度 150–600（默认 300）。原纸面写进 `TrimBox`，`BleedBox` 与 `MediaBox` 外扩；正文保持矢量可搜，只有出血区是镜像位图。
- `pdf-binding-marks` 生成 `<文件名>-装订标记.pdf`：给印后工序照着压线、打孔。`--bind-side` 装订边 `left / right / top`（默认 left）、`--bind-margin` 订口线距纸边 2–50 毫米（默认 10）、`--bind-holes` 钻孔数 0–10（默认 0，只画线）、`--bind-hole-gap` 孔距 10–200 毫米（默认 60）、`--bind-hole-size` 孔径 2–12 毫米（默认 6）、`--bind-line` 是否画虚线订口线 `on / off`。孔心取 `max(订口距离 ÷ 2, 半径 + 2 毫米)`，放不下的孔位自动跳过，绝不画到纸外。
- `pdf-gutter-add` 生成 `<文件名>-加订口.pdf`：给装订侧补白边，纸面单向外扩、内容不缩放。`--gutter-side` 取 `left / right / top / bottom`（默认 left）、`--gutter-size` 订口宽度 0.1–50 毫米（默认 3）。原纸面写进 `TrimBox`，`CropBox` 一起外扩；加在上边/下边时按 PDF 原生 y 轴抬 `y1` / 降 `y0`，内容才真的相对纸面平移。
- `pdf-spine` 生成 `<文件名>-书脊.pdf`：一条可直接交给印厂的书脊条。`--spine-pages` 总页数（留空取本文件页数）、`--spine-paper` 纸张克重 50–250（默认 80）、`--spine-thickness` 直接指定厚度 1–60 毫米（给了就跳过克重推算）、`--spine-text` 书脊文字（最多 80 字）、`--spine-bleed` 出血 0–10 毫米（默认 3）、`--spine-marks` 四角裁切十字 `on / off`。厚度按「页数 ÷ 2 × 克重 × 0.00125」估算（80g 胶版纸约 0.1 毫米/张），推算超出 1–60 毫米会提示直接指定厚度。中文字脊逐字正立、自上而下并水平居中，纯西文按顺时针 90° 竖排。
- 多跳路由优先直连，默认最多 3 跳（CLI `--max-hops`、配置 `max_hops` 可调 1–8）；目标不可达时会区分「同格式无需转换」「伪目标缺参数」「路径超过跳数上限（给出实际路径与中转格式）」和「完全没有可用路径」，不再只报一句“不支持”。
- docx → PDF 会先确认是有效 Word 文档（OOXML 包内存在 `word/document.xml`），损坏文件给出可读中文原因且不产出空文件；转换在工程 `.runtime/temp` 下进行，完成后清理临时目录；LibreOffice 用户配置固定写入 `.runtime/lo_profile`（不污染系统用户目录），并发调用自动排队互斥。
- 引擎定位顺序：环境变量 `SOFFICE_PATH` → 工程 `tools/libreoffice/` → 系统 PATH（macOS 另查 `/Applications/LibreOffice.app`）。Windows 优先用 `soffice.com` 而不是 `soffice.exe`：前者会等转换真正结束，后者只拉起后台进程就返回，容易让程序误判“已完成”却找不到 PDF。未找到时错误提示会给出配置方法。
- Linux x86-64：设置页可直接下载安装（`dpkg-deb` 解官方 deb 打包，免 root），也可 `sudo apt install libreoffice-writer`；macOS：`brew install --cask libreoffice`。任何平台找到装好的 `tools/libreoffice/` 后都会先用 `soffice --version` 自检一次。

### 数据表格转换

支持十二种格式读取；CSV / TSV / JSON / JSONL / XLSX / XLS / ODS / Avro 可读写，Parquet / ORC 在安装可选 PyArrow 后可读写，DBF / SQLite 作为只读源可转到这些目标，也可导出为 Markdown 表格：

| 格式 | 读 | 写 | 说明 |
| --- | --- | --- | --- |
| CSV | ✓ | ✓ | 自动识别逗号/分号/制表符/竖线分隔；GBK/Big5/UTF-8/UTF-16 编码自动探测 |
| TSV | ✓ | ✓ | 制表符分隔 |
| JSON | ✓ | ✓ | 对象数组（列取所有对象键的并集）、二维数组、键值对象均可读入 |
| JSONL | ✓ | ✓ | 每行一个 JSON（`.ndjson` 同样识别为 JSONL） |
| XLSX | ✓ | ✓ | 默认读活动工作表，可在 CLI 用 `--sheet` 指定；写出带表头配色、冻结首行、筛选、列宽自适应；1.53.0 起读入保留公式原文与每格数字格式，`xlsx → xlsx`（重存）原样带回公式与格式，`xlsx → xls` 保住数字格式、公式落成结果值；1.54.0 起读入保留合并单元格，`xlsx → xlsx` 默认整簿重存（多工作表一起带走），带 `--sheet` 只留一张，`xlsx → xls` 也搬合并区；1.55.0 起 `xlsx → xls` 同样默认整簿（全部工作表一起带走），表名超 31 字符会截断、重名加 `_2` |
| XLS | ✓ | ✓ | 旧版 Excel 97-2003 二进制；读取数字、布尔、日期与公式缓存值，可指定工作表；写出为 BIFF8，1.55.0 起支持整簿多工作表（带 `--sheet` 时只写一张） |
| ODS | ✓ | ✓ | OpenDocument 表格；直接解析/生成 content.xml，保留数字/布尔/日期、内联空格与换行，可指定工作表；1.55.0 起写出多张 `table`、合并区（锚点 + `covered-table-cell`）与 `number:` 数字/百分比/日期样式，读入也认合并区 |
| Avro | ✓ | ✓ | Avro Object Container File（`.avro`，`Obj\x01` 魔数）；纯标准库读写，支持 null/deflate/bzip2/xz 压缩；中文列名存在自定义 `label` 里，嵌套结构转 JSON 文本；snappy 明确报错 |
| Parquet | ✓ | ✓ | 列式表格（`.parquet` / `.pq`，头尾 `PAR1`）；需可选 PyArrow，写 snappy；整数/浮点/布尔/日期/时间/Decimal 保持类型，嵌套 list/struct 转 JSON 文本 |
| ORC | ✓ | ✓ | 列式表格（`.orc`，头 `ORC`）；需可选 PyArrow，写默认压缩；类型处理与 Parquet 一致；ORC 魔数只有 3 字节，识别时配合扩展名 |
| DBF | ✓ | — | dBASE / FoxPro 单表数据库（.dbf）；纯标准库解析，按语言驱动识别 cp936/cp932/cp950 等编码，保留字符/数字/逻辑/日期/时间戳，跳过删除标记记录 |
| SQLite | ✓ | — | `.sqlite` / `.sqlite3` / `.db`；标准库只读打开，默认第一张表，可用 `--sheet` 指定表名；支持整数/浮点/文本/NULL，BLOB 转 `[BLOB N 字节]` 占位 |

网页/桌面版：拖入表格文件，选择目标格式即可（如 `.csv` → `xlsx` / `json` / `tsv` / `avro` / `parquet`，或选 `Markdown` 导出管道表格；`.xls` / `.ods` / `.dbf` / `.sqlite` / `.avro` / `.parquet` / `.orc` 同样可转 `xlsx` / `csv` / `json`；SQLite 可在「数据表」里填表名，留空用第一张表）。Parquet / ORC 目标只在 PyArrow 就位时出现，未安装时不会给一个点了才报错的按钮。

命令行：

```
# CSV → Excel
.venv\Scripts\python.exe src\interfaces\cli.py convert 名单.csv xlsx
# Excel → JSON（指定工作表）
.venv\Scripts\python.exe src\interfaces\cli.py convert 报表.xlsx json --sheet 明细
# 旧版 XLS / ODS / DBF / SQLite → XLSX 或 JSON
.venv\Scripts\python.exe src\interfaces\cli.py convert 旧报表.xls xlsx
.venv\Scripts\python.exe src\interfaces\cli.py convert 报表.ods json --sheet 明细
.venv\Scripts\python.exe src\interfaces\cli.py convert 台账.dbf csv
.venv\Scripts\python.exe src\interfaces\cli.py convert 台账.db json --sheet 人员
# 表格 → Avro / Avro → JSON
.venv\Scripts\python.exe src\interfaces\cli.py convert 名单.csv avro
.venv\Scripts\python.exe src\interfaces\cli.py convert 数据.avro json
# 表格 → Parquet / ORC（需可选 PyArrow）
.venv\Scripts\python.exe src\interfaces\cli.py convert 名单.csv parquet
.venv\Scripts\python.exe src\interfaces\cli.py convert 数据.parquet orc
# JSON → CSV / JSONL
.venv\Scripts\python.exe src\interfaces\cli.py convert 数据.json csv
# TSV → CSV
.venv\Scripts\python.exe src\interfaces\cli.py convert 导出.tsv csv
# 表格 → Markdown（首行作表头，可直接贴进文档/喂给模型）
.venv\Scripts\python.exe src\interfaces\cli.py convert 名单.csv md
# 表格 → 单文件 HTML（表头/单元格转义，带基础样式）
.venv\Scripts\python.exe src\interfaces\cli.py convert 名单.xlsx html
```

细节：CSV/TSV 输出带 UTF-8 BOM，Windows Excel 双击打开中文不乱码；纯数字文本转数字时保留 `0012` 这类前导零编号；嵌套对象/数组序列化为 JSON 文本写入单元格；写入 xlsx 时以 `=` 开头的文本强制按字符串保存，防止公式注入；Markdown 输出首行作表头，单元格里的 `|` 转义为 `\|`、换行转 `<br>`；空文件、坏 JSON、坏 JSONL（含出错行号）、不存在的工作表都给出中文原因。XLS 可读可写（写 BIFF8），ODS 直接解析/生成 XML，均不依赖 LibreOffice；ODS 合并单元格的覆盖区域按空值处理，超宽重复空列会被裁掉。DBF 只读：按第 29 字节语言驱动解码文本（0x7A → cp936、0x7B → cp932、0x78 → cp950 等），支持字符 C、数字 N/F/O、逻辑 L、日期 D、整数 I/+、双精度 B、货币 Y、时间戳 T/@；带 `*` 删除标记的记录会跳过，备注字段 M 与二进制字段 G/P 只留占位（不读取 .dbt/.fpt 正文），破损表头或记录截断给出中文原因。SQLite 只读：以 `mode=ro` 打开，不会创建或修改数据库；默认第一张用户表，`--sheet`（Web 为「数据表」输入框）可指定表名，表名不存在会列出可选表；整数/浮点/文本/NULL 保持原类型，BLOB 转 `[BLOB N 字节]`，不展开二进制内容；库中没有用户表或文件损坏时给中文原因。Avro 用纯标准库实现：读时解析 `avro.schema`，支持 record/enum/array/map/union/fixed 与 null/deflate/bzip2/xz；写时按整列推断类型（布尔、整数、长整数、双精度、字节、字符串），字段统一为可空 union，非法 Avro 字段名自动合法化并用 `label` 保留原中文列名；snappy / zstandard 压缩与顶层非 record 的 schema 会明确提示，不假装成功。Parquet / ORC 走可选 PyArrow：写时按整列推断 bool / int64 / double / decimal128 / date32 / timestamp(us) / time64 / binary / string，超过 int64 的整数退为文本；读时保留标量类型，把 list/struct/map 转 JSON 文本，非有限浮点写为 `NaN` / `Infinity` 文本，bytes 能按 UTF-8 解码则按文本、否则占位；坏文件给“无法读取 Parquet/ORC”中文原因。PyArrow 未安装时目标列表自动隐藏，CLI 直接给出安装命令。

HTML / Markdown 里的表格也能反向导入 XLSX：取第一张 `<table>`，`colspan` / `rowspan` 展开成交错网格，`<br>` 转单元格内换行，首行作表头；Markdown 表格先渲染成 HTML 再复用同一解析器。表格也能直接写出单文件 HTML（不再走 CSV 多跳），表头与单元格全部转义，带基础边框/斑马纹样式。页面里没有表格时直接给中文原因，不产出空表。

### 字体互转

字体只做「换容器」，不重建轮廓——同一份字形数据换个包装，形状一个点都不动：

| 源轮廓 | 可写目标 | 说明 |
| --- | --- | --- |
| TrueType（glyf） | TTF / WOFF / WOFF2 | 裸 sfnt（`00 01 00 00`）与两种 Web 压缩容器 |
| PostScript（CFF） | OTF / WOFF / WOFF2 | `OTTO` 版本号保持，charstring 原样搬 |
| 字体集合（TTC） | 以上任一 | 只作读入源，取第 0 份字体 |

```
# TTF → WOFF2（网页字体）
.venv\Scripts\python.exe src\interfaces\cli.py convert 思源黑体.ttf woff2
# OTF → TTF 会被拒绝：它会重建曲线、改变字形，报错里会写清该改用哪种源
```

跨轮廓（`ttf ↔ otf`）报的是能照着改的话：「这份字体是 TrueType（glyf） 轮廓，只能转成 ttf、woff、woff2；转 otf 需要重建轮廓曲线，本版不做（会改变字形细节）。需要另一种轮廓时请改用 otf 源，或用专业字体工具另行转换。」WOFF2 依赖 brotli 压缩库（已内置），大字体压缩较慢——Noto Sans SC 这种三万字形的，约 30 秒。字体集合 `.ttc` 只读第一份，不做集合拆分输出。

### 结构化配置转换

JSON 作为中间格式，可与常见配置文件互转：

| 格式 | 读 | 写 | 约定 |
| --- | --- | --- | --- |
| YAML | ✓ | ✓ | `.yaml` / `.yml`；保留对象、数组、布尔、数字与中文 |
| TOML | ✓ | ✓ | 读用标准库 `tomllib`（Python 3.11+），写为自实现，支持表、表数组与标量数组 |
| INI / cfg | ✓ | ✓ | `configparser` 读写；`.cfg` 读入后按 INI 处理，输出统一用 `.ini`；没有节名的顶层标量落到 `[main]`，回读时自动摊平 |
| properties | ✓ | ✓ | 点号路径展开为嵌套对象（`a.b=1` → `{"a":{"b":1}}`）；JSON 数组按原样写成值，回读时还原 |
| XML | ✓ | ✓ | `@属性名` 表示属性、`#text` 表示文本；同名子元素聚成数组；JSON → XML 自动加 `<root>` 包装 |

命令行示例：

```
# YAML → JSON
.venv\Scripts\python.exe src\interfaces\cli.py convert 配置.yaml json
# JSON → TOML / INI / properties / XML
.venv\Scripts\python.exe src\interfaces\cli.py convert 配置.json toml
```

边界：YAML 只做安全加载（不执行任意对象标签）；TOML 写出不保留注释；INI 不支持嵌套节，嵌套结构请走 YAML/JSON；XML 属性顺序仍不保留（注释保留在 `$comments`、整段 CDATA 写回仍是 CDATA，但注释只能还原到「宿主元素第一个子节点之前」，混排 CDATA 退回普通转义），单元素数组回读会退化为标量（写 `array="true"` 可逆），含 DTD / 实体声明的文件直接拒绝解析；二进制或超大配置文件不做流式解析。

## 快速开始（macOS / Linux）

1. 终端进入项目目录，运行 `bash install.sh`（自动找 `python3`、建 `.venv`、装齐依赖并验证；也可用 `PYTHON=python3.12 bash install.sh` 指定版本）。
2. 三种用法任选：
   - **网页版**：`bash 启动-网页版.sh`。同样先就绪再开浏览器，端口被占用时自动顺延（`--port` 可指定起始端口，`--no-browser` 只起服务不弹窗）。
   - **桌面版**：`bash 启动-桌面版.sh`，弹出原生窗口。
   - **命令行**：
     ```
     .venv/bin/python src/interfaces/cli.py convert 图片.jpg webp -q 85
     .venv/bin/python src/interfaces/cli.py targets 图片.jpg
     ```
   - 想要双击运行：先 `chmod +x install.sh 启动-网页版.sh 启动-桌面版.sh`。

> Linux 桌面版依赖系统 WebKit（pywebview 用），若启动失败按 install.sh 结尾提示安装 `libwebkit2gtk-4.1-0` 等系统包；网页版与命令行无此要求。macOS 用系统自带 WebKit，无需额外安装。requirements.txt 为三平台通用，Pillow / PyMuPDF / opencv 等均有预编译 wheel。
>
> RAR 解压：Windows 已内置 `tools/unrar/UnRAR.exe`；macOS 可 `brew install unar`，Ubuntu/Debian 可 `sudo apt install unrar`（或安装 `unar`），也可以把对应平台的 `unrar` 可执行文件放进 `tools/unrar/`，或用环境变量 `UNRAR_PATH` 指定路径。ZIP / 7Z / TAR 系列解压无需任何外部工具。
>
> docx → PDF：Windows 与 Linux(x86-64) 都不内置 LibreOffice，第一次使用前到「设置 → 引擎状态」点「下载安装」——Windows 下官方 26.8.3 MSI（约 359MB），Linux 下官方 deb 打包（约 211MB，免 root）；两者都校验 SHA-256、装完真跑一次自检；也可手动放到 `tools/libreoffice/`。macOS 可 `brew install --cask libreoffice`，或设置 `SOFFICE_PATH` 指向 `soffice` 可执行文件。PDF → docx 不依赖 LibreOffice。

## 当前支持

| 域 | 支持 | 状态 |
| --- | --- | --- |
| 图片 | JPG / PNG / WebP / GIF / TIFF / BMP / HEIC / AVIF / TGA / PPM / PGM / PCX / JP2 / JPEG XL / HDR / EXR / DDS 互转，PSD 只读与分层导出；同格式可重新压缩/缩放；可输出多尺寸 ICO 图标；质量可调；按长边批量缩放（等比、小图不放大、动图逐帧）；多张图片合成一个 PDF；动图 GIF ↔ WebP 保留全部帧；手机竖拍照按 EXIF 方向转正；HDR / EXR 读写时按线性光处理，读入自动曝光 + 高光软肩压回 sRGB，EXR 保留透明通道 | 已可用（HEIC / AVIF 依赖 pillow-heif；JPEG XL 依赖可选 pillow-jxl-plugin，未装时目标自动隐藏；EXR 依赖 OpenEXR（Python 3.11+），HDR 依赖 OpenCV，均随主包；PSD 分层导出依赖 psd-tools，每层 PNG + layers.json + preview.png） |
| 音视频 | MP4 / MKV / WebM / MOV / AVI / WMV / FLV / TS / MPG / MPEG / 3GP / M4V / OGV / VOB / ASF / MXF / M2TS / 3G2 互转；音频含 MP3 / WAV / FLAC / M4A / AAC / OGG / Opus / WMA / AIFF / MKA / AMR / AC3 / EAC3 / DTS / WV，APE / DSF 只读源，另有 ALAC 无损输出（`.m4a` 封装）；同容器/同格式可重新编码；视频转 GIF / 动图 WebP；按时间点抽取单帧 PNG、均匀抽取 PNG 序列（`frames`）、缩略图拼版（`storyboard`）；提取音轨；四套编码预设；多音轨与字幕保留；字幕烧录进画面（SRT/VTT/ASS/SSA）；音频响度标准化（-16 LUFS）；音频淡入淡出；音量增益与峰值限制；按起止秒截取片段 | 已可用（MKV 字幕原样保留，MP4/MOV 文本字幕转 mov_text，WebM 不带字幕；烧录需重新编码并移除字幕轨；GIF/WebP 为 480px/12fps 无声；抽帧为原分辨率 PNG；序列帧默认 12 帧、拼版每行默认 4 帧且缩略图宽 320；MXF 固定 25fps + 48kHz） |
| 文档 | PDF ↔ docx 双向：PDF → docx（pdf2docx，按 PDF 书签回填 Heading 1–6 标题样式）、docx → PDF（LibreOffice 无头模式）；PDF 每页拆分 / 每页转 PNG / 按页码提取 / 删页 / 页面重排 / 插入页面 / 解密 / 裁剪 / 文字水印 / 提取内嵌图片 / 整页旋转 / 无损压缩；多份 PDF 合并；PPT/PPTX/ODP 逐页转 PNG/JPG（先进 PDF 再 150 DPI 渲染，输出 `<stem>-幻灯片/`）；PDF、docx 提取纯文本 TXT（扫描件提示 OCR）；docx 转 Markdown / 单文件 HTML（样式与图片内联）；PDF 经 docx 中转导出 Markdown（多跳路由）；PDF → PPTX（每页一页幻灯片，页面图像保真）、PDF → 可编辑 PPTX（文字层还原为文本框，带线表格还原为真表格）、PDF → XLSX（识别页面表格，逐表写工作表）、PDF → EPUB（复用 HTML 还原，图片单独打包）；EPUB → HTML/Markdown/TXT/PDF/docx（按 spine 合并章节，图片/CSS 内联） | 已可用（中文/表格排版还原，损坏文件拦截、失败不残留；PPT 逐页转图依赖 LibreOffice + PyMuPDF，docx → HTML 依赖 LibreOffice；PDF→XLSX 只导出可识别表格，扫描件需先 OCR；PDF→PPTX 为页面图像、不是可编辑文本框（要能改字选「可编辑 PPTX」，扫描件需先走 PDF OCR）；可编辑 PPTX 还原文字、带线表格、位图与矢量图形（矢量路径以贴图还原、像素不可改；无框线表格仍退回文本框，行距按 1.0 近似）；EPUB→PDF/docx 依赖 LibreOffice） |
| 文本 | Markdown → HTML / TXT；HTML → Markdown / TXT；TXT → Markdown；Markdown 经 HTML 多跳转 PDF/docx；HTML/TXT/RTF/ODT → docx | 已可用（纯 Python 做文本互转，docx/pdf 依赖 LibreOffice） |
| 数据 | CSV / TSV / JSON / JSONL / XLSX / XLS / ODS / Avro 双向，Parquet / ORC 双向往返（可选 PyArrow），DBF / SQLite 只读；也可导出 Markdown 表格；HTML / Markdown 中的表格可导入 XLSX；编码探测、表头样式、多工作表 | 已可用（openpyxl + xlrd + xlwt；XLS 写 BIFF8，ODS 直接生成 content.xml，DBF/SQLite/Avro 纯标准库；Parquet/ORC 按需装 PyArrow；Markdown 表格先渲染为 HTML 再复用解析器） |
| 配置 | JSON ↔ YAML / TOML / INI / properties / XML（`.yml` / `.cfg` 作为读入别名）；嵌套对象、数组、类型与中文往返 | 已可用（YAML 用 PyYAML，TOML 读用标准库、写为自实现，XML 用 `@attr` / `#text` 约定，拒绝 DTD/实体声明） |
| 字幕 | SRT / WebVTT / ASS / TTML / SBV / SAMI / LRC 七种互转；SSA 归一到 ASS，DFXP 归一到 TTML，SMI 归一到 SAMI；TTML 支持 `begin/end`、`begin/dur` 与秒/毫秒单位，LRC 支持多时间标签与 `[offset:]` | 已可用（ASS↔VTT↔TTML 之间保留粗体/斜体/下划线与颜色，位置用 `\an1-9` ↔ `tts:textAlign`+`tts:displayAlign` 互换；SRT 没有颜色表达，SAMI/SBV/LRC 仍只保文本；坏时间轴、空字幕给中文原因） |
| 压缩 | ZIP / 7Z / TAR / TAR.GZ / TAR.XZ / TAR.BZ2 / TAR.ZST 压缩与解压；单文件 GZ / XZ / BZ2 / ZST / BR / LZ4 压缩与解压；RAR 只读解压；加密 ZIP/7Z 创建；加密包密码（ZIP ZipCrypto/AES、7Z、RAR） | 已可用（ZST 依赖 Python 3.14+ 标准库，旧版本执行时给中文提示；BR 用 Brotli，LZ4 用 lz4.frame；流式解压边写边限体积，跨平台中文名互通、Zip Slip/路径穿越防护、Mac 元数据剥离、失败不残留） |

## 设计

架构与设计模式见 `docs/架构设计.md`；想知道"到底能转什么"，看 `docs/能力矩阵.md`——它由 `scripts/gen_capabilities.py` 从代码自动导出（111 种输入、79 个工具操作、11 个转换器），改格式后跑 `--check` 就能发现文档与代码是否脱节。格式缺口与不做的项见 `docs/格式转换缺口与路线图.md`。

四层架构：入口层 / 应用服务层 / 领域层 / 基础设施层，依赖倒置。领域层纯业务规则，不 import 第三方库。七个设计模式各有明确痛点，不堆砌。

## 测试

脚本式套件需要开发依赖（含 `python-pptx`，用于生成真实 PPTX 样本）：

```
.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

```
# 统一入口（推荐）：冒烟 + 三十三套真实引擎测试
.venv\Scripts\python.exe -m pytest

# 只跑快的
.venv\Scripts\python.exe -m pytest tests\test_smoke.py

# 逐套单跑
.venv\Scripts\python.exe tests\test_e2e.py       # 主干端到端、HEIC/AVIF、合成 PDF、长边缩放、ICO（87 项）
.venv\Scripts\python.exe tests\test_media.py     # 音视频域含多轨字幕、GIF/WebP、响度、淡入淡出、增益/限幅、截取与新容器/音频（155 项）
.venv\Scripts\python.exe tests\test_dsd_ape.py   # APE / DSF 只读源：DSF 魔数/目标、转 WAV/FLAC/ALAC/MP3/M4A、88.2/48kHz、坏文件、APE 识别与可选实体解码（25 项）
.venv\Scripts\python.exe tests\test_video_frame.py # 视频抽帧：目标列表、默认/指定/HH:MM:SS、不同画面、越界与非法时间、无残留，均匀序列与拼版（31 项）
.venv\Scripts\python.exe tests\test_subtitle_burn.py # 字幕烧录：文件校验、路径转义、SRT/VTT/ASS、画面出现字幕像素、无字幕轨、音频/fastcopy 拒绝、截取组合（23 项）
.venv\Scripts\python.exe tests\test_data.py      # 数据表格域（68 项，含 xlsx 重存保公式）
.venv\Scripts\python.exe tests\test_table_style.py # 表格公式与数字格式：两遍读入、重存保公式保格式、xls 保格式、csv 不漏公式字面量（30 项）
.venv\Scripts\python.exe tests\test_pdf_docx_fidelity.py # PDF→DOCX：带线与无边框表格、图片进包、大纲回填标题、扫描页不造假表格、坏 PDF 可读失败（20 项）
.venv\Scripts\python.exe tests\test_xlsx_merge.py # XLSX 合并单元格与多工作表：合并映射、指定工作表、整簿重存保合并保公式、xls 写合并、csv 降级（31 项）
.venv\Scripts\python.exe tests\test_docx_toc.py # DOCX 目录域：三种域写法、级别范围、标题收集、静态目录渲染、端到端页码（31 项）
.venv\Scripts\python.exe tests\test_archive_volumes.py # 分卷自检：卷数卷大小、命名连续、缺卷错误码、不足一卷不分卷、单卷可解、7Z 同链路（23 项）
.venv\Scripts\python.exe tests\test_data_formats.py # XLS/ODS 读取、工作表、类型、坏文件（29 项）
.venv\Scripts\python.exe tests\test_dbf.py        # DBF 魔数/改扩展名识别、cp936 中文、C/N/L/D/I/B/Y/T 类型、删除记录、CSV/JSON/XLSX、坏文件（21 项）
.venv\Scripts\python.exe tests\test_sqlite.py     # SQLite 魔数/改扩展名识别、目标、单表/多表、sheet 指定、BLOB/NULL、空库与坏文件（19 项）
.venv\Scripts\python.exe tests\test_avro.py       # Avro 魔数/改扩展名、双向读写、中文列名、空表、deflate/null、嵌套类型、snappy/截断/坏魔数、服务链路（24 项）
.venv\Scripts\python.exe tests\test_columnar.py   # Parquet/ORC 魔数与目标、类型往返、Decimal/日期、嵌套转文本、坏文件、缺 PyArrow 提示（30 项；未装引擎时 SKIP）
.venv\Scripts\python.exe tests\test_jxl.py        # JPEG XL 目标/引擎状态、PNG↔JXL、长边缩放、坏文件、容器魔数（18 项；未装插件时 SKIP）
.venv\Scripts\python.exe tests\test_hdr.py        # HDR/EXR 目标、PNG↔EXR/HDR、透明通道、长边缩放、同格式复制、多图 PDF、坏文件、魔数（39 项）
.venv\Scripts\python.exe tests\test_text.py      # Markdown/HTML/TXT 互转与 md→docx/pdf 路由（31 项）
.venv\Scripts\python.exe tests\test_image_formats.py # TGA/PPM/PGM/PCX/JP2/DDS/PSD 探测、往返与坏文件（40 项）
.venv\Scripts\python.exe tests\test_psd_layers.py # PSD 分层导出：每层 PNG、透明度/bbox、layers.json、preview、坏文件清理（19 项）
.venv\Scripts\python.exe tests\test_structured.py # JSON ↔ YAML/TOML/INI/properties/XML、HTML/Markdown 表格 ↔ XLSX/HTML、rowspan/colspan/嵌套表（85 项）；Web 248 项
.venv\Scripts\python.exe tests\test_archive_modern.py # ZST / TAR.ZST / BR / LZ4 压缩解压、中文名、空文件、损坏包、目录与改名识别（54 项）
.venv\Scripts\python.exe tests\test_subtitle.py # SRT/VTT/ASS/TTML/SBV/SAMI/LRC 互转、单位换算、编码与坏时间轴（43 项）
.venv\Scripts\python.exe tests\test_slides.py    # PPTX/ODP 逐页 PNG/JPG、页码命名、签名与 PDF 渲染分支（15 项）
.venv\Scripts\python.exe tests\test_pdf_edit.py # PDF 删页/重排/插入/解密/裁剪/水印、docx → 单文件 HTML（69 项）
.venv\Scripts\python.exe tests\test_pdf_exports.py # PDF → PPTX/XLSX/EPUB、表格识别、EPUB 结构与改名识别（27 项）
.venv\Scripts\python.exe -m pytest tests\test_pdf_pptx_editable.py # 可编辑 PPTX：文字/字号/颜色还原、带线表格还原成真表格、纯文字页不长表、纯图失败、混合页回退图片、加密拒绝、五处注册一致（8 项）
.venv\Scripts\python.exe -m pytest tests\test_pdf_pptx_shapes.py # 可编辑 PPTX 的图形：位图字节原样、填充矩形是可改色形状、曲线退化为 PNG 贴图、层序、表格线不生贴图（8 项）
.venv\Scripts\python.exe -m pytest tests\test_structured_comments.py # XML 注释与 CDATA：$comments 读写、位置粒度、-- 净化、跨 JSON 两跳的 CDATA（13 项）
.venv\Scripts\python.exe -m pytest tests\test_ttml_style.py # TTML 样式：颜色三种写法、位置九宫格、往返稳定、跨 SRT/VTT/ASS 不泄漏标签（27 项）
.venv\Scripts\python.exe -m pytest tests\test_pdf_reading_order.py # 多栏阅读顺序：栏缝检测、通栏切带、单栏返回 None、不丢内容、双栏 TXT 顺序、双栏 PPTX 不合并两栏、双栏不许变表格（10 项）
.venv\Scripts\python.exe -m pytest tests\test_cli_option.py # 命令行透传：--option 字面量还原、开关真进产物、缺 = 报错（7 项）
.venv\Scripts\python.exe -m pytest tests\test_structured_nested.py # 结构化嵌套：多文档 YAML、XML 命名空间往返、未声明前缀报错、单元素数组两种模式（12 项）
.venv\Scripts\python.exe -m pytest tests\test_subtitle_style.py # 字幕样式：ASS 基线样式与行内覆盖、VTT STYLE 与 cue settings、回写 ASS 覆盖标签、SRT 的 `{\anN}` 读成对齐不作正文（12 项）
.venv\Scripts\python.exe -m pytest tests\test_render_and_pdf.py # 直连渲染：无 LibreOffice 时 SVG 出图、dpi、坏 SVG 报错、CSV/JSON 直出 PDF 与分页（8 项）
.venv\Scripts\python.exe tests\test_epub_input.py # EPUB 输入：章节合并、图片/CSS 内联、链接重写、转 HTML/MD/TXT/PDF/docx（27 项）
.venv\Scripts\python.exe tests\test_document_pdf.py # 文档互转、拆分合并、TXT/Markdown、页码/图片/旋转/压缩、多跳路由、标题回填、不可达原因（112 项）
.venv\Scripts\python.exe tests\test_archive7z.py # 7Z 压缩/解压与安全（39 项）
.venv\Scripts\python.exe tests\test_archive_encrypt.py # 加密 ZIP（AES-256）/7Z 创建与解压（20 项）
.venv\Scripts\python.exe tests\test_rar_password.py # RAR 只读解压与加密包密码（52 项）
.venv\Scripts\python.exe tests\test_web_async.py # Web 异步/上传/跨站/合并、GIF/WebP/抽帧/均匀序列/拼版、字幕烧录、TXT/MD、响度、截取、缩放、页码/删页/重排/插入/解密/裁剪/水印、图片/旋转/压缩、PDF→PPTX/XLSX/EPUB、EPUB 回读、PSD 分层目标、DBF/SQLite/Avro/Parquet/ORC 目标与上传、JXL / HDR / EXR / DSF / APE / ALAC 目标与上传、ICO、不可达原因、语言注册与语言包路由、后端错误码与多语产物命名、在线目录与设置项（493 项）
.venv\Scripts\python.exe tests\test_i18n.py      # 默认语言、别名归一化、回退链、三语 key 对齐、占位符、外部语言包合并、消息词条对齐与路由参数、覆盖率审计、翻译工具、语言包打包/安装/在线目录/签名/卸载、RTL 方向、阿拉伯语 100% 覆盖、复数六分类、产物后缀本地化、字体栈与数字样式入口、CLI `--language`、watch 日志本地化、伪语言回归、发布流水线与远程安装/更新/卸载闭环、生产公钥与 GitHub 目录（89 项）
```

三十三套脚本式测试由 `tests/test_suites.py` 作为子进程统一调度，任一失败即 `pytest` 失败；`tests/test_retry_api.py` 另走真实 HTTP 验证“上传失败→历史可重试→新任务完成”；更新/签名/安装链路另有 `tests/test_updater.py` 18 项、`tests/test_signature.py` 5 项、`tests/test_update_api.py` 9 项和 `tests/test_update_signing.py` 6 项，合计 38 项。文档与 Web 的 `docx→PDF` 用例依赖本机 LibreOffice；Parquet / ORC 实体用例在未装 PyArrow 时会自动 SKIP，JPEG XL 实体用例在未装插件时自动 SKIP，不把缺可选引擎算成失败；HDR / EXR 读写器随主包，实体用例不 SKIP；APE 实体解码需要设置 `OMNIFORM_APE_SAMPLE` 或本地放样本，未提供时只验证识别与目标列表。Windows 上必须优先使用 `soffice.com`，否则 `soffice.exe` 的启动器会在转换完成前返回。

`.github/workflows/ci.yml` 在 Windows 上跑 Python 3.12/3.14：ruff、更新/签名/API 冒烟测试、全量编译，并额外构建一次 onedir 产物确认两个 exe 都在；另在 Ubuntu/macOS 上构建便携包、跑 `--check-engines`，生成 zip / dmg / tar.gz / deb / AppImage 并上传工件。

## 打包

三平台发版已经进 CI：仓库 → **Actions → Release → Run workflow**，填版本号即可。`release.yml` 并行构建 Windows（Inno Setup 安装包）、Linux（AppImage / deb / tar.gz）、macOS（dmg / zip），再由 Windows runner 汇总上传到发布仓库，并生成三平台签名清单 `update.json`。仓库 Secrets 需要两项：`RELEASE_TOKEN`（PAT，往发布仓库推资产）与 `UPDATE_SIGNING_KEY_PEM`（清单签名私钥全文）；取消勾选 `publish` 就只出包不发布，产物在运行页 Artifacts 留 7 天。下面是本机手动打包与手工发布的老路径，仍然可用。

Windows 包里的 FFmpeg 不随仓库走（`tools/ffmpeg/` 被忽略）。手动打包前先在本地放好引擎，CI 则在打包前自动跑 `python scripts/fetch_tools.py` 现抓 FFmpeg 并复验，缺引擎当场失败——**别让包装得上却用不了**。Windows 与 Linux 两个 job 都走这一步；Linux 抓的是静态包加 rarlab 的 `unrar`，并会先删掉仓库自带的 Windows 版 `UnRAR.exe`，免得它被打进 Linux 包还被报成「就绪」。UnRAR 只有 550 KB，已直接入库，两条路径都不用单独处理。

```
.venv\Scripts\python.exe scripts\build_exe.py
.venv\Scripts\python.exe scripts\build_installer.py
```

产物在 `dist/OmniForm/`（onedir）和 `dist/OmniForm-Setup-1.2.3.exe`（Windows 安装器）。安装器默认按当前用户装到 `%LOCALAPPDATA%\Programs\OmniForm`，带开始菜单、可选桌面快捷方式和卸载程序；静默安装可用 `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER /SP- /DIR=...`；`/CURRENTUSER` 是必须的，否则在受管 Windows 上可能卡在权限选择而不落盘。安装器构建依赖 Inno Setup 6/7 的 `ISCC.exe`，脚本会依次找 `.tools/InnoSetup/ISCC.exe`、`INNO_SETUP_ISCC` 和常见安装目录；`.tools/` 不入库。

macOS / Linux 用同一套 onedir 构建，再打成便携包：

```
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
python scripts/build_exe.py
python scripts/package_portable.py
```

- macOS 产物是 `dist/OmniForm.app`、`dist/OmniForm-1.2.3-macos-<arch>.zip` 和 `.dmg`；双击 `.app` 或把 dmg 里的应用拖进“应用程序”即可启动，用户数据写到 `~/Library/Application Support/OmniForm`。
- Linux 产物是 `dist/OmniForm/`、`dist/OmniForm-1.2.3-linux-<arch>.tar.gz`、`.deb`，传入 `--appimage-tool` 时再生成 `.AppImage`。tar.gz 解压后运行 `OmniForm`；deb 用 `sudo dpkg -i` 安装后从应用菜单或终端 `omniform` 启动；AppImage `chmod +x` 后直接运行。
- 所有产物都会生成同名 `.sha256`。Linux 桌面壳依赖系统 GTK/WebKit；没装时用 `--web` 或 `OmniForm-cli` 仍可完成全部转换。deb 会把程序装到 `/opt/omniform`，数据写到 `$XDG_DATA_HOME/OmniForm`（默认 `~/.local/share/OmniForm`），不会尝试写只读安装目录。
- 仓库不包含 `tools/ffmpeg`、`tools/unrar` 等大件，CI 工件只验证包结构与启动；正式分发前要在构建机放好对应平台的二进制，`build_exe.py` 会把它们复制进包。
- macOS `.app` / dmg 和 Linux 包目前都未签名；macOS 首次打开需右键“打开”，不能绕过 Gatekeeper 的企业策略仍需正式签名。

更新和发布分三步：签名 → 生成并签名清单 → 上传 GitHub Releases。

```
rem 0. 只做一次：生成清单签名密钥（私钥在 .secrets/，不要提交，务必离线备份）
.venv\Scripts\python.exe scripts\generate_update_key.py

rem 1. 先登录 Azure 并设置 Artifact Signing 参数（四项都必需）
set AZURE_TRUSTED_SIGNING_ENDPOINT=https://xxx.codesigning.azure.net/
set AZURE_TRUSTED_SIGNING_ACCOUNT=your-account
set AZURE_TRUSTED_SIGNING_PROFILE=your-profile
set AZURE_TRUSTED_SIGNING_DLIB=C:\path\Azure.CodeSigning.Dlib.dll

rem 2. 构建安装器；检测到 Azure 变量会自动签名，并复验 Authenticode
.venv\Scripts\python.exe scripts\build_installer.py

rem 3. 生成带签名的清单并发布到公开资产仓库
set GITHUB_TOKEN=...
.venv\Scripts\python.exe scripts\publish_release.py ^
  --repo myh0420/wanxiang-omniform-releases --version 1.2.3 ^
  --notes "更新清单签名、断点续传与回滚"
```

发布仓库必须公开，否则更新器不能匿名下载；源码仓库可以保持私有。首次建仓用 `scripts/create_release_repo.py --repo myh0420/wanxiang-omniform-releases`，空仓库会由 `publish_release.py` 自动写 README 建初始提交。打包版默认清单地址是 `https://github.com/myh0420/wanxiang-omniform-releases/releases/latest/download/update.json`；也可在 `data/config.json` 写 `update_manifest_url`，或设置 `OMNIFORM_UPDATE_MANIFEST` 覆盖。清单/安装包必须是 HTTPS，只有本机回环地址允许 HTTP 做测试；清单上限 256KB，安装包上限 2GB。

GitHub 的网页/下载域名在部分网络下会超时，但 `api.github.com` 通常仍可访问。更新器会先把 `github.com/.../releases/...` 地址解析成 Release Asset API 地址，优先从 API 通道读取清单和安装包；API 不可用时再回退直连，仍失败才报错。回退不改变安全边界：清单照样强制 Ed25519 验签，安装包照样校验 SHA-256。匿名 API 有每小时 60 次的额度，一次检查加一次下载约用 2 次；额度耗尽时会自动回退直连。

设置页会检查更新、下载并校验 SHA-256；安装版还会校验 Authenticode，并在清单声明了 `publisher` / `signer_thumbprint` 时校验证书主体和指纹。用户确认后退出程序、静默安装并自动重启；安装助手最多等安装器 300 秒，并在新版本启动后观察 8 秒，启动即退出会标记失败。过程写入 `data/logs/update.log`，结果写入 `data/updates/status.json`；升级后首次启动时，设置页顶部会用一条横幅给出结果（成功显示版本，失败显示原因、退出码、安装包与日志路径），点「知道了」后不再重复提示，确认记录在 `data/updates/ack.json`。设置页同时保留上次失败原因，并可在 `data/updates` 保留旧安装包时回滚上一版。下载期间状态行显示已下载/总大小与百分比，网络中断后错误里会写明已保留多少字节，并出现「重试下载」按钮；下载支持 `.part` 断点续传，重试从断点继续。便携版和源码运行不自动替换，只提供下载链接。

清单本身用 Ed25519 签名，公钥随程序打包；生产 HTTPS 默认强制验签，未签名或内容被篡改的清单会被拒绝。私钥取 `--signing-key`、`OMNIFORM_UPDATE_SIGNING_KEY` 或 `.secrets/update-signing-key.pem`；公钥在 `src/resources/update-public-key.pem`。本机回环测试可用未签名清单，设置 `OMNIFORM_ALLOW_UNSIGNED_UPDATE=1` 也能临时放行，但不要用于正式发布。

没有代码签名证书时，可以发布未签名安装包，**自动升级默认就能走**：只要清单 Ed25519 验签通过（`info.signed` 为真）且安装包与清单里的 SHA-256 逐字节一致，安装接口就接受 `NotSigned` 包 —— 这两步已经证明了「谁发的、发的是不是这个包」。接口响应里的 `verified_by` 说明放行依据：`code-signature`（系统代码签名有效）、`manifest+sha256`（清单验签 + 哈希一致）、`unsigned-opt-in`（清单也没签名、靠开关豁免）。坏签名、证书过期、根证书不受信仍然拒绝；清单声明了 `publisher` 或 `signer_thumbprint` 却拿不出签名，一律拒绝。安装助手在启动安装器前会重算哈希，把安装包复制到随机临时文件后再校验一次，降低“校验后被替换”的窗口。设置页的 **允许安装未签名版本（Beta）** 开关因此退化为「清单本身也没签名（本地/自建源）」时的额外豁免，默认开启无额外收益。发布未签名版本用：

```
.venv\Scripts\python.exe scripts\publish_release.py ^
  --repo myh0420/wanxiang-omniform-releases --version 1.2.3 ^
  --notes "未签名版本：清单验签 + SHA-256 一致即可自动升级，清单本身未签名时才需 Beta 开关" ^
  --allow-unsigned
```

正式签名后不要再用 `--allow-unsigned`；稳定通道应始终只接受 Authenticode 有效的安装包。macOS / Linux 附件用 `--extra-asset` 重复传入，例如 `--extra-asset dist/OmniForm-1.2.3-macos-arm64.dmg --extra-asset dist/OmniForm-1.2.3-linux-amd64.deb`，会与 Windows 安装器、`update.json` 一起上传到同一个 Release。

`data/`、`.runtime/` 不塞进 `_internal`，运行时在 exe 同级目录；`tools/` 由构建脚本把 FFmpeg、UnRAR 复制到同级目录（LibreOffice 除外）。前端资源在 `_internal/web`。双击 `OmniForm.exe` 开桌面版，或 `OmniForm.exe --web --port 8766` 只开网页服务；命令行用 **`OmniForm-cli.exe`**（有真实控制台），支持 `convert`、`targets`、`watch`、`locales`，例如 `OmniForm-cli.exe watch D:\inbox --target jpg` 或 `OmniForm-cli.exe locales install --zip en.zip`。桌面壳用系统分配端口，8766 被占用时不会静默连到别人的服务。

打包配置见 `packaging/omniform.spec`。打包脚本只复制 FFmpeg / UnRAR，不再把 LibreOffice 打进产物；pdf2docx 会带上 numpy / opencv，本机实测包体约 530 MB（含 GUI 与 CLI 两个 exe）；LibreOffice 由设置页按需下载。FFmpeg 的 GPLv3 全文和 `THIRD_PARTY_NOTICES.md` 会随包复制，不要再删。

## 外部引擎

FFmpeg / UnRAR 不随仓库分发（体积大），放到 `tools/` 下或用环境变量指定；LibreOffice 在 Windows 与 Linux(x86-64) 都可由设置页按需下载（Windows 走 MSI，Linux 走官方 deb 打包，均支持断点续传），macOS 用 `brew install --cask libreoffice`。PDF/A 归档需要 Ghostscript（AGPLv3，不随包分发）：装上即可，或用 `GS_PATH` 指向可执行文件，或把便携版放到 `tools/ghostscript/`。PyArrow 是 Parquet / ORC 的可选引擎：源码环境执行 `pip install -e ".[columnar]"`；打包版在设置页点「安装」，会把官方 wheel 解到 `tools/pyarrow`，不改系统 Python。JPEG XL 同理：源码执行 `pip install -e ".[jxl]"`，打包版按需把 pillow-jxl-plugin 解到 `tools/jxl`。获取渠道、许可证与缺失影响见 `tools/README.md`，就位状态可用 `python scripts/check_engines.py --versions` 或设置页查看。


## 安全与资源上限

Web 端默认只监听本机，并做同源校验：`Host` 必须是 `127.0.0.1` / `localhost` / `[::1]`，带 `Origin` 的请求必须与当前端口同源，否则返回 403（挡 DNS rebinding 与跨站表单提交）。

| 上限 | 默认值 | 环境变量 |
| --- | --- | --- |
| 单次上传体积 | 4096 MB | `OMNIFORM_MAX_UPLOAD_MB` |
| 解压后总体积 | 8192 MB | `OMNIFORM_MAX_EXTRACT_MB` |
| 解压条目数 | 200000 | `OMNIFORM_MAX_EXTRACT_ENTRIES` |

上传与下载都按 1MB 分块流式读写，不把整包读进内存；上传超限在读完请求头时就返回 413，解压超限按已写出字节实时中止（提示"疑似压缩炸弹"）。CSV/TSV/XLSX 输出对 `=`、`+`、`@`、制表符、回车开头的单元格加前置单引号，避免被 Excel 当公式执行；负数与普通文本不受影响。


## 目录

```
src/domain/          领域层：模型、端口、模板方法基类
src/application/     应用服务层：外观、注册表、队列、事件总线
src/infrastructure/  基础设施层：引擎适配器、探测器、存储、配置
src/plugins/         格式插件：每类格式一个策略
src/interfaces/      入口层：CLI / Web / 桌面壳
src/paths.py         路径约定（源码运行 vs 打包后的资源根/数据根）
src/launcher.py      打包入口（桌面 / --web / --check-engines / CLI 参数透传）
src/cli_launcher.py  打包版命令行入口（console，生成 OmniForm-cli.exe）
web/                 三入口共用的前端界面（含 i18n.js）
scripts/             引擎检查、PyInstaller 打包、Inno Setup 安装器构建
packaging/           PyInstaller 配置与 Inno Setup 安装脚本
tools/ffmpeg/        内置 FFmpeg（ffmpeg.exe / ffprobe.exe，音视频域用）
tools/unrar/         内置官方 UnRAR 7.30（RAR 只读解压用，附 license.txt）
tools/libreoffice/   可选 LibreOffice 26.8.3（设置页下载后生成，docx→PDF 用）
data/output/         转换产物
.runtime/            临时文件与缓存（零 C 盘落地）
```

## 硬约束

- 所有产物、依赖、缓存只落工程目录内（Windows 开发机默认放在 E 盘）。
- 启动脚本把 `TEMP`/`TMP` 重定向到 `.runtime/temp`。
- 不改系统环境变量、不写注册表。
- 端口 8766（避开常见服务占用的 8765）。

> 分发给他人时：删除 `.venv/` 和 `.runtime/` 再打包，让对方运行安装脚本自建环境。venv 内部记录了本机 Python 路径，不应随包分发。打包脚本默认不复制 `tools/libreoffice/`；本机已有的 LibreOffice 不会被删除，只影响产物是否带它。

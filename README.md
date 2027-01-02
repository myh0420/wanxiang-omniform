<p align="center">
  <img src="src/resources/brand/logo-lockup-horizontal.png" alt="万象 OmniForm" width="420">
</p>

<p align="center">万般格式，一键万象。本地运行的文件格式转换器，文件不出这台电脑。</p>

<p align="center">
  <img alt="version" src="https://img.shields.io/badge/version-1.66.0-2f7d63">
  <img alt="platform" src="https://img.shields.io/badge/Windows%20%C2%B7%20Linux%20%C2%B7%20macOS-x64%20%2F%20arm64-555555">
  <img alt="python" src="https://img.shields.io/badge/Python-3.10%2B-3776ab">
  <img alt="license" src="https://img.shields.io/badge/license-MIT-2f7d63">
  <img alt="offline" src="https://img.shields.io/badge/%E4%B8%8A%E4%BC%A0-%E4%B8%8D%E9%9C%80%E8%A6%81-555555">
</p>

<p align="center"><b>简体中文</b> ｜ <a href="README.en.md">English</a></p>

<p align="center"><img src="docs/images/home.png" alt="主页" width="860"></p>

## 🧰 它能做什么

- **116 种输入、1903 条转换路径**，覆盖图片、音视频、PDF 与 Office、表格、字幕、配置文件、压缩包、字体八域。
- **全部在本机完成**：不联网、不上传、不排队，断网照样用。
- **三个入口一套内核**：桌面窗口、浏览器网页、命令行；手机连同一 Wi-Fi 也能当遥控器。
- **转完就地看**：PDF、图片、音视频、Markdown、Word、PPT、Excel 都能在线预览，不必先下载再打开。
- **转完自动验货**：抽检产物结构（PDF 页数、Office 包完整性、音视频时长……），不对就在任务卡上标一条警告；输出能按日期 / 来源文件夹 / 格式自动分目录，同名文件是改名、覆盖还是直接跳过由你定。
- **一堆不同格式一次过**：格式墙最前面有「✦ 按类型自动」，图片压 WEBP、PDF 转 Word、文档转 PDF、表格转 XLSX、幻灯片转 PDF、视频转 MP4、音频转 MP3，每个文件各走各的目标、各出各的卡片；压缩包、字体这类不瞎猜，直接提示手动选。命令行写 `convert … auto` 用的是同一份规则。
- **批量有账可查**：命令行转一批，末尾给「成功 / 跳过 / 失败」汇总并可 `--report` 存成 md、csv、json；网页端历史页一键导出同一份报告，交差、贴群、存档都够用。历史页可按关键词、状态、目标格式叠着筛，导出报告跟着筛选走——点了「只看失败」再导出，拿到的就是失败那些。
- **文件夹也能直接喂**：命令行源位置给一个目录就展开成里面的文件逐个转（默认递归，`.git/`、`~$草稿.docx`、下载一半的 `.part` 不算待转文件；压缩目标例外，那时仍是整目录打成一个包），`--dry-run` 先看这批会建几个任务、各自转成什么、哪些跳过，再决定动手。
- **转完会叫你，关窗不停工**：桌面版常驻托盘，任务完成时窗口不在前台才弹系统通知，成功、跳过、失败分开说清；点关闭只把窗口缩进托盘，正在转的音视频不会跟着被杀掉，右键托盘图标可回窗口或退出。设置页「桌面提醒」里两个开关随时改，下一单就生效。

现在到底能转什么，看 [能力矩阵](docs/能力矩阵.md) —— 它由 `scripts/gen_capabilities.py` 从代码里导出来，不是手抄的清单。

## 🚀 三步工作流

1. 把文件（或整个文件夹）拖进窗口。
2. 选目标格式。列表按「常用 / 文档 / 压缩……」分组，鼠标停在某个格式上会说明它做什么、边界在哪。
3. 点「开始转换」。任务卡实时给进度，完成后给产物绝对路径和四个动作：下载、打开所在目录、预览、手机取件。

<p align="center"><img src="docs/images/formats.png" alt="选格式" width="860"></p>

*选好文件后，目标格式按组铺开，常用参数就在下面一行。*

转完的任务卡长这样 —— 产物路径、下载、打开所在目录、预览、手机取件，都在一张卡上：

<p align="center"><img src="docs/images/task-card.png" alt="任务卡" width="330"></p>

批量文件同时入队、并发转换；长任务可取消；瞬时失败（文件被占用、引擎忙）由服务端自动重试一次并如实显示「自动重试中 1/2」。

一遍转化下来，几处省事的细节：

- **格式墙能搜**：顶上搜索框按目标名、扩展名、类别都能搜，敲 `pdf` 出全部 PDF 工具，敲「压缩」出压缩那一组；一搜就按相关度排序并标出「命中 85 / 共 100」，清空回全表。
- **我的快捷**：常做的那几套参数，在预设页点「固定」就钉到首页投放区下面，点一下直接开转。最多 6 个。
- **文件夹监视有界面了**：侧栏「文件夹监视」里加监视项（目录、目标格式、规则、输出目录），丢个文件进夹子就自动转，产物按监视项落指定目录。以前只能靠命令行 `watch`。监视项还能套用格式预设：截图自动压成 webp 88、长边 1600 这种，参数跟预设走，改了预设正在跑的监视立刻跟着改。目标写 `auto` 就跟随类型——夹子里图片、PDF、表格混着放也不用建多条规则，没有默认动作的压缩包会在事件里明说跳过。
- **同时转几个能调**：设置页「同时转换几个文件」，1/2/3/4/6/8/12/16 档，默认按核数取（12 核 → 6）。改完立刻生效，正在转的不打断；升和降都算数（旧的实现往下降是假的）。音视频固定 2、Office 文档固定 1，理由写在说明里。
- **刷新页面不丢活**：F5 之后任务队列还认得刚才那批——在跑的接着显示进度、还能取消，刚完成的两下点开就能取件（最多接回最近 10 分钟内的 5 条）。手机切后台再回来也一样。切语言时已经画出来的任务卡也跟着换文案，不会英文界面里留着「排队中」。
- **四套皮肤随便换**：设置页「界面皮肤」里选，默认是深底切角的「霓虹」，另外有仪表盘味的「石墨」、浅色玻璃的「极光」，以及原来那套「素纸」。四套不只是换颜色——描边粗细、切角、硬投影、刻度尺、圆角与字体节奏各自不同，发光只给正在跑的东西（进度条、运行中的状态点、主按钮）。选择只记在当前浏览器里，电脑和手机可以各选各的，换完不用刷新也不丢任务。
- **下拉也跟皮肤走**：设置页那些下拉（目录结构、同名处理、界面语言、数字样式…）不再弹系统自带的白列表——列表由页面自己画，底色、切角、圆角、投影全部来自当前皮肤，深色皮肤下不会突然冒出一张白卡。上下键选、回车确认、Esc 收起，选中项打勾并带一条强调色竖条；值照旧写回原来的控件，保存设置、切换语言的行为一点没变。

## 👀 转换完就地看

预览是全屏层，支持翻页、左右滑动、键盘翻页、适合屏幕 / 原始大小两档、Markdown 看源码。

页面图上的字不是「死图」：**可以像网页一样拖选、复制**；点右上「查找」或直接按 `Ctrl+F`，就在整份文档里找词，命中处高亮、上一个 / 下一个跨页跳。手机上图不好拖，工具条上另有一个**「复制本页」**，一下把整页文字按行拿走。要整份稿子（送校对、查重、存档），点**「导出全文」**落一份 `.txt`：PDF 逐页拼、表格按 TSV，文件名跟着产物走，双击就用记事本打开。

| 产物 | 预览方式 |
| --- | --- |
| PDF、图片 | 逐页 / 原图渲染，左侧竖排缩略图跳页 |
| Word、PPT、ODP | 先排成页面再显示（第一次十几秒，之后命中缓存），页码与原文件一致 |
| Excel、ODS | 按 A / B / C 列标与行号显示，表头吸顶；超出 300 行 / 40 列会如实标注截断 |
| Markdown、文本、字幕 | 排版渲染或只读源码 |
| 音视频 | 直接在弹层里播放，关掉自动停 |

<p align="center"><img src="docs/images/preview-pdf.png" alt="PDF 预览" width="860"></p>

*宽屏下缩略图竖排在左，点一格跳到那一页；窄屏自动收成底部横条。*

<p align="center"><img src="docs/images/preview-find.png" alt="预览里查找" width="860"></p>

*查找条铺在标题下面，命中处标橙块、当前那处再描一圈边；计数写着「第几处 / 共几处」，跨页也能一路点下去。*

<p align="center"><img src="docs/images/preview-sheet.png" alt="表格预览" width="860"></p>

*表格不当作纯文本读，按行列渲染，列标与行号都在。*

预览只认「任务号反查产物」，且必须落在输出目录内 —— 不给任意路径读文件的口子。

## 📱 手机当遥控器

设置页打开「手机访问」，同一 Wi-Fi 下的手机扫码（或手输地址）加 6 位口令即可配对。

- 手机能做：选格式、传文件、拍照片直接投（拍卷子、拍纸质稿不用先翻相册）、触发转换、看进度、取件下载。
- 手机不能做：改设置、装引擎 —— 这些仍限本机。
- 文件始终只在这台电脑上转换，手机只是遥控器和取件窗口，不经过任何服务器。

<p align="center"><img src="docs/images/settings.png" alt="手机访问" width="860"></p>

*勾上开关，二维码和 6 位口令当场就有；旁边还写着手机能改什么、不能改什么。*

<p align="center"><img src="docs/images/mobile-preview.png" alt="手机预览" width="260"></p>

*手机上打开同一份 PDF：缩略图收在页脚，点一格跳一页。*

## 🎨 四套皮肤，换的是骨架不是配色

顶栏右下角（或设置页「界面皮肤」）随时换。四套不是同一张模板换四个色号，卡片形状、投影方式、选中态标记、数字字形都不一样：

| 皮肤 | 长什么样 |
| --- | --- |
| 霓虹（默认） | 深底切角卡，青色竖条标题，标题与导航带微光 |
| 石墨 | 全直角，青色硬偏移投影，顶栏一条刻度尺，数字等宽 |
| 极光 | 浅底紫粉光斑，白玻璃大圆角，选项也是圆角 |
| 素纸 | 米白细边卡，最安静的一套，长时间读稿不刺眼 |

<p align="center">
<img src="docs/images/skin-deck.png" alt="石墨皮肤" width="270">
<img src="docs/images/skin-aurora.png" alt="极光皮肤" width="270">
<img src="docs/images/skin-paper.png" alt="素纸皮肤" width="270">
</p>

*左起：石墨、极光、素纸（霓虹就是最上面那张首页图）。*

皮肤只改界面，不改文件名、不改格式名；选择记在这台浏览器里，手机页和电脑各存各的，换设备要重选一次。下拉框这类控件也跟着皮肤走 —— 不再弹系统那张白列表。

## ⬇️ 下载

当前版本 **1.66.5**，三平台同时出包。每个包旁边都有同名 `.sha256` 文件，下载后可以自己核。

| 平台 | 包 | 大小 | 说明 |
| --- | --- | --- | --- |
| Windows x64 | [Setup exe](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.66.5/OmniForm-Setup-1.66.5.exe) | 200 MB | 内置 FFmpeg 与 UnRAR，装上就能转音视频、解 RAR |
| Linux x64 | [AppImage](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.66.5/OmniForm-1.66.5-linux-x86_64.AppImage) · [deb](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.66.5/OmniForm-1.66.5-linux-amd64.deb) · [tar.gz](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.66.5/OmniForm-1.66.5-linux-x86_64.tar.gz) | 352 / 305 / 380 MB | AppImage 可在应用内升级；deb 用 `sudo dpkg -i`。本版比 1.66.4 大约 27%：CI 当天主引擎源不可用，回退到另一份 GPL 完整构建的 FFmpeg |
| macOS arm64 | [dmg](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.66.5/OmniForm-1.66.5-macos-arm64.dmg) · [zip](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.66.5/OmniForm-1.66.5-macos-arm64.zip) | 161 / 151 MB | 不含引擎，先 `brew install ffmpeg unrar` |

三个包都**没有代码签名**：Windows 会提示「未知发布者」，macOS 首次需右键 → 打开绕过 Gatekeeper。应用内升级不依赖签名 —— 清单用 Ed25519 签名、安装包与清单里的 SHA-256 逐字节一致才放行，缺的只是操作系统的证书。

更新清单：<https://github.com/myh0420/wanxiang-omniform-releases/releases/latest/download/update.json>（按平台分键 `windows-x64` / `linux-x64` / `macos-arm64`，只登记本次真正产出的平台）。

## 🛠️ 从源码跑起来

**Windows**：双击 `安装依赖.bat`（建工程内 `.venv`、按 `requirements.txt` 装齐并自检），然后任选一种入口：

| 入口 | 怎么开 | 说明 |
| --- | --- | --- |
| 桌面版 | `启动-桌面版.bat` | 原生窗口，端口自动分配 |
| 网页版 | `启动-网页版.bat` | 端口就绪后才开浏览器，8766 被占用自动顺延 |
| 命令行 | `.venv\Scripts\python.exe src\interfaces\cli.py convert 图片.jpg webp -q 85` | 适合批处理 |

**macOS / Linux**：`bash install.sh` 之后跑 `启动-桌面版.sh` / `启动-网页版.sh`，或 `.venv/bin/python src/interfaces/cli.py ...`。Linux 桌面版依赖系统 WebKit（`libwebkit2gtk-4.1-0`），网页版与命令行无此要求。

桌面版的托盘与完成通知由 `pystray` 提供（已写进 `requirements.txt`）。装不上也能启动：设置页会直说「这个版本没带托盘组件」，关闭窗口即退出，其余功能照旧。

产物默认落在 **非系统盘的 `OmniForm/output`**（有 E 盘这类额外磁盘就用它；没有额外磁盘才退到「文档」`\OmniForm\output`，文档不可写再退到用户主目录、程序数据目录）——既不在软件安装目录里，也不往装系统的 C 盘堆，升级、卸载、清缓存都不会碰到它。想把所有 AI 相关的东西统一收在一个工作根下（比如 `E:\AI`），设环境变量 `OMNIFORM_WORK_ROOT`，产物就落到 `<工作根>\OmniForm\output`。设置页可以改成任意目录，命令行用 `-o/--output` 覆盖；同名文件默认自动加 `-1`、`-2`，不覆盖原文件（想覆盖或想「已有同名就跳过」也能在设置页切）。

## 🗂️ 能力速览

| 域 | 能转什么（举例） | 边界与实情 |
| --- | --- | --- |
| 图片 | JPG / PNG / WebP / GIF / TIFF / BMP / HEIC / AVIF / TGA / PPM / JP2 / JXL / HDR / EXR / DDS 互转；PSD 只读与分层导出；多尺寸 ICO；多图合成 PDF | HEIC/AVIF 靠 pillow-heif；JXL、EXR 需可选依赖；HDR/EXR 按线性光处理，同格式不缩放时直接复制 |
| 音视频 | MP4 / MKV / MOV / AVI / WMV / FLV / TS / MXF / M2TS 等互转；音频 15 种；视频转 GIF/WebP、抽帧、抽音轨、字幕烧录、响度标准化、截取、重编码参数 | 需要 FFmpeg（Windows/Linux 包内置，macOS 自备）；MKV 字幕原样保留，MP4/MOV 转 mov_text，WebM 不带字幕 |
| 文档 | PDF ↔ docx 双向；Office/ODF/RTF/TXT/HTML/MD → PDF；PDF 拆分/合并/删页/重排/插页/解密/裁剪/水印/压缩/表单填写；PDF → PPTX（保版面或可编辑）、XLSX、EPUB、纯文本；PDF / Word / Excel / PPT / 图片**直接送打印机** | docx → PDF、PPT 逐页转图等依赖 LibreOffice（Windows/Linux 可在设置页一键装）；扫描件需先 OCR |
| 表格 | CSV / TSV / JSON / JSONL / XLSX / XLS / ODS / Avro 双向；Parquet / ORC 双向（可选 PyArrow）；DBF / SQLite 只读 | 公式与数字格式可随 xlsx 重存带走；xls 单表 65535 行上限会自动拆表并告知 |
| 字幕 | SRT / VTT / ASS / TTML / SBV / SAMI / LRC 七种互转 | 颜色与位置在 ASS ↔ VTT ↔ TTML 之间保真，SRT 只保文本 |
| 配置 | JSON ↔ YAML / TOML / INI / properties / XML | 多文档 YAML、XML 命名空间、注释与 CDATA 都能带回来；拒绝 DTD 与实体声明 |
| 压缩 | ZIP / 7Z / TAR 系列压缩解压；单文件 GZ / XZ / BZ2 / ZST / BR / LZ4；RAR 只读解压；ZIP/7Z 加密与分卷 | 跨平台中文名互通、Zip Slip 防护、失败不残留；解压有体积与条目上限防压缩炸弹 |
| 字体 | TTF / OTF / WOFF / WOFF2 互转；按码位子集化 | 同轮廓换容器，不动字形；`ttf ↔ otf` 要重建曲线，明确拒绝并说明改用哪种源 |

完整清单（含每个目标的参数与限制）见 [能力矩阵](docs/能力矩阵.md) 与 [命令行手册](docs/命令行手册.md)。

## ⚙️ 外部引擎

主程序开箱能转大部分格式；少数目标需要外部引擎，缺了会明确告诉你缺什么、怎么装，不会假装成功。顶栏那块「引擎部分缺失」可以直接点：跳到「设置 → 引擎状态」，红的「缺失 · 未安装」一眼看见；全都在位时它就退回一块不响应的状态牌。

| 引擎 | 用在哪 | 怎么获得 |
| --- | --- | --- |
| FFmpeg | 所有音视频目标 | Windows / Linux 包内置；macOS `brew install ffmpeg` |
| UnRAR | RAR 解压 | Windows / Linux 包内置；macOS `brew install unrar` |
| LibreOffice | Office → PDF、PPT 逐页转图、docx → HTML | 设置页一键下载（Windows MSI / Linux deb 免 root，均支持断点续传）；macOS `brew install --cask libreoffice` |
| Ghostscript | PDF/A 归档 | `winget install ArtifexSoftware.GhostScript` / `brew install ghostscript` / `apt install ghostscript` |
| RapidOCR | 扫描件 OCR 的更高准确率 | 设置页按需下载（约 31 MB wheel），或用 Windows 内置识别 |
| PyArrow | Parquet / ORC | `pip install -e ".[columnar]"` 或设置页安装 |

获取渠道、许可证与缺失影响见 [tools/README.md](tools/README.md)；就位状态用 `python scripts/check_engines.py --versions` 或设置页查看。

**引擎那一行写着「引擎探测失败」怎么办**：这不是「没装」，而是探测时真的出错了（wheel 半装、缺 DLL、被安全软件拦掉 import）。行下面写着具体异常，右边有「重新探测」——把安装补齐或放行之后点它，那一行会当场变绿，不用重启程序，也不用清缓存。

看见「引擎探测失败」这种结论时会被写进 `data/engine_cache.json`，但只活 5 分钟（健康的结论照旧缓存 12 小时）：修好安装后下一个进程自己会重探，不会一份坏快照按住一整天。装在慢盘/网络盘上、`import` 本来就要十几秒的机器，可以把这段调长：

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `OMNIFORM_ENGINE_CACHE_TTL` | 43200（12 小时） | 健康结论的缓存寿命，秒 |
| `OMNIFORM_ENGINE_FAILED_TTL` | 300（5 分钟） | 带「探测失败」结论的缓存寿命，秒 |
| `OMNIFORM_NO_ENGINE_CACHE` | 关 | 置 `1` 则完全不读写引擎缓存，每次启动真探一遍 |

手机/局域网页那边只看不改：引擎状态能看（缺什么、为什么失败都写着），但「重新探测」要回到电脑上点——那边的白名单里没有触发本机探测的接口，所以按钮会换成一句提示，而不是点了没反应。

缓存只看「这台机器上引擎怎么装的」（程序版本、平台、Python、三个 `*_PATH`、`tools/` 根），跟你的工作目录无关：换 `OMNIFORM_HOME`（隔离调试、演示环境、多份便携版各用各的 home）不会把这份缓存丢掉，新目录第一个请求照样直接命中，省掉一次约 2 秒的重依赖 `import`。

## 🛡️ 安全与上限

Web 端默认只监听本机，并做同源校验：`Host` 必须是 `127.0.0.1` / `localhost` / `[::1]`，带 `Origin` 的请求必须同源，否则 403（挡 DNS rebinding 与跨站表单提交）。

| 上限 | 默认值 | 环境变量 |
| --- | --- | --- |
| 单次上传体积 | 4096 MB | `OMNIFORM_MAX_UPLOAD_MB` |
| 解压后总体积 | 8192 MB | `OMNIFORM_MAX_EXTRACT_MB` |
| 解压条目数 | 200000 | `OMNIFORM_MAX_EXTRACT_ENTRIES` |

上传与下载按 1 MB 分块流式读写，不把整包读进内存；CSV/TSV/XLSX 输出对 `=`、`+`、`@` 开头的单元格加前置单引号，避免被 Excel 当公式执行。

设置页的「清理缓存」只删预览排版缓存、临时目录、下载缓存与 `.route-tmp`；转换产物、已装语言包、你自己的文件都不在清理范围里。被占用的文件会跳过而不是让清理失败。

失败任务的**原稿副本**是个单独的小块，会先留在 `.runtime/temp/retry/<任务号>`，等你在历史里点「重试」——它算在上面的「临时目录」里，所以「清理缓存」会连带清掉（清完那些任务就不能重试了）。不想全清、只想腾这一块：「设置 → 历史与缓存 → 清空重试缓存」。程序启动时也会扫一遍，把过了租期的批次删掉。

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `OMNIFORM_RETRY_TTL` | 3600（1 小时） | 重试副本的租期，秒；到点自动删 |
| `OMNIFORM_UPLOAD_TTL` | 3600（1 小时） | 上传批次「死档」的判定年龄，秒（崩溃/强退留下的半截上传） |
| `OMNIFORM_SWEEP_BUDGET` | 5 | 开机清扫的耗时预算，秒；超了就停手，剩下的留到下次启动 |

## ⌨️ 命令行

界面能做的大多数事都有对应命令。最常用的几条：

```bat
.venv\Scripts\python.exe src\interfaces\cli.py convert 报告.pdf docx
.venv\Scripts\python.exe src\interfaces\cli.py convert 书稿.pdf pdf-shrink --target-kb 2000
.venv\Scripts\python.exe src\interfaces\cli.py convert 书稿.pdf pdf-compress
.venv\Scripts\python.exe src\interfaces\cli.py convert 报名表.csv xlsx
.venv\Scripts\python.exe src\interfaces\cli.py convert 截图.png 报价.csv 讲义.docx auto --report 这批.md
.venv\Scripts\python.exe src\interfaces\cli.py convert 大目录 zip-split --volume-size 100
.venv\Scripts\python.exe src\interfaces\cli.py watch D:\inbox --target jpg --output D:\out
.venv\Scripts\python.exe src\interfaces\cli.py targets 图片.jpg
.venv\Scripts\python.exe src\interfaces\cli.py printers
.venv\Scripts\python.exe src\interfaces\cli.py convert 合同.pdf print --printer "HP LaserJet Pro MFP M125-M126 PCLmS" --copies 2 --duplex long
.venv\Scripts\python.exe src\interfaces\cli.py engines
.venv\Scripts\python.exe src\interfaces\cli.py engines install libreoffice
.venv\Scripts\python.exe src\interfaces\cli.py engines path --size
.venv\Scripts\python.exe src\interfaces\cli.py engines uninstall libreoffice --yes
.venv\Scripts\python.exe src\interfaces\cli.py serve --port 8800 --lan
.venv\Scripts\python.exe src\interfaces\cli.py serve --port 8800 --status
.venv\Scripts\python.exe src\interfaces\cli.py update check --json
```

- `convert` 转单个或多个文件，`targets` 看某个源能转成什么，`watch` 监听文件夹自动转，`serve` 起网页版服务，`locales` / `update` 管语言包与升级。
- `engines` 是「设置 → 引擎状态」那张表的命令行版：一行一个引擎，写着就位/缺失/探测失败与路径，缺引擎时退出码为 1（巡检脚本能直接用）；`--refresh` 跳过缓存当场重探，`--json` 给脚本消费。探测器与页面共用同一个实现，两边结论不会各说各话。
- `engines install <id>` 直接把缺的引擎装上（`libreoffice` / `pyarrow` / `jxl` / `ocr`）：走页面同一个下载与校验流程，边下边打进度，装好后退出码 0、装失败或超时为 1，`--timeout` 控制最多等多久（`--timeout 0` 是踢一脚就走）。FFmpeg、UnRAR、Ghostscript 没有下载源，会明确告诉你放 `tools/` 或走系统包管理器，不当成装成功。
- `engines path` 看各引擎落在哪个目录、是不是自动装的（`--size` 才算占用：LibreOffice 一棵树近两万文件，扫一遍大约 30 秒，所以不默认扫）；`engines uninstall <id> --yes` 只删我们自己下载解出来的 `tools/<引擎名>`，系统装的、pip 装的一个字节都不碰，不带 `--yes` 只报路径不动手，删完顺手作废引擎缓存并报腾出多少。设置页的引擎行上也有「卸载」，只出现在自动装的那几行（`source: bundled`），点之前会问清删哪个目录；命令行装到一半断了不会丢半成品，下次点安装会接着下，并先告诉你「已下多少、还差多少」。
- `serve` 不用再记 `python src/interfaces/web_api.py` 这条源码路径：`omniform serve --port 8800` 起本机服务、`--lan` 让同一 Wi-Fi 的手机连（屏幕上会给口令、手机地址，并写一份 `lan-access.txt`，停下时自动清掉）、`--status` 只看那个端口上有没有在跑（连着口令和手机链接一起报）。`--lan` 只对这次进程生效，想长期开着还是去设置页把开关打开。同一端口上已经是自己在跑时不会再起第二个实例（双击两次 `启动-网页版.bat` 就是这种情况）：它报「已经在跑了 + 地址 + 口令 + 已连接手机数」然后退出 0，加 `--lan` 而现有实例只听本机时会说「得重起，或换 `--port` 另起」并退出 2——两个实例会抢着往同一份 `lan-access.txt` 写口令，后写的盖掉前面的。
- `convert … auto` 与界面上的「✦ 按类型自动」同一套规则：每个文件按类型各挑目标（图片→webp、PDF→docx、表格→xlsx……），没有默认动作的压缩包、字体会如实报出来并以退出码 1 结束，不会静默漏转。
- `convert 文件 print` 把 PDF、Word、Excel、PPT 或图片**直接送到打印机**（不是生成「给打印用」的 PDF，也不经过网页界面打印）。`printers` 列出本机都有哪些打印机、哪台是系统默认——打印机名没法猜，先看一眼再填。PDF 与图片几秒出纸；Office 要先经 LibreOffice 排版，第一次 30 秒上下。没有纸也能验：`--printer "Microsoft Print to PDF" --print-to-file 出纸.pdf` 会静默落一份 PDF，服务器/CI 上也能跑通。仅 Windows（走系统 GDI 打印驱动），Linux / macOS 上会明确报「没有可用的打印通道」。
- `--option 键=值` 是通用透传口，参数不必逐个变成命令行选项。
- 全部参数、按域的详细示例与边界写在 [docs/命令行手册.md](docs/命令行手册.md)。

## ❓ 常见问题

<details>
<summary>为什么 Windows 说「未知发布者」？</summary>

三个平台的包都没做代码签名。应用内升级靠「清单 Ed25519 验签 + 安装包 SHA-256 一致」放行，已经能证明是谁发的、发的是不是这个包；只是没有操作系统级的证书。介意的话可以从源码跑或自行签名。
</details>

<details>
<summary>macOS 打不开，提示「无法验证开发者」？</summary>

右键点应用 → 打开，或在「系统设置 → 隐私与安全性」里点「仍要打开」。企业环境强制 Gatekeeper 策略时，只能自行签名后再分发。
</details>

<details>
<summary>Word 转 PDF 卡住 / 报缺引擎？</summary>

这类目标要 LibreOffice。Windows 与 Linux 到「设置 → 引擎状态」点安装（Windows 约 359 MB MSI，Linux 约 211 MB deb 打包，免 root，支持断点续传），装完会真跑一次 `soffice --version` 自检。macOS 用 `brew install --cask libreoffice`，或用 `SOFFICE_PATH` 指定。
</details>

<details>
<summary>PDF 转 Word 出来字号有大有小？</summary>

这是 PDF 里同一行被切成多个 span（子集字体、字重不同、字号抖动值）造成的。1.58 起写盘后按段落归一：字符数加权取主字号，差 0.5 pt 以内的 run 统一，清掉补位制表符；1.58.2 又补上字体名缺失导致的回退错位。若仍有个别段落不一致，把样张留在 issue 里。
</details>

<details>
<summary>第一次预览 Word / PPT 为什么要等十几秒？</summary>

它们要先经 LibreOffice 排成页面才能显示，产物会缓存在 `.runtime/preview_pdf/`，第二次打开基本是秒开。排不出来时会降级成文字视图，并说明原因。
</details>

## 🧪 开发与测试

```bat
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m pytest                       :: 冒烟 + 七十多个套件（含 27 个模块级脚本）
.venv\Scripts\python.exe -m pytest tests\test_smoke.py   :: 只跑快的

:: 快档：只跑和改动面相关的套件，约 4 分钟
set OMNIFORM_SUITE_SET=fast
.venv\Scripts\python.exe -m pytest tests -q

:: 改了哪几个文件就先跑哪几套（挑不出可信范围时会直接建议全量）
.venv\Scripts\python.exe scripts\pick_tests.py --explain
.venv\Scripts\python.exe scripts\pick_tests.py --run

:: 函数式用例全量（约 3.5 分钟，665 项；不跑脚本式套件）
.venv\Scripts\python.exe -m pytest tests -m "not suite" -q

:: 看全量档跑到哪了（另开一个窗口）
powershell Get-Content .runtime\temp\suite_progress.log -Wait
```

用例文件是**白名单**收集（`pyproject.toml` 的 `python_files`）：这个仓库里有一大批自己跑完 `sys.exit` 的老脚本、还有一堆模块级脚本（自建 `check()` 顶层跑），pytest 直接收会炸。代价是「忘了登记 = 全量永远不跑它」，`tests/test_collect_guard.py` 就是钉这条的：任何一个写了 `def test_` 的文件既不在 `python_files` 也不在 `test_suites.SUITES`，它就红。

模块级脚本走 `test_suites.SUITES`（`python tests/<文件>` 子进程调度，74 项，全量档约多 11 分钟）。CI 上有一个 `unit` 作业跑 665 项函数式用例（`-m "not suite"`）；真实引擎的套件只在本地跑，因为 CI 机器没有 FFmpeg / LibreOffice。

`pick_tests.py` 不猜命名约定，而是去测试文件正文里找「到底提到了哪个模块」，顺带的把脚本式套件（`test_suites.py::test_suite[...]`）一起挑出来，并把命中依据（提到 `infrastructure.job_history` 所以挑中）打出来给你核对。它不会把「没覆盖」说成「不用跑」：改动落在 `bootstrap.py`、`domain/model.py`、`paths.py` 这类扇出面很宽的文件，或者有改动文件一个测试都没提到时，直接建议跑全量。

全量档串行本来就要半小时上下（74 项实测 28 分 59 秒；单套件最重的 `test_preview_sheet` 约 5 分钟、`test_web_async` 约 2.6 分钟，都没有卡死），所以每项开始/结束都会打一行 `[开始]/[结束]` 并同步写 `.runtime/temp/suite_progress.log`，单套件完整输出在 `.runtime/temp/suite_logs/`。超时走 `taskkill /F /T` 连同套件拉起的 FFmpeg / LibreOffice 孙进程一起杀，不会因为管道没关而假死。

**别用 `-n` 并行**：本机 12 核实测 14 分钟出结果，但 `test_svg` 从 41 秒涨到 300 秒、`test_document_pdf` 从 100 秒涨到 588 秒并失败——它们抢同一个 LibreOffice。串行慢但可信。

套件产物一律落仓库内 `.runtime/temp/suite_out`（`tests/_suite_paths.py` 注入 `OMNIFORM_OUTPUT`，它压过设置页里的输出目录），不会写进你自己的产物目录。要临时指到别处：`set OMNIFORM_OUTPUT=D:\somewhere\out`。

分四层（入口 / 应用服务 / 领域 / 基础设施），依赖倒置，领域层不 import 第三方库。改格式后跑 `python scripts/gen_capabilities.py --check` 能发现文档与代码是否脱节。架构推演、路线图与分卷互认实测属于内部维护记录，不随仓库公开。

## 📦 打包与发版

三平台发版已经进 CI：仓库 → **Actions → Release → Run workflow**，填版本号即可。`release.yml` 并行构建 Windows（Inno Setup）、Linux（AppImage / deb / tar.gz）、macOS（dmg / zip），再由 Windows runner 汇总上传到发布仓库并生成三平台签名清单。仓库 Secrets 需要 `RELEASE_TOKEN` 与 `UPDATE_SIGNING_KEY_PEM`；取消勾选 `publish` 就只出包不发布。

本机手动打包、签名、清单生成与回滚的步骤在 `scripts/` 里有对应脚本；打包配置在 `packaging/omniform.spec`。

发布这一步结束时会自检：Release 里有没有清单登记的各平台主下载、latest 上的 `update.json` 是不是本版、README 下载表里指向该版本的链接是否都通。缺平台时 Release 说明顶部会直接写出缺哪个平台（`--no-verify` 可跳过自检）。

## 🗺️ 目录

```
src/domain/          领域层：模型、端口、模板方法基类
src/application/     应用服务层：外观、注册表、队列、事件总线
src/infrastructure/  基础设施层：引擎适配器、探测器、存储、配置
src/plugins/         格式插件：每类格式一个策略
src/interfaces/      入口层：CLI / Web / 桌面壳
web/                 三入口共用的前端界面
scripts/             引擎检查、打包、发版、文档生成
packaging/           PyInstaller 配置与 Inno Setup 脚本
tools/               内置 FFmpeg / UnRAR / 按需下载的 LibreOffice
data/                配置、转换历史、日志（不含产物）
.runtime/            临时文件与缓存
```

## 📌 硬约束

- 依赖、缓存、日志只落工程目录内；启动脚本把 `TEMP` / `TMP` 重定向到 `.runtime/temp`。转换产物默认落非系统盘的 `OmniForm/output`（见上文），不写系统盘、不随程序卸载消失。
- 不改系统环境变量、不写注册表。
- 端口 8766 起（避开常见服务占用的 8765），被占用时自动顺延。

> 分发给他人时先删掉 `.venv/` 与 `.runtime/`：venv 里记着本机 Python 路径，不应随包分发。

## 📚 文档

| 文档 | 内容 |
| --- | --- |
| [能力矩阵](docs/能力矩阵.md) | 每种输入能转到哪些目标，脚本生成 |
| [命令行手册](docs/命令行手册.md) | 全部子命令、参数与按域示例 |
| [更新日志](CHANGELOG.md) | 每个版本解决了什么问题、怎么验证的 |

架构推演、格式缺口路线图、分卷压缩跨平台校验清单属于内部维护记录，只随源码本地保存，不在仓库里公开。

## ⚖️ 许可

MIT。第三方组件与各自的许可证见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)；内置的 FFmpeg 为 GPLv3 构建，UnRAR 为 freeware 许可（均允许随软件分发）。

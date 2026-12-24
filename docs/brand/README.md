# 品牌素材（设计源）

这里放**设计和再生成**用的原始文件；程序运行时读的是 `src/resources/brand/` 里的定版副本。
改图只改这一份，然后按下面的「同步」一节复制过去。

## 定版文件

| 文件 | 用途 |
| --- | --- |
| `logo-icon-512.png` | 深色主图标：安装器、Windows exe、桌面壳窗口、设置页「关于」、侧栏、favicon（512 档） |
| `logo-icon-light-512.png` | 白底浅色备用图标：浅色背景物料、印刷、商店截图 |
| `logo-symbol-transparent.png` | 透明底独立符号：头像、favicon 备选、贴在其他底色上 |
| `logo-lockup-horizontal.png` | 行楷「万象」+ OmniForm 横版组合：README、关于页头图、官网头图（3:1） |
| `logo.ico` | 多尺寸图标（16/24/32/48/64/128/256）：Windows exe 与安装器 |
| `make_logo.py` | 生成脚本：改色（`TEAL_*` / `PAPER` / `INK`）、改字样、改字体（`XINGKAI`）可重出全套 |

`logo.ico` 无需单独画：脚本末尾用 Pillow 的 `save(..., sizes=[...])` 从 512 图标一次导出。

## 历史稿

`logo-v2-*` / `logo-v3-*` / `logo-v3b-*` / `logo-v4-*` 与 `logo-comparison.png` 是比稿过程，
保留下来是为了知道「为什么最终选这个」，**不进程序包**。

## 同步到程序

```powershell
Copy-Item docs\brand\logo-icon-512.png,docs\brand\logo-icon-light-512.png,
          docs\brand\logo-symbol-transparent.png,docs\brand\logo-lockup-horizontal.png,
          docs\brand\logo.ico -Destination src\resources\brand -Force
```

macOS 用的 `.icns` 由同一张 512 PNG 生成（Pillow 的 ICNS 编码器）：

```python
from PIL import Image
im = Image.open("src/resources/brand/logo-icon-512.png").convert("RGBA")
sizes = [(16, 16), (32, 32), (64, 64), (128, 128), (256, 256)]
im.save("packaging/omniform.icns", format="ICNS",
        append_images=[im.resize(s, Image.LANCZOS) for s in sizes])
```

## 配色

取自 `web/app.css` 的 CSS 变量，改品牌色时两边要一起改：

| 名称 | 值 | 用在哪 |
| --- | --- | --- |
| `TEAL_900` | `#04342c` | 深色图标底色 |
| `TEAL_600` | `#0f6e56` | 箭头、OmniForm 字标 |
| `TEAL_100` | `#9fe1cb` | 四角小块（高光） |
| `PAPER` | `#faf9f6` | 中央窗口 |
| `INK` | `#1a1a19` | 「万象」行楷字标 |

图标概念：四枚小色块（多种格式）汇入一个窗口，窗口内是一对双向箭头（互转），
对应「万般格式，一键万象」。

## 接入点

改完图之后，程序里有这些位置会用（细节见 `docs/架构设计.md` 的 20.34）：

- `src/interfaces/web_api.py`：`/favicon.ico` 与 `/brand/<白名单>`
- `web/index.html` / `web/app.css`：侧栏品牌区、设置页「关于」
- `src/interfaces/desktop.py`：桌面壳窗口图标
- `packaging/omniform.spec`、`packaging/omniform.iss`：exe 与安装器图标
- `scripts/package_portable.py`、`scripts/build_exe.py`：Linux / macOS 包图标

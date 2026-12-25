# 第三方组件与许可证

万象 OmniForm 本体的代码使用 MIT 许可证（见 `LICENSE`）。分发包内可能包含以下独立可执行程序，它们不是本项目代码的一部分，各自保留原许可证。

## FFmpeg

- 组件：`tools/ffmpeg/ffmpeg.exe`、`tools/ffmpeg/ffprobe.exe`
- 版本：`7.1-essentials_build-www.gyan.dev`（Windows x86-64）
- 构建：gyan.dev essentials build，启用 `--enable-gpl --enable-version3`
- 许可证：GNU General Public License v3.0（GPLv3），全文见 `tools/ffmpeg/LICENSE`
- 项目主页：<https://ffmpeg.org/>
- 对应源码：<https://ffmpeg.org/download.html>、<https://github.com/FFmpeg/FFmpeg>
- Linux 构建机的备用源：BtbN/FFmpeg-Builds 的 GPL 静态包（<https://github.com/BtbN/FFmpeg-Builds>，同为 `--enable-gpl --enable-version3`，许可证 GPLv3，全文随包以 `LICENSE.txt` 分发）。主源 johnvansickle 静态构建的 `GPLv3.txt` 同样随包。
- 说明：本项目仅通过命令行调用 FFmpeg，不与其静态链接。再分发时请保留本说明、GPLv3 全文，并按 GPLv3 提供对应源码或有效的源码获取方式。

## UnRAR

- 组件：`tools/unrar/UnRAR.exe`
- 版本：官方 UnRAR 7.30（Windows）
- 许可证：UnRAR freeware 许可，全文见 `tools/unrar/license.txt`
- 说明：仅用于 RAR 只读解压，不用于重建 RAR 压缩算法；允许随软件分发。

## LibreOffice

- 组件：`tools/libreoffice/`（默认不随包分发，由设置页按需下载）
- 版本：26.8.3（Windows x86-64 用官方 MSI；Linux x86-64 用官方 deb 打包，由 `dpkg-deb -x` 解包，未修改任何文件）
- 说明：解包相当于把官方安装内容原样放到项目目录，再分发时仍需遵守 MPL-2.0 （保留许可证与版权声明，修改过的文件须同样以 MPL-2.0 提供）；本项目不对其做改动
- 许可证：Mozilla Public License 2.0（MPL-2.0），全文见 `tools/libreoffice/LICENSE.html`
- 项目主页：<https://www.libreoffice.org/>

## Ghostscript（PDF/A 归档，默认不随包分发）

- 组件：`tools/ghostscript/`、系统包管理器安装的 `gs`，或 `GS_PATH` 指向的可执行文件
- 用途：仅 `pdf-a`（PDF/A-1/2/3 归档）使用，通过命令行调用，不静态链接
- 许可证：GNU Affero General Public License v3.0（AGPLv3）；Artifex 亦提供商业授权
- 项目主页：<https://ghostscript.com/>，源码：<https://git.ghostscript.com/?p=ghostscript.git>
- 说明：本项目**不随分发包捆绑** Ghostscript，只在运行时探测本机是否安装；未安装时
  `pdf-a` 报 `engine.ghostscript_missing` 并给出各平台安装命令。若用户自行把便携版
  放进 `tools/ghostscript/`，再分发时须遵守 AGPLv3（提供完整对应源码，或书面报价
  换取商业授权）。

## Python 依赖

Pillow、pillow-heif、pillow-jxl-plugin、pyarrow、pdf2docx、pypdf、python-pptx、psd-tools、markdown、markdownify、beautifulsoup4、openpyxl、xlrd、xlwt、PyYAML、py7zr、Brotli、lz4、rarfile、cryptography、pyzipper、pywebview 等 Python 包由各自 wheel 携带许可证，安装目录中保留原始 `*.dist-info` 许可证文件。pypdf 为 BSD-3-Clause，xlwt 为 BSD-3-Clause，python-pptx 为 MIT，psd-tools 为 MIT，pillow-jxl-plugin 为 Apache-2.0（内含 libjxl BSD-3-Clause），pyarrow 为 Apache-2.0。OpenEXR 3.5.5 为 BSD-3-Clause（内含 Imath BSD-3-Clause），用于 `.exr` 读写；OpenCV（opencv-python-headless，Apache-2.0）由 pdf2docx 传递引入，同时用于 Radiance `.hdr` 读写。

## 可选组件：extract-msg（默认不安装、不打包）

- 组件：`extract-msg`
- 许可证：GNU General Public License v3.0（GPL-3.0）
- 用途：仅在用户显式安装后读取 Outlook `.msg`
- 说明：为保持主包 MIT 许可，`requirements.txt` 与 PyInstaller 均不包含它；源码树中的 MSG 解析代码只有在用户自行安装该可选依赖后才生效。

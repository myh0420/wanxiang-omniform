# tools/：外部引擎（不入库，按需自备）

仓库不收录这些大体积二进制（`.gitignore` 已排除），从源码跑或拿分发包时需要自己放进来。
放好后用 `python scripts/check_engines.py --versions` 验证；设置页也会显示每个引擎的就位状态。

| 目录 | 用途 | 体积参考 | 缺失影响 |
| --- | --- | --- | --- |
| `tools/ffmpeg/ffmpeg(.exe)`、`ffprobe(.exe)` | 音视频转码与探测 | ≈160MB（Windows）/ ≈80MB（Linux 静态） | 音视频域不可用 |
| `tools/unrar/UnRAR.exe` 或 `tools/unrar/unrar` | RAR 只读解压 | ≈0.5MB | RAR 解压不可用（ZIP/7Z/TAR 不受影响） |
| `tools/libreoffice/program/soffice.exe` | docx → PDF | ≈1.5GB | 文档转 PDF 不可用（PDF→docx 不受影响）；Windows 可在设置页按需下载 |
| `tools/pyarrow/pyarrow/` | Parquet / ORC 读写 | ≈30MB wheel | 列式表格目标隐藏；设置页可按需下载 |
| `tools/jxl/pillow_jxl/` | JPEG XL 读写 | ≈5MB wheel | JXL 目标隐藏；设置页可按需下载 |

## 获取方式（官方渠道）

- **FFmpeg**：<https://ffmpeg.org/download.html>。Windows 用 gyan.dev 的 essentials 构建（`ffmpeg.exe`、`ffprobe.exe`）；Linux 用 johnvansickle 的 amd64 静态构建（`ffmpeg-*-amd64-static.tar.xz`，内含 `ffmpeg`/`ffprobe`/`GPLv3.txt`）。许可证为 GPLv3，随包分发需附 `tools/ffmpeg/LICENSE`（Windows）或 `GPLv3.txt`（Linux）和根目录 `THIRD_PARTY_NOTICES.md`。两条路都由 `python scripts/fetch_tools.py` 自动完成。
- **FFmpeg 备用源**：`johnvansickle.com` 会整站返回 0 字节（2026-12-25 撞过一次，Linux 打包直接卡住）。`scripts/fetch_tools.py` 的主源失败后自动改用 BtbN 的静态包（`https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n9.1-latest-linux64-gpl-9.1.tar.xz`，另一条是 n8.1）。两家的包目录层数不同（备用源是 `<root>/bin/ffmpeg`），挑文件按文件名匹配、取最浅路径，许可证 `LICENSE.txt` / `GPLv3.txt` 一并挑出。备用源用滚动的 `latest` tag，FFmpeg 大版本推进会改资产名，对不上就是 404，跳过继续。
- **UnRAR**：<https://www.rarlab.com/rar_add.htm>。Windows 取 `unrarw64.exe`（自解压）里的 `UnRAR.exe`；Linux 取 `rarlinux-x64-*.tar.gz` 里的 `unrar`。仓库已直接收录 Windows 的 `UnRAR.exe` 与 `license.txt`，Linux 版由 `scripts/fetch_tools.py` 现抓。freeware 许可允许随软件分发，但禁止用其重建 RAR 压缩算法。
- **macOS**：官方没有可信的 arm64 静态 FFmpeg，分发包不自带；`brew install ffmpeg unrar` 后由 PATH 回退生效。CI 遇到 macOS 会跳过准备步骤并打印原因。
- **LibreOffice**：<https://www.libreoffice.org/download/>；Windows 可直接在「设置 → 引擎状态 → 下载安装」完成，程序会下载官方 MSI、校验 SHA-256、用 `msiexec /a` 解包到 `tools/libreoffice/`。手动安装时保持 `program/soffice.exe` 这一层。许可证 MPL-2.0。
- **PyArrow**：<https://pypi.org/project/pyarrow/>；源码 `pip install "wanxiang-omniform[columnar]"`，打包版在设置页按需下载官方 wheel。Apache-2.0。
- **pillow-jxl-plugin**：<https://pypi.org/project/pillow-jxl-plugin/>；源码 `pip install "wanxiang-omniform[jxl]"`，打包版在设置页按需下载官方 wheel。Apache-2.0（wheel 内含 libjxl，BSD-3-Clause）。

## 也可以不放在 tools/ 下

FFmpeg / UnRAR / LibreOffice 支持环境变量指定，优先于内置目录：

```
FFMPEG_PATH / FFPROBE_PATH
UNRAR_PATH
SOFFICE_PATH
```

macOS / Linux 装到系统 PATH（`brew install ffmpeg unrar`、系统包管理器装 LibreOffice）同样能被找到。

## 分发建议

- 只发图片/数据/压缩功能：不带 `tools/` 也能跑，设置页会显示缺失项，不误导。
- 需要全功能：FFmpeg / UnRAR 会随 `scripts/build_exe.py` 复制到 `dist/OmniForm/tools/`；LibreOffice 默认不复制，由设置页按需下载，也可手动放到产物旁的 `tools/libreoffice/`。

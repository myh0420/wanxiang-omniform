# tools/：外部引擎（不入库，按需自备）

仓库不收录这些大体积二进制（`.gitignore` 已排除），从源码跑或拿分发包时需要自己放进来。
放好后用 `python scripts/check_engines.py --versions` 验证；设置页也会显示每个引擎的就位状态。

| 目录 | 用途 | 体积参考 | 缺失影响 |
| --- | --- | --- | --- |
| `tools/ffmpeg/ffmpeg.exe`、`ffprobe.exe` | 音视频转码与探测 | ≈160MB | 音视频域不可用 |
| `tools/unrar/UnRAR.exe` | RAR 只读解压 | ≈0.5MB | RAR 解压不可用（ZIP/7Z/TAR 不受影响） |
| `tools/libreoffice/program/soffice.exe` | docx → PDF | ≈1.5GB | 文档转 PDF 不可用（PDF→docx 不受影响）；Windows 可在设置页按需下载 |
| `tools/pyarrow/pyarrow/` | Parquet / ORC 读写 | ≈30MB wheel | 列式表格目标隐藏；设置页可按需下载 |
| `tools/jxl/pillow_jxl/` | JPEG XL 读写 | ≈5MB wheel | JXL 目标隐藏；设置页可按需下载 |

## 获取方式（官方渠道）

- **FFmpeg**：<https://ffmpeg.org/download.html>；Windows 可用 gyan.dev 的 essentials 构建，解压后把 `ffmpeg.exe`、`ffprobe.exe` 放到 `tools/ffmpeg/`。许可证为 GPLv3，随包分发需附 `tools/ffmpeg/LICENSE`（本仓库已补官方 GPLv3 全文）和根目录 `THIRD_PARTY_NOTICES.md`。
- **UnRAR**：<https://www.rarlab.com/rar_add.htm>；取官方 `unrar` 命令行版本，Windows 把 `UnRAR.exe` 放到 `tools/unrar/`。freeware 许可允许随软件分发，但禁止用其重建 RAR 压缩算法。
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

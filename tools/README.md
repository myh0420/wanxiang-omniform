# tools/：外部引擎（不入库，按需自备）

仓库不收录这些大体积二进制（`.gitignore` 已排除），从源码跑或拿分发包时需要自己放进来。
放好后用 `python scripts/check_engines.py --versions` 验证；设置页也会显示每个引擎的就位状态。

| 目录 | 用途 | 体积参考 | 缺失影响 |
| --- | --- | --- | --- |
| `tools/ffmpeg/ffmpeg.exe`、`ffprobe.exe` | 音视频转码与探测 | ≈160MB | 音视频域不可用 |
| `tools/unrar/UnRAR.exe` | RAR 只读解压 | ≈0.5MB | RAR 解压不可用（ZIP/7Z/TAR 不受影响） |
| `tools/libreoffice/program/soffice.exe` | docx → PDF | ≈1.5GB | 文档转 PDF 不可用（PDF→docx 不受影响） |

## 获取方式（官方渠道）

- **FFmpeg**：<https://ffmpeg.org/download.html>；Windows 可用 gyan.dev 的 essentials 构建，解压后把 `ffmpeg.exe`、`ffprobe.exe` 放到 `tools/ffmpeg/`。许可证为 GPLv3，随包分发需附 LICENSE。
- **UnRAR**：<https://www.rarlab.com/rar_add.htm>；取官方 `unrar` 命令行版本，Windows 把 `UnRAR.exe` 放到 `tools/unrar/`。freeware 许可允许随软件分发，但禁止用其重建 RAR 压缩算法。
- **LibreOffice**：<https://www.libreoffice.org/download/>；Windows 安装包可用 7-Zip 解包，把 `program/`、`share/` 等目录整体放到 `tools/libreoffice/`（保持 `program/soffice.exe` 这一层）。许可证 MPL-2.0。

## 也可以不放在 tools/ 下

三个引擎都支持环境变量指定，优先于内置目录：

```
FFMPEG_PATH / FFPROBE_PATH
UNRAR_PATH
SOFFICE_PATH
```

macOS / Linux 装到系统 PATH（`brew install ffmpeg unrar`、系统包管理器装 LibreOffice）同样能被找到。

## 分发建议

- 只发图片/数据/压缩功能：不带 `tools/` 也能跑，设置页会显示缺失项，不误导。
- 需要全功能：把 `tools/` 一起打包，或在 `dist/OmniForm/` 旁边放一份（`scripts/build_exe.py` 会自动复制已存在的 `tools/`）。

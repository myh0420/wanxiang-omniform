<p align="center">
  <img src="src/resources/brand/logo-lockup-horizontal.png" alt="OmniForm" width="420">
</p>

<p align="center">Any format in, one click out — a file converter that runs entirely on your machine.</p>

<p align="center">
  <img alt="version" src="https://img.shields.io/badge/version-1.66.0-2f7d63">
  <img alt="platform" src="https://img.shields.io/badge/Windows%20%C2%B7%20Linux%20%C2%B7%20macOS-x64%20%2F%20arm64-555555">
  <img alt="python" src="https://img.shields.io/badge/Python-3.10%2B-3776ab">
  <img alt="license" src="https://img.shields.io/badge/license-MIT-2f7d63">
  <img alt="offline" src="https://img.shields.io/badge/uploads-none-555555">
</p>

<p align="center"><a href="README.md">简体中文</a> ｜ <b>English</b></p>

<p align="center"><img src="docs/images/home.png" alt="Home" width="860"></p>

> This is the English entry point: install, workflow and the capability map. The Chinese
> [README.md](README.md) is the exhaustive reference, and engineering docs under `docs/`
> are Chinese-only by policy — see [Docs language policy](#docs-language-policy).

## 🧰 What it is

- **116 input formats, 1903 conversion routes** across images, audio/video, PDF and Office, spreadsheets, subtitles, config files, archives and fonts.
- **Everything runs locally.** No upload, no queue, no network needed — it works offline.
- **One engine, three front ends**: desktop window, browser UI, and CLI. A phone on the same Wi-Fi can act as a remote.
- **Preview before download**: PDF, images, audio/video, Markdown, Word, PowerPoint and Excel all open in an in-app viewer.
- **Outputs are checked after each job**: a structure pass (PDF page count, Office package integrity, media duration…) flags anything off right on the task card. Outputs can be filed by date, source folder or kind, and same-name files renamed, overwritten or skipped as you choose.
- **Batches come with a report**: a CLI batch ends with a succeeded/skipped/failed summary and can `--report` it to md, csv or json; the history page exports the same report in one click — ready to hand in, paste into a chat, or archive.
- **A folder is a valid input too**: give the CLI a directory and it expands it into files one by one (recursive by default; `.git/`, `~$draft.docx` and half-downloaded `.part` files are not treated as work; archive targets are the exception — there the whole folder is still bundled into one package). `--dry-run` shows how many jobs would be created, what each file turns into and which ones get skipped before you commit.
- **It tells you when it is done, and closing the window does not stop it**: the desktop build sits in the tray and only pops a system notification when the window is not in front, saying finished / skipped / failed separately. Closing the window just hides it — a running transcode keeps going, and the tray menu brings the window back or quits. Both switches live in Settings → Desktop alerts and apply from the next job on.

The live capability list is generated from code by `scripts/gen_capabilities.py` — see [docs/能力矩阵.md](docs/能力矩阵.md).

## 🚀 Three-step flow

1. Drop a file (or a whole folder) onto the window.
2. Pick a target format. The list is grouped (Common / Document / Archive …), and hovering a format explains what it does and where it stops.
3. Hit **Start**. The task card shows live progress, then the absolute output path plus four actions: download, reveal in folder, preview, and phone pickup.

<p align="center"><img src="docs/images/formats.png" alt="Format picker" width="860"></p>

*Once a file is in, targets appear grouped, with the common parameters one row below.*

The finished task card looks like this — output path, download, reveal in folder, preview and phone pickup, all in one place:

<p align="center"><img src="docs/images/task-card.png" alt="Task card" width="330"></p>

Batch files queue together; long jobs can be cancelled; transient failures (file locked, engine busy) are retried once by the server, and the card says so.

A few things that save the repeat work:

- **Searchable format wall**: the box at the top matches target name, extension and category — type `pdf` for every PDF tool, or a group name for that group. Hitting results are ranked and tagged "85 of 100 matches"; clear it to get the whole list back.
- **My shortcuts**: pin a preset from the Presets page and it lands under the drop zone on Home; one click starts converting with those parameters. Six at most.
- **Folder watch, now in the UI**: add a watch item (folder, target, rules, output folder) and drop a file in — it converts on arrival and lands in that item's output folder. Previously command line only. A watch item can also take a saved preset, so "screenshots in, webp 88 at 1600px out" works unattended; parameters are read at conversion time, so editing the preset updates a running watch.
- **Adjustable concurrency**: Settings → "Files converted at once", 1/2/3/4/6/8/12/16, defaulting from your core count (12 cores → 6). Takes effect immediately without interrupting running jobs, and works both up and down (the old implementation only worked upwards). Audio/video stays at 2 and Office documents at 1; the hint says why.
- **Refresh without losing work**: press F5 and the queue still knows what you handed it — running jobs keep reporting progress and can still be cancelled, finished ones are ready to download or open (up to the last 5 within 10 minutes). Same when a phone goes to the background and comes back. Switching language also redraws task cards already on screen, so an English UI no longer keeps a Chinese "queued".

## 👀 Preview where the file lands

The viewer is a full-screen layer with paging, swipe, keyboard paging, fit-to-screen vs actual size, and a source toggle for Markdown.

The text on a page image is not painted shut: **you can drag-select and copy it like a web page**; hit **Find** in the top right (or just press `Ctrl+F`) to search the whole document, with matches highlighted and previous / next hopping across pages. Dragging to select is painful on a phone, so the toolbar also has **Copy page** — one tap takes the whole page, line by line. For the whole document (proofreading, plagiarism check, archive), **Export text** drops a `.txt` next to nothing: PDFs page by page, spreadsheets as TSV, named after the product so double-clicking opens it in Notepad.

| Output | How it previews |
| --- | --- |
| PDF, images | Page-by-page rendering, vertical thumbnail strip for jumping |
| Word, PowerPoint, ODP | Paginated first, then shown (slow once, cached afterwards); page numbers match the original |
| Excel, ODS | Rendered as a real grid with A/B/C column headers and row numbers, sticky header; caps at 300 rows / 40 columns and says so |
| Markdown, text, subtitles | Rendered or read-only source |
| Audio, video | Plays inline; stops when the layer closes |

<p align="center"><img src="docs/images/preview-pdf.png" alt="PDF preview" width="860"></p>

*On wide screens the thumbnails sit in a vertical strip on the left — click one to jump; narrow screens fold it to a bottom bar.*

<p align="center"><img src="docs/images/preview-find.png" alt="Find inside a preview" width="860"></p>

*The find bar spans the row under the title: matches get an amber block and the current one an extra outline, with “n of m” counting and cross-page hopping.*

<p align="center"><img src="docs/images/preview-sheet.png" alt="Spreadsheet preview" width="860"></p>

*Spreadsheets are not read as plain text: real rows and columns, with column letters and row numbers.*

Preview resolves a *job id* to its artifact and refuses anything outside the output roots — there is no arbitrary path read.

## 📱 Phone as a remote

Enable **Phone access** in settings, then scan the QR code from a phone on the same Wi-Fi and enter the 6-digit code.

- The phone can pick formats, upload files, shoot a photo straight into the drop zone (no trip through the gallery), start conversions, watch progress and fetch results.
- The phone cannot change settings or install engines — those stay on the desktop.
- Files are still converted only on this computer; the phone is a remote and a pickup window, nothing is relayed through a server.

<p align="center"><img src="docs/images/settings.png" alt="Phone access" width="860"></p>

*Flip the switch and the QR code plus 6-digit code appear on the spot; the note beside them lists what a phone may and may not change.*

<p align="center"><img src="docs/images/mobile-preview.png" alt="Phone preview" width="260"></p>

*The same PDF opened on a phone: thumbnails fold into a footer strip, one tap to a page.*

## ⬇️ Download

Current version **1.66.0**. Every package ships with a matching `.sha256` file.

| Platform | Packages | Size | Notes |
| --- | --- | --- | --- |
| Windows x64 | [Setup exe](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.66.0/OmniForm-Setup-1.66.0.exe) | 209 MB | Bundles FFmpeg and UnRAR |
| Linux x64 | [AppImage](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.66.0/OmniForm-1.66.0-linux-x86_64.AppImage) · [deb](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.66.0/OmniForm-1.66.0-linux-amd64.deb) · [tar.gz](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.66.0/OmniForm-1.66.0-linux-x86_64.tar.gz) | 290 / 251 / 313 MB | AppImage self-updates; deb via `sudo dpkg -i` |
| macOS arm64 | [dmg](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.66.0/OmniForm-1.66.0-macos-arm64.dmg) · [zip](https://github.com/myh0420/wanxiang-omniform-releases/releases/download/v1.66.0/OmniForm-1.66.0-macos-arm64.zip) | 168 / 157 MB | No engines bundled; `brew install ffmpeg unrar` first |

None of the packages are code-signed: Windows warns about an unknown publisher, and macOS needs right-click → Open the first time. In-app updates do not depend on signing — the manifest is Ed25519-signed and the package must match its SHA-256 byte for byte, which proves who published it and that the bytes are unchanged.

Update manifest: <https://github.com/myh0420/wanxiang-omniform-releases/releases/latest/download/update.json> (keys `windows-x64`, `linux-x64`, `macos-arm64`; only platforms actually built in that run are listed).

## 🛠️ Run from source

**Windows**: double-click `安装依赖.bat` (creates a local `.venv`, installs `requirements.txt`, then self-checks), then pick an entry point:

| Entry | How | Notes |
| --- | --- | --- |
| Desktop | `启动-桌面版.bat` | Native window, port assigned automatically |
| Browser | `启动-网页版.bat` | Opens the browser only after the server is ready; falls back from 8766 when busy |
| CLI | `.venv\Scripts\python.exe src\interfaces\cli.py convert photo.jpg webp -q 85` | For scripts and scheduled jobs |

**macOS / Linux**: `bash install.sh`, then `启动-桌面版.sh` / `启动-网页版.sh`, or `.venv/bin/python src/interfaces/cli.py ...`. The Linux desktop shell needs system WebKit (`libwebkit2gtk-4.1-0`); the browser and CLI entries do not.

The desktop tray and finish notifications come from `pystray` (listed in `requirements.txt`). If it cannot be installed the app still starts: the settings page says plainly that this build has no tray component, closing the window quits, and everything else works as before.

Outputs go to **`OmniForm/output` on a non-system drive** by default (any extra disk such as `E:` wins; only when there is no extra disk does it fall back to `Documents\OmniForm\output`, then your home folder, then the program data folder) — never inside the install directory and never piling onto the C: drive. To keep everything under one work root (say `E:\AI`), set the `OMNIFORM_WORK_ROOT` environment variable and outputs land in `<root>\OmniForm\output`. Change it on the settings page, or override per run with `-o/--output`. Existing files are never overwritten by default — same names get `-1`, `-2` (you can switch to overwrite, or to skip-when-already-there, on the settings page).

## 🗂️ Capability overview

| Domain | Examples | Real boundaries |
| --- | --- | --- |
| Images | JPG / PNG / WebP / GIF / TIFF / BMP / HEIC / AVIF / TGA / PPM / JP2 / JXL / HDR / EXR / DDS; PSD read + layer export; multi-size ICO; images to PDF | HEIC/AVIF need pillow-heif; JXL and EXR are optional; HDR/EXR handled in linear light, same-format copies skip re-encoding |
| Audio / video | MP4 / MKV / MOV / AVI / WMV / FLV / TS / MXF / M2TS and 15 audio formats; GIF/WebP, frame and storyboard extraction, audio extraction, subtitle burn-in, loudness normalisation, trimming, re-encode params | Needs FFmpeg (bundled on Windows/Linux); MKV subtitles pass through, MP4/MOV become mov_text, WebM drops them |
| Documents | PDF ↔ docx both ways; Office/ODF/RTF/TXT/HTML/MD → PDF; split/merge/delete/reorder/insert/decrypt/crop/watermark/compress/forms; PDF → PPTX (fidelity or editable), XLSX, EPUB, text | docx → PDF and slide rasterising need LibreOffice (one-click install on Windows/Linux); scanned PDFs need OCR first |
| Spreadsheets | CSV / TSV / JSON / JSONL / XLSX / XLS / ODS / Avro both ways; Parquet / ORC with optional PyArrow; DBF / SQLite read-only | Formulas and number formats survive an xlsx re-save; xls 65535-row limits split into extra sheets and say so |
| Subtitles | SRT / VTT / ASS / TTML / SBV / SAMI / LRC | Colours and positions survive ASS ↔ VTT ↔ TTML; SRT keeps text only |
| Config | JSON ↔ YAML / TOML / INI / properties / XML | Multi-document YAML, XML namespaces, comments and CDATA round-trip; DTD and entity declarations are rejected |
| Archives | ZIP / 7Z / TAR family; single-file GZ / XZ / BZ2 / ZST / BR / LZ4; RAR read-only; encrypted ZIP/7Z; split volumes | Cross-platform filenames, Zip Slip protection, no half-written leftovers; extraction limits guard against zip bombs |
| Fonts | TTF / OTF / WOFF / WOFF2; codepoint subsetting | Container swap only, glyphs untouched; `ttf ↔ otf` would rebuild curves and is refused with an explanation |

Full per-target parameters and limits: [docs/能力矩阵.md](docs/能力矩阵.md) and [docs/命令行手册.md](docs/命令行手册.md).

## ⚙️ External engines

Most targets work out of the box. A few need an external engine; when one is missing the app names it and how to install it rather than pretending to succeed.

| Engine | Used for | Where to get it |
| --- | --- | --- |
| FFmpeg | All audio/video targets | Bundled on Windows/Linux; `brew install ffmpeg` on macOS |
| UnRAR | RAR extraction | Bundled on Windows/Linux; `brew install unrar` on macOS |
| LibreOffice | Office → PDF, slide rasterising, docx → HTML | One-click download in settings (MSI on Windows, deb on Linux, resumable); `brew install --cask libreoffice` on macOS |
| Ghostscript | PDF/A archiving | `winget install ArtifexSoftware.GhostScript` / `brew install ghostscript` / `apt install ghostscript` |
| RapidOCR | Higher OCR accuracy | Download in settings (~31 MB of wheels), or use the built-in Windows recogniser |
| PyArrow | Parquet / ORC | `pip install -e ".[columnar]"` or install from settings |

Licences and the impact of each missing engine: [tools/README.md](tools/README.md). Check what is in place with `python scripts/check_engines.py --versions`.

## 🛡️ Safety and limits

The web UI binds to localhost and enforces same-origin: `Host` must be `127.0.0.1` / `localhost` / `[::1]`, and requests carrying an `Origin` must match the current port, otherwise 403 (defence against DNS rebinding and cross-site form posts).

| Limit | Default | Environment variable |
| --- | --- | --- |
| Upload size | 4096 MB | `OMNIFORM_MAX_UPLOAD_MB` |
| Extracted total size | 8192 MB | `OMNIFORM_MAX_EXTRACT_MB` |
| Archive entries | 200000 | `OMNIFORM_MAX_EXTRACT_ENTRIES` |

Uploads and downloads stream in 1 MB chunks and are never held in memory as a whole; CSV/TSV/XLSX writers prefix cells starting with `=`, `+`, `@` so Excel does not treat them as formulas.

"Clear cache" in settings only removes the preview layout cache, the temp folder, downloaded engine packages and `.route-tmp`. Conversion outputs, installed language packs and your own files are never touched, and files that are in use are skipped rather than failing the cleanup.

## ⌨️ CLI

```bat
.venv\Scripts\python.exe src\interfaces\cli.py convert report.pdf docx
.venv\Scripts\python.exe src\interfaces\cli.py convert book.pdf pdf-shrink --target-kb 2000
.venv\Scripts\python.exe src\interfaces\cli.py convert table.csv xlsx
.venv\Scripts\python.exe src\interfaces\cli.py convert big-folder zip-split --volume-size 100
.venv\Scripts\python.exe src\interfaces\cli.py watch D:\inbox --target jpg --output D:\out
.venv\Scripts\python.exe src\interfaces\cli.py targets photo.jpg
.venv\Scripts\python.exe src\interfaces\cli.py update check --json
```

`convert` handles one or many files, `targets` lists what a source can become, `watch` converts a folder as files arrive, and `locales` / `update` manage language packs and upgrades. `--option key=value` passes any engine parameter without a dedicated flag. The complete reference lives in [docs/命令行手册.md](docs/命令行手册.md) (Chinese).

## ❓ FAQ

<details>
<summary>Why does Windows call the installer an unknown publisher?</summary>

No package is code-signed. In-app updates rely on the Ed25519-signed manifest plus a byte-exact SHA-256 match, which already proves the publisher and the payload; what is missing is only the OS-level certificate. Build from source or sign it yourself if that matters.
</details>

<details>
<summary>macOS refuses to open the app.</summary>

Right-click → Open, or allow it under System Settings → Privacy & Security. Environments that force Gatekeeper policy need a properly signed build.
</details>

<details>
<summary>Word → PDF hangs or says an engine is missing.</summary>

Those targets need LibreOffice. On Windows and Linux install it from Settings → Engines (Windows ~359 MB MSI, Linux ~211 MB of debs, no root required, resumable); the installer runs `soffice --version` afterwards and fails loudly if it does not start. On macOS use `brew install --cask libreoffice` or point `SOFFICE_PATH` at it.
</details>

<details>
<summary>Why do Word and PowerPoint need a few seconds on first preview?</summary>

They are paginated through LibreOffice first, then cached under `.runtime/preview_pdf/` — later opens are instant. If pagination fails, the viewer falls back to a text layout and tells you why.
</details>

## 🧪 Development

```bat
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m pytest                       :: smoke + 40+ suites against real engines
.venv\Scripts\python.exe -m pytest tests\test_smoke.py   :: fast subset

:: fast set: suites related to the current change, about 4 minutes
set OMNIFORM_SUITE_SET=fast
.venv\Scripts\python.exe -m pytest tests -q

:: follow a full run from another window
powershell Get-Content .runtime\temp\suite_progress.log -Wait
```

A full serial run takes forty-odd minutes (the heaviest suite, `test_web_async`, is about 3 minutes — nothing hangs), so every suite prints `[开始]/[结束]` lines and appends them to `.runtime/temp/suite_progress.log`; per-suite output lands in `.runtime/temp/suite_logs/`. Timeouts kill the whole process tree (`taskkill /F /T`), including the FFmpeg / LibreOffice children a suite spawns, so a stray handle can no longer make the timeout hang.

**Do not use `-n`**: on this 12-core box it does finish in 14 minutes, but `test_svg` goes from 41 s to 300 s and `test_document_pdf` from 100 s to 588 s and fails — they fight over the same LibreOffice. Serial is slower but trustworthy.

Suite artifacts always go to `.runtime/temp/suite_out` inside the repo (`tests/_suite_paths.py` sets `OMNIFORM_OUTPUT`, which overrides the output directory from settings) and never into your own output folder. Point it elsewhere with `set OMNIFORM_OUTPUT=D:\somewhere\out`.

Four layers (interface / application / domain / infrastructure) with dependency inversion; the domain layer imports no third-party library. After changing a format, run `python scripts/gen_capabilities.py --check` to catch documentation drift. Architecture notes, the format-gap roadmap and the split-archive interoperability checklist are internal maintainer records and stay out of the public repository.

## 📦 Packaging and releases

Releases are built in CI: repository → **Actions → Release → Run workflow**, enter a version. `release.yml` builds Windows (Inno Setup), Linux (AppImage / deb / tar.gz) and macOS (dmg / zip) in parallel, then a Windows runner uploads everything and writes the signed three-platform manifest. Repo secrets: `RELEASE_TOKEN` and `UPDATE_SIGNING_KEY_PEM`; unchecking `publish` builds artifacts only.

## 🗺️ Layout

```
src/domain/          domain layer: models, ports, template-method bases
src/application/     application layer: facade, registry, queue, event bus
src/infrastructure/  infrastructure: engine adapters, detectors, storage, config
src/plugins/         one policy per format family
src/interfaces/      entry layer: CLI / web / desktop shell
web/                 shared front end for all three entries
scripts/             engine checks, packaging, releases, doc generators
packaging/           PyInstaller spec and Inno Setup script
tools/               bundled FFmpeg / UnRAR, on-demand LibreOffice
```

## 📌 Hard constraints

- Dependencies, caches and logs stay inside the project directory; launchers redirect `TEMP` / `TMP` to `.runtime/temp`. Converted files go to `OmniForm/output` on a non-system drive (see above), so nothing piles onto C: and nothing disappears on uninstall.
- No system environment variables are modified and nothing is written to the registry.
- Port 8766 onwards, falling back when busy.

> Before handing the folder to someone else, delete `.venv/` and `.runtime/`: the venv records absolute paths from this machine.

## 📚 Docs

| Document | Contents |
| --- | --- |
| [Capability matrix](docs/能力矩阵.md) | Every input and its reachable targets, generated from code |
| [CLI manual](docs/命令行手册.md) | All subcommands, flags and per-domain examples (Chinese) |
| [Changelog](CHANGELOG.md) | What each release fixed and how it was verified (Chinese) |

Architecture notes, the format-gap roadmap and the split-archive interoperability checklist are kept locally by the maintainer and are not published in the repository.

## 🔤 Docs language policy

Engineering docs under `docs/` are written in Chinese; only `README.md` / `README.en.md`
are maintained in both languages. Feature names, format names and error codes stay in
their original spelling so they can be searched verbatim.

## ⚖️ Licence

MIT. Third-party components and their licences: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The bundled FFmpeg is a GPLv3 build and UnRAR is freeware — both may be redistributed with the application.

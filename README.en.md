<p align="center">
  <img src="src/resources/brand/logo-lockup-horizontal.png" alt="OmniForm" width="440">
</p>

# OmniForm (万象)

*Any format, one click.* — a cross-platform file format converter that runs entirely on
your machine and never uploads your files.

[简体中文](README.md) ｜ **English**

> This is the English entry point. It covers install, usage and the capability map.
> The Chinese [README.md](README.md) is the authoritative, exhaustive reference
> (every CLI flag, every test suite); engineering docs under `docs/` are Chinese-only
> by policy — see [Docs language policy](#docs-language-policy).

## What it does

Images, audio/video, documents, spreadsheets, structured config, subtitles, archives —
converted locally with three front ends sharing one engine:

- **Web UI** — `http://127.0.0.1:8766`, same-origin checked, chunked upload/download
- **Desktop app** — native window via pywebview
- **CLI** — `convert` / `targets` / `watch` / `locales`

Interface and messages ship in **简体中文 / English / العربية** (RTL-aware), and additional
language packs can be installed from a signed online catalog.

## Download

Current source version: **1.51.0**. 1.51.0 turns four places that used to claim support but quietly dropped data into places that carry it through. Multi-document YAML (separated by `---`) used to yield only the first document and silently discard the rest; it now arrives as `{"$documents": [...]}` and is written back as a real multi-document stream, so tools like `kubectl apply -f` no longer treat the whole array as one object. XML namespaces used to be flattened away entirely; the `xmlns` / `xmlns:prefix` declarations are now kept on the root (`@xmlns`, `@xmlns:prefix`) and prefixed names such as `dc:creator`, `dc:id` and `xml:lang` survive both into JSON and back out to XML. Reversibility of single-element arrays is opt-in: preset `xml_array_marker=true` adds `array="true"`; the default writes nothing, so a server validating against an XSD is not rejected, while files that do carry the marker still read back as arrays. ASS subtitles used to have every `{...}` override tag deleted during parsing, losing bold, colour and `\an` placement, so a convert to SRT produced one line of plain white text; the parser now reads the `[V4+ Styles]` baseline and stacks inline overrides on top, writes `<b><i><u>` plus `{\anN}` to SRT and `<c.rrggbb>` classes with a STYLE block and cue settings (`line:0% align:center`) to VTT, and rebuilds `{\b1}`, `{\c&HBBGGRR&}` and `{\anN}` when writing ASS back. SRT has no colour model of its own, so colour is only preserved between ASS and VTT — stated plainly in the docs rather than glossed over. Two hard dependencies on LibreOffice are gone as well: SVG to PNG/PDF falls back to PyMuPDF's built-in SVG interpreter when LibreOffice is missing (LibreOffice is still preferred when present, and a double failure reports both reasons), and CSV/TSV/JSON to PDF no longer takes the `→ XLSX → LibreOffice` two-hop route — PyMuPDF lays the table out directly, repeating the header on every page, wrapping long cells, banding alternate rows, paginating automatically, A4 portrait by default with `pdf_landscape` and `pdf_font_size` (5–20) to adjust, and the built-in `china-s` font for CJK. 1.50.0 reads the layout before it writes: two-column and multi-column pages (papers, newspapers, manuals) store text in content-stream order, which is frequently "left column paragraph 1 → right column paragraph 1 → left column paragraph 2" — positionally correct, unreadable once extracted. This release adds line-level layout analysis: every text line is projected on the x axis to find column gutters, and multi-column pages are reordered as "full-width headings split the page into bands → left before right inside a band → top to bottom inside a column". Plain-text exports now come out in reading order, and Editable PPTX no longer stuffs both columns into one text box — lines of the same paragraph are merged back into one box, one paragraph per line, keeping the PDF's own line pitch. Single-column documents are byte-for-byte unchanged. A related defect is fixed at the same time: PyMuPDF's table finder treats "left column + gutter + right column" as an unruled table and swallows the whole page into cells — a region must now contain real horizontal and vertical rules to count as a table. 1.49.0 turns tables in the **Editable PPTX** export from loose text boxes into real PowerPoint tables: ruled tables are recognised, rebuilt with `add_table`, given the PDF's own column edges, a bold first row as the header, and the text inside them is no longer drawn twice as text boxes. Tables without ruling still fall back to text boxes, and oversized tables (>4000 cells) are skipped instead of blowing up the layout. 1.48.0 adds an export that rebuilds a PDF's text layer as real text boxes: the new target **Editable PPTX** (`pptx-editable`) creates one text box per PDF text block, sizes the canvas from the page's own point dimensions instead of forcing a 4:3/16:9 template, and keeps each span's size, colour, bold and italic flags, so mixed Chinese/Latin paragraphs stay separate runs. The original **PPTX slides** target still renders each page as an image — pixel-faithful but not editable; the two sit side by side, pick by intent. A PDF with no text layer at all fails outright and points at PDF OCR first, so you never get a deck that opens blank. All three platform jobs were green this time, so the macOS package is back. 1.47.1 stops one broken platform from sinking a whole release: the engine-package downloader now rejects a payload on the spot (0 bytes, a short body, or an HTML error page), retries three times with 2 s / 4 s backoff, and falls back from the primary FFmpeg mirror to BtbN's GPL static build (both tarball layouts are picked correctly, licence included). On the release side, if one platform's packaging job gets preempted or killed by an upstream outage, the other platforms still publish and the manifest simply omits the missing key — older clients then say "no automatic update package for this platform yet, please download it from the releases page". 1.47.0 makes engine-package downloads resumable and lets Linux install LibreOffice in one click: a dropped connection continues from the bytes already on disk, a server that ignores `Range` restarts cleanly instead of gluing two versions together, and on Linux the official 42-`.deb` bundle is unpacked with `dpkg-deb -x` into `tools/libreoffice/` without root — after which OmniForm really runs `soffice --version` with a throwaway profile before reporting success. 1.46.0 adds PDF/A archiving (`pdf-a`, PDF/A-1/2/3): Ghostscript performs the real conversion, then OmniForm verifies the XMP `pdfaid` claim, the `OutputIntent` and full font embedding; if any check fails the job fails with the missing item named and the file stays in the output folder — it never claims compliance it does not have. Without Ghostscript the target reports `engine.ghostscript_missing` with per-platform install commands. Releases run entirely in CI: one dispatch builds Windows, Linux and macOS in parallel and a single Windows runner uploads every asset plus the signed three-platform manifest. Both the Windows and Linux packages ship FFmpeg and UnRAR. 1.44.0 lets the Linux AppImage update itself in place — back up the old image, stage the new one beside it, swap atomically, verify the new build really starts, roll back on failure; the `.deb` still needs `sudo dpkg -i`. 1.45.0 gives document-engine failures real error codes (LibreOffice start / conversion / timeout / busy, docx→HTML) with Chinese, English and Arabic messages, and moves parameter validation ahead of the engine check, so a machine without ffmpeg reports "audio targets have no picture, resolution does not apply" instead of a vague "engine not ready".

| Platform | Artifact | Notes |
| --- | --- | --- |
| Windows | `OmniForm-Setup-1.50.0.exe` (207,786,474 B, sha256 `a3a2e4bfd38f6605316115b43887a6bf29090870b0661bf9f0040039bd64f0c1`) | Bundles FFmpeg + UnRAR; LibreOffice and OCR packs download on demand (resumable); PDF/A needs Ghostscript; **unsigned** |
| Linux | `OmniForm-1.50.0-linux-x86_64.AppImage` (288,782,840 B, sha256 `d19e7ef7cb81a1d5f98a89427b87230e12f2e1d2d249a3030e4328d61b78b858`, **self-updates in place**), `...-linux-amd64.deb` (250,006,174 B, `553005d4d3cbab0069442faf90834a95223cc5f4645e9cee77d0a9430e8f1897`), `...-linux-x86_64.tar.gz` (311,759,270 B, `e085b0309c2a719074a6ce79193d6a3d2d4bb5c145bc2e6c8c184eb8a9cd5996`) | **unsigned**; bundles a static FFmpeg + `unrar`; LibreOffice installs from Settings in one click (no root, resumable); PDF/A needs `apt install ghostscript` |
| macOS (arm64) | `OmniForm-1.50.0-macos-arm64.dmg` (167,302,018 B, sha256 `03f0da70e391a294baa074a20fb446547161cb369cdd7cce42d19f65e7d389b8`), `...-macos-arm64.zip` (156,835,865 B, `c920fa8363f141547d49ae0080e0736018e3ddc4119da4cc9cd8d41d43f6044a`) | **unsigned and unnotarized**; right-click → Open on first launch to get past Gatekeeper; **no bundled engines** — run `brew install ffmpeg unrar` first (and `brew install ghostscript` for PDF/A). The macOS job passed on the first attempt for this release |

- Release page: <https://github.com/myh0420/wanxiang-omniform-releases/releases/tag/v1.50.0>
- Update manifest: <https://github.com/myh0420/wanxiang-omniform-releases/releases/latest/download/update.json> (platforms: `windows-x64`, `linux-x64`, `macos-arm64`)

Because the installer is **not code-signed**, Windows may warn about an unknown publisher. In-app upgrades no longer need the switch: if the manifest passes Ed25519 verification and the downloaded installer matches the manifest's SHA-256 byte for byte, an unsigned installer is accepted — those two checks prove who published it and that it is that exact file; only the OS code-signing certificate is missing. "allow unsigned builds (Beta)" now only matters when the manifest itself is unsigned (local or self-hosted source). Bad signatures, expired certificates and untrusted roots are still rejected, and a manifest that claims a `publisher` / `signer_thumbprint` without a signature is always refused.
On macOS, install 1.43.5 manually once — the 1.43.4 Mac client does not know the `macos-arm64` key yet — and in-app upgrades work from then on.
The manifest itself *is* signed (Ed25519, key id `CF8A45C1A8EB6FFF`).

## Quick start (Windows)

1. Run `安装依赖.bat` once — it creates a project-local `.venv` and installs `requirements.txt`.
2. Pick a front end:
   - **Web**: `启动-网页版.bat` — the browser opens only after the port is actually accepting connections; if 8766 is taken it moves to 8767, 8768… and prints the real URL.
   - **Desktop**: `启动-桌面版.bat`
   - **CLI**:
     ```
     .venv\Scripts\python.exe src\interfaces\cli.py convert photo.jpg webp -q 85
     .venv\Scripts\python.exe src\interfaces\cli.py targets photo.jpg
     ```

Output goes to `data/output/` unless you pass `-o/--output`; existing files are never
overwritten (`-1`, `-2` suffixes are added instead).

## Quick start (macOS / Linux)

```bash
bash install.sh                 # finds python3, builds .venv, installs and verifies deps
bash 启动-网页版.sh              # or 启动-桌面版.sh
.venv/bin/python src/interfaces/cli.py convert config.json xml --option xml_array_marker=true
.venv/bin/python src/interfaces/cli.py convert signups.csv pdf --option pdf_landscape=true --option pdf_font_size=9
```

`--option key=value` is the generic pass-through for engine presets: repeatable, last one wins, so an engine parameter does not need its own argparse flag. Values are restored by literal: `true/false/yes/no/on/off` become booleans, bare integers and decimals become numbers, everything else stays a string (so `12pt` is not mistaken for a number). A bare `--option` without `=` exits non-zero with the expected form instead of being silently dropped. Currently useful ones: `xml_array_marker=true` (mark single-element arrays with `array="true"` when writing XML; off by default), `pdf_landscape=true` and `pdf_font_size=9` (direction and 5-20 pt size for the direct table → PDF layout).

Linux desktop mode needs system WebKit (`libwebkit2gtk-4.1-0`); the web UI and CLI do not.

## Capability map

| Domain | Highlights |
| --- | --- |
| Images | JPG / PNG / WebP / GIF / TIFF / BMP / HEIC / AVIF / TGA / PPM / PGM / PCX / JP2 / JPEG XL / HDR / EXR / DDS, PSD read + layer export, animated GIF ↔ WebP with all frames, EXIF orientation, longest-edge batch resize, multi-size ICO, SVG → PNG/PDF, images → PDF |
| Audio / video | MP4 / MKV / WebM / MOV / AVI / WMV / FLV / TS / MPG / 3GP / M4V / OGV / VOB / ASF / MXF / M2TS / 3G2; audio incl. MP3 / WAV / FLAC / M4A / AAC / OGG / Opus / WMA / AIFF / MKA / AMR / AC3 / EAC3 / DTS / WV, APE / DSF read-only, ALAC lossless output; multi-track + subtitle preservation, subtitle burn-in, loudness normalisation (-16 LUFS), fade, gain/peak limit, trim, GIF/WebP, frame grab, frame sequences, storyboard sheets |
| Documents | PDF ↔ docx both ways (headings restored from PDF bookmarks), Office/ODF/RTF/TXT/HTML/MD → PDF, PDF split / per-page PNG / merge / delete pages / reorder / insert pages / decrypt / crop / watermark / lossless shrink / forms list + fill + create / info / metadata / stamp / page numbers / bookmarks / encrypt / n-up / booklet / flatten / shrink images / volumes / paper size / auto-crop / attachments / page labels / link list / image split / bookmark shift / delivery check / redaction / form values / blank-page removal / metadata scrub / auto bookmarks / tile watermark / annotations / annotation stats / bookmark numbering / keyword search / diff / form refill / font list / attachments / case numbers / bookmark export + refill + transplant / image-only PDF / long image / white border / multi-page TIFF / thumbnail sheet / crop marks / signature split / bleed / fold marks / registration marks / preflight / colour list / tiling / tiling preview / mirror bleed / binding marks / gutter / spine, PDF → PPTX / editable PPTX (text layer rebuilt as real text boxes, ruled tables rebuilt as real PowerPoint tables with the PDF's own column edges; shapes and pictures are not) / XLSX / EPUB / single-file HTML, PPT/PPTX/ODP → per-slide PNG/JPG, docx → single-file HTML, EML/MSG → HTML/TXT/PDF |
| Text | Markdown ↔ HTML ↔ TXT, Markdown → PDF/docx through the HTML route, HTML/TXT/RTF/ODT → docx |
| Data | CSV / TSV / JSON / JSONL / XLSX / XLS / ODS / Avro both ways, Parquet / ORC both ways with optional PyArrow, DBF / SQLite read-only, table → Markdown / single-file HTML, HTML/Markdown tables → XLSX |
| Config | JSON ↔ YAML / TOML / INI / properties / XML, nested structures and CJK round-trip |
| Subtitles | SRT / WebVTT / ASS / TTML / SBV / SAMI / LRC mutually convertible (SSA→ASS, DFXP→TTML, SMI→SAMI) |
| Archives | ZIP / 7Z / TAR / TAR.GZ / TAR.XZ / TAR.BZ2 / TAR.ZST create + extract, single-file GZ / XZ / BZ2 / ZST / BR / LZ4, RAR read-only, encrypted ZIP/7Z creation, split archives, Zip-Slip and bomb guards |

`targets <file>` lists every reachable target for a source, including multi-hop routes
(e.g. Markdown → PDF goes Markdown → HTML → PDF).

## External engines

Nothing is bundled that the licence forbids, and everything heavy is optional:

| Engine | Needed for | Availability |
| --- | --- | --- |
| FFmpeg | all audio/video work | bundled in the Windows and Linux packages (`tools/ffmpeg/`); on macOS use `brew install ffmpeg` |
| UnRAR | RAR extraction only | bundled on Windows (`tools/unrar/`), `unrar`/`unar` elsewhere |
| LibreOffice | Office/SVG → PDF, PPT per-slide images, docx → HTML, Markdown/HTML → docx | **not shipped**; downloaded on demand from Settings — official MSI on Windows, the official 42-`.deb` bundle unpacked with `dpkg-deb -x` on Linux x86-64, both SHA-256 verified and both verified by really running `soffice --version`; macOS uses `brew install --cask libreoffice` |
| PyArrow | Parquet / ORC | optional extra (`pip install -e ".[columnar]"`) or installed into `tools/pyarrow` from Settings |
| JPEG XL plugin | JPEG XL read/write | optional extra (`pip install -e ".[jxl]"`) or `tools/jxl` |
| RapidOCR | high-accuracy OCR for scanned PDFs | optional download from Settings (~31 MB of wheels, SHA-256 verified) |

`python scripts/check_engines.py --versions`, or in a packaged build
`OmniForm.exe --check-engines [--json] [--strict]`, reports what is present.

## Language packs

Built-in: `zh-CN`, `en`, `ar` (UI, messages, output file naming, CLI prompts, watch log).
Extras:

```bash
OmniForm-cli.exe locales check [--strict]      # inspect installed packs
OmniForm-cli.exe locales install --zip fr.zip  # verify signature, then install
python scripts/locales_tool.py pseudo --source en --out data/locales   # pseudo-locale qps for layout QA
```

Update check and download work from the CLI too, with the same manifest signature check.
When one platform ships several packages (AppImage / deb / tar.gz), `check` lists them and
`--asset` picks one:

```bash
OmniForm-cli.exe update check
OmniForm-cli.exe update check --platform linux-x64 --json
OmniForm-cli.exe update download --to /tmp/dl
OmniForm-cli.exe update download --asset OmniForm-1.42.0-linux-amd64.deb
OmniForm-cli.exe update download --install      # Windows install build only
OmniForm-cli.exe update install --dry-run        # show what would happen
OmniForm-cli.exe update install --file D:\dl\OmniForm-Setup-1.42.0.exe
```

The online catalog is signature-checked: packages must be signed by a key listed in
`locales/trusted_keys.json`, and `catalog.json` itself is only accepted with a valid signature.

## Updates

Settings checks the manifest, downloads the package and verifies SHA-256 (plus Authenticode on
Windows installs). After confirmation the app exits, the installer runs silently and the new
build starts; the helper writes the outcome to `data/updates/status.json` and the log to
`data/logs/update.log`. On the first start after an upgrade, Settings shows the result once as a
banner: the version on success, and the reason, exit code, installer path and log path on
failure. Dismissing it with **Got it** records the timestamp in `data/updates/ack.json`, so the
same result is not shown again; a later upgrade writes a new timestamp and the banner returns.
While downloading, the status line shows received/total and a percentage; a dropped transfer
reports how many bytes were kept and offers **Retry download**, which resumes from the `.part`
file. Rollback to the previous installer is offered while it is still kept in `data/updates`.
Portable and source runs cannot self-replace and only offer a download link.

## Safety and limits

The web server binds to loopback only and rejects cross-origin requests (`Host` must be
loopback, any `Origin` must match the serving port — blocks DNS rebinding).

| Limit | Default | Override |
| --- | --- | --- |
| Upload size | 4096 MB | `OMNIFORM_MAX_UPLOAD_MB` |
| Total extracted size | 8192 MB | `OMNIFORM_MAX_EXTRACT_MB` |
| Archive entry count | 200000 | `OMNIFORM_MAX_EXTRACT_ENTRIES` |

Uploads and downloads stream in 1 MB chunks; oversized uploads fail with 413 as soon as the
headers are read, and extraction aborts on the byte budget (reported as a likely zip bomb).
CSV/TSV/XLSX cells starting with `=`, `+`, `@`, tab or CR are prefixed with a single quote so
Excel does not execute them as formulas.

## Project layout

```
src/domain/          domain layer: models, ports, template-method bases
src/application/     services: facade, registry, queue, event bus
src/infrastructure/  engines, detectors, storage, config
src/plugins/         one strategy per format family
src/interfaces/      CLI / Web / desktop shell
web/                 shared front end (incl. i18n.js)
scripts/             engine checks, PyInstaller build, Inno Setup packaging
packaging/           PyInstaller spec + Inno Setup script
tools/ffmpeg/        bundled FFmpeg (Windows)
tools/unrar/         bundled UnRAR 7.30 (Windows, licence included)
tools/libreoffice/   optional LibreOffice 26.8.3, created by the Settings downloader
data/output/         conversion results
.runtime/            temp files and caches
```

Hard rules: every artifact, dependency and cache stays inside the project directory;
`TEMP`/`TMP` are redirected to `.runtime/temp`; no registry writes, no system environment
changes; the web UI uses port 8766.

## Tests and packaging

```bash
python -m pip install -e ".[dev]"
python -m pytest                      # smoke + 33 real-engine suites
python -m pytest tests/test_smoke.py  # fast subset
```

Releases are automated: run the **Release** workflow (`workflow_dispatch`) and it builds all
three platforms in parallel (Windows installer via Inno Setup, Linux AppImage/deb/tar.gz, macOS
dmg/zip), then one Windows runner publishes every asset plus the signed three-platform
`update.json` to `myh0420/wanxiang-omniform-releases`. Repo secrets: `RELEASE_TOKEN` (PAT with
access to the releases repo) and `UPDATE_SIGNING_KEY_PEM`. Untick `publish` to only build.

FFmpeg is not committed (`tools/ffmpeg/` is ignored). Put it there before packaging by hand;
CI runs `python scripts/fetch_tools.py` before building and fails loudly if an engine is still
missing — a package that installs but cannot convert audio/video is the worst outcome. UnRAR is
only 550 KB and is committed, so neither path needs extra work.

Packaging (Windows): `python scripts/build_exe.py` then `python scripts/build_installer.py`;
the installer is built with Inno Setup under `.tools/InnoSetup/`. Publishing by hand still works:
`scripts/publish_release.py` generates and signs `update.json` itself (do **not** also pass it as
`--extra-asset`).

## Docs language policy

- `README.md` (Chinese, exhaustive) and this file (English entry) are both maintained.
- `docs/架构设计.md`, `docs/格式转换缺口与路线图.md` and the generated `docs/能力矩阵.md`
  (capability matrix) are engineering documents and stay Chinese: they track internal
  trade-offs, rule tables and batch history that only the maintainer consumes, and they change
  with every batch — translating them would rot fast. The matrix is generated from code by
  `scripts/gen_capabilities.py`; run it with `--check` to prove docs and code still agree.
- `docs/private/` is never published.
- Anything user-visible inside the product (UI labels, messages, error codes, CLI prompts,
  output names) is localised through `locales/`, which is the part that actually needs i18n.

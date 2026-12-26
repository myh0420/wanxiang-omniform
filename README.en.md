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

Current source version: **1.58.1**. 1.58.1 fixes Chinese list numbers coming out smaller than the body text after PDF to Word, with a visible gap behind them: a PDF often writes the number half a step to a full step below the body (10.5pt body, 9pt number), which the half-point tolerance from 1.58.0 never caught, and pdf2docx turns the layout gap between number and text into a tab that survived because the last character of `1.` is an ASCII dot, not CJK. Inside a paragraph it now recognises `1.`, `(1)`, `①`, `a.`, `一、` runs, raises a smaller number to the paragraph's main size within 3pt, switches its Latin font to the paragraph's CJK font (Times digits are about seventy percent of a Han character's height, so matching size alone is not enough), and drops the blank run right behind it; tabs squeezed into the same run as Han characters are stripped per character, while tabs in Latin text are kept. Only paragraphs that are mostly CJK are touched, English lists are left alone. `tests/test_pdf_run_size.py` grew to 28 checks. 1.58.0 fixes inconsistent font sizes inside a single sentence after PDF to Word: PDF files routinely split one visual line into several spans (different font subsets, different weights, or a generator that writes 10.5 next to 10.48), and pdf2docx quantises each span's size to half a point on its own, so 10.0 and 10.5 become two separate sizes and a few characters in the sentence look visibly larger; it also inserts tab characters between those runs to restore the horizontal gaps between spans, which shows up as odd wide spaces in Chinese text. The writer now normalises per paragraph after the fact: the main size is picked by character count, runs within half a point are unified (and their character-scaling compensation removed), and only filler tabs with CJK on both sides are dropped - inline headings and superscripts are left alone. PDF to HTML reuses the same pipeline and inherits the fix. `tests/test_pdf_run_size.py` (19 checks) covers it; in the captured before/after the same sentence goes from 10pt/10.5pt plus a tab to one size. 1.57.1 fixes a UI defect 1.57.0 left behind: the two new parameter rows rendered their labels as raw keys, `label.fontSubset` and `label.advancedOptions`. The strings were fine; the plumbing was not. `web/i18n.js` resolves `data-i18n` through `locales/<code>/ui.json` (682 entries - the interface's own wording), while backend errors and job notes come from `locales/<code>/messages.json` (555 entries). 1.57.0 wrote those four strings only into the latter, and the audit only looked at the latter, so "no missing entries" passed while the page showed keys. All three `ui.json` files now carry them (686), and the audit gained two hard checks: every `data-i18n` key in `index.html` must exist in all three `ui.json` files, and a key present in both files must carry the identical text. `tests/test_ui_locale.py` (22 checks) re-verifies from the UI side: equal entry counts across languages, full coverage of the 316 label keys and 102 placeholder keys, and a placeholder example that uses the real option name `max_edge`. The interface was also exercised for real: headless Edge over CDP, a synthetically built `File` dropped into the file input, a click on `woff2` to reveal the row, a full-page screenshot, then an Arabic switch to confirm `dir=rtl` and translated labels - the script lives in `.runtime/cdp_shot.py` and needs no Playwright. One release-chain fix rode along: `pytest-timeout>=2.5` had been yanked from PyPI, which broke the first dispatch; relaxing the floor to `>=2.4` let all three platforms build in one run. 1.57.0 fills in three places where the program did the right thing but said nothing, plus one round of straightening out the regression suite. A 70,000-row CSV turned into xls is silently split into `数据` and `数据_2`, and the UI used to stay mute about it: you open the file, see an extra sheet, and assume you clicked something. Results now carry a note channel mirroring the error channel (`note_code` / `note_params`), so the engine's knowledge of how many sheets it wrote travels to the task card and the history row, rendered in the interface language - "rows exceeded the .xls single-sheet limit (65,535), so the result was split into 2 worksheets: 数据, 数据_2" - and stays silent when nothing was split. Font subsetting was CLI-only in 1.56.0; it now has an input in the parameter area that appears only for ttf / otf / woff / woff2 targets (and is cleared when you switch away, so a Latin subset never rides along to an image target) and can be saved into a format preset. For everything the interface cannot cover, the form gained an advanced-options JSON box equivalent to `--option`: options merge first, explicit controls win, only scalars are accepted, and internal keys (`cancel_event` / `upload_dir` / `relative_paths` / `output_name` / `src_ext` / `target_ext`) are rejected with `http.options_key_forbidden`, malformed JSON with `http.options_invalid`; presets are validated before saving so a broken value cannot wait in the config for its moment. The bug that drill caught: the placeholder advertised `{"image_max_side": 1600}`, while the image engine actually reads `max_edge` - unit tests pass an internal preset dict and cannot see the difference, only a real form submission can. On the regression side, the lesson was that it cannot simply go faster: four parallel workers finished in 17.6 minutes (no gain) and produced three false failures caused by workers seeing each other's upload and LibreOffice temp directories. The suite is now tiered - `OMNIFORM_SUITE_SET=fast` runs 12 suites touching the changed surface and the infrastructure in 4 min 10 s wall clock with 0 failures, while archives, images, Office and media stay in the full tier (236 cases). Each suite has a hard timeout (600 s by default, 240 s for `test_rar_password`) reported separately from assertion failures. Two conventions settled along the way: ODS sheet titles follow Excel's 31-character and illegal-character rules (interchange matters more than the ODF limit; longer titles would need their own option), and the error-code audit now also scans the web layer's `data-i18n` and `t('x')` references so UI-only strings are no longer flagged as orphans.1.56.0 handles three boundaries that come from the format itself or from an external service, where retrying is not an option. A BIFF8 xls worksheet holds 65,536 rows at most; a 70,000-row CSV used to fail with "split it yourself", leaving the header and the row numbering at the cut to the user. It now pages automatically at row 65,535 into `数据` / `数据_2` / `数据_3`, each with its own header, no rows lost or duplicated, and progress is reported per worksheet actually written; merged ranges that straddle a cut are dropped, since one worksheet cannot express a merge across segments. More than 256 columns still fails — columns cannot be paged, and a sheet cut vertically is no longer a sheet you can compare against — but the error now carries the code `tabular.xls_too_many_columns` with the limit and the actual column count, translated into Chinese, English and Arabic. Fonts gained subsetting via `font_subset` (or `subset`): specs accept `4E00-9FFF`, `U+4E00`, single code points, or comma/space lists, plus the `latin` and `cjk` aliases. It only prunes glyphs and never rebuilds outlines — layout features, font names, the .notdef box, hinting and glyph names are all kept, while bounding-box recalculation and timestamp updates are switched off; the resulting cmap is checked afterwards, and an empty intersection (subsetting a Latin font with CJK ranges) aborts with `font.subset_empty` instead of shipping an empty font. Measured on Arial with `latin`: 3,506 code points down to 344, `A` identical point by point, name still Arial, woff2 under half the size of the original TTF. The third boundary is the release pipeline itself: GitHub's hosted pool sometimes cancels a job with "not acquired by Runner even after multiple attempts", which is exactly how 1.55.0's macOS build went red once. The new `scripts/rerun_release.py` re-runs only that case: a real `conclusion=failure` returns 2 for a human, only failed jobs are re-run (never the successful ones), up to 3 rounds with exit code 3 when exhausted, and `--dry-run` inspects without posting. 1.55.0 closed three gaps where a conversion succeeded but did not survive being opened in the original tool. The legacy XLS writer used to emit only the active worksheet: a quote sheet with two tabs came out of the converter as one, and the second tab simply vanished. Per-sheet filling is now a separate function, the whole workbook is written, sheet names are cleaned to Excel's 31-character limit and de-duplicated with a `_2` suffix, and `--sheet` still keeps a single tab on request. ODS claimed to be an exchange format while writing one `table`, dropping merged ranges and writing no number styles at all; it now writes multiple tables, merge anchors plus `covered-table-cell`, and `number:` number / percentage / date styles, and `ods → xlsx` reads merged ranges back, with xlsx / xls / ods now round-tripping whole workbooks in all six directions (`--sheet` still narrows to one tab). Number formats are only written when the pattern reduces exactly (`#,##0.00`, `0.0`, `0.00%`, two date shapes); currency and accounting patterns fall back to a general number instead of being guessed. The new font domain moves the same outlines between containers: TTF / OTF / WOFF / WOFF2, where glyf can only land in ttf/woff/woff2 and CFF only in otf/woff/woff2; `ttf ↔ otf` would have to resample quadratic curves into cubic ones, so it is refused with a message that says which source to use instead. Only the wrapper changes, `head.modified` and bounding boxes stay untouched: Arial measured 4,651 glyphs / 3,506 characters point-for-point identical, and Noto Sans SC's 30,900 CFF glyphs kept their charstrings byte for byte. The eight font error codes ship with zh-CN / en / ar translations. 1.54.0 fixes three places where data existed in the source and disappeared from the output. Spreadsheets first: merged cells used to be discarded as if they were styling. The value lives only in the top-left cell, every other cell reads as empty, and writing xlsx flattened everything — users opened the result and saw a field of blank cells. openpyxl is deliberately not used for this: in read-only mode it does not parse `merged_cells` at all, and turning read-only off loads a several-hundred-thousand-row sheet into memory. The reader now opens the zip itself and parses the worksheet XML's `mergeCell` declarations directly, then maps A1 notation back to data-row indexes through the kept-row numbers recorded during the read. On write, xls emits merges through `write_merge` into BIFF8, and xlsx re-stores the whole workbook with all worksheets (previously only the active sheet was read and the rest vanished); passing `--sheet` keeps just that one sheet, because that is what the user asked for. Documents next: Word's table-of-contents field is a trap, and the trap is in the dependency. LibreOffice headless export refreshes fields like REF and PAGE — cross-references were always correct — but it does **not** refresh the index. If the TOC was never updated in Word, the PDF shows a blank block; if it was updated, the PDF prints the stale page numbers Word cached. So this release builds the TOC itself: scan heading levels (`Heading N`, custom styles carrying `outlineLvl`, paragraph-level `outlineLvl`), replace the whole field with a static table of contents (dot-leader tab, page number, clickable bookmark links), and converge page numbers by converting to PDF, locating each heading's page, writing them back and converting again — at most three rounds. Two traps here: the TOC page itself prints every heading, so plain text searching matches page 1 for everything and every page number comes out wrong; pages containing a long run of dots are recognised as TOC pages and excluded. And the rewrite cannot go through ElementTree re-serialisation, which renames the `w:` prefix to `ns0:` — it is done as string surgery on the original XML instead. Archives last: the slicing algorithm was never wrong, the definition of success was. The loop used to finish and report done, so a full disk, a locked file or a cancelled job could leave a set of missing or short volumes, and the user's extract attempt reported a corrupt archive. Splitting now self-checks volume count, per-volume byte size and naming continuity, and deletes the half-written set on any mismatch. Content that fits in one volume no longer produces a lone `.001`, and a single-volume package is accepted as a complete archive. Volume numbers of 1–6 digits are recognised. Cross-platform opening and verification steps live in `docs/分卷压缩跨平台校验清单.md`; the 7-Zip and WinRAR rows there are based on official documentation and were not tested on this machine, which the document states. TOC rebuilding is on by default; `--option toc=keep` keeps the previous straight-through export. 1.53.0 closes three places that looked fine while quietly dropping data. Formulas in spreadsheets used to be unreadable: `openpyxl`'s `data_only` is an either-or switch — with it on you see only the computed value, with it off you see `=B2*C2` — and the old reader took only half. Reading xlsx now takes two passes: the first collects the formula text and each cell's number format (`General` counts as none), and only when formulas actually exist does a second pass fetch the cached results. A cell with no cached result stays empty and is never faked as 0, because a file built by a script or stripped of cached values genuinely has nothing there. Formulas and formats live in side-channel fields beside `rows`, so pure-data targets (CSV/JSON/Markdown/PDF layout) keep reading values only and are never polluted. The data domain therefore allows one same-format pair for the first time: `xlsx → xlsx` means "store it again" — formulas and number formats come back intact, blank rows are dropped and the header is restyled. That is the only combination that can keep formulas: xls cannot store a formula together with a cached result, so writing one leaves the cell blank in every non-recalculating viewer — hence `xlsx → xls` carries the number formats and degrades formulas to their result values. ODS formula syntax would need coordinate rewriting and is out of scope, documented rather than imagined. When writing xlsx, formula cells bypass the injection guard, decided by where the string came from (the source file) rather than by how it looks, so a user-typed `=1+1` is still written as text. TTML gained the reference forms that actually dominate real files: `<style xml:id="s1">` referenced by `<p style="s1">`, `<region xml:id="r1">` referenced by `<p region="r1">`, multi-reference `style="a b"` with later-wins, and style chains — none of which used to be read, so an entire subtitle's styling and placement was lost. Parsing now builds an index first and resolves references recursively with the element's own attributes applied last (what the element says always wins); cycles are stopped by remembering expanded objects with `id()`, and a reference to a missing id is ignored instead of failing the file. PDF to Word is not new work this time: tables and images were measured first, then pinned. Ruled tables and borderless tables that rely only on alignment both become real tables (stream table parsing), embedded images reach the package, PDF outlines restore Word heading styles, and an all-bitmap scanned page neither crashes nor invents a table — five behaviours now covered by 20 regression checks. One real defect was fixed along the way: feeding a non-PDF threw from the converter's constructor, leaked the file handle and made temp-dir cleanup report "another program is using this file", surfacing to users as an unknown error; construction and conversion now fail separately with a message you can act on ("corrupted, encrypted, or not a PDF") and `close()` sits in a `finally` block. 1.52.0 separates what you can see from what you can edit, and closes three places where content existed in the source but vanished from the output. PDF to **Editable PPTX** used to carry only the text layer: bitmaps, colour blocks, illustrations and chart strokes disappeared wholesale, leaving a deck of nothing but words. Graphics are now rebuilt bottom-first — PowerPoint's stacking order *is* creation order, so images and shapes are created before the tables and text boxes that should sit on top, with no z-order fixups. Bitmaps are re-embedded from their original bytes by xref, so a JPEG is never re-encoded (each pass costs quality), and soft masks are composed into alpha and stored as PNG. A single closed rectangle becomes a real `RECTANGLE` shape whose fill, line colour and line width stay editable in PowerPoint; every other path (curves, polylines, composite artwork) is bucketed on a 6×8 grid — neighbouring buckets are merged with a union-find, otherwise one illustration is cut into nine tiles with seams showing — rendered as a transparent PNG and placed back where it was. The visual survives, the pixels do not; that is an honest downgrade, not a claim. Rules inside a recognised table region are skipped, because the table is already drawn as a real table and a second layer would thicken every cell border. The clip is taken from a text-stripped copy of the page (one `insert_pdf` copy, a redaction annotation per text block, `PDF_REDACT_IMAGE_NONE` and `PDF_REDACT_LINE_ART_NONE` to keep images and line art), otherwise the pasted artwork would draw the words a second time behind the real text box; when redaction fails the original page is used, preferring a faint double image over losing the graphics. XML gained comments and CDATA: parsing uses `TreeBuilder(insert_comments=True)`, comments land in a `$comments` array and are written back before the host element's first child (a JSON object cannot express "between child N and N+1", and that limit is documented rather than glossed over), with the illegal `--` neutralised. CDATA first shipped as an in-process value match, which turned out to be dead code: XML → JSON → XML is two separate runs and the set does not survive the hop, so the second run restored nothing — the test exposed it. The marker now travels in the structure itself: a pure-text child element that is entirely CDATA records its key name in the parent's `$cdata` array and is re-wrapped as `<![CDATA[...]]>` on write, across both hops (matching is done on stripped text, because `<script>\n <![CDATA[...]]>\n</script>` picks up indentation from outside the CDATA section). One self-inflicted defect is fixed alongside: SRT position tags such as `{\an9}` were written by us but read back as plain text, so a round trip lost the position and polluted the line (players execute the tag and jump the caption elsewhere). `_parse_srt` now reads exact `{\an1}`–`{\an9}` as `\an` alignment and strips it from the body, while compound blocks like `{\an9\pos(960,60)}` are left untouched. TTML was the last subtitle format not wired into the internal style convention: reads returned plain text and writes ran `html.escape`, so `<c.rrggbb>` came out as literal garbage. Now `tts:color`, `tts:fontWeight`, `tts:fontStyle` and `tts:textDecoration` map both ways to `<c.rrggbb>` and `<b><i><u>`, and `tts:textAlign` + `tts:displayAlign` interchange with `\an1-9` (left/start→1, center→2, right/end→3 horizontally; after→bottom, center→middle, before→top vertically; the two add up to 1–9). Writes declare `xmlns:tts`, treat white as "no colour", never guess at `rgb()`, and omit the attributes for the default bottom-centre position. One existing defect is fixed alongside: the ruled-table tolerance was a flat 2.0pt, so when a whole column had no text PyMuPDF cropped that column together with the outer rule — 3–10pt outside the bbox — and a real table was misread as unruled; it is now `max(3.0, 0.06 × longest side)`. 1.51.0 turns four places that used to claim support but quietly dropped data into places that carry it through. Multi-document YAML (separated by `---`) used to yield only the first document and silently discard the rest; it now arrives as `{"$documents": [...]}` and is written back as a real multi-document stream, so tools like `kubectl apply -f` no longer treat the whole array as one object. XML namespaces used to be flattened away entirely; the `xmlns` / `xmlns:prefix` declarations are now kept on the root (`@xmlns`, `@xmlns:prefix`) and prefixed names such as `dc:creator`, `dc:id` and `xml:lang` survive both into JSON and back out to XML. Reversibility of single-element arrays is opt-in: preset `xml_array_marker=true` adds `array="true"`; the default writes nothing, so a server validating against an XSD is not rejected, while files that do carry the marker still read back as arrays. ASS subtitles used to have every `{...}` override tag deleted during parsing, losing bold, colour and `\an` placement, so a convert to SRT produced one line of plain white text; the parser now reads the `[V4+ Styles]` baseline and stacks inline overrides on top, writes `<b><i><u>` plus `{\anN}` to SRT and `<c.rrggbb>` classes with a STYLE block and cue settings (`line:0% align:center`) to VTT, and rebuilds `{\b1}`, `{\c&HBBGGRR&}` and `{\anN}` when writing ASS back. SRT has no colour model of its own, so colour is only preserved between ASS and VTT — stated plainly in the docs rather than glossed over. Two hard dependencies on LibreOffice are gone as well: SVG to PNG/PDF falls back to PyMuPDF's built-in SVG interpreter when LibreOffice is missing (LibreOffice is still preferred when present, and a double failure reports both reasons), and CSV/TSV/JSON to PDF no longer takes the `→ XLSX → LibreOffice` two-hop route — PyMuPDF lays the table out directly, repeating the header on every page, wrapping long cells, banding alternate rows, paginating automatically, A4 portrait by default with `pdf_landscape` and `pdf_font_size` (5–20) to adjust, and the built-in `china-s` font for CJK. 1.50.0 reads the layout before it writes: two-column and multi-column pages (papers, newspapers, manuals) store text in content-stream order, which is frequently "left column paragraph 1 → right column paragraph 1 → left column paragraph 2" — positionally correct, unreadable once extracted. This release adds line-level layout analysis: every text line is projected on the x axis to find column gutters, and multi-column pages are reordered as "full-width headings split the page into bands → left before right inside a band → top to bottom inside a column". Plain-text exports now come out in reading order, and Editable PPTX no longer stuffs both columns into one text box — lines of the same paragraph are merged back into one box, one paragraph per line, keeping the PDF's own line pitch. Single-column documents are byte-for-byte unchanged. A related defect is fixed at the same time: PyMuPDF's table finder treats "left column + gutter + right column" as an unruled table and swallows the whole page into cells — a region must now contain real horizontal and vertical rules to count as a table. 1.49.0 turns tables in the **Editable PPTX** export from loose text boxes into real PowerPoint tables: ruled tables are recognised, rebuilt with `add_table`, given the PDF's own column edges, a bold first row as the header, and the text inside them is no longer drawn twice as text boxes. Tables without ruling still fall back to text boxes, and oversized tables (>4000 cells) are skipped instead of blowing up the layout. 1.48.0 adds an export that rebuilds a PDF's text layer as real text boxes: the new target **Editable PPTX** (`pptx-editable`) creates one text box per PDF text block, sizes the canvas from the page's own point dimensions instead of forcing a 4:3/16:9 template, and keeps each span's size, colour, bold and italic flags, so mixed Chinese/Latin paragraphs stay separate runs. The original **PPTX slides** target still renders each page as an image — pixel-faithful but not editable; the two sit side by side, pick by intent. A PDF with no text layer at all fails outright and points at PDF OCR first, so you never get a deck that opens blank. All three platform jobs were green this time, so the macOS package is back. 1.47.1 stops one broken platform from sinking a whole release: the engine-package downloader now rejects a payload on the spot (0 bytes, a short body, or an HTML error page), retries three times with 2 s / 4 s backoff, and falls back from the primary FFmpeg mirror to BtbN's GPL static build (both tarball layouts are picked correctly, licence included). On the release side, if one platform's packaging job gets preempted or killed by an upstream outage, the other platforms still publish and the manifest simply omits the missing key — older clients then say "no automatic update package for this platform yet, please download it from the releases page". 1.47.0 makes engine-package downloads resumable and lets Linux install LibreOffice in one click: a dropped connection continues from the bytes already on disk, a server that ignores `Range` restarts cleanly instead of gluing two versions together, and on Linux the official 42-`.deb` bundle is unpacked with `dpkg-deb -x` into `tools/libreoffice/` without root — after which OmniForm really runs `soffice --version` with a throwaway profile before reporting success. 1.46.0 adds PDF/A archiving (`pdf-a`, PDF/A-1/2/3): Ghostscript performs the real conversion, then OmniForm verifies the XMP `pdfaid` claim, the `OutputIntent` and full font embedding; if any check fails the job fails with the missing item named and the file stays in the output folder — it never claims compliance it does not have. Without Ghostscript the target reports `engine.ghostscript_missing` with per-platform install commands. Releases run entirely in CI: one dispatch builds Windows, Linux and macOS in parallel and a single Windows runner uploads every asset plus the signed three-platform manifest. Both the Windows and Linux packages ship FFmpeg and UnRAR. 1.44.0 lets the Linux AppImage update itself in place — back up the old image, stage the new one beside it, swap atomically, verify the new build really starts, roll back on failure; the `.deb` still needs `sudo dpkg -i`. 1.45.0 gives document-engine failures real error codes (LibreOffice start / conversion / timeout / busy, docx→HTML) with Chinese, English and Arabic messages, and moves parameter validation ahead of the engine check, so a machine without ffmpeg reports "audio targets have no picture, resolution does not apply" instead of a vague "engine not ready".

| Platform | Artifact | Notes |
| --- | --- | --- |
| Windows | `OmniForm-Setup-1.58.1.exe` (207,962,119 B, sha256 `49294029357613c960ff4b322b21b4e657e281c8cfb51dca2dbda587a2f43bec`) | Bundles FFmpeg + UnRAR; LibreOffice and OCR packs download on demand (resumable); PDF/A needs Ghostscript; **unsigned** |
| Linux | `OmniForm-1.58.1-linux-x86_64.AppImage` (288,975,352 B, sha256 `51068bdd41bdb854932255cdfe9852cbd46caec58e7275645ec97e114452a301`, **self-updates in place**), `...-linux-amd64.deb` (250,192,660 B, `fa558f0ffd084832f4be9e042c878c42363e00c3a6e717642975c825f016ff13`), `...-linux-x86_64.tar.gz` (311,932,672 B, `af811a282ba0a83cb943fd0cba9117cc6de30089c1c475739a7b0e9fbe454735`) | **unsigned**; bundles a static FFmpeg + `unrar`; LibreOffice installs from Settings in one click (no root, resumable); PDF/A needs `apt install ghostscript` |
| macOS (arm64) | `OmniForm-1.58.1-macos-arm64.dmg` (167,400,834 B, sha256 `34974b5c6b72f1d8d013381bdfda55bb5ba3cd66ba9de8c40824bdfaa7f6ab3d`), `...-macos-arm64.zip` (157,033,500 B, `c4f63a902e3f189c151aa76683cbfd452142df2ea62e1d6b5ab246be6c47df6b`) | **unsigned and unnotarized**; right-click → Open on first launch to get past Gatekeeper; **no bundled engines** — run `brew install ffmpeg unrar` first (and `brew install ghostscript` for PDF/A). all three platforms built green in a single run and the three-key manifest is complete |

- Release page: <https://github.com/myh0420/wanxiang-omniform-releases/releases/tag/v1.58.1>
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
| Documents | PDF ↔ docx both ways (headings restored from PDF bookmarks), Office/ODF/RTF/TXT/HTML/MD → PDF, PDF split / per-page PNG / merge / delete pages / reorder / insert pages / decrypt / crop / watermark / lossless shrink / forms list + fill + create / info / metadata / stamp / page numbers / bookmarks / encrypt / n-up / booklet / flatten / shrink images / volumes / paper size / auto-crop / attachments / page labels / link list / image split / bookmark shift / delivery check / redaction / form values / blank-page removal / metadata scrub / auto bookmarks / tile watermark / annotations / annotation stats / bookmark numbering / keyword search / diff / form refill / font list / attachments / case numbers / bookmark export + refill + transplant / image-only PDF / long image / white border / multi-page TIFF / thumbnail sheet / crop marks / signature split / bleed / fold marks / registration marks / preflight / colour list / tiling / tiling preview / mirror bleed / binding marks / gutter / spine, PDF → PPTX / editable PPTX (text layer rebuilt as real text boxes, ruled tables rebuilt as real PowerPoint tables with the PDF's own column edges, bitmaps and vector graphics restored as well: colour blocks become recolourable shapes, curves and artwork are clipped to transparent images placed back in position) / XLSX / EPUB / single-file HTML, PPT/PPTX/ODP → per-slide PNG/JPG, docx → single-file HTML, EML/MSG → HTML/TXT/PDF |
| Text | Markdown ↔ HTML ↔ TXT, Markdown → PDF/docx through the HTML route, HTML/TXT/RTF/ODT → docx |
| Data | CSV / TSV / JSON / JSONL / XLSX / XLS / ODS / Avro both ways, Parquet / ORC both ways with optional PyArrow, DBF / SQLite read-only, table → Markdown / single-file HTML, HTML/Markdown tables → XLSX; xlsx input keeps merged cells and re-stores every worksheet (1.54.0), `--sheet` keeps one sheet; xlsx → xls also writes the whole workbook (1.55.0), and xlsx → ods writes multiple tables, merged ranges and `number:` number / percentage / date styles that ods → xlsx reads back |
| Config | JSON ↔ YAML / TOML / INI / properties / XML, nested structures and CJK round-trip; XML comments survive in `$comments` and whole-element CDATA is written back as CDATA (comments only land before the first child; mixed text/CDATA falls back to escaping) |
| Subtitles | SRT / WebVTT / ASS / TTML / SBV / SAMI / LRC mutually convertible (SSA→ASS, DFXP→TTML, SMI→SAMI); bold / italic / underline / colour survive between ASS, VTT and TTML, and placement maps both ways between `\an1-9` and `tts:textAlign` + `tts:displayAlign` |
| Archives | ZIP / 7Z / TAR / TAR.GZ / TAR.XZ / TAR.BZ2 / TAR.ZST create + extract, single-file GZ / XZ / BZ2 / ZST / BR / LZ4, RAR read-only, encrypted ZIP/7Z creation, split archives, Zip-Slip and bomb guards |
| Fonts | TTF / OTF / WOFF / WOFF2 between containers on the same outlines: glyf fonts land in ttf / woff / woff2, CFF fonts in otf / woff / woff2; TTC is read-only (font 0); outlines, advance widths, character maps and charstrings are preserved exactly, `ttf ↔ otf` outline rebuilding is refused with an actionable error |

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

const state = {
  entries: [],          // { file, rel }，rel 为相对路径（文件夹保留目录结构）
  targets: [],
  selectedTarget: null,
  sourceExt: null,      // 第一个文件的扩展名，用于标注“同格式重新编码”
  jobs: new Map(),
  jobPayloads: new Map(),   // taskId -> 失败重试所需的原始文件与参数
  lang: window.OMNI_LANG || 'zh',
  settings: null,
  pendingPreset: null,  // 从预设页套用后，等文件选好再自动选中目标
};

const ARCHIVE_OUTPUTS = ['zip', '7z', 'tar', 'tar.gz', 'tar.xz', 'tar.bz2',
                         'tar.zst', 'gz', 'xz', 'bz2', 'zst', 'br', 'lz4'];
const VIDEO_TARGETS = ['mp4', 'mkv', 'webm', 'mov',
                       'avi', 'wmv', 'flv', 'ts', 'mpg', 'mpeg', '3gp', 'm4v',
                       'ogv', 'vob', 'asf', 'mxf', 'm2ts', '3g2'];
const AUDIO_TARGETS = ['mp3', 'wav', 'flac', 'm4a', 'alac', 'ogg',
                       'aac', 'opus', 'wma', 'aiff',
                       'mka', 'amr', 'ac3', 'eac3', 'dts', 'wv'];
const MEDIA_TARGETS = [...VIDEO_TARGETS, ...AUDIO_TARGETS,
                       'gif', 'frame', 'frames', 'storyboard'];
const IMAGE_TARGETS = ['png', 'jpg', 'webp', 'tiff', 'bmp', 'heic', 'avif',
                       'tga', 'ppm', 'pgm', 'pcx', 'jp2', 'dds'];
const MEDIA_ORDER = ['mp4', 'mkv', 'webm', 'mov', 'avi', 'wmv', 'flv', 'ts',
                     'mpg', 'mpeg', '3gp', 'm4v',
                     'ogv', 'vob', 'asf', 'mxf', 'm2ts', '3g2',
                     'mp3', 'wav', 'flac', 'm4a', 'alac', 'ogg', 'aac', 'opus', 'wma',
                     'aiff', 'mka', 'amr', 'ac3', 'eac3', 'dts', 'wv',
                     'frames', 'storyboard'];
const TARGET_LABELS = {
  unzip: { zh: '解压到文件夹', en: 'Extract to folder' },
  'pdf-split': { zh: '每页拆分 PDF', en: 'Split into pages' },
  'pdf-pages': { zh: '每页转 PNG', en: 'Pages to PNG' },
  'pdf-merge': { zh: '合并为一个 PDF', en: 'Merge into one PDF' },
  'pdf-insert': { zh: '插入其他 PDF 页面', en: 'Insert PDF pages' },
  'pdf-range': { zh: '提取页码范围', en: 'Extract page range' },
  'pdf-delete': { zh: '删除指定页', en: 'Delete pages' },
  'pdf-reorder': { zh: '按新页序重排', en: 'Reorder pages' },
  'pdf-decrypt': { zh: '解除密码保护', en: 'Remove password' },
  'pdf-crop': { zh: '按边距裁剪', en: 'Crop margins' },
  'pdf-watermark': { zh: '添加文字水印', en: 'Add text watermark' },
  'pdf-rotate': { zh: '旋转 PDF', en: 'Rotate PDF' },
  'pdf-images': { zh: '提取内嵌图片', en: 'Extract embedded images' },
  'pdf-compress': { zh: '压缩 PDF', en: 'Compress PDF' },
  'pdf-fields': { zh: '列出 PDF 表单字段', en: 'List PDF form fields' },
  'pdf-forms': { zh: '填写 PDF 表单', en: 'Fill PDF form' },
  'zip-split': { zh: 'ZIP 分卷压缩', en: 'Split ZIP volumes' },
  '7z-split': { zh: '7Z 分卷压缩', en: 'Split 7Z volumes' },
  alac: { zh: 'ALAC 无损（M4A）', en: 'ALAC lossless (M4A)' },
  'slides-png': { zh: '逐页转 PNG', en: 'Slides to PNG' },
  'slides-jpg': { zh: '逐页转 JPG', en: 'Slides to JPG' },
  pdf: { zh: 'PDF', en: 'PDF' },
  pptx: { zh: 'PPTX 幻灯片', en: 'PPTX slides' },
  xlsx: { zh: 'XLSX 表格', en: 'XLSX workbook' },
  epub: { zh: 'EPUB 电子书', en: 'EPUB book' },
  'psd-layers': { zh: 'PSD 分层导出', en: 'PSD layers' },
  frame: { zh: '抽取视频帧', en: 'Video frame' },
  frames: { zh: '均匀抽帧（PNG 序列）', en: 'Even frames (PNG)' },
  storyboard: { zh: '缩略图拼版', en: 'Contact sheet' },
  ico: { zh: '图标 ICO', en: 'Icon ICO' },
  md: { zh: 'Markdown', en: 'Markdown' },
  html: { zh: '网页 HTML', en: 'HTML page' },
  srt: { zh: 'SRT 字幕', en: 'SRT subtitles' },
  vtt: { zh: 'WebVTT 字幕', en: 'WebVTT subtitles' },
  ass: { zh: 'ASS 字幕', en: 'ASS subtitles' },
  ttml: { zh: 'TTML 字幕', en: 'TTML subtitles' },
  sbv: { zh: 'SBV 字幕', en: 'SBV subtitles' },
  sami: { zh: 'SAMI 字幕', en: 'SAMI subtitles' },
  lrc: { zh: 'LRC 歌词', en: 'LRC lyrics' },
  gz: { zh: 'Gzip 压缩', en: 'Gzip' },
  xz: { zh: 'XZ 压缩', en: 'XZ' },
  bz2: { zh: 'Bzip2 压缩', en: 'Bzip2' },
  'tar.bz2': { zh: 'TAR.BZ2 压缩', en: 'TAR.BZ2' },
  'tar.zst': { zh: 'TAR.ZST 压缩', en: 'TAR.ZST' },
  zst: { zh: 'Zstandard 压缩', en: 'Zstandard' },
  br: { zh: 'Brotli 压缩', en: 'Brotli' },
  lz4: { zh: 'LZ4 压缩', en: 'LZ4' },
  yaml: { zh: 'YAML', en: 'YAML' },
  yml: { zh: 'YAML', en: 'YAML' },
  toml: { zh: 'TOML', en: 'TOML' },
  ini: { zh: 'INI 配置', en: 'INI' },
  cfg: { zh: 'INI 配置', en: 'INI' },
  properties: { zh: 'Properties 配置', en: 'Properties' },
  xml: { zh: 'XML', en: 'XML' },
};

// 合并类任务：多文件要一起提交，不能拆成每文件一个任务
const IMAGE_EXTS = ['png', 'jpg', 'jpeg', 'webp', 'gif', 'tiff', 'tif',
                    'bmp', 'heic', 'heif', 'avif', 'ico',
                    'tga', 'ppm', 'pgm', 'pnm', 'pcx', 'jp2', 'j2k', 'dds'];
const isImageEntry = (e) => IMAGE_EXTS.includes(
  (e.file.name.split('.').pop() || '').toLowerCase());
const t = (k) => (window.t ? window.t(k) : k);

const $ = (id) => document.getElementById(id);

/* ---------- 文件/文件夹选择 ---------- */
const dropzone = $('dropzone');
const fileInput = $('fileInput');
const folderInput = $('folderInput');

$('browseBtn').addEventListener('click', (e) => {
  e.stopPropagation();
  fileInput.click();
});
$('folderBtn').addEventListener('click', (e) => {
  e.stopPropagation();
  folderInput.click();
});
dropzone.addEventListener('click', (e) => {
  if (e.target.closest('button, input')) return;
  fileInput.click();
});

const pick = (f) => ({ file: f, rel: f.webkitRelativePath || f.relPath || f.name });
fileInput.addEventListener('change', (e) => addEntries(Array.from(e.target.files).map(pick)));
folderInput.addEventListener('change', (e) => addEntries(Array.from(e.target.files).map(pick)));

['dragenter', 'dragover'].forEach(ev =>
  dropzone.addEventListener(ev, (e) => {
    e.preventDefault();
    dropzone.classList.add('dragover');
  })
);
['dragleave', 'drop'].forEach(ev =>
  dropzone.addEventListener(ev, (e) => {
    e.preventDefault();
    dropzone.classList.remove('dragover');
  })
);
dropzone.addEventListener('drop', async (e) => {
  const items = Array.from(e.dataTransfer.items || []);
  const roots = items.map(it => it.webkitGetAsEntry ? it.webkitGetAsEntry() : null).filter(Boolean);
  if (roots.length) {
    const collected = [];
    for (const root of roots) await walkEntry(root, '', collected);
    if (collected.length) { addEntries(collected); return; }
  }
  if (e.dataTransfer.files.length) {
    addEntries(Array.from(e.dataTransfer.files).map(pick));
  }
});

/* 拖入目录时递归收集文件并保留相对路径 */
function walkEntry(entry, prefix, out) {
  return new Promise((resolve) => {
    if (entry.isFile) {
      entry.file((file) => {
        out.push({ file, rel: prefix + entry.name });
        resolve();
      }, () => resolve());
    } else if (entry.isDirectory) {
      const reader = entry.createReader();
      const next = () => {
        reader.readEntries(async (children) => {
          if (!children.length) { resolve(); return; }
          for (const child of children) {
            await walkEntry(child, prefix + entry.name + '/', out);
          }
          next();
        }, () => resolve());
      };
      next();
    } else {
      resolve();
    }
  });
}

async function addEntries(newEntries) {
  for (const e of newEntries) {
    const dup = state.entries.some(x => x.rel === e.rel && x.file.size === e.file.size);
    if (!dup) state.entries.push(e);
  }
  if (!state.entries.length) return;
  const first = state.entries[0];
  const folder = first.rel.includes('/') ? first.rel.split('/')[0] : null;
  $('selectedCount').textContent = folder
    ? (state.lang === 'en'
      ? `Folder ${folder} (${state.entries.length} files)`
      : `文件夹 ${folder}（${state.entries.length} 个文件）`)
    : (state.lang === 'en'
      ? `${state.entries.length} file(s)`
      : `${state.entries.length} 个文件`);
  $('convertPanel').hidden = false;

  // 智能过滤：文件夹固定走压缩域；普通文件用第一个文件后缀 + 文件数向后端查询真实可用目标
  const ext = folder ? 'dir' : first.file.name.split('.').pop().toLowerCase();
  state.sourceExt = folder ? null : ext;
  try {
    const res = await fetch(`/api/targets?ext=${encodeURIComponent(ext)}&count=${state.entries.length}`);
    const data = await res.json();
    state.targets = sortTargets(data.targets || []);
    state.reason = data.reason || null;
    renderTargets();
  } catch (err) {
    state.targets = [];
    state.reason = state.lang === 'en'
      ? 'Cannot query formats, check the service.'
      : '无法查询可用格式，请检查服务是否正常';
    renderTargets();
  }
}

function sortTargets(list) {
  if (!list.some(t => MEDIA_ORDER.includes(t))) return list;
  return list.slice().sort((a, b) => {
    const ia = MEDIA_ORDER.indexOf(a), ib = MEDIA_ORDER.indexOf(b);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
  });
}

function syncProfileOptions(target) {
  const sel = $('profile');
  const isWebm = target === 'webm';
  // 这些老容器按各自标准编码（MPEG-4/MPEG-2/WMV2 等），H.265 预设不适用
  const legacy = ['avi', 'wmv', 'flv', 'ts', 'mpg', 'mpeg', '3gp', 'm4v'].includes(target);
  [...sel.options].forEach(o => {
    o.disabled = (isWebm && o.value !== 'web')
      || (legacy && o.value === 'compact');
  });
  if (isWebm) sel.value = 'web';
  else if (legacy && sel.value === 'compact') sel.value = 'compat';
  else if (sel.value === 'web' && !isWebm) sel.value = 'compat';
}

function selectTarget(target) {
  const chip = document.querySelector(`.chip[data-target="${target}"]`);
  if (!chip) return false;
  state.selectedTarget = target;
  document.querySelectorAll('.chip').forEach(c => c.classList.remove('selected'));
  chip.classList.add('selected');
  // 图片显示质量滑块，视频显示编码预设，ZIP/7Z/解压显示密码框（可留空），其他隐藏
  $('qualityRow').hidden = !['png', 'jpg', 'webp', 'gif', 'tiff', 'bmp', 'heic', 'avif'].includes(target);
  $('sizeRow').hidden = !IMAGE_TARGETS.includes(target);
  if (!IMAGE_TARGETS.includes(target)) $('maxEdge').value = '';
  $('profileRow').hidden = !VIDEO_TARGETS.includes(target);
  $('loudnormRow').hidden = !AUDIO_TARGETS.includes(target);
  $('fadeRow').hidden = !AUDIO_TARGETS.includes(target);
  if (!AUDIO_TARGETS.includes(target)) $('fade').value = '';
  $('gainRow').hidden = !AUDIO_TARGETS.includes(target);
  $('limitRow').hidden = !AUDIO_TARGETS.includes(target);
  if (!AUDIO_TARGETS.includes(target)) {
    $('gain').value = '';
    $('limit').value = '';
  }
  $('trimRow').hidden = !MEDIA_TARGETS.includes(target)
    || ['frame', 'frames', 'storyboard'].includes(target);
  $('frameAtRow').hidden = target !== 'frame';
  if (target !== 'frame') $('frameAt').value = '';
  const frameOpts = ['frames', 'storyboard'].includes(target);
  $('frameOptsRow').hidden = !frameOpts;
  if (!frameOpts) {
    $('frameCount').value = '';
    $('frameColumns').value = '';
  }
  const canBurn = VIDEO_TARGETS.includes(target)
    && VIDEO_TARGETS.includes(state.sourceExt);
  $('subtitleRow').hidden = !canBurn;
  if (!canBurn) $('subtitleFile').value = '';
  const pageTargets = ['pdf-range', 'pdf-delete', 'pdf-reorder'];
  $('pageRangeRow').hidden = !pageTargets.includes(target);
  if (!pageTargets.includes(target)) {
    $('pageRange').value = '';
  } else {
    const suffix = target === 'pdf-delete' ? '.delete'
      : target === 'pdf-reorder' ? '.reorder' : '';
    if (window.t) {
      $('pageRangeLabel').textContent = window.t('label.pages' + suffix);
      $('pageRange').placeholder = window.t('placeholder.pages' + suffix);
    }
  }
  $('rotateRow').hidden = target !== 'pdf-rotate';
  $('cropRow').hidden = target !== 'pdf-crop';
  if (target !== 'pdf-crop') $('cropMargins').value = '';
  $('watermarkRow').hidden = target !== 'pdf-watermark';
  if (target !== 'pdf-watermark') $('watermarkText').value = '';
  $('insertRow').hidden = target !== 'pdf-insert';
  if (target !== 'pdf-insert') $('insertAt').value = '';
  $('formRow').hidden = target !== 'pdf-forms';
  if (target !== 'pdf-forms') $('formValues').value = '';
  $('flattenRow').hidden = target !== 'pdf-forms';
  if (target !== 'pdf-forms') $('flatten').checked = false;
  if (!MEDIA_TARGETS.includes(target) || target === 'frame') {
    $('trimStart').value = '';
    $('trimEnd').value = '';
  }
  const needsPassword = ['unzip', 'zip', '7z', 'pdf-decrypt',
    'zip-split', '7z-split'].includes(target);
  $('passwordRow').hidden = !needsPassword;
  if (!needsPassword) $('password').value = '';
  $('volumeRow').hidden = !['zip-split', '7z-split'].includes(target);
  if (!['zip-split', '7z-split'].includes(target)) $('volumeSize').value = '';
  if (VIDEO_TARGETS.includes(target)) syncProfileOptions(target);
  $('startBtn').disabled = false;
  return true;
}

function renderTargets() {
  const box = $('targetChips');
  box.innerHTML = '';
  state.selectedTarget = null;
  $('qualityRow').hidden = true;
  $('sizeRow').hidden = true;
  $('profileRow').hidden = true;
  $('loudnormRow').hidden = true;
  $('fadeRow').hidden = true;
  $('gainRow').hidden = true;
  $('limitRow').hidden = true;
  $('trimRow').hidden = true;
  $('frameAtRow').hidden = true;
  $('frameOptsRow').hidden = true;
  $('subtitleRow').hidden = true;
  $('subtitleFile').value = '';
  $('dbTableRow').hidden = true;
  $('pageRangeRow').hidden = true;
  $('rotateRow').hidden = true;
  $('passwordRow').hidden = true;
  $('formRow').hidden = true;
  $('flattenRow').hidden = true;
  $('volumeRow').hidden = true;
  const sqliteSource = ['sqlite', 'sqlite3', 'db'].includes(state.sourceExt);
  $('dbTableRow').hidden = !sqliteSource;
  if (!sqliteSource) $('dbTable').value = '';
  if (!state.targets.length) {
    box.innerHTML = `<span style="font-size:12px;color:var(--ink-3)">${escapeHtml(state.reason || (state.lang === 'en' ? 'Unsupported format' : '暂不支持该格式'))}</span>`;
    $('startBtn').disabled = true;
    return;
  }
  state.targets.forEach(target => {
    const chip = document.createElement('button');
    chip.className = 'chip';
    let label = TARGET_LABELS[target] ? TARGET_LABELS[target][state.lang] : target;
    if (target === state.sourceExt && !TARGET_LABELS[target]) {
      const suffix = IMAGE_TARGETS.includes(target)
        ? (state.lang === 'en' ? ' (re-encode)' : '（重新压缩）')
        : (state.lang === 'en' ? ' (re-encode)' : '（重新编码）');
      label = String(target).toUpperCase() + suffix;
    }
    chip.textContent = label;
    chip.dataset.target = target;
    chip.addEventListener('click', () => selectTarget(target));
    box.appendChild(chip);
  });
  $('startBtn').disabled = true;

  // 预设套用：文件选好后自动选中预设目标
  if (state.pendingPreset) {
    const p = state.pendingPreset;
    if (selectTarget(p.target)) {
      if (p.quality) { $('quality').value = p.quality; $('qualityValue').textContent = p.quality; }
      if (p.profile) $('profile').value = p.profile;
    }
    state.pendingPreset = null;
  }
}

$('clearBtn').addEventListener('click', () => {
  state.entries = [];
  state.targets = [];
  state.selectedTarget = null;
  state.sourceExt = null;
  $('convertPanel').hidden = true;
  $('passwordRow').hidden = true;
  $('password').value = '';
  $('volumeRow').hidden = true;
  $('volumeSize').value = '';
  fileInput.value = '';
  folderInput.value = '';
});

$('quality').addEventListener('input', (e) => {
  $('qualityValue').textContent = e.target.value;
});

/* ---------- 开始转换 ---------- */
const POLL_MS = 350;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/* 轮询任务状态，实时更新进度条，直到完成/失败 */
async function pollJob(tid, jid) {
  while (true) {
    let data;
    try {
      const res = await fetch(`/api/job?id=${encodeURIComponent(jid)}`);
      data = await res.json();
    } catch (err) {
      updateTaskCard(tid, 'failed', null, 'Network error: ' + err.message);
      return;
    }
    if (data.status === 'done') {
      updateTaskCard(tid, 'done', data.output, null, data.is_dir);
      return;
    }
    if (data.status === 'failed') {
      updateTaskCard(tid, 'failed', null, data.error || t('task.failed'));
      return;
    }
    updateTaskProgress(tid, data.progress || 0, data.status,
                       data.attempt, data.max_attempts, data.retrying);
    await sleep(POLL_MS);
  }
}

/* 记录一次提交的原始参数：失败后重试必须复用同一批 File，而不是重新读表单 */
function capturePayload(entries, target) {
  return {
    entries,
    target,
    fields: {
      quality: String(parseInt($('quality').value, 10)),
      profile: ($('profile') && $('profile').value) || 'compat',
      loudnorm: $('loudnorm') && $('loudnorm').checked ? '1' : '0',
      fade: $('fade') && $('fade').value.trim(),
      gain: $('gain') && $('gain').value.trim(),
      limit: $('limit') && $('limit').value.trim(),
      trimStart: $('trimStart') && $('trimStart').value.trim(),
      trimEnd: $('trimEnd') && $('trimEnd').value.trim(),
      frameAt: $('frameAt') && $('frameAt').value.trim(),
      frameCount: $('frameCount') && $('frameCount').value.trim(),
      frameColumns: $('frameColumns') && $('frameColumns').value.trim(),
      subtitleFile: ($('subtitleFile') && $('subtitleFile').files[0]) || null,
      sheet: $('dbTable') && $('dbTable').value.trim(),
      maxEdge: $('maxEdge') && $('maxEdge').value.trim(),
      pages: $('pageRange') && $('pageRange').value.trim(),
      crop: $('cropMargins') && $('cropMargins').value.trim(),
      watermark: $('watermarkText') && $('watermarkText').value.trim(),
      form: $('formValues') && $('formValues').value.trim(),
      flatten: $('flatten') && $('flatten').checked ? '1' : '0',
      at: $('insertAt') && $('insertAt').value.trim(),
      rotate: target === 'pdf-rotate'
        ? ($('rotateAngle').value || '90') : '',
      password: ($('password') && $('password').value) || '',
      volumeSize: ($('volumeSize') && $('volumeSize').value.trim()) || '',
    },
  };
}

/* 上传并入队：/api/convert 立即返回 job_id，不再等转换完成 */
async function submitJob(tid, entries, target, savedPayload) {
  const card = $(`task-${tid}`);
  const payload = savedPayload || capturePayload(entries, target);
  state.jobPayloads.set(tid, payload);
  try {
    const form = new FormData();
    for (const e of payload.entries) form.append('file', e.file, e.rel);
    form.append('target', payload.target);
    form.append('quality', payload.fields.quality);
    form.append('profile', payload.fields.profile);
    form.append('loudnorm', payload.fields.loudnorm);
    if (payload.fields.fade) form.append('fade', payload.fields.fade);
    if (payload.fields.gain) form.append('gain', payload.fields.gain);
    if (payload.fields.limit) form.append('limit', payload.fields.limit);
    if (payload.fields.trimStart) form.append('trim_start', payload.fields.trimStart);
    if (payload.fields.trimEnd) form.append('trim_end', payload.fields.trimEnd);
    if (payload.fields.frameAt) form.append('frame_at', payload.fields.frameAt);
    if (payload.fields.frameCount) form.append('frame_count', payload.fields.frameCount);
    if (payload.fields.frameColumns) form.append('frame_columns', payload.fields.frameColumns);
    if (payload.fields.subtitleFile) {
      form.append('subtitle', payload.fields.subtitleFile, payload.fields.subtitleFile.name);
    }
    if (payload.fields.sheet) form.append('sheet', payload.fields.sheet);
    if (payload.fields.maxEdge) form.append('max_edge', payload.fields.maxEdge);
    if (payload.fields.pages) form.append('pages', payload.fields.pages);
    if (payload.fields.rotate) form.append('rotate', payload.fields.rotate);
    if (payload.fields.crop) form.append('crop', payload.fields.crop);
    if (payload.fields.watermark) form.append('watermark', payload.fields.watermark);
    if (payload.fields.form) form.append('form', payload.fields.form);
    form.append('flatten', payload.fields.flatten);
    if (payload.fields.at) form.append('at', payload.fields.at);
    form.append('password', payload.fields.password);
    if (payload.fields.volumeSize) form.append('volume_size', payload.fields.volumeSize);
    const res = await fetch('/api/convert', { method: 'POST', body: form });
    const data = await res.json();
    if (!data.job_id) {
      updateTaskCard(tid, 'failed', null, data.error || 'Submit failed');
      return;
    }
    if (card) {
      card.dataset.jobId = data.job_id;
      const cancelBtn = card.querySelector('.cancel-btn');
      if (cancelBtn && data.cancelable && data.status !== 'done' && data.status !== 'failed') {
        cancelBtn.hidden = false;
      }
    }
    if (data.status === 'done') {
      updateTaskCard(tid, 'done', data.output, null, data.is_dir);
      return;
    }
    if (data.status === 'failed') {
      updateTaskCard(tid, 'failed', null, data.error || t('task.failed'));
      return;
    }
    updateTaskProgress(tid, data.progress || 0, data.status,
                       data.attempt, data.max_attempts, data.retrying);
    await pollJob(tid, data.job_id);
  } catch (err) {
    updateTaskCard(tid, 'failed', null, 'Network error: ' + err.message);
  }
}

$('startBtn').addEventListener('click', async () => {
  if (!state.selectedTarget || !state.entries.length) return;
  const btn = $('startBtn');
  btn.disabled = true;
  btn.textContent = t('btn.converting');
  const target = state.selectedTarget;
  const suffix = () => Math.random().toString(36).slice(2, 6);

  let tasks;
  if (ARCHIVE_OUTPUTS.includes(target)) {
    // 压缩：全部文件一次提交，保留相对路径
    const tid = `local-${Date.now()}-a-${suffix()}`;
    addTaskCard(tid, `${state.entries.length} → ${target.toUpperCase()}`, target);
    tasks = [submitJob(tid, state.entries, target)];
  } else if (target === 'unzip') {
    // 解压：只处理第一个压缩包
    const e0 = state.entries[0];
    const tid = `local-${Date.now()}-u-${suffix()}`;
    addTaskCard(tid, e0.file.name, target);
    tasks = [submitJob(tid, [e0], target)];
  } else if (target === 'pdf-merge' ||
             (target === 'pdf' && state.entries.every(isImageEntry))) {
    // 合并：多份 PDF（或一张/多张图片）合成一个产物
    const tid = `local-${Date.now()}-m-${suffix()}`;
    const title = target === 'pdf-merge'
      ? `${state.entries.length} 份 PDF → 合并`
      : (state.entries.length === 1
        ? state.entries[0].file.name
        : `${state.entries.length} 张图片 → PDF`);
    addTaskCard(tid, title, target);
    tasks = [submitJob(tid, state.entries, target)];
  } else {
    // 普通转换：全部文件同时入队（后端线程池并发执行），各自轮询进度
    tasks = state.entries.map((entry) => {
      const tid = `local-${Date.now()}-${suffix()}`;
      addTaskCard(tid, entry.file.name, target);
      return submitJob(tid, [entry], target);
    });
  }

  await Promise.all(tasks);
  btn.disabled = false;
  btn.innerHTML = `${t('btn.start')} <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M5 12h14m-6-6 6 6-6 6"/></svg>`;
});

/* ---------- 任务卡渲染 ---------- */
function addTaskCard(id, filename, target) {
  $('emptyState')?.remove();
  const card = document.createElement('div');
  card.className = 'task-card';
  card.id = `task-${id}`;
  const targetLabel = TARGET_LABELS[target] ? TARGET_LABELS[target][state.lang] : String(target || '').toUpperCase();
  card.innerHTML = `
    <div class="task-file">${escapeHtml(filename)}</div>
    ${target ? `<div class="task-arrow">→ ${escapeHtml(targetLabel)}</div>` : ''}
    <div class="task-status running" id="status-${id}">
      <span class="dot amber"></span><span>${t('task.pending')}</span>
    </div>
    <div class="progress-track"><div class="progress-fill" style="width:0%"></div></div>
    <button class="cancel-btn" type="button" hidden>${t('task.cancel')}</button>
  `;
  const cancelBtn = card.querySelector('.cancel-btn');
  cancelBtn.addEventListener('click', async () => {
    const jid = card.dataset.jobId;
    if (!jid) return;
    cancelBtn.disabled = true;
    cancelBtn.textContent = '…';
    try {
      const res = await fetch(`/api/cancel?id=${encodeURIComponent(jid)}`, { method: 'POST' });
      const data = await res.json();
      if (!data.canceled) {
        cancelBtn.textContent = data.reason || '—';
      }
    } catch (err) {
      cancelBtn.disabled = false;
      cancelBtn.textContent = t('task.cancel');
    }
  });
  $('taskList').prepend(card);
  updateTaskCount();
}

/* 更新进度条宽度与状态文字（status: pending / running） */
function updateTaskProgress(id, percent, status, attempt, maxAttempts, retrying) {
  const card = $(`task-${id}`);
  const s = $(`status-${id}`);
  if (!card || !s) return;
  const pct = Math.max(0, Math.min(100, Number(percent) || 0));
  const fill = card.querySelector('.progress-fill');
  if (fill) fill.style.width = pct + '%';
  const label = s.querySelector('span:last-child');
  if (label && s.classList.contains('running')) {
    if (status === 'pending') {
      label.textContent = t('task.pending');
    } else if (retrying) {
      label.textContent = `${t('task.retrying')} ${attempt || 1}/${maxAttempts || attempt || 1}`;
    } else {
      label.textContent = pct >= 1
        ? `${t('task.running')} ${Math.round(pct)}%`
        : t('task.running');
    }
  }
}

function resetTaskCard(id) {
  const card = $(`task-${id}`);
  const s = $(`status-${id}`);
  if (!card || !s) return;
  s.className = 'task-status running';
  s.innerHTML = `<span class="dot amber"></span><span>${t('task.pending')}</span>`;
  const track = card.querySelector('.progress-track');
  if (track) {
    track.style.display = '';
    const fill = card.querySelector('.progress-fill');
    if (fill) fill.style.width = '0%';
  }
  card.querySelectorAll('.download-link, .retry-btn').forEach(el => el.remove());
  const cancel = card.querySelector('.cancel-btn');
  if (cancel) cancel.hidden = true;
}

function updateTaskCard(id, status, output, error, isDir) {
  const s = $(`status-${id}`);
  const card = $(`task-${id}`);
  if (!s || !card) return;
  const track = card.querySelector('.progress-track');
  if (track) track.style.display = 'none';
  const cancelBtn = card.querySelector('.cancel-btn');
  if (cancelBtn) cancelBtn.hidden = true;
  card.querySelectorAll('.retry-btn').forEach(el => el.remove());

  if (status === 'done') {
    state.jobPayloads.delete(id);
    s.className = 'task-status done';
    s.innerHTML = `<span class="dot teal"></span><span>${t('task.done')}</span>`;
    if (output) {
      if (isDir) {
        const el = document.createElement('div');
        el.className = 'download-link';
        el.textContent = `${t('task.outDir')}：${output}`;
        card.appendChild(el);
      } else {
        const a = document.createElement('a');
        a.className = 'download-link';
        a.href = `/api/download?name=${encodeURIComponent(output)}`;
        a.textContent = `${t('task.download')} ${output}`;
        card.appendChild(a);
      }
    }
  } else if (error === '已取消' || error === 'Canceled') {
    state.jobPayloads.delete(id);
    s.className = 'task-status canceled';
    s.innerHTML = `<span class="dot gray"></span><span>${t('task.canceled')}</span>`;
  } else {
    s.className = 'task-status failed';
    s.innerHTML = `<span class="dot red"></span><span>${escapeHtml(error || t('task.failed'))}</span>`;
    if (state.jobPayloads.has(id)) {
      const retry = document.createElement('button');
      retry.className = 'retry-btn';
      retry.type = 'button';
      retry.textContent = t('task.retry');
      retry.addEventListener('click', async () => {
        const payload = state.jobPayloads.get(id);
        if (!payload) return;
        const serverId = card.dataset.jobId;
        resetTaskCard(id);
        if (serverId) {
          try {
            const res = await fetch(`/api/retry?id=${encodeURIComponent(serverId)}`, {
              method: 'POST',
            });
            const data = await res.json();
            if (res.ok && data.job_id) {
              card.dataset.jobId = data.job_id;
              if (data.status === 'done') {
                updateTaskCard(id, 'done', data.output, null, data.is_dir);
                return;
              }
              if (data.status === 'failed') {
                updateTaskCard(id, 'failed', null, data.error || t('task.failed'));
                return;
              }
              updateTaskProgress(id, data.progress || 0, data.status,
                                 data.attempt, data.max_attempts, data.retrying);
              await pollJob(id, data.job_id);
              return;
            }
          } catch (err) {
            /* 服务端任务已清理或网络失败：回退到本地文件重提 */
          }
        }
        await submitJob(id, payload.entries, payload.target, payload);
      });
      card.appendChild(retry);
    }
  }
}

function updateTaskCount() {
  const n = document.querySelectorAll('.task-card').length;
  $('taskCount').textContent = n;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])
  );
}

function fmtTime(sec) {
  if (!sec) return '—';
  const d = new Date(sec * 1000);
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/* ---------- 页面切换 ---------- */
const PAGES = ['home', 'presets', 'history', 'settings'];

function showPage(nav) {
  PAGES.forEach(p => {
    const el = $(`page-${p}`);
    if (el) el.hidden = p !== nav;
  });
  document.querySelectorAll('.nav-item').forEach(b => b.classList.toggle('active', b.dataset.nav === nav));
  $('pageTitle').textContent = t(`title.${nav}`);
  $('pageTitle').dataset.i18n = `title.${nav}`;
  $('pageSub').textContent = t(`sub.${nav}`);
  $('pageSub').dataset.i18n = `sub.${nav}`;
  if (nav === 'history') loadHistory();
  if (nav === 'settings') loadSettings();
  if (nav === 'presets') loadPresets();
}

document.querySelectorAll('.nav-item').forEach(btn => {
  btn.addEventListener('click', () => showPage(btn.dataset.nav));
});

/* ---------- 转换历史 ---------- */
async function loadHistory() {
  const box = $('historyList');
  box.innerHTML = `<p class="hint">${t('common.loading')}</p>`;
  try {
    const res = await fetch('/api/history?limit=100');
    const data = await res.json();
    const items = data.items || [];
    if (!items.length) {
      box.innerHTML = `<p class="hint">${t('history.empty')}</p>`;
      return;
    }
    box.innerHTML = '';
    for (const it of items) {
      const row = document.createElement('div');
      row.className = 'history-row';
      const ok = it.status === 'done';
      const action = ok && it.output
        ? (it.is_dir
          ? `<span class="hint">${escapeHtml(it.output)}</span>`
          : `<a class="download-link" href="/api/download?name=${encodeURIComponent(it.output)}">${t('task.download')}</a>`)
        : (it.retryable
          ? `<button class="retry-btn history-retry" type="button" data-id="${escapeHtml(it.job_id)}">${t('task.retry')}</button>`
          : `<span class="hint">${escapeHtml(it.error || '—')}</span>`);
      row.innerHTML = `
        <div class="history-main">${escapeHtml(it.source)} → ${escapeHtml(it.target)}</div>
        <div class="history-meta">${fmtTime(it.finished_at || it.created_at)}</div>
        <div class="history-status ${ok ? 'ok' : 'bad'}">${ok ? t('task.done') : t('task.failed')}</div>
        <div class="history-action">${action}</div>
      `;
      const retry = row.querySelector('.history-retry');
      if (retry) {
        retry.addEventListener('click', async () => {
          retry.disabled = true;
          retry.textContent = t('task.retrying');
          try {
            const resp = await fetch(`/api/retry?id=${encodeURIComponent(it.job_id)}`, {
              method: 'POST',
            });
            const data = await resp.json();
            if (!resp.ok || !data.job_id) {
              retry.disabled = false;
              retry.textContent = t('task.retry');
              retry.title = data.error || '';
              return;
            }
            retry.textContent = t('history.retrySubmitted');
            setTimeout(loadHistory, 1500);
          } catch (err) {
            retry.disabled = false;
            retry.textContent = t('task.retry');
          }
        });
      }
      box.appendChild(row);
    }
  } catch (err) {
    box.innerHTML = `<p class="hint">${t('common.error')}: ${escapeHtml(err.message)}</p>`;
  }
}
$('historyRefresh').addEventListener('click', loadHistory);

/* ---------- 格式预设 ---------- */
async function loadPresets() {
  const box = $('presetList');
  try {
    const res = await fetch('/api/presets');
    const data = await res.json();
    const presets = data.presets || [];
    if (!presets.length) {
      box.innerHTML = `<p class="hint">${t('presets.empty')}</p>`;
      return;
    }
    box.innerHTML = '';
    for (const p of presets) {
      const row = document.createElement('div');
      row.className = 'preset-row';
      row.innerHTML = `
        <div class="preset-name">${escapeHtml(p.name)}</div>
        <div class="preset-meta">${escapeHtml(p.target)} · Q${p.quality} · ${escapeHtml(p.profile)}</div>
        <button class="link-btn apply">${t('presets.apply')}</button>
        <button class="link-btn delete">${t('presets.delete')}</button>
      `;
      row.querySelector('.apply').addEventListener('click', () => {
        state.pendingPreset = { ...p };
        showPage('home');
        if (state.entries.length) renderTargets();
      });
      row.querySelector('.delete').addEventListener('click', async () => {
        await fetch('/api/presets/delete', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: p.name }),
        });
        loadPresets();
      });
      box.appendChild(row);
    }
  } catch (err) {
    box.innerHTML = `<p class="hint">${t('common.error')}: ${escapeHtml(err.message)}</p>`;
  }
}

$('presetSaveBtn').addEventListener('click', async () => {
  const name = $('presetName').value.trim();
  const target = $('presetTarget').value.trim().replace(/^\./, '').toLowerCase();
  if (!name || !target) return;
  const payload = {
    name,
    target,
    quality: parseInt($('presetQuality').value, 10) || 85,
    profile: $('presetProfile').value,
  };
  await fetch('/api/presets', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  $('presetName').value = '';
  $('presetTarget').value = '';
  loadPresets();
});

/* ---------- 设置 ---------- */
let enginePoll = null;

function renderEngines(engines) {
  const list = $('engineList');
  list.innerHTML = '';
  (engines || []).forEach(e => {
    const busy = ['downloading', 'verifying', 'extracting'].includes(e.state);
    const failed = e.state === 'failed';
    const row = document.createElement('div');
    row.className = 'engine-row';
    let stateText = e.ready ? t('settings.ready')
      : t(e.optional ? 'settings.optional' : 'settings.missing');
    if (busy) stateText = `${e.progress || 0}%`;
    else if (failed) stateText = t('settings.installFailed');
    const detail = busy || failed ? (e.message || '') : (e.path || e.message || '—');
    const dotClass = e.ready ? 'teal' : (busy ? 'amber' : (e.optional ? 'amber' : 'red'));
    row.innerHTML = `
      <span class="dot ${dotClass}"></span>
      <span class="engine-name">${escapeHtml(e.name)}</span>
      <span class="engine-state">${escapeHtml(stateText)}</span>
      <span class="engine-path" title="${escapeHtml(detail)}">${escapeHtml(detail)}</span>
    `;
    if (e.installable && !e.ready && !busy) {
      const btn = document.createElement('button');
      btn.className = 'link-btn engine-install';
      btn.textContent = t('settings.install');
      btn.addEventListener('click', () => installEngine(e.id, btn));
      row.appendChild(btn);
    }
    list.appendChild(row);
  });
  const required = (engines || []).filter(e => !e.optional);
  const allReady = required.every(e => e.ready);
  $('engineText').textContent = allReady ? t('engine.ready') : t('engine.partial');
  $('engineText').dataset.i18n = allReady ? 'engine.ready' : 'engine.partial';
  $('engineDot').className = `dot ${allReady ? 'teal' : 'amber'}`;
}

async function installEngine(engineId, btn) {
  btn.disabled = true;
  btn.textContent = t('settings.installing');
  try {
    const res = await fetch(`/api/engines/install?id=${encodeURIComponent(engineId || '')}`, { method: 'POST' });
    if (!res.ok) throw new Error('install request failed');
    await loadSettings();
  } catch (err) {
    btn.disabled = false;
    btn.textContent = t('settings.install');
  }
}

function startEnginePolling() {
  if (enginePoll) clearInterval(enginePoll);
  enginePoll = setInterval(async () => {
    try {
      const s = await fetch('/api/settings').then(r => r.json());
      renderEngines(s.engines || []);
      const busy = (s.engines || []).some(e =>
        ['downloading', 'verifying', 'extracting'].includes(e.state));
      if (!busy) {
        clearInterval(enginePoll);
        enginePoll = null;
      }
    } catch (err) { /* 下次轮询再试 */ }
  }, 1500);
}

async function loadSettings() {
  try {
    const res = await fetch('/api/settings');
    state.settings = await res.json();
    const s = state.settings;
    $('outputDir').value = s.output_dir || '';
    $('outputHint').textContent = `${t('settings.outputHint')}${s.default_output_dir}`;
    $('languageSelect').value = s.language || 'zh';
    $('limitHint').textContent = `${t('settings.limit')}：${s.limits.max_upload_mb} MB`;
    $('updateVersion').textContent = `${t('settings.updateCurrent')}：${s.version || '—'}`;
    $('allowUnsigned').checked = !!s.allow_unsigned_updates;
    $('allowUnsignedHint').textContent = s.allow_unsigned_updates
      ? t('settings.allowUnsignedOn')
      : t('settings.allowUnsignedHint');
    if (!s.update_configured) {
      $('updateHint').textContent = t('settings.updateNotConfigured');
    }
    renderUpdateState(s);
    renderEngines(s.engines || []);
    if ((s.engines || []).some(e =>
      ['downloading', 'verifying', 'extracting'].includes(e.state))) {
      startEnginePolling();
    }
  } catch (err) {
    $('engineText').textContent = t('common.error');
  }
}

let updateAction = 'check';
let updateInfo = null;
let updateFile = null;

function appendUpdateLink() {
  const status = $('updateStatus');
  if (!updateFile) return;
  const link = document.createElement('a');
  link.className = 'download-link';
  link.href = `/api/update/file?name=${encodeURIComponent(updateFile.name)}`;
  link.textContent = updateFile.name;
  status.appendChild(document.createTextNode(' '));
  status.appendChild(link);
}

function showUpdateDownload() {
  const status = $('updateStatus');
  if (!updateFile) return;
  status.textContent = `${t('settings.updateDownloaded')} ${(updateFile.size / 1048576).toFixed(1)} MB`;
  appendUpdateLink();
}

function renderUpdateState(s) {
  const status = $('updateStatus');
  const last = (s && s.update_status) || {};
  if (last.state === 'failed') {
    status.textContent = t('settings.updateLastFailed')
      .replace('{msg}', last.message || '—');
  } else if (last.state === 'installed') {
    status.textContent = t('settings.updateLastInstalled')
      .replace('{version}', last.version || '—');
  }
  const rollback = $('updateRollbackBtn');
  if (rollback) {
    rollback.hidden = !(s && s.auto_install_supported && s.update_previous);
    rollback.dataset.version = (s && s.update_previous) || '';
  }
}

$('updateBtn').addEventListener('click', async () => {
  const btn = $('updateBtn');
  const status = $('updateStatus');
  if (updateAction === 'install') {
    const version = updateInfo ? updateInfo.latest : '';
    if (!window.confirm(t('settings.updateInstallConfirm').replace('{version}', version))) {
      return;
    }
    btn.disabled = true;
    btn.textContent = t('settings.updateInstalling');
    status.textContent = t('settings.updateInstalling');
    try {
      const res = await fetch('/api/update/install', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: true, version }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || t('settings.updateInstallBlocked'));
      status.textContent = t('settings.updateRestarting');
    } catch (err) {
      status.textContent = `${t('settings.updateInstallBlocked')}：${err.message}`;
      appendUpdateLink();
      btn.disabled = false;
      btn.textContent = t('settings.updateInstall');
    }
    return;
  }
  if (updateAction === 'download') {
    btn.disabled = true;
    btn.textContent = t('settings.updateDownloading');
    try {
      const res = await fetch('/api/update/download', { method: 'POST' });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || t('settings.updateError'));
      updateFile = { name: data.filename, size: data.size };
      const auto = state.settings && state.settings.auto_install_supported;
      if (auto) {
        updateAction = 'install';
        btn.textContent = t('settings.updateInstall');
      } else {
        btn.textContent = t('settings.updateDownload');
      }
      showUpdateDownload();
      if (!auto) {
        status.appendChild(document.createTextNode(' ' + t('settings.updatePortable')));
      }
    } catch (err) {
      status.textContent = `${t('settings.updateError')}：${err.message}`;
      btn.textContent = t('settings.updateDownload');
    } finally {
      btn.disabled = false;
    }
    return;
  }

  btn.disabled = true;
  btn.textContent = t('settings.updateChecking');
  status.textContent = '';
  try {
    const res = await fetch('/api/update/check');
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || t('settings.updateError'));
    if (data.available) {
      updateInfo = data;
      updateFile = null;
      status.textContent = `${t('settings.updateAvailable')}：${data.latest}`;
      $('updateHint').textContent = data.notes || '';
      updateAction = 'download';
      btn.textContent = t('settings.updateDownload');
    } else {
      status.textContent = t('settings.updateLatest');
      btn.textContent = t('settings.updateCheck');
      updateAction = 'check';
    }
  } catch (err) {
    status.textContent = `${t('settings.updateError')}：${err.message}`;
    btn.textContent = t('settings.updateCheck');
    updateAction = 'check';
  } finally {
    btn.disabled = false;
  }
});

$('updateRollbackBtn').addEventListener('click', async () => {
  const btn = $('updateRollbackBtn');
  const status = $('updateStatus');
  const version = btn.dataset.version || '';
  if (!window.confirm(t('settings.updateRollbackConfirm').replace('{version}', version))) {
    return;
  }
  btn.disabled = true;
  status.textContent = t('settings.updateInstalling');
  try {
    const res = await fetch('/api/update/rollback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirm: true }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || t('settings.updateError'));
    status.textContent = t('settings.updateRestarting');
  } catch (err) {
    status.textContent = `${t('settings.updateInstallBlocked')}：${err.message}`;
    btn.disabled = false;
  }
});

$('allowUnsigned').addEventListener('change', async (e) => {
  const box = e.target;
  const enabled = box.checked;
  if (enabled && !window.confirm(t('settings.allowUnsignedConfirm'))) {
    box.checked = false;
    return;
  }
  box.disabled = true;
  try {
    const res = await fetch('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        allow_unsigned_updates: enabled,
        confirm_unsigned: enabled,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || t('common.error'));
    state.settings = data;
    $('allowUnsignedHint').textContent = data.allow_unsigned_updates
      ? t('settings.allowUnsignedOn')
      : t('settings.allowUnsignedHint');
  } catch (err) {
    box.checked = !enabled;
    $('allowUnsignedHint').textContent = err.message;
  } finally {
    box.disabled = false;
  }
});

$('saveOutputBtn').addEventListener('click', async () => {
  const btn = $('saveOutputBtn');
  btn.disabled = true;
  try {
    const res = await fetch('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ output_dir: $('outputDir').value.trim() }),
    });
    const data = await res.json();
    if (!res.ok) {
      $('outputHint').textContent = data.error || t('common.error');
    } else {
      $('outputHint').textContent = `${t('settings.saved')}：${data.output_dir}`;
      $('outputDir').value = data.output_dir;
    }
  } finally {
    btn.disabled = false;
  }
});

$('languageSelect').addEventListener('change', async (e) => {
  const lang = e.target.value;
  try { localStorage.setItem('omniform.lang', lang); } catch (err) { /* 忽略隐私模式 */ }
  await fetch('/api/settings', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ language: lang }),
  }).catch(() => {});
  location.reload();
});

$('langBtn').addEventListener('click', () => {
  const next = state.lang === 'en' ? 'zh' : 'en';
  try { localStorage.setItem('omniform.lang', next); } catch (err) { /* 忽略 */ }
  fetch('/api/settings', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ language: next }),
  }).catch(() => {}).finally(() => location.reload());
});

/* ---------- 快捷卡 ---------- */
document.querySelectorAll('.quick-card').forEach(card => {
  card.addEventListener('click', () => {
    showPage('home');
    dropzone.scrollIntoView({ behavior: 'smooth', block: 'center' });
    dropzone.classList.add('dragover');
    setTimeout(() => dropzone.classList.remove('dragover'), 600);
  });
});

/* ---------- 启动 ---------- */
if (window.applyI18n) window.applyI18n();
fetch('/api/settings').then(r => r.json()).then((s) => {
  state.settings = s;
  const required = (s.engines || []).filter(e => !e.optional);
  const allReady = required.every(e => e.ready);
  $('engineText').textContent = allReady ? t('engine.ready') : t('engine.partial');
  $('engineText').dataset.i18n = allReady ? 'engine.ready' : 'engine.partial';
  $('engineDot').className = `dot ${allReady ? 'teal' : 'amber'}`;
}).catch(() => {});

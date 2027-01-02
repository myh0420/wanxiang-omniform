const state = {
  entries: [],          // { file, rel }，rel 为相对路径（文件夹保留目录结构）
  targets: [],
  targetItems: [],      // /api/targets 的结构化结果：{ ext, category, tool }，用于分组
  expandedGroups: new Set(),  // 已展开的组（切文件不清空：重选文件不用再点一次）
  selectedTarget: null,
  sourceExt: null,      // 第一个文件的扩展名，用于标注“同格式重新编码”
  jobs: new Map(),
  jobPayloads: new Map(),   // taskId -> 失败重试所需的原始文件与参数
  lang: window.OMNI_LANG || 'zh-CN',
  settings: null,
  localePackItems: null,      // 已渲染的语言包行，切换语言时原地重画
  localePackFromCatalog: false,
  localeCatalog: null,        // 最近一次在线目录结果，用于语言切换后重算提示
  pendingPreset: null,  // 从预设页套用后，等文件选好再自动选中目标
  lan: null,            // /api/lan 快照：开关状态、口令、地址、二维码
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

/* 目标格式区的分组规则。常用清单只决定「排在最前面的是谁」，不声明能力：
   不在这张表里的格式照旧出现在它所属的组里，一个都不会少。
   分组键（document / image / …）来自后端注册表的 category，前端不猜扩展名。 */
const COMMON_TARGETS = ['pdf', 'docx', 'xlsx', 'pptx', 'png', 'jpg',
                        'mp4', 'mp3', 'zip', '7z', 'txt', 'md'];
const GROUP_ORDER = ['common', 'document', 'image', 'data', 'media',
                     'subtitle', 'archive', 'font', 'other'];
const GROUP_TITLE = {
  common: 'ui.group.common',
  document: 'cat.document',
  image: 'cat.image',
  data: 'cat.data',
  media: 'cat.media',
  subtitle: 'cat.subtitle',
  archive: 'cat.archive',
  font: 'cat.font',
  other: 'ui.group.other',
};
const GROUP_PREVIEW = 8;    // 每组先露 8 个，其余折在「展开全部」后面
const TARGET_SEARCH_MIN = 12;  // 目标超过这个数才给搜索框：三五个格式直接点更快
function t(key, params, fallback) {
  if (window.OmniI18n) return window.OmniI18n.t(key, params, fallback);
  if (window.t) return window.t(key, params, fallback);
  return fallback !== undefined ? fallback : key;
}

// 所有界面数字走同一入口：阿拉伯-印度数字设置只影响显示，不影响参数值。
function num(value, options) {
  if (window.OmniI18n && window.OmniI18n.formatNumber) {
    return window.OmniI18n.formatNumber(value, options);
  }
  const number = Number(value);
  return Number.isFinite(number) ? String(number) : String(value);
}

function targetLabel(target) {
  // 没有自然语言名时才退回扩展名，退回时用大写：DOCX、ZIP 看着像格式名，
  // 小写 docx 像变量名。有了词条就照词条原样显示（Markdown 不该被压成 MARKDOWN）。
  return t(`ui.target.${target}`, null, String(target).toUpperCase());
}

// 合并类任务：多文件要一起提交，不能拆成每文件一个任务
const IMAGE_EXTS = ['png', 'jpg', 'jpeg', 'webp', 'gif', 'tiff', 'tif',
                    'bmp', 'heic', 'heif', 'avif', 'ico',
                    'tga', 'ppm', 'pgm', 'pnm', 'pcx', 'jp2', 'j2k', 'dds'];
const isImageEntry = (e) => IMAGE_EXTS.includes(
  (e.file.name.split('.').pop() || '').toLowerCase());

const $ = (id) => document.getElementById(id);

/* ---------- 打印机列表 ----------
   只在真选到「打印」时才去问一次，同一页里反复切目标不再请求(后端自己也有 60 秒缓存)。
   第一项永远是「系统默认」：这台机器的默认打印机被系统设成了 Microsoft Print to PDF，
   不写清是哪台，用户以为自己打给了纸，其实落了个 PDF 文件。 */
let printersLoaded = false;
let printersPending = null;
async function loadPrinters(force) {
  const sel = $('printPrinter');
  if (!sel) return;
  if (printersLoaded && !force) return;
  if (printersPending) return printersPending;
  printersPending = (async () => {
    let data = null;
    try {
      const res = await fetch('/api/printers');
      if (res.ok) data = await res.json();
    } catch (err) {
      data = null;
    }
    const keep = sel.value;
    const rows = (data && data.printers) || [];
    sel.innerHTML = '';
    const auto = document.createElement('option');
    auto.value = '';
    auto.textContent = t('option.printer.auto', null, '系统默认打印机');
    sel.appendChild(auto);
    if (!rows.length) {
      auto.textContent = t('option.printer.none', null, '没找到可用打印机');
    }
    for (const row of rows) {
      const opt = document.createElement('option');
      opt.value = row.name;
      opt.textContent = row.default
        ? `${row.name} · ${t('option.printer.defaultTag', null, '当前默认')}`
        : row.name;
      sel.appendChild(opt);
    }
    sel.value = rows.some((row) => row.name === keep) ? keep : '';
    printersLoaded = true;
  })();
  try {
    await printersPending;
  } finally {
    printersPending = null;
  }
}

/* ---------- 界面皮肤 ----------
   皮肤只记在这台浏览器里：同一份数据在电脑和手机上想用不同皮肤很常见，
   没必要发到服务端同步。首屏那个属性由 index.html 里 <head> 那段早脚本
   先挂好（否则会先闪一下默认皮肤），这里负责切换、回写与点亮设置页那排色块。 */
const SKINS = ['paper', 'neon', 'deck', 'aurora'];
const DEFAULT_SKIN = 'neon';
const SKIN_KEY = 'omniform.skin';

function readStoredSkin() {
  try {
    const value = localStorage.getItem(SKIN_KEY);
    return SKINS.includes(value) ? value : null;
  } catch (err) {
    return null;   // 隐私模式读不到，照默认走
  }
}

function syncSkinChips() {
  const active = document.documentElement.getAttribute('data-skin') || DEFAULT_SKIN;
  document.querySelectorAll('.skin-chip').forEach((chip) => {
    chip.setAttribute('aria-checked', String(chip.dataset.swatch === active));
  });
}

function applySkin(name) {
  const skin = SKINS.includes(name) ? name : DEFAULT_SKIN;
  document.documentElement.setAttribute('data-skin', skin);
  try { localStorage.setItem(SKIN_KEY, skin); } catch (err) { /* 忽略 */ }
  syncSkinChips();
  // 现在没有 canvas 要重绘；留事件，将来加图表时按同一份变量取色
  document.dispatchEvent(new CustomEvent('omniform:skinchange', { detail: { skin } }));
}

function initSkins() {
  const skin = readStoredSkin()
    || document.documentElement.getAttribute('data-skin')
    || DEFAULT_SKIN;
  document.documentElement.setAttribute('data-skin', skin);
  syncSkinChips();
  document.querySelectorAll('.skin-chip').forEach((chip) => {
    chip.addEventListener('click', () => applySkin(chip.dataset.swatch));
  });
}

initSkins();

/* ---------- 自绘下拉 ----------
   原生 <select> 收起来当数据源：展开的那张列表由操作系统画，不认我们这套皮肤
   变量，深色皮肤下点开还是一张白卡，还带系统高亮——跟整页两种观感，也没法治。
   所以每个 <select> 旁边配一个页面自己画的按钮与列表，颜色、圆角、投影全部
   走皮肤令牌。值仍写回原生 select，`.value` 读写、change 监听、词条替换、
   序号之类的既有逻辑一律不动（原生控件留在 DOM 里，只是 display:none）。 */
const pickState = { open: null };
let pickSeq = 0;

function pickLabelText(sel) {
  const opt = sel.selectedOptions && sel.selectedOptions[0];
  const text = opt ? String(opt.textContent || '') : '';
  return text.trim() || '—';
}

function closePick() {
  const open = pickState.open;
  if (!open) return;
  pickState.open = null;
  open.trigger.setAttribute('aria-expanded', 'false');
  if (open.menu.parentNode) open.menu.parentNode.removeChild(open.menu);
}

function placePick(trigger, menu) {
  const box = trigger.getBoundingClientRect();
  const width = Math.max(box.width, 148);
  menu.style.minWidth = `${width}px`;
  menu.style.maxWidth = `${Math.min(window.innerWidth - 16, Math.max(width, 320))}px`;
  const left = Math.min(box.left, Math.max(8, window.innerWidth - width - 8));
  menu.style.left = `${Math.max(8, left)}px`;
  const room = window.innerHeight - box.bottom;
  const wanted = Math.min(menu.scrollHeight || 240, 320) + 8;
  if (room < wanted && box.top > room) {
    menu.style.top = '';
    menu.style.bottom = `${window.innerHeight - box.top + 4}px`;
  } else {
    menu.style.bottom = '';
    menu.style.top = `${box.bottom + 4}px`;
  }
}

function pickOptions(menu) {
  return Array.from(menu.querySelectorAll('.pick-option:not([disabled])'));
}

function choosePick(sel, trigger, value) {
  // 先收起再派事件：change 处理器可能重画整块设置面板，菜单不能挂在半路上
  closePick();
  if (sel.value !== value) {
    sel.value = value;
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  }
  if (trigger.isConnected) trigger.focus();
}

function openPick(sel, trigger, menu) {
  const sameTrigger = pickState.open && pickState.open.trigger === trigger;
  closePick();
  if (sameTrigger) return;
  menu.textContent = '';
  // 按 sel 的原始顺序铺：碰到 optgroup 就先立一个分组标题，
  // 组里的 option 照旧渲染（.pick-option 之外的东西 pickOptions 不会当成可选项）
  const addOption = (opt) => {
    const item = document.createElement('button');
    item.type = 'button';
    item.className = 'pick-option';
    item.setAttribute('role', 'option');
    item.setAttribute('aria-selected', String(opt.selected));
    item.textContent = String(opt.textContent || '').trim() || '—';
    item.disabled = opt.disabled;
    if (opt.selected) item.classList.add('is-current');
    item.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      choosePick(sel, trigger, opt.value);
    });
    menu.appendChild(item);
  };
  Array.from(sel.children).forEach((child) => {
    if (child.tagName === 'OPTGROUP') {
      if (child.disabled || !child.children.length) return;
      const head = document.createElement('div');
      head.className = 'pick-group';
      head.setAttribute('role', 'presentation');
      head.textContent = String(child.label || '').trim();
      menu.appendChild(head);
      Array.from(child.children).forEach(addOption);
      return;
    }
    if (child.tagName === 'OPTION') addOption(child);
  });
  document.body.appendChild(menu);
  placePick(trigger, menu);
  pickState.open = { sel, trigger, menu };
  trigger.setAttribute('aria-expanded', 'true');
  const current = menu.querySelector('.pick-option.is-current')
    || menu.querySelector('.pick-option:not([disabled])');
  if (current) {
    current.focus({ preventScroll: true });
    if (current.scrollIntoView) current.scrollIntoView({ block: 'nearest' });
  }
}

function stepPick(ev, delta) {
  const open = pickState.open;
  if (!open) return false;
  const items = pickOptions(open.menu);
  if (!items.length) return false;
  const at = items.indexOf(document.activeElement);
  const next = Math.max(0, Math.min(items.length - 1, (at < 0 ? 0 : at + delta)));
  items[next].focus({ preventScroll: true });
  ev.preventDefault();
  return true;
}

/* 首字母/连打跳转：原生 select 一直有，换成自绘后不能悄悄丢掉——
   长列表（语言、OCR 语言、字体、目标格式）滚着找太费劲。连打按前缀匹配，
   600ms 内算同一次输入；单个字母连按就在同首字的项之间轮转。 */
const pickType = { buffer: '', at: 0 };

function typeAheadPick(ev) {
  const open = pickState.open;
  if (!open) return false;
  if (ev.key.length !== 1 || ev.ctrlKey || ev.metaKey || ev.altKey) return false;
  const now = Date.now();
  if (now - pickType.at > 600) pickType.buffer = '';
  pickType.at = now;
  pickType.buffer += ev.key.toLowerCase();
  const needle = pickType.buffer;
  const items = pickOptions(open.menu);
  if (!items.length) return false;
  const at = items.indexOf(document.activeElement);
  // 从当前项往后找，绕回开头：连按同一个字母才能一项项轮过去
  const order = items.slice(at + 1).concat(items.slice(0, at + 1));
  const text = (item) => String(item.textContent || '').toLowerCase();
  const target = order.find((item) => text(item).startsWith(needle))
    || order.find((item) => text(item).includes(needle));
  if (!target) return false;
  target.focus({ preventScroll: true });
  ev.preventDefault();
  return true;
}

function watchPick(sel, trigger, labelEl) {
  const sync = () => {
    const text = pickLabelText(sel);
    if (labelEl.textContent !== text) labelEl.textContent = text;
    trigger.disabled = sel.disabled;
  };
  sync();
  // 选项文字会随语言包换掉、条数会随设置增删：盯住子树，标签跟着走
  const observer = new MutationObserver(sync);
  observer.observe(sel, {
    childList: true, subtree: true, characterData: true,
    attributes: true, attributeFilter: ['label', 'selected', 'disabled'],
  });
  sel.addEventListener('change', sync);
  // 脚本里直接写 sel.value 不会触发任何事件，只能钩住 setter 让标签当场跟上
  const proto = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
  if (proto && proto.get && proto.set) {
    try {
      Object.defineProperty(sel, 'value', {
        configurable: true,
        get() { return proto.get.call(sel); },
        set(next) { proto.set.call(sel, next); sync(); },
      });
    } catch (err) { /* 钩不上就靠 change 事件，不能因此让整页脚本停住 */ }
  }
}

function enhanceSelect(sel) {
  if (!sel || sel.dataset.pick === '1') return;
  if (sel.hidden || sel.closest('[hidden]')) return;   // 藏着的（目标筛选）等露出来再说
  sel.dataset.pick = '1';
  const pickId = `pick-${++pickSeq}`;
  const trigger = document.createElement('button');
  trigger.type = 'button';
  trigger.id = pickId;
  trigger.className = `${sel.className ? `${sel.className} ` : ''}pick-trigger`.trim();
  trigger.setAttribute('role', 'combobox');
  trigger.setAttribute('aria-haspopup', 'listbox');
  trigger.setAttribute('aria-expanded', 'false');
  ['data-i18n-title', 'data-i18n-aria-label', 'title', 'aria-label'].forEach((name) => {
    const value = sel.getAttribute(name);
    if (value) trigger.setAttribute(name, value);
  });
  const labelEl = document.createElement('span');
  labelEl.className = 'pick-label';
  const caret = document.createElement('span');
  caret.className = 'pick-caret';
  caret.setAttribute('aria-hidden', 'true');
  trigger.append(labelEl, caret);
  const menu = document.createElement('div');
  menu.className = 'pick-menu';
  menu.id = `${pickId}-menu`;
  menu.setAttribute('role', 'listbox');
  menu.setAttribute('aria-labelledby', pickId);
  trigger.setAttribute('aria-controls', menu.id);
  sel.classList.add('pick-native');
  sel.setAttribute('aria-hidden', 'true');
  sel.tabIndex = -1;
  sel.parentNode.insertBefore(trigger, sel.nextSibling);
  trigger.addEventListener('click', (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    openPick(sel, trigger, menu);
  });
  trigger.addEventListener('keydown', (ev) => {
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp' || ev.key === 'Enter' || ev.key === ' ') {
      ev.preventDefault();
      openPick(sel, trigger, menu);
    }
  });
  menu.addEventListener('keydown', (ev) => {
    if (ev.key === 'ArrowDown') stepPick(ev, 1);
    else if (ev.key === 'ArrowUp') stepPick(ev, -1);
    else if (ev.key === 'PageDown') stepPick(ev, 8);
    else if (ev.key === 'PageUp') stepPick(ev, -8);
    else if (ev.key === 'Home' || ev.key === 'End') {
      const items = pickOptions(menu);
      const target = ev.key === 'Home' ? items[0] : items[items.length - 1];
      if (target) target.focus({ preventScroll: true });
      ev.preventDefault();
    } else if (ev.key === 'Escape') {
      if (pickState.open) {
        const owner = pickState.open.trigger;
        closePick();
        owner.focus();
      }
      ev.preventDefault();
    } else if (ev.key === 'Tab') {
      // 收起来之后焦点不能凭空消失（菜单一删，焦点就掉到 body，再按 Tab 会从页首重新走）。
      // 先把焦点交回触发器、不拦默认动作，浏览器的 Tab 就从触发器这一步往后算。
      const owner = pickState.open ? pickState.open.trigger : null;
      closePick();
      if (owner) owner.focus();
    } else {
      typeAheadPick(ev);
    }
  });
  watchPick(sel, trigger, labelEl);
}

function enhanceSelects(root) {
  (root || document).querySelectorAll('select').forEach(enhanceSelect);
}

enhanceSelects(document);
// 设置面板会整块重画、目标筛选会按条件露出来：新冒出来的下拉也要接上
new MutationObserver((records) => {
  records.forEach((record) => {
    if (record.type === 'attributes') {
      // 视图是整块 hidden 切换的：露出来的那块里通常还有一堆没接上的下拉
      if (record.target.tagName === 'SELECT') enhanceSelect(record.target);
      else if (!record.target.hidden) enhanceSelects(record.target);
      return;
    }
    record.addedNodes.forEach((node) => {
      if (node.nodeType !== 1) return;
      if (node.tagName === 'SELECT') enhanceSelect(node);
      else if (node.querySelectorAll) enhanceSelects(node);
    });
  });
}).observe(document.body, {
  childList: true, subtree: true, attributes: true, attributeFilter: ['hidden'],
});

// 菜单是 fixed 定位，页面一滚就会飘；滚动、改窗口大小、点别处一律收起
document.addEventListener('pointerdown', (ev) => {
  const open = pickState.open;
  if (!open) return;
  if (open.menu.contains(ev.target) || open.trigger.contains(ev.target)) return;
  closePick();
}, true);
document.addEventListener('scroll', () => closePick(), true);
window.addEventListener('resize', () => closePick());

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

/* 拍照上传：只在触摸设备上露出来。
   手机点「选择文件」要翻相册，拍卷子/拍纸质稿时直接调相机少一层。
   拍完的图走同一条 addEntries，目标格式照旧在下面选。 */
const cameraInput = $('cameraInput');
const cameraBtn = $('cameraBtn');
const coarse = window.matchMedia && window.matchMedia('(pointer: coarse)').matches;
if (cameraBtn && !coarse) {
  const wrap = cameraBtn.closest('.cam-only');
  if (wrap) wrap.remove();
} else if (cameraBtn && cameraInput) {
  cameraBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    cameraInput.click();
  });
  cameraInput.addEventListener('change', (e) => {
    const files = Array.from(e.target.files || []);
    if (!files.length) return;
    addEntries(files.map(pick));
    showToast(t('drop.cameraAdded', { n: num(files.length) }));
    cameraInput.value = '';
  });
}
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

function sizeText(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${num(n)} B`;
  if (n < 1048576) return `${num(n / 1024, { maximumFractionDigits: 0 })} KB`;
  if (n < 1073741824) return `${num(n / 1048576, { maximumFractionDigits: 1 })} MB`;
  return `${num(n / 1073741824, { maximumFractionDigits: 2 })} GB`;
}

/* 已选文件必须“看得见”：计数 + 文件名清单 + 拖拽区回执，三处一起刷 */
const SELECTED_LIST_LIMIT = 200;
function renderSelection() {
  const entries = state.entries;
  const count = $('selectedCount');
  const list = $('selectedList');
  const hint = $('dropHint');
  if (!entries.length) {
    if (list) { list.textContent = ''; list.hidden = true; }
    if (hint) { hint.textContent = ''; hint.hidden = true; }
    return;
  }
  const first = entries[0];
  const folder = first.rel.includes('/') ? first.rel.split('/')[0] : null;
  if (count) {
    count.textContent = folder
      ? t('ui.files.folder', { folder, count: entries.length })
      : t('ui.files.count', { count: entries.length });
  }
  if (list) {
    list.textContent = '';
    entries.slice(0, SELECTED_LIST_LIMIT).forEach((e) => {
      const li = document.createElement('li');
      const name = document.createElement('span');
      name.className = 'file-name';
      name.textContent = e.rel || e.file.name;
      name.title = name.textContent;
      const size = document.createElement('span');
      size.className = 'file-size';
      size.textContent = sizeText(e.file.size);
      li.appendChild(name);
      li.appendChild(size);
      list.appendChild(li);
    });
    if (entries.length > SELECTED_LIST_LIMIT) {
      const li = document.createElement('li');
      const more = document.createElement('span');
      more.className = 'file-more';
      more.textContent = t('ui.files.listMore', { count: entries.length - SELECTED_LIST_LIMIT });
      li.appendChild(more);
      list.appendChild(li);
    }
    list.hidden = false;
  }
  if (hint) {
    hint.textContent = t('drop.added', { count: entries.length });
    hint.hidden = false;
  }
}

async function addEntries(newEntries) {
  for (const e of newEntries) {
    const dup = state.entries.some(x => x.rel === e.rel && x.file.size === e.file.size);
    if (!dup) state.entries.push(e);
  }
  if (!state.entries.length) return;
  renderSelection();
  $('convertPanel').hidden = false;

  // 智能过滤：文件夹固定走压缩域；普通文件用第一个文件后缀 + 文件数向后端查询真实可用目标
  const first = state.entries[0];
  const folder = first.rel.includes('/') ? first.rel.split('/')[0] : null;
  const ext = folder ? 'dir' : first.file.name.split('.').pop().toLowerCase();
  state.sourceExt = folder ? null : ext;
  try {
    const res = await fetch(`/api/targets?ext=${encodeURIComponent(ext)}&count=${state.entries.length}`);
    const data = await res.json();
    state.targets = sortTargets(data.targets || []);
    state.targetItems = Array.isArray(data.items) && data.items.length
      ? data.items
      : state.targets.map(ext => ({ ext, category: null, tool: '-' in String(ext) }));
    state.reason = data.reason || null;
    renderTargets();
  } catch (err) {
    state.targets = [];
    state.targetItems = [];
    state.reason = t('ui.targets.queryFailed');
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

/* 把目标拆成「常用 + 各自所属域」几组。
   分组键来自后端 category；常用组按 COMMON_TARGETS 的书写顺序排，
   其余组保持注册表给的顺序（后端已经按「能直接转的在前」排过）。 */
function groupTargets(items) {
  const groups = new Map();
  const common = new Set(COMMON_TARGETS);
  items.forEach(item => {
    const ext = String(item.ext || '');
    if (!ext) return;
    const key = common.has(ext.toLowerCase()) ? 'common' : (item.category || 'other');
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push({ ...item, ext });
  });
  const head = groups.get('common');
  if (head) {
    head.sort((a, b) => COMMON_TARGETS.indexOf(a.ext.toLowerCase())
                      - COMMON_TARGETS.indexOf(b.ext.toLowerCase()));
  }
  return GROUP_ORDER.filter(key => groups.has(key)).map(key => ({
    key,
    titleKey: GROUP_TITLE[key] || GROUP_TITLE.other,
    items: groups.get(key),
  }));
}

/* 悬停／聚焦时给这一项的一句说明：优先逐项文案，缺了退到所属域的一句话。
   两者都没有就不显示——宁可没有提示，也不给一句「这是 PDF」。 */
function hasText(key) {
  return Boolean(window.OmniI18n && typeof window.OmniI18n.has === 'function'
                 && window.OmniI18n.has(key));
}

/* 读屏用的完整名：格式名 + 一句说明。分隔符按语言给（阿拉伯语用「،」）。 */
function targetAriaLabel(label, hint) {
  const sep = String(state.lang || '').toLowerCase().startsWith('ar') ? '، ' : '：';
  return `${label}${sep}${hint}`;
}

function targetHint(item) {
  const ext = String(item.ext || '').toLowerCase();
  if (ext && hasText(`ui.tip.${ext}`)) return t(`ui.tip.${ext}`);
  const cat = String(item.category || '');
  if (cat && hasText(`ui.catHint.${cat}`)) return t(`ui.catHint.${cat}`);
  return '';
}

/* 点选的目标是什么：一行说明摆在 chip 区下面。
   桌面靠 hover 看说明，手机上没有任何悬停，只能靠这一行。 */
function renderTargetHintLine(target) {
  const line = $('targetHintLine');
  if (!line) return;
  const ext = String(target || '');
  if (!ext) {
    line.textContent = '';
    line.hidden = true;
    return;
  }
  // 「按类型自动」不是一种格式，它的一句说明就是那三分支规则本身
  if (ext === 'auto') {
    const rules = t('ui.tip.auto', null, '');
    line.textContent = rules;
    line.hidden = !rules;
    return;
  }
  const item = (state.targetItems || []).find(it => String(it.ext) === ext) || { ext };
  const hint = targetHint(item);
  // 只写说明本身：上面那个 chip 已经写着目标名，再拼一遍就成了「Markdown — Markdown…」
  line.textContent = hint;
  line.hidden = !hint;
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
  // 触摸屏没有 hover：选中后把这一项的一句话原文摆在下面
  renderTargetHintLine(target);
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
  const isMediaTarget = MEDIA_TARGETS.includes(target);
  const isVideoTarget = VIDEO_TARGETS.includes(target);
  const isAudioTarget = AUDIO_TARGETS.includes(target);
  const mediaRows = ['mediaRow', 'mediaAudioRow', 'mediaExtraRow'];
  // 抽帧产物是图片，没有编码参数可言
  const frameTarget = ['frame', 'frames', 'storyboard'].includes(target);
  const mediaEditable = isMediaTarget && !frameTarget;
  $('mediaRow').hidden = !(mediaEditable && isVideoTarget);
  $('mediaAudioRow').hidden = !(mediaEditable && (isVideoTarget || isAudioTarget));
  $('mediaExtraRow').hidden = !(mediaEditable && (isVideoTarget || isAudioTarget));
  if (!(mediaEditable && isVideoTarget)) {
    $('mediaSize').value = '';
    $('mediaFps').value = '';
    $('mediaBitrate').value = '';
  }
  if (!mediaEditable) {
    $('mediaArate').value = '';
    $('mediaChannels').value = '';
    $('mediaAbitrate').value = '';
  }
  if (!mediaEditable) {
    $('mediaVolume').value = '';
    $('mediaNoAudio').checked = false;
  }
  // 目标体积只对可调质量/减色的位图目标有效
  const sizeTargets = ['jpg', 'jpeg', 'webp', 'png', 'avif', 'heic', 'jxl',
  'pdf-shrink'];
  $('targetRow').hidden = !sizeTargets.includes(target);
  if (!sizeTargets.includes(target)) $('targetKb').value = '';
  const bindTarget = target === 'pdf-binding-marks';
  const gutterTarget = target === 'pdf-gutter-add';
  const spineTarget = target === 'pdf-spine';
  $('bindRow').hidden = !bindTarget;
  $('bindMoreRow').hidden = !bindTarget;
  $('gutterRow').hidden = !gutterTarget;
  $('spineRow').hidden = !spineTarget;
  $('spineMoreRow').hidden = !spineTarget;
  if (!bindTarget) {
    $('bindMargin').value = '';
    $('bindHoles').value = '';
    $('bindHoleGap').value = '';
    $('bindHoleSize').value = '';
    $('bindSide').value = 'left';
    $('bindLine').checked = true;
  }
  if (!gutterTarget) {
    $('gutterSize').value = '';
    $('gutterSide').value = 'left';
  }
  if (!spineTarget) {
    $('spinePages').value = '';
    $('spinePaper').value = '';
    $('spineThickness').value = '';
    $('spineText').value = '';
    $('spineBleed').value = '';
    $('spineMarks').checked = true;
  }
  const pageTargets = ['pdf-range', 'pdf-delete', 'pdf-reorder', 'pdf-stamp',
    'pdf-pagenum', 'pdf-to-tiff', 'pdf-split', 'pdf-pages'];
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
  $('formSpecRow').hidden = target !== 'pdf-form-create';
  if (target !== 'pdf-form-create') $('formSpec').value = '';
  $('flattenRow').hidden = target !== 'pdf-forms';
  if (target !== 'pdf-forms') $('flatten').checked = false;
  $('metaRow').hidden = target !== 'pdf-metadata';
  if (target !== 'pdf-metadata') $('metaValues').value = '';
  const isStamp = target === 'pdf-stamp';
  $('stampRow').hidden = !isStamp;
  $('stampTextRow').hidden = !isStamp;
  $('stampOptsRow').hidden = !isStamp;
  if (!isStamp) {
    $('stampFile').value = '';
    $('stampText').value = '';
  }
  if (!isStamp) {
    $('stampAt').value = '';
    $('stampWidth').value = '';
    $('stampOpacity').value = '';
  }
  const isPageNum = target === 'pdf-pagenum';
  $('pageNumRow').hidden = !isPageNum;
  if (!isPageNum) {
    $('pagenumAt').value = 'bottom-center';
    $('pagenumFormat').value = '';
    $('pagenumStart').value = '';
  }
  $('tocRow').hidden = target !== 'pdf-toc';
  if (target !== 'pdf-toc') $('tocValues').value = '';
  const isEncrypt = target === 'pdf-encrypt';
  $('encryptRow').hidden = !isEncrypt;
  $('encryptPermRow').hidden = !isEncrypt;
  if (!isEncrypt) {
    $('pdfUserPassword').value = '';
    $('pdfOwnerPassword').value = '';
    $('pdfPermissions').value = '';
  }
  $('nupRow').hidden = target !== 'pdf-nup';
  if (target !== 'pdf-nup') {
    $('nup').value = '2';
    $('nupPaper').value = 'a4';
    $('nupGap').value = '';
  }
  $('bookletRow').hidden = target !== 'pdf-booklet';
  if (target !== 'pdf-booklet') {
    $('bookletPaper').value = 'a4';
    $('bookletGap').value = '';
  }
  $('splitTocRow').hidden = target !== 'pdf-split-toc';
  if (target !== 'pdf-split-toc') $('splitLevel').value = '1';
  $('flattenScopeRow').hidden = target !== 'pdf-flatten';
  if (target !== 'pdf-flatten') $('flattenScope').value = 'all';
  $('shrinkRow').hidden = target !== 'pdf-shrink';
  if (target !== 'pdf-shrink') {
    $('shrinkDpi').value = '';
    $('shrinkQuality').value = '';
  }
  $('splitPartsRow').hidden = target !== 'pdf-split-parts';
  if (target !== 'pdf-split-parts') {
    $('splitParts').value = '';
    $('splitEvery').value = '';
  }
  $('resizeRow').hidden = target !== 'pdf-resize';
  if (target !== 'pdf-resize') {
    $('resizePaper').value = 'a4';
    $('resizeMode').value = 'fit';
  }
  $('autocropRow').hidden = target !== 'pdf-autocrop';
  if (target !== 'pdf-autocrop') {
    $('autocropMargin').value = '';
    $('autocropThreshold').value = '';
  }
  $('imagesRow').hidden = target !== 'pdf-images';
  if (target !== 'pdf-images') {
    $('imagePerPage').checked = false;
    $('imageMinSize').value = '';
  }
  $('outlineShiftRow').hidden = target !== 'pdf-outline-shift';
  if (target !== 'pdf-outline-shift') {
    $('tocShift').value = '';
    $('tocShiftDrop').checked = false;
  }
  $('checkDpiRow').hidden = target !== 'pdf-check';
  if (target !== 'pdf-check') $('checkDpi').value = '';
  $('redactRow').hidden = target !== 'pdf-redact';
  if (target !== 'pdf-redact') {
    $('redactText').value = '';
    $('redactPages').value = '';
    $('redactFill').value = 'black';
  }
  $('blankRow').hidden = target !== 'pdf-clean-blank';
  if (target !== 'pdf-clean-blank') $('blankThreshold').value = '';
  $('outlineRow').hidden = target !== 'pdf-outline-generate';
  if (target !== 'pdf-outline-generate') {
    $('outlineRatio').value = '';
    $('outlineMaxLevel').value = '';
    $('outlineOverwrite').checked = false;
  }
  $('tileRow').hidden = target !== 'pdf-watermark-tile';
  $('tileMoreRow').hidden = target !== 'pdf-watermark-tile';
  if (target !== 'pdf-watermark-tile') {
    $('tileText').value = '';
    $('tileAngle').value = '';
    $('tileSize').value = '';
    $('tileGap').value = '';
    $('tileOpacity').value = '';
  }
  $('annotsRow').hidden = target !== 'pdf-annots-export';
  if (target !== 'pdf-annots-export') $('annotsFormat').value = 'csv';
  $('outlineNumberRow').hidden = target !== 'pdf-outline-number';
  if (target !== 'pdf-outline-number') {
    $('outlineNumberSep').value = '';
    $('outlineNumberSuffix').value = '';
    $('outlineNumberForce').checked = false;
  }
  $('findRow').hidden = target !== 'pdf-text-find';
  if (target !== 'pdf-text-find') {
    $('findText').value = '';
    $('findContext').value = '';
    $('findFormat').value = 'csv';
  }
  const wantPair = target === 'pdf-compare' || target === 'pdf-forms-import'
    || target === 'pdf-outline-import' || target === 'pdf-bookmark-copy';
  $('pairRow').hidden = !wantPair;
  $('compareRow').hidden = target !== 'pdf-compare';
  if (wantPair) {
    let labelKey = 'label.pairCsv';
    let hintKey = 'hint.pairForms';
    let accept = '.csv,.txt';
    if (target === 'pdf-compare') {
      labelKey = 'label.pairFile';
      hintKey = 'hint.pairCompare';
      accept = '.pdf';
    } else if (target === 'pdf-outline-import') {
      labelKey = 'label.pairOutline';
      hintKey = 'hint.pairOutline';
      accept = '.csv,.json,.txt';
    } else if (target === 'pdf-bookmark-copy') {
      labelKey = 'label.pairMaster';
      hintKey = 'hint.pairMaster';
      accept = '.pdf';
    }
    const pairLabel = $('pairLabel');
    pairLabel.dataset.i18n = labelKey;
    pairLabel.textContent = t(labelKey);
    const pairHint = $('pairHint');
    pairHint.dataset.i18n = hintKey;
    pairHint.textContent = t(hintKey);
    $('pairFile').accept = accept;
  } else {
    $('pairFile').value = '';
    $('compareThreshold').value = '';
  }
  $('fontRow').hidden = target !== 'pdf-font-report';
  if (target !== 'pdf-font-report') $('fontFormat').value = 'csv';
  $('attachRow').hidden = target !== 'pdf-attach-add';
  if (target !== 'pdf-attach-add') $('attachDesc').value = '';
  const wantBates = target === 'pdf-bates-number';
  $('batesRow').hidden = !wantBates;
  $('batesMoreRow').hidden = !wantBates;
  $('outlineExportRow').hidden = target !== 'pdf-outline-export';
  if (target !== 'pdf-outline-export') $('outlineFormat').value = 'csv';
  const wantOverwriteRow = target === 'pdf-outline-import'
    || target === 'pdf-bookmark-copy';
  $('outlineOverwriteRow').hidden = !wantOverwriteRow;
  if (!wantOverwriteRow) $('outlineOverwrite2').checked = false;
  const wantRaster = target === 'pdf-rasterize';
  $('rasterRow').hidden = !wantRaster;
  const wantLong = target === 'pdf-longimage';
  $('longRow').hidden = !wantLong;
  $('longMoreRow').hidden = !wantLong;
  $('marginRow').hidden = target !== 'pdf-margin';
  const wantTiff = target === 'pdf-to-tiff';
  $('tiffRow').hidden = !wantTiff;
  $('tiffMoreRow').hidden = !wantTiff;
  const ocrTargets = ['pdf-ocr', 'pdf-ocr-text', 'image-ocr'];
  const wantOcr = ocrTargets.includes(target);
  $('ocrRow').hidden = !wantOcr;
  $('ocrPdfRow').hidden = !(target === 'pdf-ocr' || target === 'pdf-ocr-text');
  if (!wantOcr) {
    $('ocrLang').value = 'auto';
    $('ocrDpi').value = '';
  }
  if ($('ocrPdfRow').hidden) {
    $('ocrMinChars').value = '';
    $('ocrPages').value = '';
  }
  const gridTarget = target === 'image-grid';
  $('gridRow').hidden = !gridTarget;
  $('gridMoreRow').hidden = !gridTarget;
  if (!gridTarget) {
    $('gridCols').value = '';
    $('gridCell').value = '';
    $('gridGap').value = '';
    $('gridBg').value = 'white';
    $('gridFit').value = 'contain';
    $('gridLabel').checked = false;
  }
  const wantThumbs = target === 'pdf-thumbnails';
  $('thumbRow').hidden = !wantThumbs;
  $('thumbMoreRow').hidden = !wantThumbs;
  const wantSignature = target === 'pdf-signature';
  $('signatureRow').hidden = !wantSignature;
  $('signatureHintRow').hidden = !wantSignature;
  if (!wantSignature) {
    $('signatureSize').value = '';
    $('signaturePad').value = 'none';
  }
  $('bleedRow').hidden = target !== 'pdf-bleed-add';
  if (target !== 'pdf-bleed-add') $('bleedSize').value = '';
  const wantFold = target === 'pdf-fold-marks';
  const wantReg = target === 'pdf-registration-marks';
  $('regRow').hidden = !wantReg;
  $('regMoreRow').hidden = !wantReg;
  if (!wantReg) {
    $('regOffset').value = '';
    $('regLength').value = '';
    $('regBars').value = 'cmyk';
  }
  const wantPc = target === 'pdf-print-check';
  $('printCheckRow').hidden = !wantPc;
  $('printCheckHintRow').hidden = !wantPc;
  if (!wantPc) {
    $('pcDpi').value = '';
    $('pcBleed').value = '';
  }
  // 打印：参数只有「哪台机、几份、单双面、多细」。打印机列表走 /api/printers，
  // 由系统装机情况决定，不在前端硬写。
  const wantPrint = target === 'print';
  $('printRow').hidden = !wantPrint;
  $('printMoreRow').hidden = !wantPrint;
  $('printHintRow').hidden = !wantPrint;
  if (wantPrint) {
    loadPrinters();
  } else {
    $('printPrinter').value = '';
    $('printCopies').value = '';
    $('printDuplex').value = 'default';
    $('printDpi').value = '';
  }
  $('colorRow').hidden = target !== 'pdf-color-report';
  if (target !== 'pdf-color-report') $('colorFormat').value = 'csv';
  const wantPoster = target === 'pdf-tile-poster';
  $('posterRow').hidden = !wantPoster;
  $('posterMoreRow').hidden = !wantPoster;
  if (!wantPoster) {
    $('tilePaper').value = 'a4';
    $('tileOverlap').value = '';
    $('tileMarks').value = 'cross';
  }
  const wantGuide = target === 'pdf-tile-guide';
  $('tileGuideRow').hidden = !wantGuide;
  if (!wantGuide) {
    $('guidePaper').value = 'a4';
    $('guideWidth').value = '';
  }
  const wantMirror = target === 'pdf-bleed-mirror';
  $('mirrorRow').hidden = !wantMirror;
  if (!wantMirror) $('mirrorSize').value = '';
  $('foldRow').hidden = !wantFold;
  $('foldMoreRow').hidden = !wantFold;
  if (!wantFold) {
    $('foldCols').value = '';
    $('foldRows').value = '';
    $('foldLength').value = '';
    $('foldStyle').value = 'ticks';
  }
  const wantMarks = target === 'pdf-crop-marks';
  $('marksRow').hidden = !wantMarks;
  $('marksMoreRow').hidden = !wantMarks;
  if (!wantTiff) {
    $('tiffDpi').value = '';
    $('tiffColor').value = 'rgb';
    $('tiffCompress').value = '';
  }
  if (!wantThumbs) {
    $('thumbCols').value = '';
    $('thumbWidth').value = '';
    $('thumbGap').value = '';
  }
  if (!wantMarks) {
    $('marksBleed').value = '';
    $('marksLength').value = '';
    $('marksOffset').value = '';
  }
  if (!wantRaster) {
    $('rasterDpi').value = '';
    $('rasterColor').value = 'rgb';
  }
  if (!wantLong) {
    $('longDpi').value = '';
    $('longGap').value = '';
    $('longMaxHeight').value = '';
  }
  if (target !== 'pdf-margin') {
    $('marginSize').value = '';
    $('marginGutter').value = '';
  }
  if (!wantBates) {
    $('batesPrefix').value = '';
    $('batesStart').value = '';
    $('batesDigits').value = '';
    $('batesSuffix').value = '';
    $('batesAt').value = 'bottom-right';
    $('batesSize').value = '';
  }
  $('pageLabelsRow').hidden = target !== 'pdf-page-labels';
  if (target !== 'pdf-page-labels') {
    $('labelStartsAt').value = '';
    $('labelStart').value = '';
    $('labelStyle').value = 'decimal';
    $('labelPrefix').value = '';
    $('labelFront').value = 'roman';
  }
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
  // 字体子集：只对字体产物有意义。切走时清空，免得把 Arial 的片段套到图片上
  const fontTargets = ['ttf', 'otf', 'woff', 'woff2'];
  $('fontSubsetRow').hidden = !fontTargets.includes(target);
  if (!fontTargets.includes(target)) $('fontSubset').value = '';
  if (VIDEO_TARGETS.includes(target)) syncProfileOptions(target);
  $('startBtn').disabled = false;
  return true;
}

/* 「按类型自动」是伪目标：它不出现在能力清单里，也不带任何编码参数，
   点它只表示「每个文件按自己的扩展名挑默认动作」。 */
function makeAutoChip() {
  const chip = document.createElement('button');
  chip.type = 'button';
  chip.className = 'chip chip-auto';
  chip.dataset.target = 'auto';
  chip.dataset.fixed = '1';        // 搜索只筛真格式，这条永远留在最前面
  const label = targetLabel('auto');
  chip.textContent = label;
  const hint = t('ui.tip.auto', null, '');
  if (hint) {
    chip.dataset.tip = hint;
    chip.setAttribute('aria-label', targetAriaLabel(label, hint));
  }
  chip.addEventListener('click', () => selectTarget('auto'));
  bindChipTip(chip);
  return chip;
}

/* 一个目标就是一个圆角按钮：点它选目标，鼠标移上去（或键盘聚焦）给一句说明。 */
function makeTargetChip(item) {
  const target = String(item.ext);
  const chip = document.createElement('button');
  chip.type = 'button';
  chip.className = 'chip';
  let label = targetLabel(target);
  if (target === state.sourceExt && !window.OmniI18n?.has?.(`ui.target.${target}`)) {
    const suffix = IMAGE_TARGETS.includes(target)
      ? t('ui.targets.reencode.image')
      : t('ui.targets.reencode.media');
    label = String(target).toUpperCase() + suffix;
  }
  chip.textContent = label;
  chip.dataset.target = target;
  // 记下所属域：切换语言时要用它重算「本域一句话」的兜底说明
  chip.dataset.category = String(item.category || '');
  const hint = targetHint(item);
  if (hint) {
    chip.dataset.tip = hint;
    chip.setAttribute('aria-label', targetAriaLabel(label, hint));
  }
  chip.addEventListener('click', () => selectTarget(target));
  bindChipTip(chip);
  return chip;
}

/* ---------- 目标格式的悬停说明 ---------- */
let chipTipTimer = null;

function chipTipEl() {
  let el = $('chipTip');
  if (!el) {
    el = document.createElement('div');
    el.id = 'chipTip';
    el.className = 'chip-tip';
    el.hidden = true;
    document.body.appendChild(el);
  }
  return el;
}

function bindChipTip(chip) {
  chip.addEventListener('mouseenter', () => showChipTip(chip));
  chip.addEventListener('mouseleave', hideChipTip);
  chip.addEventListener('focus', () => showChipTip(chip));
  chip.addEventListener('blur', hideChipTip);
}

/* 说明文字的两种来源：data-tip 是当场写好的句子，data-tip-key 是词条键。
   用键的那种换了语言还在——所以长说明一律走键，别把中文烤进 DOM。 */
function chipTipText(el) {
  const key = el.dataset.tipKey;
  if (key) return hasText(key) ? String(t(key)) : '';
  return el.dataset.tip || '';
}

function showChipTip(chip, immediate) {
  const text = chipTipText(chip);
  if (!text) return;
  clearTimeout(chipTipTimer);
  const paint = () => {
    if (!chip.isConnected) return;
    const el = chipTipEl();
    el.textContent = text;
    el.hidden = false;
    const rect = chip.getBoundingClientRect();
    const pad = 8;
    const width = el.offsetWidth;
    const height = el.offsetHeight;
    let left = rect.left + rect.width / 2 - width / 2;
    left = Math.max(pad, Math.min(left, window.innerWidth - width - pad));
    let top = rect.bottom + 8;
    // 下方放不下就翻到上方，再不行贴边——浮层永远不跑到窗口外
    if (top + height > window.innerHeight - pad) {
      top = Math.max(pad, rect.top - height - 8);
    }
    el.style.left = `${Math.round(left)}px`;
    el.style.top = `${Math.round(top)}px`;
  };
  if (immediate) paint();
  // 250ms 后才弹：沿着一排格式划过去时，不会被一串浮层追着跑
  else chipTipTimer = setTimeout(paint, 250);
}

/* 小标签旁的「i」：悬停就弹，点一下钉住（说明长，鼠标一动就消失没法读），
   再点它自己或点页面别处收起。 */
let infoTipLock = null;

function bindInfoTip(btn) {
  if (btn.dataset.tipBound === '1') return;
  btn.dataset.tipBound = '1';
  btn.addEventListener('mouseenter', () => showChipTip(btn));
  btn.addEventListener('mouseleave', () => {
    if (infoTipLock !== btn) hideChipTip();
  });
  btn.addEventListener('focus', () => showChipTip(btn));
  btn.addEventListener('blur', () => {
    if (infoTipLock !== btn) hideChipTip();
  });
  btn.addEventListener('click', (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    if (infoTipLock === btn) {
      infoTipLock = null;
      btn.classList.remove('on');
      hideChipTip();
      return;
    }
    if (infoTipLock) infoTipLock.classList.remove('on');
    infoTipLock = btn;
    btn.classList.add('on');
    showChipTip(btn, true);
  });
}

function initInfoTips(root) {
  (root || document).querySelectorAll('.info-dot[data-tip-key]')
    .forEach(bindInfoTip);
}

document.addEventListener('click', () => {
  if (!infoTipLock) return;
  infoTipLock.classList.remove('on');
  infoTipLock = null;
  hideChipTip();
});

function hideChipTip() {
  clearTimeout(chipTipTimer);
  const el = $('chipTip');
  if (!el) return;
  el.hidden = true;
}

window.addEventListener('scroll', hideChipTip, true);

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
  $('mediaRow').hidden = true;
  $('mediaAudioRow').hidden = true;
  $('mediaExtraRow').hidden = true;
  $('targetRow').hidden = true;
  $('bindRow').hidden = true;
  $('bindMoreRow').hidden = true;
  $('gutterRow').hidden = true;
  $('spineRow').hidden = true;
  $('spineMoreRow').hidden = true;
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
  $('formSpecRow').hidden = true;
  $('flattenRow').hidden = true;
  $('metaRow').hidden = true;
  $('stampRow').hidden = true;
  $('stampTextRow').hidden = true;
  $('stampOptsRow').hidden = true;
  $('pageNumRow').hidden = true;
  $('tocRow').hidden = true;
  $('encryptRow').hidden = true;
  $('encryptPermRow').hidden = true;
  $('nupRow').hidden = true;
  $('bookletRow').hidden = true;
  $('splitTocRow').hidden = true;
  $('flattenScopeRow').hidden = true;
  $('shrinkRow').hidden = true;
  $('gridRow').hidden = true;
  $('gridMoreRow').hidden = true;
  $('ocrRow').hidden = true;
  $('ocrPdfRow').hidden = true;
  $('splitPartsRow').hidden = true;
  $('resizeRow').hidden = true;
  $('autocropRow').hidden = true;
  $('pageLabelsRow').hidden = true;
  $('imagesRow').hidden = true;
  $('outlineShiftRow').hidden = true;
  $('checkDpiRow').hidden = true;
  $('redactRow').hidden = true;
  $('blankRow').hidden = true;
  $('outlineRow').hidden = true;
  $('tileRow').hidden = true;
  $('tileMoreRow').hidden = true;
  $('annotsRow').hidden = true;
  $('outlineNumberRow').hidden = true;
  $('findRow').hidden = true;
  $('pairRow').hidden = true;
  $('compareRow').hidden = true;
  $('fontRow').hidden = true;
  $('attachRow').hidden = true;
  $('batesRow').hidden = true;
  $('batesMoreRow').hidden = true;
  $('outlineExportRow').hidden = true;
  $('outlineOverwriteRow').hidden = true;
  $('rasterRow').hidden = true;
  $('longRow').hidden = true;
  $('longMoreRow').hidden = true;
  $('marginRow').hidden = true;
  $('tiffRow').hidden = true;
  $('tiffMoreRow').hidden = true;
  $('thumbRow').hidden = true;
  $('thumbMoreRow').hidden = true;
  $('marksRow').hidden = true;
  $('marksMoreRow').hidden = true;
  $('signatureRow').hidden = true;
  $('signatureHintRow').hidden = true;
  $('bleedRow').hidden = true;
  $('foldRow').hidden = true;
  $('foldMoreRow').hidden = true;
  $('regRow').hidden = true;
  $('regMoreRow').hidden = true;
  $('printCheckRow').hidden = true;
  $('printCheckHintRow').hidden = true;
  $('colorRow').hidden = true;
  $('volumeRow').hidden = true;
  const sqliteSource = ['sqlite', 'sqlite3', 'db'].includes(state.sourceExt);
  $('dbTableRow').hidden = !sqliteSource;
  if (!sqliteSource) $('dbTable').value = '';
  if (!state.targets.length) {
    box.innerHTML = `<span style="font-size:12px;color:var(--ink-3)">${escapeHtml(state.reason || t('ui.targets.unsupported'))}</span>`;
    $('startBtn').disabled = true;
    const row = $('targetSearchRow');
    if (row) row.hidden = true;
    resetTargetFilter();
    return;
  }
  const groups = groupTargets(state.targetItems.length
    ? state.targetItems
    : state.targets.map(ext => ({ ext, category: null, tool: '-' in String(ext) })));
  // 「按类型自动」摆在整墙最前面：它不是一个输出格式，是「这批文件各走各的默认动作」。
  // 一次拖进来截图 + Word + 几个 pdf 时最有用——以前只能挑一个目标，全部套同一个。
  box.appendChild(makeAutoChip());
  // 全局序号：搜索改过顺序后，清空要能按原位还原
  let chipOrder = 0;
  let groupOrder = 0;
  groups.forEach(group => {
    const wrap = document.createElement('div');
    wrap.className = `chip-group${group.key === 'common' ? ' is-common' : ''}`;
    // 记下分组键与标题词条：切语言时按这两个值原地换文字，不重建 DOM
    wrap.dataset.group = group.key;
    wrap.dataset.titleKey = group.titleKey;
    wrap.dataset.order = String(groupOrder++);
    const head = document.createElement('div');
    head.className = 'chip-group-head';
    head.textContent = t(group.titleKey, null, group.key);
    const row = document.createElement('div');
    row.className = 'chip-group-chips';
    const hidden = [];
    group.items.forEach((item, index) => {
      const chip = makeTargetChip(item);
      // 记住「本来折着」：搜索时会把折着的也放出来，清空时要按原位收回去
      chip.dataset.folded = index >= GROUP_PREVIEW ? '1' : '';
      chip.dataset.order = String(chipOrder++);
      if (index >= GROUP_PREVIEW) {
        chip.hidden = true;
        chip.classList.add('chip-extra');
        hidden.push(chip);
      }
      row.appendChild(chip);
    });
    wrap.append(head, row);
    if (hidden.length) {
      // 折叠只切 DOM 的显示，不重渲染：已选目标与填好的参数都不会被冲掉
      const more = document.createElement('button');
      more.type = 'button';
      more.className = 'chip chip-more';
      more.setAttribute('aria-expanded', 'false');
      const rest = () => t('ui.targets.expand', { count: hidden.length },
                           `展开全部（还有 ${hidden.length} 个）`);
      more.textContent = rest();
      more.addEventListener('click', () => {
        const open = more.getAttribute('aria-expanded') === 'true';
        hidden.forEach(chip => { chip.hidden = open; });
        more.setAttribute('aria-expanded', String(!open));
        // 展开状态记在分组上：清空搜索后照这个状态还回去，不会「刚展开又被收起」
        wrap.dataset.expanded = open ? '' : '1';
        more.textContent = open ? rest() : t('ui.targets.collapse', null, '收起');
        // 展开/收起都会让 chip 换位，浮层留着就会指着错的地方
        hideChipTip();
      });
      row.appendChild(more);
    }
    box.appendChild(wrap);
  });
  $('startBtn').disabled = true;

  // 目标清单每次都是重建的：搜索框里的词不能留到下一个文件上，
  // 否则换个文件过来一看只剩两个格式，会以为是清单出问题
  const searchRow = $('targetSearchRow');
  if (searchRow) searchRow.hidden = state.targets.length <= TARGET_SEARCH_MIN;
  resetTargetFilter();

  // 预设套用：文件选好后自动选中预设目标
  if (state.pendingPreset) {
    const p = state.pendingPreset;
    if (selectTarget(p.target)) {
      if (p.quality) { $('quality').value = p.quality; $('qualityValue').textContent = num(p.quality); }
      if (p.profile) $('profile').value = p.profile;
      if (p.font_subset) $('fontSubset').value = p.font_subset;
      if (p.options) $('advancedOptions').value = p.options;
    }
    state.pendingPreset = null;
  }
}

/* ---------- 目标格式搜索 ---------- */
/* 一个目标能被哪些字搜到：扩展名、界面上的名字、那句悬停说明、所属域。
   搜「excel」要能出 xlsx，搜「pdf」要能出 pdf 与 pdf-* 那一串工具目标。 */
function targetSearchText(item) {
  const ext = String(item.ext || '').toLowerCase();
  const parts = [ext, String(targetLabel(ext))];
  if (hasText(`ui.target.${ext}`)) parts.push(String(t(`ui.target.${ext}`)));
  if (hasText(`ui.tip.${ext}`)) parts.push(String(t(`ui.tip.${ext}`)));
  const cat = String(item.category || '');
  if (cat) parts.push(cat, hasText(`ui.catHint.${cat}`) ? String(t(`ui.catHint.${cat}`)) : '');
  return parts.join(' ').toLowerCase();
}

/* 命中分两档：名字本身就叫这个（搜 pdf 里的 pdf-merge）算前排，
   只在说明/分类里提到（docx 的「可转 PDF」）算后排，避免一搜就一排不相干的 */
function targetSearchRank(item, terms) {
  const ext = String(item.ext || '').toLowerCase();
  const head = `${ext} ${String(targetLabel(ext))}`.toLowerCase();
  return terms.some(term => head.includes(term)) ? 0 : 1;
}

/* 搜索时按命中档位重排，同档内保持原顺序；没词时按原序号还原 */
function orderTargetChips(row, terms) {
  const chips = Array.from(row.querySelectorAll('.chip[data-target]'));
  if (chips.length < 2) return;
  const sorted = chips.slice().sort((a, b) =>
    (Number(a.dataset.rank || 0) - Number(b.dataset.rank || 0))
    || (Number(a.dataset.order || 0) - Number(b.dataset.order || 0)));
  if (sorted.every((chip, index) => chip === chips[index])) return;
  const more = row.querySelector('.chip-more');
  // 一律插到「展开全部」前面：按钮永远留在行尾
  sorted.forEach(chip => row.insertBefore(chip, more));
}

/* 搜索时把「命中更硬」的分组提到前面：搜 pdf 就有 pdf 工具那几排在头里，
   全是「可转 PDF」的组垫后；清空按原序号还原 */
function orderTargetGroups(box, terms) {
  const groups = Array.from(box.querySelectorAll(':scope > .chip-group'));
  if (groups.length < 2) return;
  const rank = (group) => {
    if (!terms.length) return 0;
    const chips = Array.from(group.querySelectorAll('.chip[data-target]:not([hidden])'));
    if (!chips.length) return 9;
    return Math.min(...chips.map(chip => Number(chip.dataset.rank || 0)));
  };
  const sorted = groups.slice().sort((a, b) =>
    (rank(a) - rank(b)) || (Number(a.dataset.order || 0) - Number(b.dataset.order || 0)));
  if (sorted.every((group, index) => group === groups[index])) return;
  sorted.forEach(group => box.append(group));
}

/* 按搜索框里的词过滤格式：不重建 DOM，只切显隐 —— 已选目标与填好的参数都不动。
   多词按「全部命中」算（「pdf 图」这种限定才有意义），没词就回到分组折叠状态。 */
function applyTargetFilter() {
  const box = $('targetChips');
  if (!box) return;
  const input = $('targetSearch');
  const terms = String((input && input.value) || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
  const all = Array.from(box.querySelectorAll('.chip[data-target]'));
  // 伪目标（按类型自动）不参与筛选，也不算进「命中 N / 共 M」的分母：
  // 用户搜 pdf 时是在找真格式，把「按类型自动」算成一条命中只会让计数骗人
  const fixed = all.filter(chip => chip.dataset.fixed === '1');
  fixed.forEach(chip => { chip.hidden = terms.length > 0; });
  const chips = all.filter(chip => chip.dataset.fixed !== '1');
  let hit = 0;
  chips.forEach(chip => {
    const ext = chip.dataset.target || '';
    const item = (state.targetItems || []).find(it => String(it.ext) === ext)
      || { ext, category: chip.dataset.category || '' };
    const match = terms.every(term => targetSearchText(item).includes(term));
    chip.dataset.rank = terms.length ? String(targetSearchRank(item, terms)) : '0';
    if (match) hit += 1;
    if (terms.length) chip.hidden = !match;
    else {
      // 折叠中的项只在用户自己展开过的那一组里露出来
      const expanded = chip.closest('.chip-group')?.dataset.expanded === '1';
      chip.hidden = chip.dataset.folded === '1' && !expanded;
    }
  });
  box.querySelectorAll('.chip-group').forEach(wrap => {
    const any = Array.from(wrap.querySelectorAll('.chip[data-target]')).some(c => !c.hidden);
    wrap.hidden = terms.length ? !any : false;
    const more = wrap.querySelector('.chip-more');
    // 搜索时要能看到被折起来的命中项，所以把「展开全部」先收走
    if (more) more.hidden = terms.length > 0;
  });
  // 顺序放在显隐之后：分组排位要看「这个组还有没有命中的项」
  box.querySelectorAll('.chip-group-chips').forEach(row => orderTargetChips(row, terms));
  orderTargetGroups(box, terms);
  const count = $('targetSearchCount');
  if (count) {
    count.hidden = !terms.length;
    if (terms.length) {
      count.textContent = t('ui.targets.searchCount',
                             { hit: num(hit), total: num(chips.length) },
                             `命中 ${hit} / ${chips.length}`);
    }
  }
  const clear = $('targetSearchClear');
  if (clear) clear.hidden = !terms.length;
  const empty = $('targetSearchEmpty');
  if (empty) empty.hidden = !(terms.length && !hit);
}

function resetTargetFilter() {
  const input = $('targetSearch');
  if (input) input.value = '';
  applyTargetFilter();
}

$('targetSearch')?.addEventListener('input', applyTargetFilter);
$('targetSearch')?.addEventListener('keydown', (event) => {
  if (event.key !== 'Escape') return;
  // Esc 只用来清这个框，别让它顺手把别的层关掉
  event.preventDefault();
  event.stopPropagation();
  resetTargetFilter();
});
$('targetSearchClear')?.addEventListener('click', () => {
  resetTargetFilter();
  $('targetSearch')?.focus();
});

$('clearBtn').addEventListener('click', () => {
  state.entries = [];
  state.targets = [];
  state.selectedTarget = null;
  state.sourceExt = null;
  renderSelection();
  $('convertPanel').hidden = true;
  $('passwordRow').hidden = true;
  $('password').value = '';
  $('volumeRow').hidden = true;
  $('volumeSize').value = '';
  fileInput.value = '';
  folderInput.value = '';
});

$('quality').addEventListener('input', (e) => {
  $('qualityValue').textContent = num(e.target.value);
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
      updateTaskCard(tid, 'done', data.output, null, data.is_dir,
                     null, null, null, data.duration, null, data.typical,
                     data.output_path, data.note && data.note.text,
                     data.verify && data.verify.text);
      return;
    }
    if (data.status === 'failed') {
      updateTaskCard(tid, 'failed', null, data.error || t('task.failed'),
                     data.is_dir, data.error_kind, data.error_kind_text, data.error_action,
                       data.duration, data.diagnostics);
      return;
    }
    updateTaskProgress(tid, data.progress || 0, data.status,
                       data.attempt, data.max_attempts, data.retrying, data.stage);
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
    mediaSize: $('mediaSize') && $('mediaSize').value.trim(),
    mediaFps: $('mediaFps') && $('mediaFps').value.trim(),
    mediaBitrate: $('mediaBitrate') && $('mediaBitrate').value.trim(),
    mediaArate: $('mediaArate') && $('mediaArate').value.trim(),
    mediaChannels: $('mediaChannels') ? $('mediaChannels').value : '',
    mediaAbitrate: $('mediaAbitrate') && $('mediaAbitrate').value.trim(),
    mediaVolume: $('mediaVolume') && $('mediaVolume').value.trim(),
    mediaNoAudio: $('mediaNoAudio') && $('mediaNoAudio').checked,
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
      formSpec: $('formSpec') && $('formSpec').value.trim(),
      flatten: $('flatten') && $('flatten').checked ? '1' : '0',
      meta: $('metaValues') && $('metaValues').value.trim(),
      stampFile: ($('stampFile') && $('stampFile').files[0]) || null,
      stampText: $('stampText') && $('stampText').value.trim(),
      stampAt: $('stampAt') && $('stampAt').value.trim(),
      stampWidth: $('stampWidth') && $('stampWidth').value.trim(),
      stampOpacity: $('stampOpacity') && $('stampOpacity').value.trim(),
      pagenumAt: $('pagenumAt') ? $('pagenumAt').value : '',
      pagenumFormat: $('pagenumFormat') && $('pagenumFormat').value.trim(),
      pagenumStart: $('pagenumStart') && $('pagenumStart').value.trim(),
      toc: $('tocValues') && $('tocValues').value.trim(),
      pdfUserPassword: ($('pdfUserPassword') && $('pdfUserPassword').value) || '',
      pdfOwnerPassword: ($('pdfOwnerPassword') && $('pdfOwnerPassword').value) || '',
      pdfPermissions: $('pdfPermissions') && $('pdfPermissions').value.trim(),
      nup: $('nup') ? $('nup').value : '',
      nupPaper: $('nupPaper') ? $('nupPaper').value : '',
      nupGap: $('nupGap') && $('nupGap').value.trim(),
      bookletPaper: $('bookletPaper') ? $('bookletPaper').value : '',
      bookletGap: $('bookletGap') && $('bookletGap').value.trim(),
      splitLevel: $('splitLevel') ? $('splitLevel').value : '',
      flattenScope: $('flattenScope') ? $('flattenScope').value : '',
      ocrLang: $('ocrLang') ? $('ocrLang').value : 'auto',
      ocrDpi: $('ocrDpi') && $('ocrDpi').value.trim(),
      ocrMinChars: $('ocrMinChars') && $('ocrMinChars').value.trim(),
      ocrPages: $('ocrPages') && $('ocrPages').value.trim(),
      gridCols: $('gridCols') && $('gridCols').value.trim(),
      gridCell: $('gridCell') && $('gridCell').value.trim(),
      gridGap: $('gridGap') && $('gridGap').value.trim(),
      gridBg: $('gridBg') ? $('gridBg').value : 'white',
      gridFit: $('gridFit') ? $('gridFit').value : 'contain',
      gridLabel: $('gridLabel') && $('gridLabel').checked,
      shrinkDpi: $('shrinkDpi') && $('shrinkDpi').value.trim(),
      shrinkQuality: $('shrinkQuality') && $('shrinkQuality').value.trim(),
      splitParts: $('splitParts') && $('splitParts').value.trim(),
      splitEvery: $('splitEvery') && $('splitEvery').value.trim(),
      resizePaper: $('resizePaper') ? $('resizePaper').value : '',
      resizeMode: $('resizeMode') ? $('resizeMode').value : '',
      autocropMargin: $('autocropMargin') && $('autocropMargin').value.trim(),
      autocropThreshold: $('autocropThreshold') && $('autocropThreshold').value.trim(),
      labelStartsAt: $('labelStartsAt') && $('labelStartsAt').value.trim(),
      labelStart: $('labelStart') && $('labelStart').value.trim(),
      labelStyle: $('labelStyle') ? $('labelStyle').value : '',
      labelPrefix: $('labelPrefix') ? $('labelPrefix').value : '',
      labelFront: $('labelFront') ? $('labelFront').value : '',
      imagePerPage: $('imagePerPage') && $('imagePerPage').checked ? '1' : '0',
      imageMinSize: $('imageMinSize') && $('imageMinSize').value.trim(),
      tocShift: $('tocShift') && $('tocShift').value.trim(),
      tocShiftDrop: $('tocShiftDrop') && $('tocShiftDrop').checked ? '1' : '0',
      checkDpi: $('checkDpi') && $('checkDpi').value.trim(),
      redactText: $('redactText') ? $('redactText').value.trim() : '',
      redactPages: $('redactPages') ? $('redactPages').value.trim() : '',
      redactFill: $('redactFill') ? $('redactFill').value : '',
      blankThreshold: $('blankThreshold')
        && $('blankThreshold').value.trim(),
      outlineRatio: $('outlineRatio') && $('outlineRatio').value.trim(),
      outlineMaxLevel: $('outlineMaxLevel')
        && $('outlineMaxLevel').value.trim(),
      outlineOverwrite: ($('outlineOverwrite') && $('outlineOverwrite').checked)
        || ($('outlineOverwrite2') && $('outlineOverwrite2').checked)
        ? '1' : '0',
      outlineFormat: $('outlineFormat') ? $('outlineFormat').value : '',
      rasterDpi: $('rasterDpi') && $('rasterDpi').value.trim(),
      rasterColor: $('rasterColor') ? $('rasterColor').value : '',
      longDpi: $('longDpi') && $('longDpi').value.trim(),
      longGap: $('longGap') && $('longGap').value.trim(),
      longMaxHeight: $('longMaxHeight')
        && $('longMaxHeight').value.trim(),
      marginSize: $('marginSize') && $('marginSize').value.trim(),
      marginGutter: $('marginGutter') && $('marginGutter').value.trim(),
      tiffDpi: $('tiffDpi') && $('tiffDpi').value.trim(),
      tiffColor: $('tiffColor') && $('tiffColor').value,
      tiffCompress: $('tiffCompress') && $('tiffCompress').value,
      thumbCols: $('thumbCols') && $('thumbCols').value.trim(),
      thumbWidth: $('thumbWidth') && $('thumbWidth').value.trim(),
      thumbGap: $('thumbGap') && $('thumbGap').value.trim(),
      marksBleed: $('marksBleed') && $('marksBleed').value.trim(),
      marksLength: $('marksLength') && $('marksLength').value.trim(),
      marksOffset: $('marksOffset') && $('marksOffset').value.trim(),
      signatureSize: $('signatureSize') && $('signatureSize').value.trim(),
      signaturePad: $('signaturePad') && $('signaturePad').value,
      bleedSize: $('bleedSize') && $('bleedSize').value.trim(),
      foldCols: $('foldCols') && $('foldCols').value.trim(),
      foldRows: $('foldRows') && $('foldRows').value.trim(),
      foldLength: $('foldLength') && $('foldLength').value.trim(),
      foldStyle: $('foldStyle') && $('foldStyle').value,
      regOffset: $('regOffset') && $('regOffset').value.trim(),
      regLength: $('regLength') && $('regLength').value.trim(),
      regBars: $('regBars') && $('regBars').value,
      pcDpi: $('pcDpi') && $('pcDpi').value.trim(),
      pcBleed: $('pcBleed') && $('pcBleed').value.trim(),
      printer: $('printPrinter') && $('printPrinter').value,
      printCopies: $('printCopies') && $('printCopies').value.trim(),
      printDuplex: $('printDuplex') && $('printDuplex').value,
      printDpi: $('printDpi') && $('printDpi').value.trim(),
      colorFormat: $('colorFormat') && $('colorFormat').value,
      tilePaper: $('tilePaper') && $('tilePaper').value,
      tileOverlap: $('tileOverlap') && $('tileOverlap').value.trim(),
      tileMarks: $('tileMarks') && $('tileMarks').value,
      guidePaper: $('guidePaper') && $('guidePaper').value,
      guideWidth: $('guideWidth') && $('guideWidth').value.trim(),
      mirrorSize: $('mirrorSize') && $('mirrorSize').value.trim(),
      targetKb: $('targetKb') && $('targetKb').value.trim(),
      bindSide: $('bindSide') ? $('bindSide').value : '',
      bindMargin: $('bindMargin') && $('bindMargin').value.trim(),
      bindHoles: $('bindHoles') && $('bindHoles').value.trim(),
      bindHoleGap: $('bindHoleGap') && $('bindHoleGap').value.trim(),
      bindHoleSize: $('bindHoleSize') && $('bindHoleSize').value.trim(),
      bindLine: $('bindLine') && $('bindLine').checked ? 'on' : 'off',
      gutterSide: $('gutterSide') ? $('gutterSide').value : '',
      gutterSize: $('gutterSize') && $('gutterSize').value.trim(),
      spinePages: $('spinePages') && $('spinePages').value.trim(),
      spinePaper: $('spinePaper') && $('spinePaper').value.trim(),
      spineThickness: $('spineThickness') && $('spineThickness').value.trim(),
      spineText: $('spineText') && $('spineText').value.trim(),
      spineBleed: $('spineBleed') && $('spineBleed').value.trim(),
      spineMarks: $('spineMarks') && $('spineMarks').checked ? 'on' : 'off',
      tileText: $('tileText') && $('tileText').value.trim(),
      tileAngle: $('tileAngle') && $('tileAngle').value.trim(),
      tileSize: $('tileSize') && $('tileSize').value.trim(),
      tileGap: $('tileGap') && $('tileGap').value.trim(),
      tileOpacity: $('tileOpacity') && $('tileOpacity').value.trim(),
      annotsFormat: $('annotsFormat') ? $('annotsFormat').value : '',
      outlineNumberSep: $('outlineNumberSep')
        && $('outlineNumberSep').value.trim(),
      outlineNumberSuffix: $('outlineNumberSuffix')
        && $('outlineNumberSuffix').value,
      outlineNumberForce: $('outlineNumberForce')
        && $('outlineNumberForce').checked ? '1' : '0',
      findText: $('findText') && $('findText').value.trim(),
      findContext: $('findContext') && $('findContext').value.trim(),
      findFormat: $('findFormat') ? $('findFormat').value : '',
      compareThreshold: $('compareThreshold')
        && $('compareThreshold').value.trim(),
      fontFormat: $('fontFormat') ? $('fontFormat').value : '',
      attachDesc: $('attachDesc') && $('attachDesc').value.trim(),
      batesPrefix: $('batesPrefix') && $('batesPrefix').value.trim(),
      batesStart: $('batesStart') && $('batesStart').value.trim(),
      batesDigits: $('batesDigits') && $('batesDigits').value.trim(),
      batesSuffix: $('batesSuffix') && $('batesSuffix').value.trim(),
      batesAt: $('batesAt') ? $('batesAt').value : '',
      batesSize: $('batesSize') && $('batesSize').value.trim(),
      at: $('insertAt') && $('insertAt').value.trim(),
      rotate: target === 'pdf-rotate'
        ? ($('rotateAngle').value || '90') : '',
      password: ($('password') && $('password').value) || '',
      volumeSize: ($('volumeSize') && $('volumeSize').value.trim()) || '',
      fontSubset: ($('fontSubset') && $('fontSubset').value.trim()) || '',
      options: ($('advancedOptions') && $('advancedOptions').value.trim()) || '',
    },
  };
}

/* 上传进度：fetch 看不到上传过程。手机传一段视频、桌面传几百 MB 的 PDF 时，
   卡片一直停在「排队中」、进度条 0%，用户只能猜是不是卡死了。换成 XHR，
   边传边把进度画到卡片上；传完再交给服务端转换的轮询。 */
function postForm(url, form, onUpload) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', url);
    if (onUpload && xhr.upload) {
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable) onUpload(e.loaded, e.total);
      };
      xhr.upload.onload = () => onUpload(-1, -1);   // 传完了，等服务端接收入队
    }
    xhr.onerror = () => reject(new Error('network'));
    xhr.onabort = () => reject(new Error('aborted'));
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText || '{}'); } catch (_) { data = null; }
      resolve({ ok: xhr.status >= 200 && xhr.status < 300, status: xhr.status, data });
    };
    xhr.send(form);
  });
}

/* 上传阶段的进度：和转换进度共用同一条进度条，但文案说清是在传、不是在转 */
function showUploadProgress(id, loaded, total) {
  const card = $(`task-${id}`);
  const s = $(`status-${id}`);
  if (!card || !s) return;
  const fill = card.querySelector('.progress-fill');
  const label = s.querySelector('span:last-child');
  if (loaded < 0) {                     // 已经发完，等服务端接收入队
    card.dataset.uploading = '0';
    delete card.dataset.uploadDone;
    if (fill) fill.style.width = '100%';
    if (label && s.classList.contains('running')) label.textContent = t('task.starting');
    return;
  }
  const pct = total > 0 ? Math.max(0, Math.min(100, Math.round(loaded / total * 100))) : 0;
  card.dataset.uploading = pct >= 100 ? '0' : '1';
  // 切语言的时侯要靠这三个数把「上传中 x%」按新语言重画，不能只留一句成品文案
  card.dataset.uploadPct = String(pct);
  card.dataset.uploadDone = String(loaded);
  card.dataset.uploadTotal = String(total);
  if (fill) fill.style.width = pct + '%';
  if (label && s.classList.contains('running')) {
    label.textContent = t('task.uploading', {
      pct: num(pct), done: sizeText(loaded), total: sizeText(total),
    });
  }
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
    if (payload.fields.mediaSize) form.append('media_size', payload.fields.mediaSize);
    if (payload.fields.mediaFps) form.append('media_fps', payload.fields.mediaFps);
    if (payload.fields.mediaBitrate) form.append('media_bitrate', payload.fields.mediaBitrate);
    if (payload.fields.mediaArate) form.append('media_arate', payload.fields.mediaArate);
    if (payload.fields.mediaChannels) form.append('media_channels', payload.fields.mediaChannels);
    if (payload.fields.mediaAbitrate) form.append('media_abrate', payload.fields.mediaAbitrate);
    if (payload.fields.mediaVolume) form.append('media_volume', payload.fields.mediaVolume);
    if (payload.fields.mediaNoAudio) form.append('media_no_audio', '1');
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
    if (payload.fields.formSpec) form.append('form_spec', payload.fields.formSpec);
    form.append('flatten', payload.fields.flatten);
    if (payload.fields.meta) form.append('meta', payload.fields.meta);
    if (payload.fields.stampFile) {
      form.append('stamp', payload.fields.stampFile, payload.fields.stampFile.name);
    }
    if (payload.fields.stampText) form.append('stamp_text', payload.fields.stampText);
    if (payload.fields.stampAt) form.append('stamp_at', payload.fields.stampAt);
    if (payload.fields.stampWidth) form.append('stamp_width', payload.fields.stampWidth);
    if (payload.fields.stampOpacity) form.append('stamp_opacity', payload.fields.stampOpacity);
    if (payload.fields.pagenumAt) form.append('pagenum_at', payload.fields.pagenumAt);
    if (payload.fields.pagenumFormat) form.append('pagenum_format', payload.fields.pagenumFormat);
    if (payload.fields.pagenumStart) form.append('pagenum_start', payload.fields.pagenumStart);
    if (payload.fields.toc) form.append('toc', payload.fields.toc);
    if (payload.fields.pdfUserPassword) form.append('pdf_user_password', payload.fields.pdfUserPassword);
    if (payload.fields.pdfOwnerPassword) form.append('pdf_owner_password', payload.fields.pdfOwnerPassword);
    if (payload.fields.pdfPermissions) form.append('pdf_permissions', payload.fields.pdfPermissions);
    if (payload.fields.nup) form.append('nup', payload.fields.nup);
    if (payload.fields.nupPaper) form.append('nup_paper', payload.fields.nupPaper);
    if (payload.fields.nupGap) form.append('nup_gap', payload.fields.nupGap);
    if (payload.fields.bookletPaper) form.append('booklet_paper', payload.fields.bookletPaper);
    if (payload.fields.bookletGap) form.append('booklet_gap', payload.fields.bookletGap);
    if (payload.fields.splitLevel) form.append('split_level', payload.fields.splitLevel);
    if (payload.fields.flattenScope) form.append('flatten_scope', payload.fields.flattenScope);
    if (payload.fields.ocrLang) form.append('ocr_lang', payload.fields.ocrLang);
    if (payload.fields.ocrDpi) form.append('ocr_dpi', payload.fields.ocrDpi);
    if (payload.fields.ocrMinChars) form.append('ocr_min_chars', payload.fields.ocrMinChars);
    if (payload.fields.ocrPages) form.append('ocr_pages', payload.fields.ocrPages);
    if (payload.fields.gridCols) form.append('grid_cols', payload.fields.gridCols);
    if (payload.fields.gridCell) form.append('grid_cell', payload.fields.gridCell);
    if (payload.fields.gridGap) form.append('grid_gap', payload.fields.gridGap);
    if (payload.fields.gridBg) form.append('grid_bg', payload.fields.gridBg);
    if (payload.fields.gridFit) form.append('grid_fit', payload.fields.gridFit);
    if (payload.fields.gridLabel) form.append('grid_label', '1');
    if (payload.fields.shrinkDpi) form.append('shrink_dpi', payload.fields.shrinkDpi);
    if (payload.fields.shrinkQuality) form.append('shrink_quality', payload.fields.shrinkQuality);
    if (payload.fields.splitParts) form.append('split_parts', payload.fields.splitParts);
    if (payload.fields.splitEvery) form.append('split_every', payload.fields.splitEvery);
    if (payload.fields.resizePaper) form.append('resize_paper', payload.fields.resizePaper);
    if (payload.fields.resizeMode) form.append('resize_mode', payload.fields.resizeMode);
    if (payload.fields.autocropMargin) form.append('autocrop_margin', payload.fields.autocropMargin);
    if (payload.fields.autocropThreshold) form.append('autocrop_threshold', payload.fields.autocropThreshold);
    if (payload.fields.labelStartsAt) form.append('label_starts_at', payload.fields.labelStartsAt);
    if (payload.fields.labelStart) form.append('label_start', payload.fields.labelStart);
    if (payload.fields.labelStyle) form.append('label_style', payload.fields.labelStyle);
    if (payload.fields.labelPrefix) form.append('label_prefix', payload.fields.labelPrefix);
    if (payload.fields.labelFront) form.append('label_front', payload.fields.labelFront);
    form.append('image_per_page', payload.fields.imagePerPage);
    if (payload.fields.imageMinSize) form.append('image_min_size', payload.fields.imageMinSize);
    if (payload.fields.tocShift) form.append('toc_shift', payload.fields.tocShift);
    form.append('toc_shift_drop', payload.fields.tocShiftDrop);
    if (payload.fields.checkDpi) form.append('check_dpi', payload.fields.checkDpi);
    if (payload.fields.redactText) form.append('redact_text', payload.fields.redactText);
    if (payload.fields.redactPages) form.append('redact_pages', payload.fields.redactPages);
    if (payload.fields.redactFill) form.append('redact_fill', payload.fields.redactFill);
    if (payload.fields.blankThreshold) form.append('blank_threshold', payload.fields.blankThreshold);
    if (payload.fields.outlineRatio) form.append('outline_ratio', payload.fields.outlineRatio);
    if (payload.fields.outlineMaxLevel) form.append('outline_max_level', payload.fields.outlineMaxLevel);
    form.append('outline_overwrite', payload.fields.outlineOverwrite);
    if (payload.fields.tileText) form.append('tile_text', payload.fields.tileText);
    if (payload.fields.tileAngle) form.append('tile_angle', payload.fields.tileAngle);
    if (payload.fields.tileSize) form.append('tile_size', payload.fields.tileSize);
    if (payload.fields.tileGap) form.append('tile_gap', payload.fields.tileGap);
    if (payload.fields.tileOpacity) form.append('tile_opacity', payload.fields.tileOpacity);
    if (payload.fields.annotsFormat) form.append('annots_format', payload.fields.annotsFormat);
    if (payload.fields.outlineNumberSep) form.append('outline_number_sep', payload.fields.outlineNumberSep);
    if (payload.fields.outlineNumberSuffix) form.append('outline_number_suffix', payload.fields.outlineNumberSuffix);
    form.append('outline_number_force', payload.fields.outlineNumberForce);
    if (payload.fields.outlineFormat) form.append('outline_format', payload.fields.outlineFormat);
    if (payload.fields.rasterDpi) form.append('raster_dpi', payload.fields.rasterDpi);
    if (payload.fields.rasterColor) form.append('raster_color', payload.fields.rasterColor);
    if (payload.fields.longDpi) form.append('long_dpi', payload.fields.longDpi);
    if (payload.fields.longGap) form.append('long_gap', payload.fields.longGap);
    if (payload.fields.longMaxHeight) form.append('long_max_height', payload.fields.longMaxHeight);
    if (payload.fields.marginSize) form.append('margin_size', payload.fields.marginSize);
    if (payload.fields.marginGutter) form.append('margin_gutter', payload.fields.marginGutter);
    if (payload.fields.tiffDpi) form.append('tiff_dpi', payload.fields.tiffDpi);
    if (payload.fields.tiffColor && payload.fields.tiffColor !== 'rgb') {
      form.append('tiff_color', payload.fields.tiffColor);
    }
    if (payload.fields.tiffCompress) {
      form.append('tiff_compress', payload.fields.tiffCompress);
    }
    if (payload.fields.thumbCols) {
      form.append('thumb_cols', payload.fields.thumbCols);
    }
    if (payload.fields.thumbWidth) {
      form.append('thumb_width', payload.fields.thumbWidth);
    }
    if (payload.fields.thumbGap) form.append('thumb_gap', payload.fields.thumbGap);
    if (payload.fields.marksBleed) {
      form.append('marks_bleed', payload.fields.marksBleed);
    }
    if (payload.fields.marksLength) {
      form.append('marks_length', payload.fields.marksLength);
    }
    if (payload.fields.marksOffset) {
      form.append('marks_offset', payload.fields.marksOffset);
    }
    if (payload.fields.signatureSize) {
      form.append('signature_size', payload.fields.signatureSize);
    }
    if (payload.fields.signaturePad && payload.fields.signaturePad !== 'none') {
      form.append('signature_pad', payload.fields.signaturePad);
    }
    if (payload.fields.bleedSize) {
      form.append('bleed_size', payload.fields.bleedSize);
    }
    if (payload.fields.foldCols) form.append('fold_cols', payload.fields.foldCols);
    if (payload.fields.foldRows) form.append('fold_rows', payload.fields.foldRows);
    if (payload.fields.foldLength) {
      form.append('fold_length', payload.fields.foldLength);
    }
    if (payload.fields.foldStyle && payload.fields.foldStyle !== 'ticks') {
      form.append('fold_style', payload.fields.foldStyle);
    }
    if (payload.fields.regOffset) {
      form.append('reg_offset', payload.fields.regOffset);
    }
    if (payload.fields.regLength) {
      form.append('reg_length', payload.fields.regLength);
    }
    if (payload.fields.regBars && payload.fields.regBars !== 'cmyk') {
      form.append('reg_bars', payload.fields.regBars);
    }
    if (payload.fields.pcDpi) form.append('pc_dpi', payload.fields.pcDpi);
    if (payload.fields.pcBleed) form.append('pc_bleed', payload.fields.pcBleed);
    if (payload.fields.printer) form.append('printer', payload.fields.printer);
    if (payload.fields.printCopies) {
      form.append('copies', payload.fields.printCopies);
    }
    if (payload.fields.printDuplex && payload.fields.printDuplex !== 'default') {
      form.append('duplex', payload.fields.printDuplex);
    }
    if (payload.fields.printDpi) form.append('print_dpi', payload.fields.printDpi);
    if (payload.fields.colorFormat && payload.fields.colorFormat !== 'csv') {
      form.append('color_format', payload.fields.colorFormat);
    }
    if (payload.fields.tilePaper && payload.fields.tilePaper !== 'a4') {
      form.append('tile_paper', payload.fields.tilePaper);
    }
    if (payload.fields.tileOverlap) {
      form.append('tile_overlap', payload.fields.tileOverlap);
    }
    if (payload.fields.tileMarks && payload.fields.tileMarks !== 'cross') {
      form.append('tile_marks', payload.fields.tileMarks);
    }
    if (payload.fields.guidePaper && payload.fields.guidePaper !== 'a4') {
      form.append('guide_paper', payload.fields.guidePaper);
    }
    if (payload.fields.guideWidth) {
      form.append('guide_width', payload.fields.guideWidth);
    }
    if (payload.fields.mirrorSize) {
      form.append('mirror_size', payload.fields.mirrorSize);
    }
    if (payload.fields.targetKb) form.append('target_kb', payload.fields.targetKb);
    if (payload.fields.bindSide) form.append('bind_side', payload.fields.bindSide);
    if (payload.fields.bindMargin) form.append('bind_margin', payload.fields.bindMargin);
    if (payload.fields.bindHoles) form.append('bind_holes', payload.fields.bindHoles);
    if (payload.fields.bindHoleGap) form.append('bind_hole_gap', payload.fields.bindHoleGap);
    if (payload.fields.bindHoleSize) form.append('bind_hole_size', payload.fields.bindHoleSize);
    if (payload.fields.bindLine) form.append('bind_line', payload.fields.bindLine);
    if (payload.fields.gutterSide) form.append('gutter_side', payload.fields.gutterSide);
    if (payload.fields.gutterSize) form.append('gutter_size', payload.fields.gutterSize);
    if (payload.fields.spinePages) form.append('spine_pages', payload.fields.spinePages);
    if (payload.fields.spinePaper) form.append('spine_paper', payload.fields.spinePaper);
    if (payload.fields.spineThickness) form.append('spine_thickness', payload.fields.spineThickness);
    if (payload.fields.spineText) form.append('spine_text', payload.fields.spineText);
    if (payload.fields.spineBleed) form.append('spine_bleed', payload.fields.spineBleed);
    if (payload.fields.spineMarks) form.append('spine_marks', payload.fields.spineMarks);
    if (payload.fields.findText) form.append('find_text', payload.fields.findText);
    if (payload.fields.findContext) form.append('find_context', payload.fields.findContext);
    if (payload.fields.findFormat) form.append('find_format', payload.fields.findFormat);
    if (payload.fields.compareThreshold) form.append('compare_threshold', payload.fields.compareThreshold);
    if (payload.fields.fontFormat) form.append('font_format', payload.fields.fontFormat);
    if (payload.fields.attachDesc) form.append('attach_desc', payload.fields.attachDesc);
    if (payload.fields.batesPrefix) form.append('bates_prefix', payload.fields.batesPrefix);
    if (payload.fields.batesStart) form.append('bates_start', payload.fields.batesStart);
    if (payload.fields.batesDigits) form.append('bates_digits', payload.fields.batesDigits);
    if (payload.fields.batesSuffix) form.append('bates_suffix', payload.fields.batesSuffix);
    if (payload.fields.batesAt) form.append('bates_at', payload.fields.batesAt);
    if (payload.fields.batesSize) form.append('bates_size', payload.fields.batesSize);
    if (payload.fields.at) form.append('at', payload.fields.at);
    form.append('password', payload.fields.password);
    if (payload.fields.volumeSize) form.append('volume_size', payload.fields.volumeSize);
    if (payload.fields.fontSubset) form.append('font_subset', payload.fields.fontSubset);
    if (payload.fields.options) form.append('options', payload.fields.options);
    const res = await postForm('/api/convert', form,
                               (loaded, total) => showUploadProgress(tid, loaded, total));
    if (card) card.dataset.uploading = '0';
    const data = res.data || {};
    if (!data.job_id) {
      updateTaskCard(tid, 'failed', null,
                     data.error || (res.ok ? 'Submit failed' : `HTTP ${res.status}`),
                     data.is_dir, data.error_kind, data.error_kind_text, data.error_action,
                       data.duration, data.diagnostics);
      return;
    }
    if (card) {
      card.dataset.jobId = data.job_id;
      const cancelBtn = card.querySelector('.cancel-btn');
      if (cancelBtn && data.cancelable && data.status !== 'done' && data.status !== 'failed') {
        cancelBtn.hidden = false;
        updateCancelAll();      // 有一张卡能取消了，「全部取消」就该露出来
      }
    }
    if (data.status === 'done') {
      updateTaskCard(tid, 'done', data.output, null, data.is_dir,
                     null, null, null, data.duration, null, data.typical,
                     data.output_path, data.note && data.note.text,
                     data.verify && data.verify.text);
      return;
    }
    if (data.status === 'failed') {
      updateTaskCard(tid, 'failed', null, data.error || t('task.failed'),
                     data.is_dir, data.error_kind, data.error_kind_text, data.error_action,
                       data.duration, data.diagnostics);
      return;
    }
    updateTaskProgress(tid, data.progress || 0, data.status,
                       data.attempt, data.max_attempts, data.retrying, data.stage);
    await pollJob(tid, data.job_id);
  } catch (err) {
    updateTaskCard(tid, 'failed', null, 'Network error: ' + err.message);
  }
}

$('startBtn').addEventListener('click', async () => {
  if (!state.selectedTarget || !state.entries.length) return;
  const gate = await runFontGate();
  if (gate === 'cancel') return;
  await runConversion();
});

/* ---------- 字体闸门：转换前查原稿字体 ---------- */
// 只有「源文档的字体参与排版」的组合才值得查：PDF 转 docx/html 要按字体写
// run，Office 转 PDF 要按字体渲染。图片、音视频、压缩包跟字体无关，查了只是
// 白白上传一遍文件。
const FONT_GATE_PDF_TARGETS = ['docx', 'html', 'md', 'txt', 'pptx', 'epub'];
const FONT_GATE_OFFICE_SOURCES = ['docx', 'doc', 'pptx', 'ppt', 'xlsx', 'xls',
                                  'odt', 'odp', 'ods'];

function entryExt(entry) {
  return ((entry.file.name.split('.').pop() || '') + '').toLowerCase();
}

function needsFontGate(entry, target) {
  if (!target) return false;
  const ext = entryExt(entry);
  if (ext === 'pdf') {
    return FONT_GATE_PDF_TARGETS.includes(target) || target.startsWith('pdf-');
  }
  if (FONT_GATE_OFFICE_SOURCES.includes(ext)) {
    return target === 'pdf';
  }
  return false;
}

async function fetchFontReport(entry) {
  const form = new FormData();
  form.append('file', entry.file, entry.rel || entry.file.name);
  // 超时兜底：桌面壳里如果后端卡住，按钮会永远停在「检查中」，
  // 用户只能以为软件死了。25 秒没回音就当失败，让他还能继续转换。
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 25000);
  const started = performance.now();
  try {
    const res = await fetch('/api/fonts/preflight',
                            { method: 'POST', body: form, signal: ctrl.signal });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const data = await res.json();
    data._ms = Math.round(performance.now() - started);
    return data;
  } finally {
    clearTimeout(timer);
  }
}

// 转换面板里的常驻小卡片：让人在点「开始」之前就知道会用什么字体
function renderFontGate(report) {
  const box = $('fontGate');
  const list = $('fontGateList');
  const stateEl = $('fontGateState');
  const note = $('fontGateNote');
  const recheck = $('fontGateRecheck');
  if (!box || !list) return;
  list.innerHTML = '';
  note.hidden = true;
  if (!report || !report.detected || !report.fonts || !report.fonts.length) {
    box.hidden = true;
    if (recheck) recheck.hidden = true;
    return;
  }
  box.hidden = false;
  const missing = report.fonts.filter(f => !f.installed && f.reliable);
  const seconds = report._ms ? (report._ms / 1000).toFixed(1) : '';
  stateEl.textContent = (missing.length
    ? t('font.stateMissing', { count: num(missing.length) })
    : t('font.stateOk')) +
    (seconds ? ' · ' + t('font.checkedIn', { seconds }) : '');
  stateEl.className = 'font-gate-state' + (missing.length ? ' warn' : '');
  report.fonts.slice(0, 6).forEach((font) => {
    const li = document.createElement('li');
    const tag = document.createElement('span');
    tag.className = 'font-gate-tag ' + (font.installed || !font.reliable ? 'ok' : 'missing');
    tag.textContent = font.installed
      ? t('font.tagInstalled')
      : (font.reliable ? t('font.tagMissing') : t('font.tagUnknown'));
    const name = document.createElement('span');
    name.className = 'font-gate-name';
    name.textContent = font.name;
    const meta = document.createElement('span');
    meta.className = 'font-gate-meta';
    // 拆成「替代已就绪」与「替代也没有」两种说法：只写「将用微软雅黑」时，
    // 用户无法知道转换到底会不会真的换上可用字体，还是又落回宋体。
    const ready = (font.substitutes_ready || []).join(' / ');
    const noSubs = (font.substitutes_missing || []).join(' / ');
    const chars = num(font.chars);
    if (font.installed || !font.reliable) {
      meta.textContent = t('font.metaChars', { chars });
    } else if (ready) {
      meta.textContent = t('font.metaSubReady', { chars, target: ready });
    } else if (noSubs) {
      meta.textContent = t('font.metaSubNone', { chars, target: noSubs });
    } else {
      meta.textContent = t('font.metaChars', { chars });
    }
    li.append(tag, name, meta);
    list.appendChild(li);
  });
  if (report.partial) {
    note.hidden = false;
    note.textContent = t('font.partial', { total: num(report.total || 0) });
  }
  if (!report.reliable) {
    note.hidden = false;
    note.textContent = t('font.unreliable');
  }
  recheck.hidden = false;
}

async function runFontGate() {
  const target = state.selectedTarget;
  const first = state.entries.find(e => needsFontGate(e, target));
  if (!first) {
    if ($('fontGate')) $('fontGate').hidden = true;
    return 'skip';
  }
  let report = null;
  try {
    report = await fetchFontReport(first);
  } catch (err) {
    // 体检失败不能挡住转换本身：静默降级，按老路子转
    if ($('fontGate')) $('fontGate').hidden = true;
    return 'skip';
  }
  renderFontGate(report);
  if (!report || !report.ok || !report.needs_decision) return 'skip';
  const result = await openFontModal(report);
  if (result === null) return 'cancel';
  if (result.apply !== false) await applyFontChoices(report, result.choices,
                                                    result.remember);
  return 'skip';
}

function fontModalHTML(font) {
  const subs = font.substitutes || [];
  const choices = [];
  subs.forEach((name, index) => {
    choices.push(`
      <label class="font-choice">
        <input type="radio" name="fontpick-${escapeHtml(font.key)}" value="substitute:${escapeHtml(name)}"${index === 0 ? ' checked' : ''}>
        <span>${t('font.useSubstitute', { target: escapeHtml(name) })}
          ${index === 0 ? `<span class="hint">${t('font.onThisMachine')}</span>` : ''}</span>
      </label>`);
  });
  if (font.downloadable) {
    const size = font.downloadable.size
      ? (Math.round(font.downloadable.size / 1048576 * 10) / 10) + ' MB'
      : '';
    choices.push(`
      <label class="font-choice">
        <input type="radio" name="fontpick-${escapeHtml(font.key)}" value="install:${escapeHtml(font.downloadable.id)}">
        <span>${t('font.downloadOpen', { label: escapeHtml(font.downloadable.label), size })}
          <span class="hint">${escapeHtml(font.downloadable.license || '')}</span></span>
      </label>`);
  }
  choices.push(`
    <label class="font-choice">
      <input type="radio" name="fontpick-${escapeHtml(font.key)}" value="keep">
      <span>${t('font.iWillInstall')}</span>
    </label>`);
  const pages = (font.pages || []).length;
  return `
    <div class="font-item" data-key="${escapeHtml(font.key)}" data-name="${escapeHtml(font.name)}">
      <div class="font-item-head">
        <span class="font-item-name">${escapeHtml(font.name)}</span>
        <span class="font-item-meta">${t('font.itemMeta', { pages: num(pages), chars: num(font.chars) })}</span>
      </div>
      ${choices.join('')}
      <div class="font-item-progress" hidden>
        <span class="msg"></span>
        <div class="bar"><i></i></div>
      </div>
    </div>`;
}

function openFontModal(report) {
  return new Promise((resolve) => {
    const modal = $('fontModal');
    const items = $('fontModalItems');
    const remember = $('fontRemember');
    items.innerHTML = (report.missing || []).map(fontModalHTML).join('');
    modal.hidden = false;
    const close = (value) => {
      modal.hidden = true;
      $('fontModalApply').disabled = false;
      $('fontModalAnyway').disabled = false;
      $('fontModalClose').removeEventListener('click', onClose);
      $('fontModalApply').removeEventListener('click', onApply);
      $('fontModalAnyway').removeEventListener('click', onAnyway);
      resolve(value);
    };
    const onClose = () => close(null);
    const onAnyway = () => close({ apply: false, choices: [] });
    const onApply = () => {
      const choices = [];
      (report.missing || []).forEach((font) => {
        const picked = items.querySelector(
          `input[name="fontpick-${CSS.escape(font.key)}"]:checked`);
        if (!picked) return;
        const [kind, value] = picked.value.split(':');
        choices.push({ font: font.name, kind, value,
                       family: kind === 'substitute' ? value : '',
                       fontId: kind === 'install' ? value : '' });
      });
      $('fontModalApply').disabled = true;
      $('fontModalAnyway').disabled = true;
      resolve({ apply: true, choices, remember: remember.checked, done: close });
    };
    $('fontModalClose').addEventListener('click', onClose);
    $('fontModalAnyway').addEventListener('click', onAnyway);
    $('fontModalApply').addEventListener('click', onApply);
  });
}

async function installFontFromModal(fontId, fontName, itemEl) {
  const progress = itemEl.querySelector('.font-item-progress');
  const msg = progress.querySelector('.msg');
  const bar = progress.querySelector('.bar i');
  progress.hidden = false;
  msg.textContent = t('font.downloadStarting');
  const res = await fetch('/api/fonts/install', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: fontId }),
  });
  const start = await res.json();
  if (!res.ok) {
    throw new Error(start.error || t('font.downloadFailed'));
  }
  for (;;) {
    await new Promise(r => setTimeout(r, 700));
    const st = await (await fetch('/api/fonts/install/progress')).json();
    bar.style.width = `${st.percent || 0}%`;
    msg.textContent = st.message || t('font.downloading');
    if (!st.running) {
      if (st.error) throw new Error(st.message || st.error);
      msg.textContent = t('font.installDone');
      return st.result || {};
    }
  }
}

async function applyFontChoices(report, choices, remember) {
  const modal = $('fontModal');
  for (const choice of choices) {
    if (choice.kind === 'install') {
      const itemEl = modal.querySelector(
        `.font-item[data-key="${CSS.escape(report.missing.find(f => f.name === choice.font).key)}"]`);
      try {
        await installFontFromModal(choice.fontId, choice.font, itemEl);
      } catch (err) {
        if (itemEl) {
          const msg = itemEl.querySelector('.font-item-progress .msg');
          if (msg) msg.textContent = err.message;
        }
        // 下载失败不拦住转换：退回「用推荐字体」，让用户至少拿到产物
        await postFontDecision(choice.font, 'substitute',
                               (report.missing.find(f => f.name === choice.font) || {}).substitutes?.[0] || '', remember);
        continue;
      }
    }
    await postFontDecision(choice.font, choice.kind, choice.family, remember);
  }
}

async function postFontDecision(font, action, family, remember) {
  try {
    await fetch('/api/fonts/decision', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ font, action, family, temporary: remember === false }),
    });
  } catch (err) { /* 记不住不影响这次转换 */ }
}

// 「重新检查」：用户可能刚自己去装了原字体，点一下就地刷新结论，不用重选文件。
// 按钮文案必须走完整闭环（检查中 → 检测完成/检查失败 → 恢复「重新检查」）：
// 早先成功路径忘了改回文案，「检查中…」会永久停在按钮上，用户以为程序卡死。
$('fontGateRecheck')?.addEventListener('click', async () => {
  const first = state.entries.find(e => needsFontGate(e, state.selectedTarget));
  if (!first) return;
  const btn = $('fontGateRecheck');
  if (btn.disabled) return;
  const label = t('font.recheck');
  btn.disabled = true;
  btn.textContent = t('font.checking');
  try {
    renderFontGate(await fetchFontReport(first));
    btn.textContent = t('font.checkDone');
  } catch (err) {
    btn.textContent = t('font.checkFailed');
  } finally {
    btn.disabled = false;
    setTimeout(() => { btn.textContent = label; }, 1600);
  }
});

/* ---------- 按类型自动分派 ----------
   一次拖进来一批混合素材（截图、Word、几份 pdf）时，以前只能挑一个目标全部套同一个：
   想「图片压 webp、文档转 pdf」就得拖两遍、选两遍。这里给每个文件按扩展名挑一个最
   合理的默认动作，仍然是每文件一个任务、一份产物，只是不用手点。
   没把握的类型（压缩包、字体、纯数据导出）不硬猜——宁可留一条明确的失败卡。 */
const AUTO_RULES = [
  { kind: 'image', exts: IMAGE_EXTS, chain: ['webp', 'jpg', 'png'] },
  // PDF 反过来是想变可编辑，不是再压一遍
  { kind: 'pdf', exts: ['pdf'], chain: ['docx', 'pdf-shrink'] },
  { kind: 'document', exts: ['doc', 'docx', 'odt', 'rtf', 'wps', 'pages',
                             'txt', 'md', 'html', 'htm'], chain: ['pdf', 'docx'] },
  { kind: 'sheet', exts: ['xlsx', 'xls', 'xlsm', 'ods', 'csv', 'tsv',
                          'json', 'xml', 'yaml', 'yml'], chain: ['xlsx', 'csv'] },
  { kind: 'slides', exts: ['pptx', 'ppt', 'odp', 'key'], chain: ['pdf', 'pptx'] },
  { kind: 'video', exts: ['mp4', 'mov', 'mkv', 'avi', 'wmv', 'flv', 'webm',
                          'ts', 'm4v', 'mpg', 'mpeg', '3gp', 'vob'],
    chain: ['mp4', 'mkv'] },
  { kind: 'audio', exts: ['mp3', 'wav', 'flac', 'aac', 'm4a', 'ogg', 'opus',
                          'wma', 'aiff', 'alac'], chain: ['mp3', 'm4a'] },
];

/* 上面这份只是离线兜底：规则真源在服务端 application/auto_dispatch.py，
   命令行 `convert … auto` 用的是同一份。拉到服务端版本就替换掉，
   两处各写一份迟早会对不上（网页能分派的格式，命令行分派不了）。 */
async function loadAutoRules() {
  let payload = null;
  try {
    const res = await fetch('/api/auto-rules');
    if (res.ok) payload = await res.json();
  } catch (err) {
    return;             // 静态打开页面时没有本地服务，用兜底
  }
  const rules = Array.isArray(payload?.rules) ? payload.rules : [];
  if (!rules.length) return;
  state.autoRules = rules;
}

function extOfEntry(entry) {
  return (String(entry?.file?.name || '').split('.').pop() || '').toLowerCase();
}

/* 目标与源同格式就不算转换（webp 拖进来别再压 webp），顺着链子取下一个 */
function autoTargetForEntry(entry) {
  const ext = extOfEntry(entry);
  const rules = state.autoRules || AUTO_RULES;
  const rule = rules.find(r => (r.exts || []).includes(ext));
  if (!rule) return '';
  return (rule.chain || []).find(t => t !== ext) || '';
}

async function runConversion() {
  const btn = $('startBtn');
  btn.disabled = true;
  btn.textContent = t('btn.converting');
  const target = state.selectedTarget;
  const suffix = () => Math.random().toString(36).slice(2, 6);  let tasks;
  if (target === 'auto') {
    // 每个文件按自己的类型各定一个目标：还是每文件一个任务，只是目标不再统一
    tasks = state.entries.map((entry) => {
      const tid = `local-${Date.now()}-${suffix()}`;
      const picked = autoTargetForEntry(entry);
      if (!picked) {
        // 不静默丢文件：留一张卡说清「这个类型没有默认动作」，让用户改手动选
        addTaskCard(tid, entry.file.name, '');
        updateTaskCard(tid, 'failed', null, t('ui.auto.noTarget',
          { ext: String(extOfEntry(entry) || '?').toUpperCase() }));
        return null;
      }
      addTaskCard(tid, entry.file.name, picked);
      return submitJob(tid, [entry], picked);
    }).filter(Boolean);
  } else if (ARCHIVE_OUTPUTS.includes(target)) {
    // 压缩：全部文件一次提交，保留相对路径
    const tid = `local-${Date.now()}-a-${suffix()}`;
    addTaskCard(tid, `${num(state.entries.length)} → ${target.toUpperCase()}`, target);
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
      ? t('ui.merge.pdfCount', { count: state.entries.length })
      : (state.entries.length === 1
        ? state.entries[0].file.name
        : t('ui.merge.imagesToPdf', { count: state.entries.length }));
    addTaskCard(tid, title, target);
    tasks = [submitJob(tid, state.entries, target)];
  } else if (target === 'pdf-attach-add') {
    // 加附件：第一个文件是 PDF，其余文件作为附件一起提交
    const tid = `local-${Date.now()}-a-${suffix()}`;
    addTaskCard(tid, state.entries[0].file.name, target);
    tasks = [submitJob(tid, state.entries, target)];
  } else if (target === 'pdf-compare' || target === 'pdf-forms-import'
             || target === 'pdf-outline-import'
             || target === 'pdf-bookmark-copy') {
    // 双文件目标：主文件 + 第二个文件（参考版 / 表单值 CSV）进同一个任务
    const primary = state.entries[0];
    const picked = $('pairFile') && $('pairFile').files
      ? $('pairFile').files[0] : null;
    const second = picked
      ? { file: picked, rel: picked.name }
      : (state.entries[1] || null);
    const tid = `local-${Date.now()}-p-${suffix()}`;
    addTaskCard(tid, primary.file.name, target);
    tasks = [submitJob(tid, second ? [primary, second] : [primary], target)];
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
}

/* ---------- 任务卡渲染 ---------- */
function addTaskCard(id, filename, target) {
  $('emptyState')?.remove();
  const card = document.createElement('div');
  card.className = 'task-card';
  card.id = `task-${id}`;
  const jobTargetLabel = target ? targetLabel(target) : '';
  card.innerHTML = `
    <div class="task-file">${escapeHtml(filename)}</div>
    ${target ? `<div class="task-arrow" data-job-target="${escapeHtml(target)}">→ ${escapeHtml(jobTargetLabel)}</div>` : ''}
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
      // 按钮上塞长句会把卡片撑变形，原因改成一句提示
      cancelBtn.disabled = false;
      cancelBtn.textContent = t('task.cancel');
      if (!data.canceled) showToast(data.reason || t('task.nothingToCancel'));
      else updateCancelAll();
    } catch (err) {
      cancelBtn.disabled = false;
      cancelBtn.textContent = t('task.cancel');
    }
  });
  $('taskList').prepend(card);
  updateTaskCount();
}

/* ---------- 刷新页面后把服务端还在跑/刚跑完的任务挂回来 ----------
   页面自己不存任务（不往 localStorage 写任务），所以刷新即失忆；但任务是服务端在跑的。
   这里按 /api/jobs 现取：「排队中 / 在跑」的接着轮询（进度、取消都在），刚跑完的还能
   取件——手机切后台被系统回收、回来页面重载，就靠这一下把队列接回来。 */
const RESTORE_RECENT_SECONDS = 600;

async function restoreQueue() {
  let jobs = [];
  try {
    const res = await fetch(`/api/jobs?recent=${RESTORE_RECENT_SECONDS}`);
    if (!res.ok) return;
    const data = await res.json();
    jobs = data.jobs || [];
  } catch (err) {
    return;                 // 静态打开页面时没有本地服务
  }
  let restored = 0;
  for (const job of jobs) {
    if (!job || !job.job_id) continue;
    // 卡片 id 直接就用服务端任务号：以前加了个 restore- 前缀当本地占位，
    // 结果刷新后点「预览」「发到手机」都拿这个假 id 去问服务端，一律 404
    const tid = job.job_id;
    if ($(`task-${tid}`)) continue;          // 已在队列里就别挂第二张
    addTaskCard(tid, job.filename || t('task.restoredOne'), job.target);
    const card = $(`task-${tid}`);
    if (!card) continue;
    card.dataset.jobId = job.job_id;         // 取消、重试、手机取件都要它
    restored += 1;
    if (job.status === 'pending' || job.status === 'running') {
      updateTaskProgress(tid, job.progress || 0, job.status,
                         job.attempt, job.max_attempts, job.retrying, job.stage);
      pollJob(tid, job.job_id);              // 不 await：恢复不该挡住页面
    } else if (job.status === 'done') {
      updateTaskCard(tid, 'done', job.output, null, !!job.is_dir, null, null, null,
                     job.duration, null, job.typical, job.output_path,
                     job.note && job.note.text, job.verify && job.verify.text, false);
    } else {
      updateTaskCard(tid, 'failed', null, job.error || t('task.failed'),
                     !!job.is_dir, job.error_kind, job.error_kind_text,
                     job.error_action, job.duration, job.diagnostics, null, null,
                     null, null, !!job.canceled);
    }
  }
  if (restored) {
    updateTaskCount();
    showToast(t('task.restored', { count: num(restored) }));
  }
}

/* 语言切换后刷新已渲染的动态文案（不重建任务、不丢状态） */
function refreshDynamicLabels() {
  updateTaskCount();
  if ($('quality') && $('qualityValue')) {
    $('qualityValue').textContent = num($('quality').value);
  }
  document.querySelectorAll('.task-card[id^="task-"]').forEach(card => {
    const id = card.id.slice(5);
    if (!card.dataset.progress) return;
    updateTaskProgress(id, Number(card.dataset.progress || 0),
                       card.dataset.progressStatus || 'running',
                       Number(card.dataset.attempt || 0),
                       Number(card.dataset.maxAttempts || 0),
                       card.dataset.retrying === '1',
                       card.dataset.stage || '');
  });
  if (state.entries.length) renderSelection();
  document.querySelectorAll('#targetChips .chip[data-target]').forEach(chip => {
    const target = chip.dataset.target;
    let label = targetLabel(target);
    if (target === state.sourceExt && !window.OmniI18n?.has?.(`ui.target.${target}`)) {
      const suffix = IMAGE_TARGETS.includes(target)
        ? t('ui.targets.reencode.image')
        : t('ui.targets.reencode.media');
      label = String(target).toUpperCase() + suffix;
    }
    chip.textContent = label;
  });
  document.querySelectorAll('.task-arrow[data-job-target]').forEach(el => {
    el.textContent = `→ ${targetLabel(el.dataset.jobTarget)}`;
  });
  refreshTargetsText();
  if (!state.targets.length && state.reason) renderTargets();
  refreshSettingsLabels();
  redrawTaskCards();
  // 手机访问那块的状态句也是拼出来的，切语言要跟着换
  renderLan();
  // 历史行里的时间戳由 Intl 按当前语言生成，切换语言后重画一次。
  if ($('page-history') && !$('page-history').hidden) loadHistory();
}

/* 切换语言／数字体系时把目标区文字重刷一遍。
   只改文字与属性，不重建节点：已选目标、展开状态、填好的参数都保住。 */
function refreshTargetsText() {
  document.querySelectorAll('#targetChips .chip-group').forEach(wrap => {
    const head = wrap.querySelector('.chip-group-head');
    if (head && wrap.dataset.titleKey) {
      head.textContent = t(wrap.dataset.titleKey, null, wrap.dataset.group || '');
    }
    const more = wrap.querySelector('.chip-more');
    if (more) {
      const rest = wrap.querySelectorAll('.chip-extra').length;
      const open = more.getAttribute('aria-expanded') === 'true';
      more.textContent = open
        ? t('ui.targets.collapse', null, '收起')
        : t('ui.targets.expand', { count: rest }, `展开全部（还有 ${rest} 个）`);
    }
    wrap.querySelectorAll('.chip[data-target]').forEach(chip => {
      const hint = targetHint({ ext: chip.dataset.target, category: chip.dataset.category });
      if (hint) {
        chip.dataset.tip = hint;
        chip.setAttribute('aria-label', targetAriaLabel(chip.textContent, hint));
      } else {
        delete chip.dataset.tip;
        chip.removeAttribute('aria-label');
      }
    });
  });
  // 浮层里存的是上一门语言的句子，切完直接收起来，下次悬停重算
  hideChipTip();
  // 「按类型自动」不在任何分组里，切语言要自己换一遍提示句
  const autoChip = document.querySelector('#targetChips .chip-auto');
  if (autoChip) {
    const hint = t('ui.tip.auto', null, '');
    if (hint) {
      autoChip.dataset.tip = hint;
      autoChip.setAttribute('aria-label', targetAriaLabel(autoChip.textContent, hint));
    } else {
      delete autoChip.dataset.tip;
      autoChip.removeAttribute('aria-label');
    }
  }
  // chip 下面那行说明也要跟着换语言
  renderTargetHintLine(state.selectedTarget);
  // 搜索的匹配范围里有界面文案（格式名、悬停说明），换语言后要重算一遍命中
  applyTargetFilter();
}

/* 切语言后重画已经渲染出来的任务卡：只换文字，不重建卡片、不丢进度、不动上传的文件。
   卡片里「完成/Canceled」这类状态是本地词条，但错误原因、补充说明、抽检警告、「下一步」
   按钮文案全是后端按 Accept-Language 渲染好的句子，本地没有词条可翻，所以只能重取。 */
const TASK_VOLATILE = '.output-path, .task-actions, .task-note, .task-verify,'
                    + ' .task-stage, .task-duration, .error-hint, .error-action, .retry-btn';

/* 上一轮渲染追加的节点先摘掉：不摘就会越切语言越多份 */
function stripTaskVolatile(card) {
  card.querySelectorAll(TASK_VOLATILE).forEach(el => el.remove());
  const track = card.querySelector('.progress-track');
  if (track) track.style.display = '';
  const fill = card.querySelector('.progress-fill');
  if (fill) fill.style.width = '0%';
  const cancel = card.querySelector('.cancel-btn');
  if (cancel) cancel.hidden = true;
}

/* 服务端已经查不到这个任务（换进程、清理过）：至少把状态行按本地词条重画，
   错误原因这类后端句子保留原样，不硬编中文。 */
function redrawTaskStatusOnly(card, id) {
  const s = $(`status-${id}`);
  if (!s) return;
  const kind = (s.className.match(/task-status\s+(\w+)/) || [])[1] || 'running';
  const dot = { done: 'teal', failed: 'red', canceled: 'gray', running: 'amber' }[kind] || 'amber';
  const label = {
    done: t('task.done'), failed: t('task.failed'),
    canceled: t('task.canceled'), running: t('task.pending'),
  }[kind] || t('task.pending');
  // 正在上传的卡不能画成「排队中」：文件还在路上，说排队是骗人
  const uploading = card && card.dataset.uploading === '1' && card.dataset.uploadTotal;
  const text = uploading
    ? t('task.uploading', {
        pct: num(card.dataset.uploadPct || 0),
        done: sizeText(card.dataset.uploadDone),
        total: sizeText(card.dataset.uploadTotal),
      })
    : label;
  s.innerHTML = `<span class="dot ${dot}"></span><span>${escapeHtml(text)}</span>`;
}

async function redrawTaskCards() {
  // 不带 data-job-id 的卡也要算进来：卡片是提交前就建好的，服务端回执还没到的那几秒
  // 它只有「排队中」这一句本地文案，漏掉它就会在英文界面上留一句中文。
  const cards = [...document.querySelectorAll('.task-card')];
  await Promise.all(cards.map(async (card) => {
    const jid = card.dataset.jobId;
    const id = card.id.replace(/^task-/, '');
    if (!jid) {
      redrawTaskStatusOnly(card, id);
      return;
    }
    let data = null;
    try {
      const res = await fetch(`/api/job?id=${encodeURIComponent(jid)}`);
      if (res.ok) data = await res.json();
    } catch (err) { data = null; }
    if (!data) {
      redrawTaskStatusOnly(card, id);
      return;
    }
    stripTaskVolatile(card);
    if (data.status === 'pending' || data.status === 'running') {
      updateTaskProgress(id, data.progress || 0, data.status,
                         data.attempt, data.max_attempts, data.retrying, data.stage);
      return;
    }
    if (data.status === 'done') {
      updateTaskCard(id, 'done', data.output, null, !!data.is_dir,
                     null, null, null, data.duration, null, data.typical,
                     data.output_path, data.note && data.note.text,
                     data.verify && data.verify.text, false);
      return;
    }
    // canceled 用服务端给的布尔位判：阿拉伯语下 error 已被翻成阿拉伯语，
    // 再拿「已取消 / Canceled」这两个字面量去比对，取消的卡会被画成失败。
    updateTaskCard(id, 'failed', null, data.error || t('task.failed'),
                   !!data.is_dir, data.error_kind, data.error_kind_text,
                   data.error_action, data.duration, data.diagnostics,
                   null, null, null, null, !!data.canceled);
  }));
  updateTaskCount();
  updateCancelAll();
}

function refreshSettingsLabels() {
  const s = state.settings;
  if (!s) return;
  // 路径单独包一层 .path-ltr：RTL 语言里整段拼接会把盘符和冒号镜像得看不出路径
  const hint = $('outputHint');
  hint.textContent = t('settings.outputHint');
  const hintPath = document.createElement('span');
  hintPath.className = 'path-ltr';
  hintPath.textContent = s.default_output_dir;
  hint.appendChild(hintPath);
  $('limitHint').textContent = t('settings.limitValue', { mb: s.limits.max_upload_mb });
  $('updateVersion').textContent = t('settings.updateCurrentValue', { version: s.version || '—' });
  $('allowUnsignedHint').textContent = s.allow_unsigned_updates
    ? t('settings.allowUnsignedOn')
    : t('settings.allowUnsignedHint');
  if (!s.update_configured) $('updateHint').textContent = t('settings.updateNotConfigured');
  updateLocaleStoreHint();
  if (state.localePackItems) {
    renderLocalePacks(state.localePackItems, state.localePackFromCatalog);
  }
  renderEngines(s.engines || [], s.engines_pending === true, s.engines_error || '');
  // 回执与「上次自动更新失败」都带版本号/退出码，切换语言后一起按新语言重画。
  renderUpdateState(s);
}

/* 更新进度条宽度与状态文字（status: pending / running） */
/* 阶段提示行：服务端给的是已本地化的句子（打印排版要几十秒，得让人知道在等什么）。
   文本存进 dataset.stage，切语言重画时从这里恢复，不必为一行字再问一次接口。 */
function renderTaskStage(card, stage) {
  const text = typeof stage === 'string'
    ? stage
    : (stage && stage.text ? stage.text : '');
  card.dataset.stage = text;
  let el = card.querySelector('.task-stage');
  if (!text) {
    if (el) el.hidden = true;
    return;
  }
  if (!el) {
    el = document.createElement('div');
    el.className = 'task-stage';
    const track = card.querySelector('.progress-track');
    if (track && track.parentNode) track.parentNode.insertBefore(el, track.nextSibling);
    else card.appendChild(el);
  }
  el.hidden = false;
  el.textContent = text;
}

function updateTaskProgress(id, percent, status, attempt, maxAttempts, retrying, stage) {
  const card = $(`task-${id}`);
  const s = $(`status-${id}`);
  if (!card || !s) return;
  const pct = Math.max(0, Math.min(100, Number(percent) || 0));
  card.dataset.progress = String(pct);
  card.dataset.progressStatus = status || '';
  card.dataset.attempt = String(attempt || '');
  card.dataset.maxAttempts = String(maxAttempts || '');
  card.dataset.retrying = retrying ? '1' : '0';
  const fill = card.querySelector('.progress-fill');
  if (fill) fill.style.width = pct + '%';
  renderTaskStage(card, stage);
  const label = s.querySelector('span:last-child');
  if (label && s.classList.contains('running')) {
    if (status === 'pending') {
      label.textContent = t('task.pending');
    } else if (retrying) {
      label.textContent = `${t('task.retrying')} ${num(attempt || 1)}/${num(maxAttempts || attempt || 1)}`;
    } else {
      label.textContent = pct >= 1
        ? `${t('task.running')} ${num(Math.round(pct))}%`
        : t('task.running');
    }
  }
}

/* 耗时只在结束时显示：排队中的任务没有可信的「已用时间」 */
function appendDuration(card, duration, typical) {
  if (duration === null || duration === undefined) return;
  const seconds = num(Number(duration).toFixed(1));
  const el = document.createElement('div');
  el.className = 'task-duration';
  // 基准要谨慎：样本不足、或中位数本身不到 1 秒时不给，否则「0.2 秒比 0.1 秒
  // 慢 2 倍」这种噪音比没有基准更扰人
  if (typical && typical.median > 0 && typical.count >= 3 && typical.median >= 1) {
    el.textContent = t('task.durationTypical', {
      seconds,
      median: num(Number(typical.median).toFixed(1)),
      target: typical.target || '',
      count: num(typical.count),
    });
    if (typical.ratio && typical.ratio >= 2) {
      const slow = document.createElement('span');
      slow.className = 'task-slow';
      slow.textContent = ' · ' + t('task.durationSlow', {
        times: num(Number(typical.ratio).toFixed(1)),
      });
      el.appendChild(slow);
    }
  } else {
    el.textContent = t('task.duration', { seconds });
  }
  card.appendChild(el);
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
  updateCancelAll();
}

/* 「打开所在目录」按钮：payload 传 job_id（任务自己的产物）或 path（输出目录） */
function revealButton(payload, label) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'ghost-btn task-open-dir';
  btn.textContent = label || t('task.openDir');
  btn.addEventListener('click', () => revealPath(payload, btn));
  return btn;
}

/* job_id 只在本次进程内有效，服务重启后任务表就空了；output_path 是磁盘上的
   真切路径。两个都带上，服务端优先信任 job_id，查不到再退到 path。 */
function revealPayload(jobId, path) {
  const payload = {};
  if (jobId) payload.job_id = jobId;
  if (path) payload.path = path;
  return payload;
}

async function revealPath(payload, btn) {
  const original = btn.textContent;
  btn.disabled = true;
  try {
    const res = await fetch('/api/reveal', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || t('common.error'));
    btn.textContent = t('task.openDirDone');
  } catch (err) {
    btn.textContent = t('task.openDirFailed', { detail: err.message });
  }
  setTimeout(() => {
    btn.textContent = original;
    btn.disabled = false;
  }, 2600);
}

function updateTaskCard(id, status, output, error, isDir, kind, kindText, action,
                        duration, diagnostics, typical, outputPath, noteText,
                        verifyText, canceled) {
  const s = $(`status-${id}`);
  const card = $(`task-${id}`);
  if (!s || !card) return;
  card.dataset.uploading = '0';       // 已经有结论了，别再按「上传中」重画
  // 有结论了，「正在渲染 3/240 页」这类阶段提示必须撤掉，否则会和「完成」并排显示
  const stageEl = card.querySelector('.task-stage');
  if (stageEl) stageEl.remove();
  delete card.dataset.stage;
  const track = card.querySelector('.progress-track');
  if (track) track.style.display = 'none';
  const cancelBtn = card.querySelector('.cancel-btn');
  if (cancelBtn) cancelBtn.hidden = true;
  updateCancelAll();
  card.querySelectorAll('.retry-btn').forEach(el => el.remove());

  if (status === 'done') {
    state.jobPayloads.delete(id);
    s.className = 'task-status done';
    s.innerHTML = `<span class="dot teal"></span><span>${t('task.done')}</span>`;
    if (output) {
      // 先说清楚「存哪了」：解压这类按目录输出的任务以前只给一个文件夹名，
      // 用户根本不知道最终落在磁盘的哪个位置。
      const where = outputPath || '';
      if (where) {
        const pathLine = document.createElement('div');
        pathLine.className = 'output-path';
        pathLine.textContent = where;
        pathLine.title = where;
        card.appendChild(pathLine);
      }
      const actions = document.createElement('div');
      actions.className = 'task-actions';
      if (isDir) {
        const el = document.createElement('div');
        el.className = 'download-link';
        el.textContent = `${t('task.outDir')}${t('common.sep')}${output}`;
        actions.appendChild(el);
      } else {
        const a = document.createElement('a');
        a.className = 'download-link';
        a.href = `/api/download?name=${encodeURIComponent(output)}`;
        a.textContent = `${t('task.download')} ${output}`;
        actions.appendChild(a);
      }
      const revealTarget = revealPayload(id, where);
      if (revealTarget.job_id || revealTarget.path) {
        actions.appendChild(revealButton(revealTarget));
      }
      // 产物要拿到手机上：开一张二维码，手机扫码直接下载
      if (!isDir) {
        actions.appendChild(previewButton(id));
        const shareBtn = document.createElement('button');
        shareBtn.type = 'button';
        shareBtn.className = 'ghost-btn task-share';
        shareBtn.textContent = t('task.share');
        shareBtn.addEventListener('click', () => openShare(id));
        actions.appendChild(shareBtn);
      }
      card.appendChild(actions);
    }
    // 成功也可能有话要说（例如 xls 行超上限被拆成两张工作表）：
    // 不写这句，用户只会看到产物、不知道里面多了一张表
    if (noteText) {
      const note = document.createElement('div');
      note.className = 'task-note';
      note.textContent = noteText;
      card.appendChild(note);
    }
    // 产物抽检没过：状态仍是完成（产物真在磁盘上），但要把「打开看过再说」说清楚
    if (verifyText) {
      card.querySelectorAll('.task-verify').forEach(el => el.remove());
      const warn = document.createElement('div');
      warn.className = 'task-verify';
      warn.textContent = `⚠ ${verifyText}`;
      card.appendChild(warn);
    }
    appendDuration(card, duration, typical);
  } else if (canceled || error === '已取消' || error === 'Canceled') {
    state.jobPayloads.delete(id);
    s.className = 'task-status canceled';
    s.innerHTML = `<span class="dot gray"></span><span>${t('task.canceled')}</span>`;
  } else {
    s.className = 'task-status failed';
    s.innerHTML = `<span class="dot red"></span><span>${escapeHtml(error || t('task.failed'))}</span>`;
    card.querySelectorAll('.error-hint').forEach(el => el.remove());
    const hintText = kindText || (kind && kind !== 'unknown' && kind !== 'canceled'
      ? t(`error_kind.${kind}`) : '');
    if (hintText) {
      const hint = document.createElement('div');
      hint.className = 'error-hint';
      hint.textContent = hintText;
      card.appendChild(hint);
    }
    appendDuration(card, duration, typical);
    // 反馈问题最麻烦的是「说不清是什么任务」：把码、参数、版本、目标拼成一行
    if (diagnostics) {
      const copy = document.createElement('button');
      copy.type = 'button';
      copy.className = 'error-action task-diag';
      copy.textContent = t('task.copyDiag');
      copy.addEventListener('click', async () => {
        const ok = await copyText(diagnostics);
        copy.textContent = ok ? t('task.copied') : t('task.copyFailed');
        copy.disabled = ok;
        if (ok) setTimeout(() => {
          copy.textContent = t('task.copyDiag');
          copy.disabled = false;
        }, 2000);
      });
      card.appendChild(copy);
    }
    // 光说「该做什么」还不够：能一步到位的地方给个入口
    // 「下一步」由服务端按语言渲染好：page 跳哪页，label 按钮上写什么
    if (action && action.page && action.label) {
      const goto = document.createElement('button');
      goto.type = 'button';
      goto.className = 'error-action';
      goto.textContent = action.label;
      goto.addEventListener('click', () => (
        action.page === 'settings' ? goToEngines() : showPage(action.page)));
      card.appendChild(goto);
    }
    // 目标格式选错了，用户自己能修：把同一批文件带回首页让他重选，
    // 不要求重新拖一遍文件。文件只在本次会话里（payload 存的是 File），
    // 刷新后没有 payload，这个按钮就不出现。
    if (kind === 'format' && state.jobPayloads.has(id)) {
      const retarget = document.createElement('button');
      retarget.type = 'button';
      retarget.className = 'error-action';
      retarget.textContent = t('error_action.retarget');
      retarget.addEventListener('click', () => {
        const payload = state.jobPayloads.get(id);
        if (!payload) return;
        state.entries = [];
        state.selectedTarget = null;
        showPage('home');
        addEntries(payload.entries.map(e => ({ file: e.file, rel: e.rel })))
          .then(() => {
            const box = $('targetChips');
            if (!box) return;
            box.classList.remove('flash');
            void box.offsetWidth;   // 强制回流，同一张卡片连点两次也能再闪一次
            box.classList.add('flash');
            box.scrollIntoView({ behavior: 'smooth', block: 'center' });
          });
      });
      card.appendChild(retarget);
    }
    if (state.jobPayloads.has(id) || card.dataset.jobId) {
      const retry = document.createElement('button');
      retry.className = 'retry-btn';
      retry.type = 'button';
      retry.textContent = t('task.retry');
      retry.addEventListener('click', async () => {
        const payload = state.jobPayloads.get(id) || null;
        const serverId = card.dataset.jobId;
        if (!payload && !serverId) return;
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
                updateTaskCard(id, 'done', data.output, null, data.is_dir,
                               null, null, null, data.duration, null, data.typical,
                               data.output_path, data.note && data.note.text,
                               data.verify && data.verify.text);
                return;
              }
              if (data.status === 'failed') {
                updateTaskCard(id, 'failed', null, data.error || t('task.failed'),
                       data.is_dir, data.error_kind, data.error_kind_text, data.error_action,
                       data.duration, data.diagnostics);
                return;
              }
              updateTaskProgress(id, data.progress || 0, data.status,
                                 data.attempt, data.max_attempts, data.retrying, data.stage);
              await pollJob(id, data.job_id);
              return;
            }
            // 服务端任务已清理（源临时文件没了）：把原因说出来，别只留一张空壳卡
            if (!payload) {
              updateTaskCard(id, 'failed', null, data.error || t('task.failed'),
                             !!data.is_dir, data.error_kind, data.error_kind_text,
                             data.error_action, data.duration, data.diagnostics,
                             null, null, null, null, !!data.canceled);
              return;
            }
          } catch (err) {
            /* 网络失败：还有本地文件就回退到重提 */
          }
        }
        if (payload) await submitJob(id, payload.entries, payload.target, payload);
      });
      card.appendChild(retry);
    }
  }
}

function updateTaskCount() {
  const n = document.querySelectorAll('.task-card').length;
  $('taskCount').textContent = num(n);
  updateCancelAll();
}

/* 「全部取消」只在队列里确实还有在跑/排队的任务时露出来。
   已完成的卡片取消按钮是 hidden 的，这里按同一批判断。 */
function updateCancelAll() {
  const btn = $('cancelAllBtn');
  if (!btn) return;
  const live = Array.from(document.querySelectorAll('.task-card')).filter((card) => {
    const cancel = card.querySelector('.cancel-btn');
    return card.dataset.jobId && cancel && !cancel.hidden;
  });
  btn.hidden = live.length === 0;
  btn.disabled = false;
  const label = t('task.cancelAll');
  // 词条还没加载完时 t() 会把 key 原样吐回来，别把 key 显示给用户
  if (label && label.indexOf('task.') !== 0) btn.textContent = label;
}

/* 一次性把队列里还在跑的都停掉：网络盘上误拖了 200 个文件时，
   一个个点取消点不过来。串行发请求，失败的跳过，最后给一句回声。 */
async function cancelAllTasks() {
  const btn = $('cancelAllBtn');
  const cards = Array.from(document.querySelectorAll('.task-card')).filter((card) => {
    const cancel = card.querySelector('.cancel-btn');
    return card.dataset.jobId && cancel && !cancel.hidden && !cancel.disabled;
  });
  if (!cards.length) {
    showToast(t('task.nothingToCancel'));
    updateCancelAll();
    return;
  }
  if (btn) btn.disabled = true;
  let stopped = 0;
  for (const card of cards) {
    try {
      const res = await fetch(`/api/cancel?id=${encodeURIComponent(card.dataset.jobId)}`, {
        method: 'POST',
      });
      const data = await res.json();
      if (data.canceled) stopped += 1;
    } catch (_) {
      /* 单个失败不影响其余，最后按总数回报 */
    }
  }
  const message = stopped === cards.length
    ? t('task.canceledSome', { n: num(stopped), total: num(cards.length) })
    : t('task.canceledSomeRunning', { n: num(stopped), total: num(cards.length) });
  showToast(message);
  updateCancelAll();
}

/* 复制到剪贴板：127.0.0.1 属于安全上下文，优先用异步 API；不行再退回 textarea */
async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (err) {
    /* 权限被拒或非安全上下文：走下面的兜底 */
  }
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.position = 'fixed';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch (err) {
    ok = false;
  }
  ta.remove();
  return ok;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])
  );
}

function fmtTime(sec) {
  if (!sec) return '—';
  if (window.OmniI18n && window.OmniI18n.formatDateTime) {
    return window.OmniI18n.formatDateTime(sec);
  }
  const d = new Date(sec * 1000);
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/* ---------- 页面切换 ---------- */
const PAGES = ['home', 'presets', 'watch', 'history', 'settings'];

function showPage(nav) {
  if (nav !== 'watch') stopWatchPoll();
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
  if (nav === 'watch') loadWatch();
}

document.querySelectorAll('.nav-item').forEach(btn => {
  btn.addEventListener('click', () => showPage(btn.dataset.nav));
});

/* 顶栏那块「引擎部分缺失」以前只是块牌子：看见了缺，还得自己翻到设置页、
   在一堆面板里找「引擎状态」。点它直接带过去，把那一块晃一下标出落点。 */
const engineBadgeEl = $('engineBadge');
// 点了徽章 → 等引擎行画出来那一刻再定位。引擎列表是异步拉的，靠固定延时
// 猜不准：常量小列表还没影子，常量大会把「闪一下」拖到屏幕外。
let engineJumpPending = false;

/* 把引擎列表送到视口中部。宽屏时页面主体是内部滚动容器（.main 有 overflow-y），
   这种嵌套滚动里 scrollIntoView 常把目标顶到底边、甚至不动，自己算更稳；
   窄屏/手机是整页滚动（.main 撑开、不自己滚），再按 .main 算就永远不动——
   这条在手机那侧实测过：点顶栏徽章跳到设置页，列表仍在 2500px 之外。 */
function centerEngines() {
  const list = $('engineList');
  if (!list) return;
  const box = list.getBoundingClientRect();
  let scroller = list.closest('.main');
  if (scroller && scroller.scrollHeight <= scroller.clientHeight + 4) scroller = null;
  if (!scroller) {
    const root = document.scrollingElement || document.documentElement;
    // 列表比一屏还高时没有「居中」可言，就把它顶到视口上方一点点。别拿
    // `list.closest('.panel')` 当锚点：设置页整个是一块 .panel（高 3600+），
    // 按它的顶算只能滚几十像素，实测跳过去停在最上面的「输出目录」。
    const pad = box.height >= window.innerHeight * 0.85
      ? 12 : Math.max(16, (window.innerHeight - box.height) / 2);
    window.scrollTo(0, Math.max(0, root.scrollTop + box.top - pad));
    return;
  }
  const base = scroller.getBoundingClientRect().top;
  const pad = Math.max(16, (scroller.clientHeight - box.height) / 2);
  scroller.scrollTop = Math.max(0, scroller.scrollTop + (box.top - base) - pad);
}

if (engineBadgeEl) {
  engineBadgeEl.addEventListener('click', () => {
    // 全就绪时不带箭头、光标也不变手，就别再跳走打断当前操作
    if (engineBadgeEl.dataset.missing === '0') return;
    goToEngines();
  });
}

/* 设置页是第一次进来才搭出来的，点按钮那一刻 `#engineList` 可能还不存在——早先这里
   `if (!list) return;` 直接退出，整条跳转就静默不做了（第一次进设置页实测：页切了，
   `.main.scrollTop` 仍是 0，列表在 2026px 之外）。所以别在入口判空，闪烁与定位都交给
   下面这个循环，等列表真出现再做。 */
let engineFlashPending = false;

function flashEnginePanel() {
  const list = $('engineList');
  const panel = (list && (list.closest('.panel') || list.parentElement)) || null;
  if (!panel) return false;
  // 掐掉再加一次，连点两下也要重新晃，不能第二次没反应
  panel.classList.remove('flash');
  void panel.offsetWidth;
  panel.classList.add('flash');
  setTimeout(() => panel.classList.remove('flash'), 1300);
  return true;
}

/* 定位之后还得跟着布局变化再校几帧：设置页里字体、预设、语言这些区块是分批到的，
   引擎行也是异步画的，任何一块后到都会把列表整体往下推（宽屏实测：先按当时高度
   摆好，最后一行画完列表被推到视口底边之外，只剩 899px 的顶）。所以不摆一次就完，
   而是盯到「列表顶两次量下来不动」或到点为止。

   节奏用 setTimeout 而不是 requestAnimationFrame：页面不在前台（切到别的标签、
   窗口被遮住）时浏览器会停掉 rAF，单靠它这条循环一帧都不跑，跳转就彻底不动了。
   定时器在后台只是被压到秒级，至少还会走。 */
function settleEngines(ms = 2200) {
  const t0 = performance.now();
  const end = t0 + ms;
  let last = null;
  let still = 0;
  const tick = () => {
    const list = $('engineList');
    if (list) {
      if (engineFlashPending) engineFlashPending = !flashEnginePanel();
      centerEngines();
      const top = list.getBoundingClientRect().top;
      if (last !== null && Math.abs(top - last) < 2) still += 1;
      else still = 0;
      last = top;
      // 别只看「两次没动」就收工：切页那一瞬列表还是空的、`.main` 也还没撑开，
      // 位置当然稳定，几百毫秒后引擎行才到、字体预设才到，列表又被推开。
      if (still >= 2 && performance.now() - t0 > 600 && list.children.length > 0) return;
    }
    if (performance.now() < end) setTimeout(tick, 120);
  };
  centerEngines();            // 先就地来一次：不等任何回调
  setTimeout(tick, 60);
}

/* 跳到设置页并把「引擎状态」那一块送到视口里。
   三处都要这个落点：顶栏徽章、任务卡上「打开设置检查引擎」、以及懒加载后的校正。
   以前只有徽章自己会滚，任务卡点过去停在设置页最顶上，引擎列表在 2900px 之外。 */
function goToEngines() {
  showPage('settings');
  engineJumpPending = true;
  engineFlashPending = true;
  settleEngines();
}

/* 手机/局域网页是只读的：/api/engines/refresh 不在局域网白名单里（POST 一律 403），
   所以那边不给按钮——点了没反应比没有更糟，改成一句「到电脑上点」。 */
function isLanView() {
  const host = location.hostname;
  return !(host === '127.0.0.1' || host === 'localhost'
    || host === '[::1]' || host === '::1');
}

function engineRetryNode() {
  if (isLanView()) {
    const hint = document.createElement('span');
    hint.className = 'engine-state';
    hint.textContent = t('settings.engineProbeRetryOnPc');
    return hint;
  }
  const btn = document.createElement('button');
  btn.className = 'link-btn engine-retry';
  btn.textContent = t('settings.engineProbeRetry');
  btn.dataset.engineRetry = '1';   // 动作由文档级委托接管，见 uninstallEngine 上方那段
  return btn;
}

/* ---------- 转换历史 ---------- */
/* 统计条：一眼看清失败集中在哪一类、哪个码，比逐条读红字快 */
function renderHistoryStats(stats) {
  const box = $('historyStats');
  if (!box) return;
  if (!stats || !stats.total) {
    box.hidden = true;
    box.textContent = '';
    return;
  }
  const kindText = (stats.kinds || [])
    .map(k => `${k.label} ${num(k.count)}`).join(' · ');
  const topText = (stats.top_codes || [])
    .map(c => `${c.text}（${num(c.count)}）`).join('、');
  const parts = [t('history.stats', {
    count: stats.total, done: stats.done, failed: stats.failed,
  })];
  if (kindText) parts.push(kindText);
  if (topText) parts.push(t('history.statsTop', { items: topText }));
  box.innerHTML = parts
    .map(text => `<span class="stat">${escapeHtml(text)}</span>`).join('');
  box.hidden = false;
}

function toggleHistoryExport(hasItems) {
  // 没有记录就不给导出：点下去只会拿到一份「这一批没有任务」的空报告
  // href 由 updateHistoryReportLinks() 统一拼（要跟当前筛选走），这里只管显隐
  for (const id of ['historyReportMd', 'historyReportCsv']) {
    const el = $(id);
    if (!el) continue;
    el.hidden = !hasItems;
    if (!hasItems) el.removeAttribute('href');
  }
}

// 删历史记录：只删记录，产物文件一个都不动。命令行那边是 `history --delete`，
// 走的是同一个 HistoryStore.remove，所以序号口径与「删了什么」的回报一致。
async function deleteHistoryRows(ids) {
  const list = (ids || []).filter(Boolean);
  if (!list.length) return;
  if (!window.confirm(t('history.deleteConfirm', { count: num(list.length) }))) return;
  try {
    const res = await fetch('/api/history/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ job_ids: list }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(data.error || t('common.error'));
      return;
    }
    if (data.running && data.running.length) {
      // 还在排队/正在跑的那几条不删：进度没落定，删了等于把「正在转」抹掉
      showToast(t('history.deleteRunning', { count: num(data.running.length) }));
    } else {
      showToast(t('history.deleted', { count: num(data.deleted || 0) }));
    }
    await loadHistory();
  } catch (err) {
    showToast(`${t('common.error')}${t('common.sep')}${err.message}`);
  }
}

async function loadHistory() {
  const box = $('historyList');
  box.innerHTML = `<p class="hint">${t('common.loading')}</p>`;
  try {
    const res = await fetch('/api/history?limit=100');
    const data = await res.json();
    const items = data.items || [];
    renderHistoryStats(data.stats);
    fillHistoryTargets(items);
    toggleHistoryExport(items.length > 0);
    $('historyTools').hidden = items.length === 0;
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
      const deleteBtn = `<button class="link-btn history-delete" type="button" data-id="${escapeHtml(it.job_id)}">${t('history.delete')}</button>`;
      row.innerHTML = `
        <div class="history-main">${escapeHtml(it.source)} → ${escapeHtml(it.target)}</div>
        <div class="history-meta">${fmtTime(it.finished_at || it.created_at)}${it.duration != null
          ? ` · ${escapeHtml(t('task.duration', { seconds: num(Number(it.duration).toFixed(1)) }))}` : ''}</div>
        <div class="history-status ${ok ? 'ok' : 'bad'}">${ok ? t('task.done') : t('task.failed')}</div>
        <div class="history-action">${action}</div>
      `;
      // 删除只挂在这一条的 action 格里：整页列表已经有筛选和搜索，按条删不该再开
      // 一个弹窗去搜；点之前问一句，并说清「只删记录、产物文件不动」
      const deleteSlot = () => {
        const cell = row.querySelector('.history-action');
        if (cell) cell.insertAdjacentHTML('beforeend', deleteBtn);
      };
      if (ok && it.note && it.note.text) {
        const note = document.createElement('div');
        note.className = 'task-note';
        note.textContent = it.note.text;
        // 挂在主标题里面而不是同级：history-row 是四列网格，
        // 同级插入会变成一个新的网格单元，把时间和状态顶到右边
        const main = row.querySelector('.history-main');
        if (main) main.appendChild(note);
      }
      if (ok && it.verify && it.verify.text) {
        const warn = document.createElement('div');
        warn.className = 'task-verify';
        warn.textContent = `⚠ ${it.verify.text}`;
        const main = row.querySelector('.history-main');
        if (main) main.appendChild(warn);
      }
      const retry = row.querySelector('.history-retry');
      // 完成的记录要交代「东西存哪了」：目录名只有一层，光看名字找不到盘上位置
      if (ok && it.output) {
        const cell = row.querySelector('.history-action');
        if (cell && it.output_path) {
          const where = document.createElement('div');
          where.className = 'output-path';
          where.textContent = it.output_path;
          where.title = it.output_path;
          cell.appendChild(where);
        }
        if (cell) {
          const target = revealPayload(it.job_id, it.output_path);
          if (target.job_id || target.path) {
            cell.appendChild(revealButton(target));
          }
          // 手机上经常就想翻一眼稿子，别逼他先下载再找软件
          if (!it.is_dir && it.job_id) {
            cell.appendChild(previewButton(it.job_id));
          }
        }
      }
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
      deleteSlot();          // 排在下载/打开目录/预览之后：删除是最后才该点的那个
      const del = row.querySelector('.history-delete');
      if (del) {
        del.addEventListener('click', () => deleteHistoryRows([it.job_id]));
      }
      box.appendChild(row);
      row.dataset.id = it.job_id;
      // 搜索用的底稿：文件名、格式、存到哪、备注、错误都放进去，
      // 用户找「上次那份教材」时打关键词就行，不用逐条读
      row.dataset.status = ok ? 'done' : 'failed';
      row.dataset.target = String(it.target || '').toLowerCase();
      row.dataset.search = [
        it.source, it.target, it.output, it.output_path,
        it.note && it.note.text, it.error,
      ].filter(Boolean).join(' ').toLowerCase();
    }
    // 刷新后把控件里留着的筛选条件重新应用一遍：以前只在输入/切换时才过滤，
    // 点「刷新」就变回全量了，控件明明还写着「只看失败」
    filterHistory();
  } catch (err) {
    box.innerHTML = `<p class="hint">${t('common.error')}: ${escapeHtml(err.message)}</p>`;
  }
}
$('historyRefresh').addEventListener('click', loadHistory);

// 批量删：删的是「当前筛选出来看得见的这些」，筛选条件由用户当场看着设，
// 不另开一个「按条件删」的语法让他在弹窗里再描述一遍。
const historyDeleteShownBtn = $('historyDeleteShown');
if (historyDeleteShownBtn) {
  historyDeleteShownBtn.addEventListener('click', () => {
    const ids = Array.from($('historyList').querySelectorAll('.history-row'))
      .filter(row => !row.hidden)
      .map(row => row.dataset.id)
      .filter(Boolean);
    if (!ids.length) {
      showToast(t('history.deleteNothingShown'));
      return;
    }
    deleteHistoryRows(ids);
  });
}

/* 历史里翻东西：按关键词 + 状态 + 目标格式过一遍已经渲染好的行，不重新请求。
   关键词命中范围是文件名、目标格式、存放位置、备注与错误原因——
   用户记得的往往是「那份教材」或「D:\稿子」，不是 job id。 */
function filterHistory() {
  const box = $('historyList');
  if (!box) return;
  const query = ($('historySearch').value || '').trim().toLowerCase();
  const mode = $('historyFilter').value || 'all';
  const target = ($('historyTarget')?.value || '').toLowerCase();
  const rows = Array.from(box.querySelectorAll('.history-row'));
  let shown = 0;
  rows.forEach((row) => {
    const matchText = !query || (row.dataset.search || '').includes(query);
    const matchState = mode === 'all' || row.dataset.status === mode;
    // 目标格式是「这批转成了什么」：一次拖进来 40 张图压 webp 和几个 pdf 混在
    // 一起时，摊成一长串根本分不清，按格式一刀切下去才看得见规模
    const matchTarget = !target || (row.dataset.target || '') === target;
    const show = matchText && matchState && matchTarget;
    row.hidden = !show;
    if (show) shown += 1;
  });

  const total = rows.length;
  const count = $('historyCount');
  const filtered = query || mode !== 'all' || target;
  if (count) {
    count.textContent = filtered
      ? t('history.matched', { shown: num(shown), total: num(total) })
      : '';
  }
  // 批量删按钮上写清「删几条」：按钮文案是静态的，数字靠这行带出来，
  // 免得用户以为它删的是全部历史
  const delShown = $('historyDeleteShown');
  if (delShown) {
    delShown.hidden = shown === 0;
    delShown.textContent = t('history.deleteShown', { count: num(shown) });
  }
  updateHistoryReportLinks();

  // 全被过滤掉时得说一句，不然一片空白像加载失败
  let note = $('historyNoMatch');
  if (!note) {
    note = document.createElement('p');
    note.className = 'hint history-nomatch';
    note.id = 'historyNoMatch';
    box.appendChild(note);
  }
  if (total && shown === 0) {
    note.textContent = t('history.noMatch');
    note.hidden = false;
  } else {
    note.hidden = true;
  }
}

/* 导出报告要跟着眼下的筛选走：点了「只看失败」再把全量 200 条导出去，
   等于白筛。q/status/target 三个都带上去，服务端按同样的口径过滤。 */
function updateHistoryReportLinks() {
  const query = ($('historySearch').value || '').trim();
  const mode = $('historyFilter')?.value || 'all';
  const target = $('historyTarget')?.value || '';
  const lang = (window.OmniI18n && window.OmniI18n.code) || '';
  const params = new URLSearchParams({ limit: '200' });
  if (mode && mode !== 'all') params.set('status', mode);
  if (target) params.set('target', target);
  if (query) params.set('q', query);
  if (lang) params.set('lang', lang);
  const href = `/api/history/report?${params.toString()}`;
  [['historyReportMd', 'md'], ['historyReportCsv', 'csv']].forEach(([id, fmt]) => {
    const el = $(id);
    if (!el) return;
    const url = new URL(href, location.origin);
    url.searchParams.set('format', fmt);
    el.href = url.pathname + '?' + url.searchParams.toString();
    // 说明这份报告是「按当前筛选」导出的，避免以后拿它当全量
    el.title = t('history.reportScoped');
  });
}

/* 目标格式下拉：只列历史里真实出现过的格式，按出现次数从多到少排。
   空历史不给这个下拉（没得选）。 */
let historyTargets = [];

function fillHistoryTargets(items) {
  const tally = new Map();
  for (const it of items || []) {
    const key = String(it.target || '').toLowerCase();
    if (!key) continue;
    tally.set(key, (tally.get(key) || 0) + 1);
  }
  historyTargets = [...tally.entries()].sort(
    (a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  refreshHistoryTargets();
}

/* 拿已统计好的格式表重建选项：切语言、换数字写法时不必重新请求历史 */
function refreshHistoryTargets() {
  const sel = $('historyTarget');
  if (!sel) return;
  const keep = sel.value;
  sel.innerHTML = '';
  const all = document.createElement('option');
  all.value = '';
  all.textContent = t('history.filterTargetAll');
  sel.appendChild(all);
  historyTargets.forEach(([ext, count]) => {
    const opt = document.createElement('option');
    opt.value = ext;
    opt.textContent = `${String(ext).toUpperCase()} · ${num(count)}`;
    sel.appendChild(opt);
  });
  sel.hidden = historyTargets.length === 0;
  // 语言换了、列表重建了，之前选中的格式要留住
  if (keep && historyTargets.some(([ext]) => ext === keep)) sel.value = keep;
  else sel.value = '';
}

let historyFilterTimer = null;
$('historySearch').addEventListener('input', () => {
  clearTimeout(historyFilterTimer);
  historyFilterTimer = setTimeout(filterHistory, 140);
});
$('historyFilter').addEventListener('change', filterHistory);
$('historyTarget').addEventListener('change', filterHistory);
$('cancelAllBtn')?.addEventListener('click', cancelAllTasks);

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
        <div class="preset-meta">${escapeHtml(p.target)} · Q${num(p.quality)} · ${escapeHtml(p.profile)}</div>
        <div class="preset-actions">
          <button class="link-btn pin${p.pinned ? ' on' : ''}">${escapeHtml(p.pinned ? t('quick.unpin') : t('quick.pin'))}</button>
          <button class="link-btn apply">${t('presets.apply')}</button>
          <button class="link-btn delete">${t('presets.delete')}</button>
        </div>
      `;
      row.querySelector('.pin').addEventListener('click', async (event) => {
        const btn = event.currentTarget;
        btn.disabled = true;
        try {
          const res = await fetch('/api/presets/pin', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name: p.name, pinned: !p.pinned }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            // 钉满了要原话回给用户，不然按了没反应像坏了
            showToast(data.error || t('common.error'));
            btn.disabled = false;
            return;
          }
          loadPresets();
          loadPinnedQuick();
        } catch (err) {
          showToast(`${t('common.error')}${t('common.sep')}${err.message}`);
          btn.disabled = false;
        }
      });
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
    font_subset: ($('presetFontSubset') && $('presetFontSubset').value.trim()) || '',
    options: ($('presetOptions') && $('presetOptions').value.trim()) || '',
  };
  await fetch('/api/presets', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  $('presetName').value = '';
  $('presetTarget').value = '';
  $('presetFontSubset').value = '';
  $('presetOptions').value = '';
  loadPresets();
});

/* ---------- 文件夹监视 ---------- */
let watchTimer = null;
let watchState = { items: [], running: false };

// 目标格式是手打的，给一份常见清单做候选，省得拼错（拼错后端也会拦）
// 第一项是动作不是格式：整条规则改成「跟随类型」，每个文件各挑默认目标
const WATCH_TARGET_HINTS = [
  'pdf', 'docx', 'xlsx', 'pptx', 'md', 'txt', 'html', 'csv', 'json',
  'png', 'jpg', 'webp', 'tif', 'bmp', 'heic', 'gif',
  'mp4', 'mp3', 'wav', 'flac', 'zip', '7z', 'tar.gz',
];

/* 内置参数档：不用先存预设也能给监视项一个质量取向。
   名字带 builtin: 前缀，后端 watch_preset 认这几个键——不写配置文件，
   页面上永远可选，也不会被删掉后变成「预设丢了」。 */
const WATCH_BUILTIN_PRESETS = [
  { key: 'small', quality: 60 },
  { key: 'balanced', quality: 80 },
  { key: 'high', quality: 95 },
  { key: 'lossless', quality: 100 },
  { key: 'web', quality: 75 },
];

function watchBuiltinLabel(entry) {
  const key = `watch.builtin.${entry.key}`;
  return hasText(key) ? String(t(key)) : `builtin:${entry.key}`;
}

/* 一个候选的说明：优先用格式墙那份 ui.tip.*，没有就不写，别硬造句 */
function watchTargetDesc(value) {
  const key = `ui.tip.${String(value || '').toLowerCase()}`;
  return hasText(key) ? String(t(key)) : '';
}

function watchTargetOptions() {
  return [{ value: 'auto', label: t('ui.target.auto'),
            desc: watchTargetDesc('auto') }]
    .concat(WATCH_TARGET_HINTS.map(v => ({ value: v, label: v,
                                           desc: watchTargetDesc(v) })));
}

function watchTargetRows(filter) {
  const q = String(filter || '').trim().toLowerCase();
  const rows = watchTargetOptions();
  if (!q) return rows;
  return rows.filter(o => o.value.toLowerCase().includes(q)
    || String(o.label).toLowerCase().includes(q)
    || String(o.desc || '').toLowerCase().includes(q));
}

/* 一个「可手打 + 点箭头看全量」的格式下拉。监视表单里两处用它：
   统一的「统一转成」和每条分类型规则的目标列——逻辑只写一份。 */
function makeTargetCombo(input, toggle, menu) {
  if (!input || !toggle || !menu) return null;
  // renderWatch 会被轮询反复调用：事件只绑一次，否则一次点击会开合好几次
  if (input.dataset.comboReady === '1') return null;
  input.dataset.comboReady = '1';
  const host = menu.parentElement;   // 菜单打开时会临时挪到 body，关掉要放回原处
  const st = { active: 0, open: false, mode: 'all' };

  const paint = () => {
    const items = [...menu.querySelectorAll('.combo-item')];
    items.forEach((el, i) => el.classList.toggle('active', i === st.active));
    const active = items[st.active];
    if (active && active.scrollIntoView) active.scrollIntoView({ block: 'nearest' });
  };

  /* 菜单挂在 body 上按视口定位：皮肤给面板加的分层效果会让面板里的绝对定位元素
     被后面的行盖住，菜单看起来像被切断（字浮在菜单上面）。挪到 body 就没这问题。 */
  const place = () => {
    const r = input.getBoundingClientRect();
    const vw = document.documentElement.clientWidth;
    const vh = document.documentElement.clientHeight;
    const width = Math.max(180, Math.min(Math.max(r.width, 300), vw - 16));
    let left = r.left;
    if (left + width > vw - 8) left = Math.max(8, vw - 8 - width);
    const top = r.bottom + 4;
    menu.style.position = 'fixed';
    menu.style.width = width + 'px';
    menu.style.minWidth = '0';
    menu.style.left = left + 'px';
    menu.style.right = 'auto';
    menu.style.top = top + 'px';
    menu.style.maxHeight = Math.max(120, Math.min(234, vh - top - 8)) + 'px';
  };

  /* 原生 datalist 框里有值时就只剩匹配项：选过一次再想换格式，得先把输入清空。
     这里自己画菜单——点箭头永远给全量候选，打字才过滤。 */
  const open = (filter) => {
    // 一次只开一个：手里这个还没开时，先把别处开着的关掉
    if (comboOpenClose && comboOpenClose !== close) comboOpenClose();
    const rows = watchTargetRows(filter);
    menu.innerHTML = rows.length
      ? rows.map(o => `<div class="combo-item" role="option" data-value="${escapeHtml(o.value)}">`
          + `<span class="ext">${escapeHtml(o.label)}</span>`
          + (o.desc ? `<span class="desc">${escapeHtml(o.desc)}</span>` : '')
          + '</div>').join('')
      : `<div class="combo-empty">${escapeHtml(t('watch.targetNoMatch'))}</div>`;
    if (menu.parentElement !== document.body) document.body.appendChild(menu);
    menu.hidden = false;
    st.open = true;
    // all = 全量候选（点箭头/刚聚焦来的），filter = 打字过滤后的
    st.mode = filter ? 'filter' : 'all';
    input.setAttribute('aria-expanded', 'true');
    place();
    comboOpenClose = close;
    // 当前值在候选里就把高亮落在它上面，不在就落到第一项
    const current = input.value.trim().toLowerCase();
    const hit = rows.findIndex(o => o.value.toLowerCase() === current);
    st.active = hit >= 0 ? hit : 0;
    paint();
  };

  const close = () => {
    menu.hidden = true;
    st.open = false;
    input.setAttribute('aria-expanded', 'false');
    if (comboOpenClose === close) comboOpenClose = null;
    if (host && menu.parentElement !== host) host.appendChild(menu);
  };

  const pick = (value) => {
    input.value = String(value || '');
    // 用 change 而不是 input：input 事件会让上面那条「打字就过滤」的监听把菜单又打开
    input.dispatchEvent(new Event('change', { bubbles: true }));
    close();
    if (input.isConnected) input.focus();
  };

  // 点箭头：正在过滤就切回全量（「选过一次就换不了」的出口），已经是全量才收起
  toggle.addEventListener('click', (ev) => {
    ev.preventDefault();
    if (st.open && st.mode === 'all') { close(); return; }
    open('');
    input.focus();
  });
  input.addEventListener('focus', () => {
    if (!st.open) open('');
  });
  input.addEventListener('click', () => {
    if (!st.open) open('');
  });
  input.addEventListener('input', () => open(input.value));
  input.addEventListener('keydown', (ev) => {
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
      if (!st.open) { open(''); return; }
      ev.preventDefault();
      const rows = watchTargetRows(input.value);
      if (!rows.length) return;
      const step = ev.key === 'ArrowDown' ? 1 : -1;
      st.active = (st.active + step + rows.length) % rows.length;
      paint();
      return;
    }
    if (ev.key === 'Enter') {
      if (!st.open) return;
      const row = watchTargetRows(input.value)[st.active];
      if (row) { ev.preventDefault(); pick(row.value); }
      return;
    }
    if (ev.key === 'Escape') close();
  });
  // 用 mousedown：blur 会先跑，click 到不了菜单里的项
  menu.addEventListener('mousedown', (ev) => {
    const item = ev.target.closest('.combo-item');
    if (!item) return;
    ev.preventDefault();
    pick(item.dataset.value);
  });
  document.addEventListener('mousedown', (ev) => {
    if (!st.open) return;
    // 菜单此刻挂在 body 上，不再在自己那一格里
    if (host && host.contains(ev.target)) return;
    if (menu.contains(ev.target)) return;
    close();
  });
  // 页面一滚菜单就跟丢了位置：直接收起，比让它飘在错地方好
  window.addEventListener('scroll', (ev) => {
    if (st.open && ev.target !== menu) close();
  }, true);
  window.addEventListener('resize', () => {
    if (st.open) close();
  });
  return { open, close, pick };
}

/* 同一时间只允许一个格式菜单开着 */
let comboOpenClose = null;

function initWatchTargetCombo() {
  makeTargetCombo($('watchTarget'), $('watchTargetToggle'), $('watchTargetMenu'));
}

/* 分类型规则：一行一条「源类型 → 目标类型」。
   以前让用户照着 placeholder 手写 `png=webp, docx=pdf`，打错一个括号就静默不生效；
   现在每行两个框、一个删除，最后拼成后端认的那串交给 rules 字段。 */
function ruleRow(from, to) {
  const row = document.createElement('div');
  row.className = 'rule-row';

  const fromEl = document.createElement('input');
  fromEl.className = 'text-input rule-from';
  fromEl.maxLength = 8;
  fromEl.autocomplete = 'off';
  fromEl.spellcheck = false;
  fromEl.value = String(from || '');
  fromEl.placeholder = t('watch.rulesFrom');
  fromEl.setAttribute('data-i18n-placeholder', 'watch.rulesFrom');
  fromEl.setAttribute('aria-label', t('watch.rulesFrom'));
  fromEl.setAttribute('data-i18n-aria-label', 'watch.rulesFrom');

  const arrow = document.createElement('span');
  arrow.className = 'rule-arrow';
  arrow.setAttribute('aria-hidden', 'true');
  arrow.textContent = '→';

  const combo = document.createElement('div');
  combo.className = 'combo rule-to-combo';
  const toEl = document.createElement('input');
  toEl.className = 'text-input rule-to';
  toEl.maxLength = 16;
  toEl.autocomplete = 'off';
  toEl.spellcheck = false;
  toEl.value = String(to || '');
  toEl.placeholder = t('watch.rulesTo');
  toEl.setAttribute('data-i18n-placeholder', 'watch.rulesTo');
  toEl.setAttribute('aria-label', t('watch.rulesTo'));
  toEl.setAttribute('data-i18n-aria-label', 'watch.rulesTo');
  toEl.setAttribute('role', 'combobox');
  toEl.setAttribute('aria-expanded', 'false');
  toEl.setAttribute('aria-autocomplete', 'list');
  const toggle = document.createElement('button');
  toggle.className = 'combo-btn';
  toggle.type = 'button';
  toggle.textContent = '▾';
  toggle.setAttribute('aria-label', t('watch.targetPick'));
  toggle.setAttribute('data-i18n-aria-label', 'watch.targetPick');
  const menu = document.createElement('div');
  menu.className = 'combo-menu';
  menu.setAttribute('role', 'listbox');
  menu.hidden = true;
  combo.append(toEl, toggle, menu);

  const del = document.createElement('button');
  del.className = 'rule-del';
  del.type = 'button';
  del.textContent = '×';
  del.setAttribute('aria-label', t('watch.rulesRemove'));
  del.setAttribute('data-i18n-aria-label', 'watch.rulesRemove');

  row.append(fromEl, arrow, combo, del);
  makeTargetCombo(toEl, toggle, menu);
  fromEl.addEventListener('input', syncWatchRules);
  toEl.addEventListener('change', syncWatchRules);
  del.addEventListener('click', () => {
    row.remove();
    ensureRuleRows();   // 删到一条不剩时补一个空行，否则这块没法再填
    syncWatchRules();
  });
  return row;
}

function ensureRuleRows() {
  const host = $('watchRulesRows');
  if (host && !host.querySelector('.rule-row')) host.appendChild(ruleRow('', ''));
}

function addRuleRow(from, to, focus) {
  const host = $('watchRulesRows');
  if (!host) return null;
  const row = ruleRow(from, to);
  host.appendChild(row);
  syncWatchRules();
  if (focus) row.querySelector('.rule-from').focus();
  return row;
}

/* 行 → 后端认的 "a=b, c=d"。空行、只填一半的行都跳过；
   同一个源类型写了多条时只认第一条（后写的不该悄悄覆盖前面的）。 */
function watchRulesText() {
  const host = $('watchRulesRows');
  if (!host) return '';
  const seen = new Set();
  const parts = [];
  [...host.querySelectorAll('.rule-row')].forEach((row) => {
    const from = row.querySelector('.rule-from').value.trim()
      .replace(/^\./, '').toLowerCase();
    const to = row.querySelector('.rule-to').value.trim()
      .replace(/^\./, '').toLowerCase();
    if (!from || !to || seen.has(from)) return;
    seen.add(from);
    parts.push(`${from}=${to}`);
  });
  return parts.join(', ');
}

function syncWatchRules() {
  const field = $('watchRules');
  if (field) field.value = watchRulesText();
}

function initWatchRulesEditor() {
  const host = $('watchRulesRows');
  const add = $('watchRulesAdd');
  if (!host || !add) return;
  // renderWatch 会被轮询反复调用：只绑一次，否则点一下「加一条」会冒出好几行
  if (host.dataset.rulesReady !== '1') {
    host.dataset.rulesReady = '1';
    add.addEventListener('click', () => addRuleRow('', '', true));
  }
  ensureRuleRows();
  syncWatchRules();
}

/* 监视项里写的目标可能不是格式（auto），显示时换成一句话 */
function watchTargetText(value) {
  const ext = String(value || '').toLowerCase();
  if (!ext) return t('watch.sameDir');
  return ext === 'auto' ? t('ui.target.auto') : ext;
}

function watchPresetLabel(p) {
  // 「名字 · q88 · webp」：只写名字分不清参数，写太多又挤成一行看不懂
  const bits = [p.name];
  if (Number.isFinite(Number(p.quality))) bits.push(`q${num(p.quality)}`);
  if (p.target) bits.push(String(p.target));
  return bits.join(' · ');
}

function fillWatchPresetOptions(presets) {
  const sel = $('watchPreset');
  if (!sel) return;
  const keep = sel.value;
  const rows = Array.isArray(presets) ? presets.filter(p => p && p.name) : [];
  // 内置档永远在最上面：新机器一个预设都没存过，只给「默认参数」等于没得选
  const builtin = WATCH_BUILTIN_PRESETS
    .map(b => `<option value="builtin:${b.key}">${escapeHtml(watchBuiltinLabel(b))}</option>`)
    .join('');
  const mine = rows
    .map(p => `<option value="${escapeHtml(p.name)}">${escapeHtml(watchPresetLabel(p))}</option>`)
    .join('');
  sel.innerHTML = `<option value="">${escapeHtml(t('watch.presetNone'))}</option>`
    + `<optgroup label="${escapeHtml(t('watch.presetGroupBuiltin'))}">${builtin}</optgroup>`
    + (rows.length
        ? `<optgroup label="${escapeHtml(t('watch.presetGroupMine'))}">${mine}</optgroup>`
        : '');
  // 轮询会反复重填：用户刚选的那一项要留在原位，不能被刷回默认
  if (keep) sel.value = keep;
  if (sel.value !== keep) sel.value = '';
}

/* 列表里显示「套「内置：均衡」」而不是「套「builtin:balanced」」 */
function watchPresetText(name) {
  const text = String(name || '');
  if (!text) return '';
  if (text.startsWith('builtin:')) {
    const entry = WATCH_BUILTIN_PRESETS.find(b => b.key === text.slice(8));
    if (entry) return t('watch.presetTag', { name: watchBuiltinLabel(entry) });
  }
  return t('watch.presetTag', { name: text });
}

async function fetchPresetsForWatch() {
  try {
    const res = await fetch('/api/presets');
    if (!res.ok) return null;
    const data = await res.json();
    return data.presets || [];
  } catch (err) {
    return null;
  }
}

function watchEventText(e) {
  const name = e.source || '';
  switch (e.kind) {
    case 'done': return t('watch.evDone', { name });
    case 'retry': return t('watch.evRetry', { name, delay: num(e.delay || 0) });
    case 'giveup': return t('watch.evGiveup', { name });
    case 'skip': return t('watch.evSkip', {
      name,
      reason: t(e.message === 'unsupported' ? 'watch.skipUnsupported'
        : e.message === 'no_auto_rule' ? 'watch.skipNoAutoRule'
        : 'watch.skipNoRule'),
    });
    case 'start': return t('watch.evStart', { count: num(e.message || 0) });
    case 'stop': return t('watch.evStop');
    case 'error':
      if (e.message === 'preset_gone') {
        return t('watch.evPresetGone', { name });
      }
      return t('watch.evError', { detail: e.message || name });
    default: return t('watch.evError', { detail: e.message || name });
  }
}

function renderWatch(data) {
  if (!data) return;
  watchState = { items: data.items || [], running: !!data.running };
  const running = watchState.running;
  initWatchTargetCombo();
  initWatchRulesEditor();

  $('watchState').textContent = running
    ? t('watch.running', { count: num(watchState.items.length) })
    : t('watch.stopped');
  $('watchState').classList.toggle('on', running);
  const toggle = $('watchToggle');
  toggle.textContent = running ? t('watch.stop') : t('watch.start');
  toggle.dataset.i18n = running ? 'watch.stop' : 'watch.start';
  toggle.classList.toggle('ghost-btn', running);
  toggle.classList.toggle('primary-btn', !running);
  toggle.disabled = false;

  const box = $('watchList');
  if (!watchState.items.length) {
    box.innerHTML = `<p class="hint">${t('watch.none')}</p>`;
  } else {
    box.innerHTML = '';
    watchState.items.forEach((item, index) => {
      const row = document.createElement('div');
      row.className = 'watch-row';
      const rules = Object.entries(item.rules || {})
        .map(([src, dst]) => `${src}→${watchTargetText(dst)}`).join(', ');
      const meta = [
        item.target ? `${t('watch.to')} ${watchTargetText(item.target)}` : '',
        rules,
        item.preset ? watchPresetText(item.preset) : '',
        item.output ? `${t('watch.out')} ${item.output}` : t('watch.sameDir'),
        item.recursive ? '' : t('watch.topOnly'),
      ].filter(Boolean).join(' · ');
      row.innerHTML = `
        <div class="watch-root">${escapeHtml(item.root)}</div>
        <div class="watch-meta">${escapeHtml(meta)}</div>
        <div class="preset-actions">
          <button class="link-btn delete">${t('presets.delete')}</button>
        </div>
      `;
      row.querySelector('.delete').addEventListener('click', async () => {
        const items = watchState.items.filter((_, i) => i !== index);
        await saveWatch(items, $('watchAutoStart').checked);
      });
      box.appendChild(row);
    });
  }

  const stats = data.stats || {};
  const statText = (stats.processed || stats.failed || stats.skipped)
    ? t('watch.stats', {
        done: num(stats.processed || 0),
        failed: num(stats.failed || 0),
        skipped: num(stats.skipped || 0),
      }) : '';
  $('watchStats').textContent = statText;

  const events = (data.events || []).slice().reverse();
  const list = $('watchEvents');
  list.innerHTML = '';
  $('watchEmpty').hidden = events.length > 0;
  for (const e of events) {
    const li = document.createElement('li');
    li.className = `watch-event ${e.kind}`;
    const when = new Date((e.ts || 0) * 1000);
    const clock = `${String(when.getHours()).padStart(2, '0')}:${String(when.getMinutes()).padStart(2, '0')}:${String(when.getSeconds()).padStart(2, '0')}`;
    li.innerHTML = `<span class="watch-time">${clock}</span>
      <span class="watch-text">${escapeHtml(watchEventText(e))}</span>
      ${e.output ? `<span class="watch-out" title="${escapeHtml(e.output)}">${escapeHtml(String(e.output).split(/[\\/]/).pop())}</span>` : ''}`;
    list.appendChild(li);
  }

  $('watchAutoStart').checked = !!data.auto_start;
  // 只在运行中轮询：停着的时候没必要每 3 秒问一次
  if (running) startWatchPoll(); else stopWatchPoll();
}

async function fetchWatch() {
  try {
    const res = await fetch('/api/watch');
    if (!res.ok) return null;
    return await res.json();
  } catch (err) {
    return null;
  }
}

async function loadWatch() {
  const [data, presets] = await Promise.all([fetchWatch(), fetchPresetsForWatch()]);
  if (presets) fillWatchPresetOptions(presets);
  if (data) renderWatch(data);
}

function startWatchPoll() {
  if (watchTimer) return;
  watchTimer = setInterval(loadWatch, 3000);
}

function stopWatchPoll() {
  if (!watchTimer) return;
  clearInterval(watchTimer);
  watchTimer = null;
}

async function saveWatch(items, autoStart) {
  try {
    const res = await fetch('/api/watch/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items, auto_start: !!autoStart }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(data.error || t('common.error'));
      return null;
    }
    renderWatch(data);
    return data;
  } catch (err) {
    showToast(`${t('common.error')}${t('common.sep')}${err.message}`);
    return null;
  }
}

$('watchAddBtn').addEventListener('click', async () => {
  const root = $('watchRoot').value.trim();
  if (!root) {
    showToast(t('watch.needRoot'));
    $('watchRoot').focus();
    return;
  }
  const target = $('watchTarget').value.trim().replace(/^\./, '').toLowerCase();
  const rules = watchRulesText();
  if (!target && !rules) {
    showToast(t('watch.needTarget'));
    $('watchTarget').focus();
    return;
  }
  const btn = $('watchAddBtn');
  btn.disabled = true;
  const items = watchState.items.concat([{
    root,
    target,
    rules,
    preset: $('watchPreset') ? $('watchPreset').value : '',
    output: $('watchOutput').value.trim(),
    recursive: $('watchRecursive').checked,
    flatten: $('watchFlatten').checked,
  }]);
  const saved = await saveWatch(items, $('watchAutoStart').checked);
  btn.disabled = false;
  if (!saved) return;
  // 加完清掉目录和目标，规则与输出留着：多半要连着加同一套配置的另一个目录
  $('watchRoot').value = '';
  $('watchTarget').value = '';
  showToast(t('watch.added'));
});

$('watchToggle').addEventListener('click', async () => {
  const btn = $('watchToggle');
  btn.disabled = true;
  const running = watchState.running;
  try {
    const res = await fetch(running ? '/api/watch/stop' : '/api/watch/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(data.error || t('common.error'));
      btn.disabled = false;
      return;
    }
    renderWatch(data);
    showToast(running ? t('watch.stoppedToast') : t('watch.startedToast'));
  } catch (err) {
    showToast(`${t('common.error')}${t('common.sep')}${err.message}`);
    btn.disabled = false;
  }
});

$('watchRefresh').addEventListener('click', loadWatch);

$('watchAutoStart').addEventListener('change', async () => {
  await saveWatch(watchState.items, $('watchAutoStart').checked);
});

$('watchPickDir').addEventListener('click', async () => {
  const btn = $('watchPickDir');
  btn.disabled = true;
  try {
    const title = encodeURIComponent(t('watch.pickDirTitle'));
    const res = await fetch(`/api/settings/pick-dir?title=${title}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      // 没有图形环境时退回手填，别把整页卡住
      showToast(data.error || t('common.error'));
      return;
    }
    if (data.path) $('watchRoot').value = data.path;
  } catch (err) {
    showToast(`${t('common.error')}${t('common.sep')}${err.message}`);
  } finally {
    btn.disabled = false;
  }
});

/* ---------- 设置 ---------- */
let enginePoll = null;
let enginePendingRetry = 0;

function renderEngines(engines, pending, error) {
  const list = $('engineList');
  list.innerHTML = '';
  if (pending === true) {
    // 后端不在请求里探引擎（冷探测 3.0 秒），这次先给一张「正在探测」的行，
    // 探完自己回来问。徽章这轮不动，免得把「还没数完」显示成「全部就绪」。
    const row = document.createElement('div');
    row.className = 'engine-row';
    row.innerHTML = `
      <span class="dot amber"></span>
      <span class="engine-name">${escapeHtml(t('settings.engineProbing'))}</span>
      <span class="engine-state"></span>
      <span class="engine-path">${escapeHtml(t('settings.engineProbingHint'))}</span>
    `;
    list.appendChild(row);
    scheduleEngineRetry();
    // 别在这里把 engineJumpPending 用掉：这一行只是一张占位，真正的高度要等
    // 真实行画出后才有。占位时就居中，跳过去只能滚一小截（手机侧实测只滚了 65px），
    // 用户依旧看不见引擎列表。留给下面那次带真数据的渲染去定位。
    return;
  }
  // 一份结论都没探出来、后台又报了异常：不能留着「正在探测」永远转。
  // 如实写原因，并给一个重试按钮（重试真去作废缓存、重踢一次探测）。
  if (error) {
    enginePendingRetry = 0;
    const row = document.createElement('div');
    row.className = 'engine-row';
    row.innerHTML = `
      <span class="dot red"></span>
      <span class="engine-name">${escapeHtml(t('settings.engineProbeFailed'))}</span>
      <span class="engine-state"></span>
      <span class="engine-path" title="${escapeHtml(error)}">${escapeHtml(error)}</span>
    `;
    const btn = engineRetryNode();
    row.appendChild(btn);
    list.appendChild(row);
    return;
  }
  const anyBroken = (engines || []).some(e => e.probe_failed);
  // 有引擎探不出来时别把自问次数清零：用户刚修好安装的那一刻，列表不该停在
  // 红色上等人来点，自己回来问几轮就该变绿。
  if (!anyBroken) enginePendingRetry = 0;
  (engines || []).forEach(e => {
    const busy = ['downloading', 'verifying', 'extracting'].includes(e.state);
    const failed = e.state === 'failed';
    const row = document.createElement('div');
    row.className = 'engine-row';
    let stateText = e.ready ? t('settings.ready')
      : t(e.optional ? 'settings.optional' : 'settings.missing');
    if (busy) stateText = `${num(e.progress || 0)}%`;
    else if (failed) stateText = t(e.probe_failed ? 'settings.engineProbeFailed' : 'settings.installFailed');
    const detail = busy || failed ? (e.message || '') : (e.path || e.message || '—');
    const displayName = t(`engine.name.${e.id}`, null, e.name);
    const dotClass = e.ready ? 'teal' : (busy ? 'amber' : (e.optional ? 'amber' : 'red'));
    row.innerHTML = `
      <span class="dot ${dotClass}"></span>
      <span class="engine-name">${escapeHtml(displayName)}</span>
      <span class="engine-state">${escapeHtml(stateText)}</span>
      <span class="engine-path" title="${escapeHtml(detail)}">${escapeHtml(detail)}</span>
    `;
    if (e.installable && !e.ready && !busy) {
      const btn = document.createElement('button');
      btn.className = 'link-btn engine-install';
      // 失败过就不是「装」而是「重试」：文案得跟着状态走，不然读起来像第一次装
      btn.textContent = t(failed ? 'settings.installRetry' : 'settings.install');
      btn.dataset.engineInstall = e.id || '';
      row.appendChild(btn);
    } else if (e.ready && e.source === 'bundled' && !busy) {
      // 只有「我们自己下载解出来那份」才给卸载：系统装的、pip 装的不归我们删
      const btn = document.createElement('button');
      btn.className = 'link-btn engine-remove';
      btn.textContent = t('settings.uninstall');
      btn.title = t('settings.uninstallHint', { path: e.path || '' });
      // 动作不绑在按钮上：这行会被懒加载与探测轮询反复重画，绑在节点上的监听器跟着
      // 旧节点一起没了（真机实测「按钮画出来了、点了没反应」）。改成留 data 标记 +
      // 文档级委托，重画多少次都接得住。
      btn.dataset.engineId = e.id || '';
      btn.dataset.engineName = displayName;
      btn.dataset.enginePath = e.path || '';
      row.appendChild(btn);
    } else if (e.probe_failed) {
      // 坏安装/缺 DLL 这种「探不出来」：装好之后点一下就能变绿，不必整页刷新。
      row.appendChild(engineRetryNode());
    }
    list.appendChild(row);
  });
  const required = (engines || []).filter(e => !e.optional);
  syncEngineBadge(required.every(e => e.ready));
  if (anyBroken) scheduleEngineRetry();
  // 从顶栏徽章跳过来的：列表这回有内容了，按真高度再摆一次，别停在半截
  if (engineJumpPending) {
    engineJumpPending = false;
    settleEngines();
  }
}

/* 顶栏那块徽章的文案、圆点、以及「缺引擎时才显得能点」只写这一处。
   启动时是按 /api/settings 算的，设置页里是按渲染好的列表算的，两处都走这里，
   以前各写一半，箭头与手型就在首屏那条路上漏掉了。 */
function syncEngineBadge(allReady) {
  const text = $('engineText');
  if (text) {
    text.textContent = allReady ? t('engine.ready') : t('engine.partial');
    text.dataset.i18n = allReady ? 'engine.ready' : 'engine.partial';
  }
  const dot = $('engineDot');
  if (dot) dot.className = `dot ${allReady ? 'teal' : 'amber'}`;
  const badge = $('engineBadge');
  if (badge) badge.dataset.missing = allReady ? '0' : '1';
}

/* 引擎行上的两个动作（下载安装 / 卸载 / 重新探测）走文档级委托。
   引擎行是懒加载 + 探测轮询反复重画出来的，每画一次都新建按钮节点；委托挂在
   document 上一次就够，省掉逐次绑定的开销，也不会因为行被重画而丢掉动作。 */
document.addEventListener('click', (ev) => {
  const node = ev.target instanceof Element ? ev.target : null;
  if (!node) return;
  const install = node.closest('.engine-install');
  if (install && !install.disabled) {
    installEngine(install.dataset.engineInstall || '', install);
    return;
  }
  const remove = node.closest('.engine-remove');
  if (remove && !remove.disabled) {
    uninstallEngine({ id: remove.dataset.engineId || '',
                      name: remove.dataset.engineName || '',
                      path: remove.dataset.enginePath || '' }, remove);
    return;
  }
  const retry = node.closest('.engine-retry');
  if (retry && !retry.disabled) refreshEngineProbe(retry);
});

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

/* 卸载：LibreOffice 一份就 1.6 GB，点一下就得先问清楚删的是什么、多大。
   后端只删 tools/<引擎名> 那一层，删完回报腾出多少；结果照实说，不美化。 */
async function uninstallEngine(engine, btn) {
  const name = t(`engine.name.${engine.id}`, null, engine.name);
  const ask = t('settings.uninstallConfirm', { name, path: engine.path || '' });
  if (!window.confirm(ask)) return;
  btn.disabled = true;
  btn.textContent = t('settings.uninstalling');
  try {
    const res = await fetch(`/api/engines/uninstall?id=${encodeURIComponent(engine.id || '')}`, { method: 'POST' });
    if (!res.ok) throw new Error('uninstall request failed');
    const data = await res.json();
    if (data && data.removed) {
      showToast(t('settings.uninstalled', { name, mb: num(Math.round(data.freed_mb || 0)) }));
    } else if (data && data.reason === 'absent') {
      showToast(t('settings.uninstallAbsent', { name }));
    } else {
      showToast(t('settings.uninstallRefused', { detail: (data && data.detail) || (data && data.reason) || '' }));
    }
    await loadSettings();
  } catch (err) {
    btn.disabled = false;
    btn.textContent = t('settings.uninstall');
  }
}

function scheduleEngineRetry() {
  // 冷环境里引擎预热要十几秒（挨个起 soffice / ffmpeg 探版本），所以别问两次就放弃：
  // 最多 12 次，间隔先密后疏，累计约 17 秒，探完那一次就把这行换掉。
  if (enginePendingRetry >= 12) return;
  enginePendingRetry += 1;
  const delay = Math.min(600 * enginePendingRetry, 1500);
  setTimeout(async () => {
    try {
      const res = await fetch('/api/settings');
      if (!res.ok) return;
      const s = await res.json();
      if (s && s.engines) {
        state.settings = { ...(state.settings || {}), ...s };
        renderEngines(s.engines, s.engines_pending === true, s.engines_error || '');
      }
    } catch (err) {
      scheduleEngineRetry();
    }
  }, delay);
}

async function refreshEngineProbe(btn) {
  btn.disabled = true;
  btn.textContent = t('settings.engineProbeRetrying');
  try {
    const res = await fetch('/api/engines/refresh', { method: 'POST' });
    if (!res.ok) throw new Error('refresh request failed');
    const s = await res.json().catch(() => null);
    if (s && Array.isArray(s.engines)) {
      state.settings = { ...(state.settings || {}), engines: s.engines,
        engines_pending: s.pending === true, engines_error: s.engines_error || '' };
      renderEngines(s.engines, s.pending === true, s.engines_error || '');
    } else {
      await loadSettings();
    }
  } catch (err) {
    btn.disabled = false;
    btn.textContent = t('settings.engineProbeRetry');
  }
}

function startEnginePolling() {
  if (enginePoll) clearInterval(enginePoll);
  enginePoll = setInterval(async () => {
    try {
      const s = await fetch('/api/settings').then(r => r.json());
      renderEngines(s.engines || [], s.engines_pending === true, s.engines_error || '');
      const busy = (s.engines || []).some(e =>
        ['downloading', 'verifying', 'extracting'].includes(e.state));
      if (!busy) {
        clearInterval(enginePoll);
        enginePoll = null;
      }
    } catch (err) { /* 下次轮询再试 */ }
  }, 1500);
}

/* 同时转几个文件：只开放单文件池（图片/文本/表格…）。
   音视频固定 2、Office 文档固定 1，这两个不放进下拉，调了也只会在锁前排队。 */
function renderFilesWorkers(s) {
  const select = $('filesWorkersSelect');
  if (!select || !s) return;
  const max = Math.max(2, Number(s.files_workers_max) || 16);
  const current = Math.max(1, Number(s.files_workers) || 1);
  const steps = [1, 2, 3, 4, 6, 8, 12, 16].filter(n => n <= max);
  if (!steps.includes(current)) steps.push(current);
  steps.sort((a, b) => a - b);
  select.innerHTML = steps
    .map(n => `<option value="${n}">${t('settings.perfOption', { n: num(n) })}</option>`)
    .join('');
  select.value = String(current);
  if ($('filesWorkersHint')) {
    $('filesWorkersHint').textContent = t('settings.perfHint', {
      def: num(s.files_workers_default || current),
    });
  }
}

// 重试缓存的体量在后端后台算（递归走目录可能上秒），这里隔一会儿回头问一次，
// 问到不再是 stale 为止；条数不用等，第一次渲染就显示出来了。
let retrySizingRetry = 0;

function pollRetrySizing() {
  if (retrySizingRetry >= 5) return;
  retrySizingRetry += 1;
  setTimeout(async () => {
    try {
      const res = await fetch('/api/settings');
      if (!res.ok) return;
      const s = await res.json();
      if (s && s.retry_cache) {
        state.settings = { ...(state.settings || {}), ...s };
        renderHousekeeping({ ...(s.housekeeping || {}), history_limit: s.history_limit });
      }
    } catch (err) {
      pollRetrySizing();
    }
  }, 900 * retrySizingRetry);
}

// 缓存体量要递归走目录，后端不再让请求等它（等过一次 20 秒，设置页打不开）。
// 所以这里可能先拿到 pending：显示「统计中」，然后自己隔一会儿再问，问到为止。
let housekeepingRetry = 0;

/* 缓存体量是后台线程递归走目录算的，本机 1.1 GB 要 40 秒。这里退避着问，
   覆盖到 70 秒左右（1+2+…+8+8+8+8+8 秒），问够了就停手，不再骚扰接口。 */
function scheduleHousekeepingRetry() {
  if (housekeepingRetry >= 12) return;
  housekeepingRetry += 1;
  setTimeout(async () => {
    try {
      const res = await fetch('/api/settings');
      if (!res.ok) return;
      const s = await res.json();
      if (s && s.housekeeping) {
        state.settings = { ...(state.settings || {}), ...s };
        renderHousekeeping({ ...s.housekeeping, history_limit: s.history_limit });
      }
    } catch (err) {
      scheduleHousekeepingRetry();
    }
  }, Math.min(1000 * housekeepingRetry, 8000));
}

function renderHousekeeping(info) {
  const pending = info.pending === true;
  if ($('historyUsage')) {
    $('historyUsage').textContent = pending
      ? t('settings.housekeepingPending')
      : t('settings.historyRows', {
        rows: num(info.history_rows || 0),
        size: info.history_size || '0 B',
      });
  }
  // 缓存体量单独一面：它要递归走目录（本机 1.1 GB 要 40 秒），先回「统计中」，
  // 后台算完再刷一次。历史行数是毫秒级的，不该陪着一起等。
  const cachesPending = info.caches_pending === true;
  if ($('cacheUsage')) {
    $('cacheUsage').textContent = (pending || cachesPending)
      ? t('settings.housekeepingPending')
      : t('settings.cacheUsage', { size: info.cache_size || '0 B' });
  }
  // 失败任务的重试副本：有多少条就露一行 + 一个只清这一块的按钮。
  // 没有失败任务时整行藏起来，不留「0 条」这种没信息量的字。
  if ($('retryUsage')) {
    // 重试缓存不走 60 秒的体量缓存（后端单独给 retry_cache），刚失败也能立刻看到
    const retry = info.retry || (state.settings && state.settings.retry_cache) || null;
    const rows = retry ? Number(retry.count || 0) : 0;
    $('retryUsage').hidden = !rows;
    if (rows) {
      // 体量是后台算的（递归走目录），没量过先写「统计中」，量过就一直显示数字，
      // 只是到点会悄悄重算（stale）——别让这一行每半分钟闪回「统计中」。
      const size = retry.size || t('settings.retryCacheSizing');
      $('retryUsage').textContent = t('settings.retryCacheUsage', {
        count: num(rows), size,
      });
      if (retry.stale && !retry.size) pollRetrySizing();
    }
    if ($('clearRetryCacheBtn')) $('clearRetryCacheBtn').hidden = !rows || isLanView();
  }
  // 手机/局域网页清不了（POST /api/settings/clear-retry-cache 不在白名单里）：
  // 不给按钮，改一句「到电脑上清」，别让人点了没反应。没失败任务时这句也照旧说明用途。
  if ($('retryCacheHint')) {
    $('retryCacheHint').textContent = isLanView()
      ? t('settings.retryCachePc')
      : t('settings.retryCacheHint');
  }
  if (pending || cachesPending) scheduleHousekeepingRetry();
  else housekeepingRetry = 0;
  if ($('historyLimitSelect') && info.history_limit) {
    const value = String(info.history_limit);
    const select = $('historyLimitSelect');
    if (![...select.options].some(opt => opt.value === value)) {
      const opt = document.createElement('option');
      opt.value = value;
      opt.textContent = value;
      select.appendChild(opt);
    }
    select.value = value;
  }
}

// 桌面提醒：托盘与完成通知只有桌面壳里有。浏览器打开时整块隐藏，
// 不留「点了没反应」的空开关；桌面壳里 pystray 缺失时也禁用并说明原因。
function renderDesktopAlerts(s) {
  const block = $('desktopAlerts');
  if (!block) return;
  block.hidden = !s.desktop_shell;
  if (!s.desktop_shell) return;
  const ready = s.tray_available === true;
  const notify = $('notifyToggle');
  const tray = $('trayToggle');
  if (notify) {
    notify.checked = s.notify_done !== false;
    notify.disabled = !ready;
  }
  if (tray) {
    tray.checked = s.close_to_tray !== false;
    tray.disabled = !ready;
  }
  const hint = $('trayHint');
  if (hint) hint.textContent = t(ready ? 'settings.trayHint' : 'settings.trayMissing');
}

async function loadSettings() {  try {
    const res = await fetch('/api/settings');
    state.settings = await res.json();
    const s = state.settings;
    $('outputDir').value = s.output_dir || '';
    state.outputDir = s.output_dir || s.default_output_dir || '';
    // 提示写清「当前生效在哪」+「默认在哪」，自定义目录时额外点出来
    $('outputHint').textContent = [
      `${t('settings.outputHint')}${s.default_output_dir}`,
      s.output_dir_custom ? `　${s.output_dir_exists === false ? '⚠ ' : ''}${s.output_dir}` : '',
    ].join('');
    const activeLanguage = window.OmniI18n?.auto
      ? 'auto'
      : (window.OmniI18n?.code || s.language || s.default_language || 'zh-CN');
    $('languageSelect').value = activeLanguage;
    $('limitHint').textContent = t('settings.limitValue', { mb: s.limits.max_upload_mb });
    // 输出规则 / 抽检开关 / 历史与缓存（1.64.0）
    if ($('subdirsSelect')) $('subdirsSelect').value = s.output_subdirs || 'none';
    if ($('conflictSelect')) $('conflictSelect').value = s.conflict || 'rename';
    if ($('verifyToggle')) $('verifyToggle').checked = s.verify_output !== false;
    renderFilesWorkers(s);
    renderDesktopAlerts(s);
    renderHousekeeping({ ...(s.housekeeping || {}), history_limit: s.history_limit });
    $('updateVersion').textContent = t('settings.updateCurrentValue', { version: s.version || '—' });
    $('allowUnsigned').checked = !!s.allow_unsigned_updates;
    $('allowUnsignedHint').textContent = s.allow_unsigned_updates
      ? t('settings.allowUnsignedOn')
      : t('settings.allowUnsignedHint');
    $('localeCatalogUrl').value = s.locale_catalog_url || '';
    $('localeRequireSignature').checked = !!s.locale_require_signature;
    $('localeAutoUpdate').checked = !!s.locale_auto_update;
    state.localeCatalog = null;
    updateLocaleStoreHint();
    renderLocalePacks((s.locale_packs || []).map(item => ({
      ...item,
      installed: true,
      canUninstall: !!item.external,
      updateAvailable: false,
    })), false);
    if (!s.update_configured) {
      $('updateHint').textContent = t('settings.updateNotConfigured');
    }
    renderUpdateState(s);
    renderEngines(s.engines || [], s.engines_pending === true, s.engines_error || '');
    // 设置页每次进来都取一次最新快照：开关刚点完、刚重启，这里都要对上
    loadLan();
    if ((s.engines || []).some(e =>
      ['downloading', 'verifying', 'extracting'].includes(e.state))) {
      startEnginePolling();
    }
  } catch (err) {
    $('engineText').textContent = t('common.error');
  }
}

/* ---------- 语言包 ---------- */
function localeBadge(text, warn = false) {
  const badge = document.createElement('span');
  badge.className = warn ? 'locale-badge warn' : 'locale-badge';
  badge.textContent = text;
  return badge;
}

function renderLocalePacks(items, fromCatalog = true) {
  const list = $('localePackList');
  if (!list) return;
  state.localePackItems = items;
  state.localePackFromCatalog = fromCatalog;
  list.innerHTML = '';
  if (!items.length) {
    if (fromCatalog) {
      const p = document.createElement('p');
      p.className = 'hint';
      p.textContent = t('settings.localeCatalogEmpty');
      list.appendChild(p);
    }
    return;
  }
  for (const item of items) {
    const row = document.createElement('div');
    row.className = 'locale-row';

    const name = document.createElement('div');
    name.className = 'engine-name';
    name.textContent = item.nativeName || item.code;
    if (item.builtin) name.appendChild(localeBadge(t('settings.localeBuiltin')));
    if (item.external) name.appendChild(localeBadge(t('settings.localeInstalled')));
    if (item.updateAvailable) {
      name.appendChild(localeBadge(t('settings.localeUpdate')));
    }
    if (fromCatalog) {
      if (item.signed && item.keyTrusted) {
        name.appendChild(localeBadge(t('settings.localeSigned')));
      } else if (item.signed) {
        name.appendChild(localeBadge(t('settings.localeKeyUntrusted'), true));
      } else {
        name.appendChild(localeBadge(t('settings.localeUnsigned'), true));
      }
    }

    const meta = document.createElement('div');
    meta.className = 'locale-meta';
    const bits = [];
    if (item.version) bits.push(t('settings.localeVersion', { version: item.version }));
    if (item.currentVersion && item.currentVersion !== item.version) {
      bits.push(t('settings.localeCurrent', { version: item.currentVersion }));
    }
    meta.textContent = bits.join(' · ');

    const spacer = document.createElement('div');
    const actions = document.createElement('div');

    if (fromCatalog && (item.updateAvailable || !item.installed)) {
      const install = document.createElement('button');
      install.className = 'primary-btn';
      install.textContent = item.updateAvailable
        ? t('settings.localeUpdate') : t('settings.localeInstall');
      install.addEventListener('click', () => installLocalePack(item, install));
      actions.appendChild(install);
    }
    if (item.canUninstall) {
      const remove = document.createElement('button');
      remove.className = 'ghost-btn';
      remove.textContent = t('settings.localeRemove');
      remove.addEventListener('click', () => removeLocalePack(item, remove));
      actions.appendChild(remove);
    }
    row.append(name, meta, spacer, actions);
    list.appendChild(row);
  }
}

function updateLocaleStoreHint() {
  const hint = $('localeStoreHint');
  if (!hint) return;
  if (state.localeCatalog) {
    hint.textContent = `${t('settings.localeCatalogMeta', {
      count: (state.localeCatalog.locales || []).length,
    })} · ${t('settings.localeTrustedKeys', {
      count: (state.localeCatalog.trusted_keys || []).length,
    })}`;
    return;
  }
  hint.textContent = t('settings.localeTrustedKeys', {
    count: (state.settings?.locale_trusted_keys || []).length,
  });
}

async function loadLocaleCatalog(saveUrl = false) {
  const hint = $('localeStoreHint');
  const status = $('localeStoreStatus');
  const btn = $('localeCatalogBtn');
  const url = $('localeCatalogUrl').value.trim();
  if (saveUrl) {
    btn.disabled = true;
    btn.textContent = t('settings.localeCatalogChecking');
    try {
      const saved = await fetch('/api/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ locale_catalog_url: url }),
      });
      const savedData = await saved.json();
      if (!saved.ok) throw new Error(savedData.error || t('common.error'));
    } catch (err) {
      if (hint) hint.textContent = `${t('settings.localeCatalogError')}${t('common.sep')}${err.message}`;
      btn.disabled = false;
      btn.textContent = t('settings.localeCatalogCheck');
      return;
    }
  }
  try {
    const res = await fetch('/api/locales/catalog');
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || t('settings.localeCatalogError'));
    state.localeCatalog = data;
    updateLocaleStoreHint();
    if (status) status.textContent = '';
    $('localeRequireSignature').checked = !!data.require_signature;
    renderLocalePacks(data.locales || [], true);
  } catch (err) {
    state.localeCatalog = null;
    if (hint) hint.textContent = `${t('settings.localeCatalogError')}${t('common.sep')}${err.message}`;
    renderLocalePacks([], false);
  } finally {
    btn.disabled = false;
    btn.textContent = t('settings.localeCatalogCheck');
  }
}

async function installLocalePack(item, btn) {
  const status = $('localeStoreStatus');
  btn.disabled = true;
  btn.textContent = t('settings.localeInstalling');
  try {
    const res = await fetch('/api/locales/install', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code: item.code }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || t('common.error'));
    if (status) {
      status.textContent = t('settings.localeInstallDone', {
        name: item.nativeName || item.code,
      });
    }
    setTimeout(() => window.location.reload(), 900);
  } catch (err) {
    if (status) status.textContent = t('settings.localeUpdateFailed', { msg: err.message });
    btn.disabled = false;
    btn.textContent = item.updateAvailable
      ? t('settings.localeUpdate') : t('settings.localeInstall');
  }
}

async function removeLocalePack(item, btn) {
  const name = item.nativeName || item.code;
  if (!window.confirm(t('settings.localeRemoveConfirm', { name }))) return;
  const status = $('localeStoreStatus');
  btn.disabled = true;
  btn.textContent = t('settings.localeRemoving');
  try {
    const res = await fetch('/api/locales/uninstall', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code: item.code }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || t('common.error'));
    if (status) status.textContent = t('settings.localeRemoveDone', { name });
    setTimeout(() => window.location.reload(), 700);
  } catch (err) {
    if (status) status.textContent = t('settings.localeUpdateFailed', { msg: err.message });
    btn.disabled = false;
    btn.textContent = t('settings.localeRemove');
  }
}

async function updateLocalePacks() {
  const btn = $('localeUpdateBtn');
  const status = $('localeStoreStatus');
  btn.disabled = true;
  try {
    const res = await fetch('/api/locales/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dry_run: false }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || t('common.error'));
    if (status) {
      status.textContent = data.updated
        ? t('settings.localeUpdateDone', { count: data.updated })
        : t('settings.localeNoUpdate');
    }
    if (data.updated) setTimeout(() => window.location.reload(), 900);
  } catch (err) {
    if (status) status.textContent = t('settings.localeUpdateFailed', { msg: err.message });
  } finally {
    btn.disabled = false;
  }
}

async function saveLocaleToggle(patch) {
  try {
    const res = await fetch('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || t('common.error'));
  } catch (err) {
    $('localeStoreStatus').textContent =
      t('settings.localeUpdateFailed', { msg: err.message });
  }
}

$('localeCatalogBtn').addEventListener('click', () => loadLocaleCatalog(true));
$('localeUpdateBtn').addEventListener('click', updateLocalePacks);
$('localeRequireSignature').addEventListener('change', (event) => {
  saveLocaleToggle({ locale_require_signature: event.target.checked });
});
$('localeAutoUpdate').addEventListener('change', (event) => {
  saveLocaleToggle({ locale_auto_update: event.target.checked });
});

let updateAction = 'check';
let updateInfo = null;
let updateFile = null;
let updateAssets = [];   // check 返回的同平台全部包，[0] 是主下载
/* 页面带 ?platform=linux-x64 时，更新检查与下载都按这个平台走，
   这样在 Windows 上也能预览并取走 Linux 的 deb/AppImage。 */
const updatePlatform = (() => {
  try {
    return new URLSearchParams(window.location.search).get('platform') || '';
  } catch (err) {
    return '';
  }
})();

/* 跨平台预览（?platform=linux-x64）时说明：这些包装不到本机，别下错。 */
function renderUpdateForeign(data) {
  const box = $('updateForeign');
  if (!box) return;
  if (data && data.foreign) {
    box.textContent = t('settings.updateForeign')
      .replace('{platform}', data.platform || '')
      .replace('{local}', data.local_platform || '');
    box.hidden = false;
  } else {
    box.hidden = true;
    box.textContent = '';
  }
}

/* 同平台其它安装包（Linux 的 deb / tar.gz）：默认不下，点了才下载并给链接。
   下载接口会校验 SHA-256，链接只对校验过的文件有效。 */
function renderUpdateAssets() {
  const box = $('updateAssets');
  if (!box) return;
  box.textContent = '';
  const others = (updateAssets || []).slice(1);
  if (!others.length) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const label = document.createElement('div');
  label.className = 'hint';
  label.textContent = t('settings.updateOtherAssets');
  box.appendChild(label);
  others.forEach((asset) => {
    const sizeMb = window.OmniI18n
      ? num(asset.size / 1048576, { maximumFractionDigits: 1 })
      : (asset.size / 1048576).toFixed(1);
    const btn = document.createElement('button');
    btn.className = 'ghost-btn';
    btn.textContent = `${asset.name} · ${sizeMb} MB`;
    btn.addEventListener('click', async () => {
      const status = $('updateStatus');
      const label2 = btn.textContent;
      btn.disabled = true;
      btn.textContent = t('settings.updateDownloading');
      startDownloadPoll();
      try {
        const body = { asset: asset.name };
        if (updatePlatform) body.platform = updatePlatform;
        const res = await fetch('/api/update/download', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || t('settings.updateError'));
        const link = document.createElement('a');
        link.className = 'download-link';
        link.href = `/api/update/file?name=${encodeURIComponent(data.filename)}`;
        link.textContent = data.filename;
        btn.replaceWith(link);
      } catch (err) {
        btn.disabled = false;
        btn.textContent = label2;
        status.textContent = `${t('settings.updateError')}${t('common.sep')}${err.message}`;
      } finally {
        stopDownloadPoll();
      }
    });
    box.appendChild(btn);
  });
}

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
  const sizeMb = window.OmniI18n
    ? num(updateFile.size / 1048576, { maximumFractionDigits: 1 })
    : (updateFile.size / 1048576).toFixed(1);
  status.textContent = `${t('settings.updateDownloaded')} ${sizeMb} MB`;
  appendUpdateLink();
}

function updateText(key, vars) {
  let text = t(key);
  Object.keys(vars || {}).forEach((name) => {
    text = text.replace(`{${name}}`, vars[name]);
  });
  return text;
}

/* 上次升级的结果回执：只显示一次，点过「知道了」后端就不再返回 */
function renderUpdateReceipt(s) {
  const box = $('updateReceipt');
  if (!box) return;
  const receipt = (s && s.update_receipt) || {};
  if (!receipt.state) {
    box.hidden = true;
    return;
  }
  const failed = receipt.state === 'failed';
  box.hidden = false;
  box.classList.toggle('is-failed', failed);
  box.dataset.updatedAt = receipt.updated_at || '';
  $('updateReceiptTitle').textContent = t(failed
    ? 'settings.updateReceiptFailedTitle'
    : 'settings.updateReceiptInstalledTitle');
  if (failed) {
    const code = receipt.exit_code === undefined || receipt.exit_code === null
      ? '—'
      : (window.OmniI18n ? num(receipt.exit_code) : String(receipt.exit_code));
    $('updateReceiptBody').textContent = updateText(
      'settings.updateReceiptFailedBody',
      { message: receipt.message || '—', code },
    );
  } else {
    $('updateReceiptBody').textContent = updateText(
      'settings.updateReceiptInstalledBody',
      { version: receipt.version || '—', current: (s && s.version) || '—' },
    );
  }
  const details = [];
  if (receipt.installer) {
    details.push(updateText('settings.updateReceiptInstaller',
      { path: receipt.installer }));
  }
  if (receipt.log) {
    details.push(updateText('settings.updateReceiptLog', { path: receipt.log }));
  }
  const detailBox = $('updateReceiptDetail');
  detailBox.textContent = details.join(' · ');
  detailBox.hidden = details.length === 0;
}

async function ackUpdateReceipt() {
  const box = $('updateReceipt');
  if (!box || box.hidden) return;
  const stamp = box.dataset.updatedAt || '';
  box.hidden = true;
  if (!stamp) return;
  try {
    await fetch('/api/update/ack', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ updated_at: stamp }),
    });
  } catch (err) {
    // 记不上就等下次启动再提示一次，不打断当前操作
  }
}

$('updateReceiptAck').addEventListener('click', ackUpdateReceipt);

function renderUpdateState(s) {
  const status = $('updateStatus');
  // 语言/数字样式切换后要按新语言重画回执，这里留一份最近一次设置。
  state.settings = s;
  renderUpdateReceipt(s);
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

let downloadPoll = null;

function stopDownloadPoll() {
  if (downloadPoll) clearInterval(downloadPoll);
  downloadPoll = null;
}

function mbText(bytes) {
  const mb = Number(bytes || 0) / 1048576;
  return window.OmniI18n ? num(mb, { maximumFractionDigits: 1 }) : mb.toFixed(1);
}

/* 进度是服务端登记的当前下载目标，不带参数；失败就静默，不能影响下载本身 */
async function pollDownloadProgress() {
  try {
    const res = await fetch('/api/update/download/progress');
    if (!res.ok) return;
    const p = await res.json();
    if (!p || !p.total) return;
    const percent = window.OmniI18n ? num(p.percent || 0) : String(p.percent || 0);
    $('updateStatus').textContent = t('settings.updateDownloadProgress')
      .replace('{done}', mbText(p.received))
      .replace('{total}', mbText(p.total))
      .replace('{percent}', percent);
  } catch (err) { /* 进度只是显示，失败不重试 */ }
}

function startDownloadPoll() {
  stopDownloadPoll();
  pollDownloadProgress();
  downloadPoll = setInterval(pollDownloadProgress, 800);
}

async function downloadUpdate() {
  const btn = $('updateBtn');
  const status = $('updateStatus');
  btn.disabled = true;
  btn.textContent = t('settings.updateDownloading');
  $('updateRetryBtn').hidden = true;
  startDownloadPoll();
  try {
    const body = {};
    if (updatePlatform) body.platform = updatePlatform;
    const res = await fetch('/api/update/download', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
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
    status.textContent = `${t('settings.updateError')}${t('common.sep')}${err.message}`;
    btn.textContent = t('settings.updateDownload');
    $('updateRetryBtn').hidden = false;
  } finally {
    stopDownloadPoll();
    btn.disabled = false;
  }
}

$('updateRetryBtn').addEventListener('click', downloadUpdate);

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
      status.textContent = `${t('settings.updateInstallBlocked')}${t('common.sep')}${err.message}`;
      appendUpdateLink();
      btn.disabled = false;
      btn.textContent = t('settings.updateInstall');
    }
    return;
  }
  if (updateAction === 'download') {
    await downloadUpdate();
    return;
  }

  btn.disabled = true;
  btn.textContent = t('settings.updateChecking');
  status.textContent = '';
  try {
    const res = await fetch('/api/update/check'
      + (updatePlatform ? `?platform=${encodeURIComponent(updatePlatform)}` : ''));
    const data = await res.json();
    if (!res.ok) {
      const err = new Error(data.error || t('settings.updateError'));
      err.code = data.error_code || '';
      throw err;
    }
    if (data.available) {
      updateInfo = data;
      updateFile = null;
      updateAssets = data.assets || [];
      status.textContent = `${t('settings.updateAvailable')}${t('common.sep')}${data.latest}`;
      $('updateHint').textContent = data.notes || '';
      renderUpdateAssets();
      renderUpdateForeign(data);
      updateAction = 'download';
      btn.textContent = t('settings.updateDownload');
    } else {
      status.textContent = t('settings.updateLatest');
      btn.textContent = t('settings.updateCheck');
      renderUpdateForeign(null);
      updateAction = 'check';
    }
  } catch (err) {
    if (err.code === 'update.not_configured') {
      // 状态行只留一句短的，配置方法放在 hint 里，别再叠「检查更新失败：…」。
      $('updateHint').textContent = err.message;
      status.textContent = t('settings.updateNotConfigured');
    } else {
      status.textContent = `${t('settings.updateError')}${t('common.sep')}${err.message}`;
    }
    btn.textContent = t('settings.updateCheck');
    renderUpdateForeign(null);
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
    status.textContent = `${t('settings.updateInstallBlocked')}${t('common.sep')}${err.message}`;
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

/* 输出规则：改完立即生效，不用点保存 —— 下拉本身就是「设定」 */
async function saveRule(body, hintEl) {
  try {
    const res = await fetch('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || t('common.error'));
    state.settings = data;
    if (hintEl) hintEl.textContent = t('settings.saved');
  } catch (err) {
    if (hintEl) hintEl.textContent = err.message;
  }
}

if ($('subdirsSelect')) {
  $('subdirsSelect').addEventListener('change', () => {
    saveRule({ output_subdirs: $('subdirsSelect').value }, $('outputHint'));
  });
}
if ($('filesWorkersSelect')) {
  $('filesWorkersSelect').addEventListener('change', async () => {
    const wanted = Number($('filesWorkersSelect').value);
    await saveRule({ files_workers: wanted }, $('filesWorkersHint'));
    // 保存后按服务端实际落定的值回显（越界会被夹到范围内），别只信自己填的
    if (state.settings) renderFilesWorkers(state.settings);
    else $('filesWorkersSelect').value = String(wanted);
  });
}
if ($('conflictSelect')) {
  $('conflictSelect').addEventListener('change', () => {
    saveRule({ conflict: $('conflictSelect').value }, $('outputHint'));
  });
}
if ($('verifyToggle')) {
  $('verifyToggle').addEventListener('change', () => {
    saveRule({ verify_output: $('verifyToggle').checked }, $('outputHint'));
  });
}
// 桌面提醒：两个复选框各自即时落库，桌面壳的回调每次现读配置，改动下一单
// 就生效，不必重启程序
if ($('notifyToggle')) {
  $('notifyToggle').addEventListener('change', () => {
    saveRule({ notify_done: $('notifyToggle').checked }, $('trayHint'));
  });
}
if ($('trayToggle')) {
  $('trayToggle').addEventListener('change', () => {
    saveRule({ close_to_tray: $('trayToggle').checked }, $('trayHint'));
  });
}
if ($('historyLimitSelect')) {
  $('historyLimitSelect').addEventListener('change', async () => {
    await saveRule({ history_limit: Number($('historyLimitSelect').value) });
    loadSettings();
  });
}
if ($('clearHistoryBtn')) {
  $('clearHistoryBtn').addEventListener('click', async () => {
    if (!window.confirm(t('settings.historyClearConfirm'))) return;
    const btn = $('clearHistoryBtn');
    btn.disabled = true;
    try {
      const res = await fetch('/api/settings/clear-history', { method: 'POST' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || t('common.error'));
      $('historyUsage').textContent = t('settings.historyCleared', { rows: num(data.cleared || 0) });
      renderHousekeeping(data.housekeeping || {});
      loadHistory();
    } catch (err) {
      $('historyUsage').textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  });
}
if ($('clearCacheBtn')) {
  $('clearCacheBtn').addEventListener('click', async () => {
    const btn = $('clearCacheBtn');
    btn.disabled = true;
    try {
      const res = await fetch('/api/settings/clear-cache', { method: 'POST' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || t('common.error'));
      $('cacheUsage').textContent = t('settings.cacheCleared', { size: data.freed || '0 B' });
      renderHousekeeping(data.housekeeping || {});
    } catch (err) {
      $('cacheUsage').textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  });
}

if ($('clearRetryCacheBtn')) {
  $('clearRetryCacheBtn').addEventListener('click', async () => {
    if (!window.confirm(t('settings.retryCacheConfirm'))) return;
    const btn = $('clearRetryCacheBtn');
    btn.disabled = true;
    try {
      const res = await fetch('/api/settings/clear-retry-cache', { method: 'POST' });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.error || t('common.error'));
      // 只更新这一行：housekeeping 的体量另有后台重算，不拿它盖掉「已清空」的结果
      $('retryUsage').hidden = false;
      $('retryUsage').textContent = t('settings.retryCacheCleared', {
        size: data.freed || '0 B',
      });
      if ($('clearRetryCacheBtn')) $('clearRetryCacheBtn').hidden = true;
      // 记下清空后的状态，免得下次 renderHousekeeping 拿旧值把按钮又摆出来
      if (state.settings && data.retry) state.settings.retry_cache = data.retry;
    } catch (err) {
      $('retryUsage').hidden = false;
      $('retryUsage').textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  });
}

/* 弹系统目录选择框：网页版拿不到真实路径，只能由本机后端弹窗
   （Linux 无图形会话或没装 tkinter 时后端会报错，此时退回手填） */
$('pickOutputBtn').addEventListener('click', async () => {
  const btn = $('pickOutputBtn');
  const original = btn.textContent;
  btn.disabled = true;
  btn.textContent = t('common.loading');
  try {
    const res = await fetch('/api/settings/pick-dir', { method: 'POST' });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || t('common.error'));
    if (data.path) {
      $('outputDir').value = data.path;
      $('outputHint').textContent = `${t('settings.saved')}${t('common.sep')}${data.path}`;
      // 选完立刻落盘：用户选了目录却忘了点保存，是最容易再踩一次的坑
      const saved = await fetch('/api/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ output_dir: data.path }),
      });
      const info = await saved.json();
      if (saved.ok && info.output_dir) {
        $('outputDir').value = info.output_dir;
        $('outputHint').textContent = `${t('settings.saved')}${t('common.sep')}${info.output_dir}`;
      }
    }
  } catch (err) {
    $('outputHint').textContent = t('settings.pickDirFailed', { detail: err.message });
  } finally {
    btn.disabled = false;
    btn.textContent = original;
  }
});

$('openOutputBtn').addEventListener('click', () => {
  const path = $('outputDir').value.trim() || state.outputDir || '';
  if (!path) return;
  revealPath({ path }, $('openOutputBtn'));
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
      $('outputHint').textContent = `${t('settings.saved')}${t('common.sep')}${data.output_dir}`;
      $('outputDir').value = data.output_dir;
    }
  } finally {
    btn.disabled = false;
  }
});

/* 语言切换由 i18n.js 统一处理（菜单 / 设置页共用同一套逻辑） */

/* ---------- 快捷卡 ---------- */
document.querySelectorAll('.quick-card').forEach(card => {
  card.addEventListener('click', () => {
    showPage('home');
    dropzone.scrollIntoView({ behavior: 'smooth', block: 'center' });
    dropzone.classList.add('dragover');
    setTimeout(() => dropzone.classList.remove('dragover'), 600);
  });
});

/* ---------- 我的快捷：钉在首页的预设 ----------
   常用目标就那几个（PDF 转 Word、图片压成 webp…），每次都去格式墙里翻一遍太钝。
   预设页能钉住，首页点一下就把目标、质量、编码参数一起套上并直接开始转。 */
const QUICK_PINNED_MAX = 6;

async function loadPinnedQuick() {
  const box = $('quickPinned');
  const block = $('quickPinnedBlock');
  if (!box || !block) return;
  let presets = [];
  try {
    const res = await fetch('/api/presets');
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    presets = (data.presets || []).filter(p => p && p.pinned === true);
  } catch (err) {
    block.hidden = true;
    return;
  }
  box.innerHTML = '';
  if (!presets.length) {
    block.hidden = true;
    return;
  }
  presets.slice(0, QUICK_PINNED_MAX).forEach(p => {
    const card = document.createElement('button');
    card.type = 'button';
    card.className = 'quick-card is-pinned';
    card.dataset.preset = p.name;
    card.title = t('quick.useHint', { name: p.name, target: p.target },
                   `点一下按「${p.name}」直接转换`);
    const name = document.createElement('span');
    name.className = 'quick-pin-name';
    name.textContent = p.name;
    const desc = document.createElement('span');
    desc.className = 'quick-desc';
    desc.textContent = `${t('quick.to')} ${p.target}`;
    card.append(name, desc);
    card.addEventListener('click', () => usePinnedPreset(p));
    box.appendChild(card);
  });
  block.hidden = false;
}

function usePinnedPreset(p) {
  const target = String(p.target || '').trim().toLowerCase();
  if (!state.entries.length) {
    showToast(t('quick.needFile'));
    dropzone.scrollIntoView({ behavior: 'smooth', block: 'center' });
    dropzone.classList.add('dragover');
    setTimeout(() => dropzone.classList.remove('dragover'), 600);
    return;
  }
  state.pendingPreset = { ...p };
  renderTargets();
  if (state.selectedTarget !== target) {
    // 这个文件换不成该目标：说清是哪一项不行，别让人以为快捷键坏了
    showToast(t('quick.unsupported', { target: p.target }));
    return;
  }
  if (!$('startBtn').disabled) $('startBtn').click();
}

$('quickPinnedManage')?.addEventListener('click', () => showPage('presets'));

/* ---------- 贴上去就投 ----------
   从资源管理器复制文件、或截完图直接 Ctrl+V，比拖一遍省事。
   只有剪贴板里真有文件才接管，纯文本粘贴照旧交给输入框。 */
document.addEventListener('paste', (event) => {
  const data = event.clipboardData;
  if (!data) return;
  const files = [];
  for (const item of Array.from(data.items || [])) {
    if (item.kind !== 'file') continue;
    const file = item.getAsFile ? item.getAsFile() : null;
    if (file) files.push(file);
  }
  if (!files.length) {
    for (const file of Array.from(data.files || [])) files.push(file);
  }
  if (!files.length) return;      // 纯文本：不拦，正常粘贴
  const target = event.target;
  // 在输入框里粘贴文件没有意义，但截图往输入框贴是常见动作，所以只放过纯文本输入
  if (target && (target.tagName === 'TEXTAREA' || target.isContentEditable)) {
    if (!event.clipboardData.types.includes('Files')) return;
  }
  event.preventDefault();
  showPage('home');
  addEntries(files.map(pick));
  dropzone.scrollIntoView({ behavior: 'smooth', block: 'center' });
  dropzone.classList.add('dragover');
  setTimeout(() => dropzone.classList.remove('dragover'), 600);
  showToast(t('drop.pasted', { n: num(files.length) }));
});

/* ---------- 启动 ---------- */
(async function boot() {
  try { await window.i18nReady; } catch (err) { /* 语言包失败也继续启动 */ }
  state.lang = (window.OmniI18n && window.OmniI18n.code) || window.OMNI_LANG || 'zh-CN';
  refreshDynamicLabels();
  bindLanControls();
  bindShareControls();
  bindPreviewControls();
  // 监视页那三个「i」：说明句子塞不进 placeholder，悬停/点击才给全
  initInfoTips();
  loadLan();
  loadPinnedQuick();
  loadAutoRules();          // 按类型自动的规则以服务端为准（命令行共用同一份）
  restoreQueue();          // 刷新/重开页面：把服务端还在跑的任务接回队列
  try {
    const res = await fetch('/api/settings');
    const s = await res.json();
    state.settings = s;
    const required = (s.engines || []).filter(e => !e.optional);
    syncEngineBadge(required.every(e => e.ready));
  } catch (err) { /* 静态打开时没有本地服务 */ }
})();

/* ---------- 手机访问：开关、口令、二维码 ---------- */
async function loadLan() {
  try {
    const res = await fetch('/api/lan');
    if (!res.ok) return;
    state.lan = await res.json();
  } catch (err) {
    return;             // 静态打开页面时没有本地服务，不报错
  }
  renderLan();
}

function renderLan() {
  const info = state.lan;
  const toggle = $('lanToggle');
  if (toggle && info) toggle.checked = !!info.enabled;
  const hint = $('lanHint');
  const card = $('lanCard');
  if (!hint || !card) return;
  const active = Boolean(info && info.active);
  // 提示句以「真的能用吗」为准：卡片已经给出地址，就不能同时说「已关闭」
  if (!info) {
    hint.textContent = '';
  } else if (active) {
    hint.textContent = t('settings.lanOn');
  } else if (info.enabled) {
    // 设置开着但没绑上（改完没重启）：这时候手机一定连不上，要说清楚
    hint.textContent = t('settings.lanRestart');
  } else {
    hint.textContent = t('settings.lanOff');
  }
  card.hidden = !active;
  if (!active) return;
  const codeEl = $('lanCode');
  if (codeEl) codeEl.textContent = info.code;
  const qr = $('lanQr');
  if (qr) {
    if (info.qr) {
      qr.src = info.qr;
      qr.hidden = false;
    } else {
      qr.hidden = true;      // 没装 segno：退回手输地址 + 口令
    }
  }
  const urls = $('lanUrls');
  if (urls) {
    urls.textContent = info.urls && info.urls.length
      ? `${t('settings.lanUrls')}${info.urls.join('   ·   ')}`
      : t('settings.lanNoUrl');
  }
  const copy = $('lanCopyBtn');
  if (copy) copy.disabled = !(info.urls && info.urls.length);
}

async function lanPost(path) {
  const res = await fetch(path, { method: 'POST' });
  if (!res.ok) return null;
  return res.json();
}

function bindLanControls() {
  const toggle = $('lanToggle');
  if (toggle) {
    toggle.addEventListener('change', async () => {
      const wanted = toggle.checked;
      try {
        const res = await fetch('/api/lan', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled: wanted }),
        });
        if (!res.ok) {
          toggle.checked = !wanted;      // 手机上改不了：回滚开关，别显示成功
          const data = await res.json().catch(() => ({}));
          const hint = $('lanHint');
          if (hint) hint.textContent = data.error || t('settings.lanScope');
          return;
        }
        state.lan = await res.json();
        renderLan();
      } catch (err) {
        toggle.checked = !wanted;
      }
    });
  }
  const rotate = $('lanRotateBtn');
  if (rotate) {
    rotate.addEventListener('click', async () => {
      const data = await lanPost('/api/lan/rotate');
      if (!data) return;
      state.lan = data;
      renderLan();
      rotate.textContent = t('settings.lanRotated');
      setTimeout(() => { rotate.textContent = t('settings.lanRotate'); }, 1800);
    });
  }
  const copy = $('lanCopyBtn');
  if (copy) {
    copy.addEventListener('click', async () => {
      const url = state.lan && state.lan.urls && state.lan.urls[0];
      if (!url) return;
      const ok = await copyText(url);
      copy.textContent = ok ? t('settings.lanCopied') : t('settings.lanCopyFailed');
      setTimeout(() => { copy.textContent = t('settings.lanCopy'); }, 1800);
    });
  }
}

/* ---------- 手机取件：把产物变成一张能扫的码 ---------- */
function humanSize(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return '';
  const units = ['B', 'KB', 'MB', 'GB'];
  let i = 0;
  let v = n;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${i === 0 ? v : v.toFixed(1)} ${units[i]}`;
}

async function openShare(jobId) {
  const modal = $('shareModal');
  if (!modal) return;
  jobId = serverJobId(jobId);          // 接回的卡片带的是本地占位 id
  let data = null;
  try {
    const res = await fetch(`/api/share?id=${encodeURIComponent(jobId)}`);
    if (res.ok) data = await res.json();
  } catch (err) { data = null; }
  if (!data) {
    $('shareName').textContent = t('share.failed');
    $('shareNote').textContent = '';
    modal.hidden = false;
    return;
  }
  $('shareName').textContent = data.name
    ? `${t('share.file')}${data.name}`
    : t('share.noFile');
  const qr = $('shareQr');
  const url = $('shareUrl');
  const size = $('shareSize');
  const note = $('shareNote');
  const active = Boolean(data.active);
  if (active && data.url) {
    if (qr) {
      qr.src = data.qr || '';
      qr.hidden = !data.qr;
    }
    if (url) url.textContent = data.url;
    if (size) size.textContent = data.size ? humanSize(data.size) : '';
    if (note) note.textContent = t('share.hint');
  } else {
    if (qr) qr.hidden = true;
    if (url) url.textContent = '';
    if (size) size.textContent = '';
    if (note) note.textContent = t('share.needLan');
  }
  modal.hidden = false;
}

function bindShareControls() {
  const modal = $('shareModal');
  if (!modal) return;
  const close = () => { modal.hidden = true; };
  $('shareClose')?.addEventListener('click', close);
  $('shareDone')?.addEventListener('click', close);
  modal.addEventListener('click', (event) => {
    if (event.target === modal) close();
  });
  $('shareCopyBtn')?.addEventListener('click', async () => {
    const text = $('shareUrl')?.textContent || '';
    if (!text) return;
    const btn = $('shareCopyBtn');
    const ok = await copyText(text);
    if (btn) {
      btn.textContent = ok ? t('share.copied') : t('share.copyFailed');
      setTimeout(() => { btn.textContent = t('share.copy'); }, 1800);
    }
  });
}

document.addEventListener('omniform:languagechange', (event) => {
  state.lang = event.detail.code;
  refreshDynamicLabels();
  // 预设页那一列和首页快捷卡都是生成出来的，切语言要各自重画
  if (!$('page-presets')?.hidden) loadPresets();
  loadPinnedQuick();
  // 监视页的状态、事件、统计都是拼出来的，切语言要按当前数据重画一遍
  if (!$('page-watch')?.hidden) loadWatch();
  // 并发下拉的档位文案也是拼的（含默认值那句话），切语言同样要重画
  if (state.settings) renderFilesWorkers(state.settings);
  // 「历史记录 / 缓存占用」两行的数字和单位也是拼的，切语言要按原数据重画
  if (state.settings?.housekeeping) renderHousekeeping(state.settings.housekeeping);
  // 预览层里的按钮文案与「第 N 页」都不在 data-i18n 扫描范围内，切语言要自己重画
  if (!$('previewModal')?.hidden) refreshPreviewLabels();
  // 历史页的目标格式下拉是拿历史数据拼出来的（含份数），切语言要重画选项
  if (!$('page-history')?.hidden) { refreshHistoryTargets(); filterHistory(); }
});

document.addEventListener('omniform:numeralschange', () => {
  refreshDynamicLabels();
  if (!$('previewModal')?.hidden) refreshPreviewLabels();
  if (!$('page-history')?.hidden) { refreshHistoryTargets(); filterHistory(); }
});

/* ---------- 产物预览：PDF 翻页 / 图片 / 文本 / Markdown / 音视频 ----------
   手机是主要场景：任务卡点「预览」，全屏看，左右滑动或点按翻页，
   不下载也能判断这份稿子对不对。所有内容都从 /api/preview* 按任务号取，
   前端拿不到、也不传任何磁盘路径。 */
const previewState = {
  jobId: '',
  name: '',
  kind: '',
  layout: '',
  ext: '',
  pages: 0,
  page: 1,
  actual: false,
  source: false,
  text: '',
  html: '',
  exportNote: '',
  reqSeq: 0,
  // 文本层与查找：PDF/Word/PPT 预览显示的是页面图，浏览器自带 Ctrl+F 找不到
  // 上面的字。后端按页宽高归一化给出文字块与命中矩形，这里按百分比铺回去。
  layerSeq: 0,
  layer: null,
  search: { q: '', term: '', pages: [], total: 0, index: -1, loading: false, seq: 0 },
};

// 缩略图懒加载：只有滚到看得见的缩略图才去要图，200 页的标书也不会
// 一开预览就打出 200 个请求
let previewThumbObserver = null;

/* 刷新后接回的任务卡用的是本地占位 id（restore-job-1），而服务端只认 job_id：
   预览、手机取件、取消、重试都要先换成卡片上记着的真实任务号，否则 404。 */
function serverJobId(id) {
  if (!id) return '';
  const card = document.getElementById(`task-${id}`);
  const real = card && card.dataset.jobId;
  return real && real !== id ? real : id;
}

function previewButton(jobId) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'ghost-btn task-preview';
  btn.textContent = t('preview.open');
  btn.addEventListener('click', () => openPreview(serverJobId(jobId)));
  return btn;
}

function previewPageUrl(page, widthOverride) {
  const stage = $('previewStage');
  const id = encodeURIComponent(previewState.jobId);
  if (previewState.kind !== 'pdf') return `/api/preview/page?id=${id}`;
  // 按屏幕实际像素要图：手机 390px 宽给 780，桌面给到 1600 就够清楚，
  // 上限 2000 是因为再大对阅读没帮助、只会让首帧更慢。
  const width = widthOverride
    ? Math.max(80, Math.min(2000, Math.round(widthOverride)))
    : Math.min(2000, Math.max(720, Math.round((stage?.clientWidth || 420) * 2)));
  return `/api/preview/page?id=${id}&page=${page}&w=${width}`;
}

function previewLoading(text) {
  const stage = $('previewStage');
  stage.innerHTML = '';
  const hint = document.createElement('p');
  hint.className = 'hint';
  hint.textContent = text;
  stage.appendChild(hint);
  return hint;
}

function showPreviewImage(page) {
  const stage = $('previewStage');
  stage.className = `preview-stage${previewState.actual ? ' actual' : ''}`;
  const hint = previewLoading(t('preview.loadingPage', { page, pages: previewState.pages || 1 }));
  const wrap = document.createElement('div');
  wrap.className = 'preview-page';
  wrap.dataset.page = String(page);
  const img = document.createElement('img');
  img.alt = previewState.name;
  img.decoding = 'async';
  img.addEventListener('load', () => {
    if (hint.parentNode === stage) hint.replaceWith(wrap);
    syncPageMetrics(wrap);
    decoratePreviewPage(wrap, page);
  });
  img.addEventListener('error', () => {
    if (hint.parentNode === stage) hint.textContent = t('preview.pageFailed');
  });
  wrap.appendChild(img);
  img.src = previewPageUrl(page);
  stage.onclick = (event) => {
    // 点图在「适合屏幕 / 原始大小」之间切换：手机上看小字必须能放大。
    // 落在文字层上的点击留给拖选文字，不去抢。
    const target = event.target;
    if (target === stage || target.tagName === 'IMG'
        || target.classList.contains('preview-page')) {
      previewState.actual = !previewState.actual;
      stage.classList.toggle('actual', previewState.actual);
      updateFitLabel();
      requestAnimationFrame(() => syncPageMetrics(wrap));
    }
  };
}

/* 文本层：页面图上铺一层透明真文字，拖一下就能选中并复制（图片本身选不出字）。
   字号后端给的是「字号 ÷ 页高」的比例，这里乘图片实际高度换算成 px。 */
function syncPageMetrics(wrap) {
  if (!wrap) return;
  const img = wrap.querySelector('img');
  if (!img || !img.clientHeight) return;
  wrap.style.setProperty('--page-h', `${img.clientHeight}px`);
}

function decoratePreviewPage(wrap, page) {
  paintPreviewHits(wrap, page);
  loadPreviewLayer(page);
  const pending = previewState.pendingHit;
  if (pending && pending.page === page) {
    previewState.pendingHit = null;
    requestAnimationFrame(() => scrollHitIntoView(pending));
  }
}

async function loadPreviewLayer(page) {
  if (previewState.kind !== 'pdf') return;
  const seq = ++previewState.layerSeq;
  let data = null;
  try {
    const res = await fetch(`/api/preview/layer?id=${encodeURIComponent(previewState.jobId)}&page=${page}`);
    if (!res.ok) return;
    data = await res.json();
  } catch (_) {
    return;   // 取不到文字就只是不能选字，不影响看图
  }
  if (seq !== previewState.layerSeq) return;
  const live = $('previewStage').querySelector('.preview-page');
  if (!live || live.dataset.page !== String(page)) return;
  previewState.layer = data;
  buildTextLayer(live, data);
  paintPreviewHits(live, page);
}

function buildTextLayer(wrap, data) {
  wrap.querySelectorAll('.preview-textlayer').forEach((el) => el.remove());
  const spans = (data && data.spans) || [];
  if (!spans.length) return;
  const layer = document.createElement('div');
  layer.className = 'preview-textlayer';
  layer.setAttribute('aria-hidden', 'false');
  spans.forEach((s) => {
    const span = document.createElement('span');
    span.textContent = s.t;
    span.style.left = `${(s.x * 100).toFixed(3)}%`;
    span.style.top = `${(s.y * 100).toFixed(3)}%`;
    span.style.width = `${(s.w * 100).toFixed(3)}%`;
    span.style.height = `${(s.h * 100).toFixed(3)}%`;
    span.style.setProperty('--s', String(s.s || 0.02));
    layer.appendChild(span);
  });
  wrap.appendChild(layer);
}

/* 查找命中：色块按百分比铺在原文字上，当前那处描一圈实边 */
function paintPreviewHits(wrap, page) {
  if (!wrap) return;
  wrap.querySelectorAll('.preview-hit').forEach((el) => el.remove());
  const flat = previewState.search.flat || [];
  if (!flat.length) return;
  const layer = wrap.querySelector('.preview-textlayer');
  flat.forEach((hit, index) => {
    if (hit.page !== page) return;
    const box = document.createElement('div');
    box.className = `preview-hit${index === previewState.search.index ? ' current' : ''}`;
    box.style.left = `${(hit.x * 100).toFixed(3)}%`;
    box.style.top = `${(hit.y * 100).toFixed(3)}%`;
    box.style.width = `${(hit.w * 100).toFixed(3)}%`;
    box.style.height = `${(hit.h * 100).toFixed(3)}%`;
    wrap.appendChild(box);
  });
  if (layer) wrap.appendChild(layer);   // 命中块压在图与文字层之间，别挡住选字
}

function repaintHits() {
  const wrap = $('previewStage').querySelector('.preview-page');
  if (wrap) paintPreviewHits(wrap, Number(wrap.dataset.page));
}

function scrollHitIntoView(hit) {
  const stage = $('previewStage');
  const wrap = stage.querySelector('.preview-page');
  if (!wrap || wrap.dataset.page !== String(hit.page)) return;
  const img = wrap.querySelector('img');
  if (!img || !img.clientHeight) return;
  const offset = wrap.offsetTop + hit.y * img.clientHeight
    + (hit.h * img.clientHeight) / 2 - stage.clientHeight / 2;
  stage.scrollTo({ top: Math.max(0, offset), behavior: 'smooth' });
}

let toastTimer = null;

/* 一句话确认：复制成功、全部取消、粘贴投递这类动作做完给个回声。
   两秒多自己走，不拦点击也不占正文位置。 */
function showToast(message) {
  const box = $('toast');
  if (!box) return;
  box.textContent = message;
  box.hidden = false;
  requestAnimationFrame(() => box.classList.add('show'));
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    box.classList.remove('show');
    setTimeout(() => {
      if (!box.classList.contains('show')) box.hidden = true;
    }, 220);
  }, 2400);
}

/* 当前页文字层拼回一段可读文本：y 一变就换行，顺序沿用 PDF 的读取顺序 */
function previewPageText() {
  const layer = previewState.layer;
  const spans = (layer && layer.spans) || [];
  if (!spans.length) return '';
  const lines = [];
  let line = '';
  let lastY = null;
  spans.forEach((span) => {
    if (lastY !== null && Math.abs(span.y - lastY) > 0.006) {
      if (line) lines.push(line);
      line = '';
    }
    line += span.t;
    lastY = span.y;
  });
  if (line) lines.push(line);
  return lines.join('\n').trim();
}

function legacyCopy(text) {
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.top = '-1000px';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.select();
  // iOS 上 select() 之后还要 setSelectionRange，否则复制出空串
  if (typeof area.setSelectionRange === 'function') {
    area.setSelectionRange(0, text.length);
  }
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch (_) {
    ok = false;
  }
  area.remove();
  return ok;
}

/* 手机上长按选字很难用鼠标那样拖，给一个「整页拿走」的按钮。
   局域网是 http，不是安全上下文，clipboard API 常常不可用，退回 execCommand。 */
async function copyPreviewPageText() {
  const text = previewPageText();
  if (!text) {
    showToast(t('preview.copyEmpty'));
    return;
  }
  try {
    let done = false;
    if (navigator.clipboard && navigator.clipboard.writeText && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(text);
        done = true;
      } catch (_) {
        // 窗口没聚焦、权限被拒都会抛，退回老办法再试一次
        done = false;
      }
    }
    if (!done) done = legacyCopy(text);
    if (!done) {
      showToast(t('preview.copyFailed'));
      return;
    }
    showToast(t('preview.copied', { chars: num(text.length) }));
  } catch (err) {
    showToast(t('preview.copyFailed'));
  }
}

/* 整份导出 .txt：后端逐页拼好直接顶下来，前端只管落盘与回报字数。
   和「复制本页」是两个尺度——一页靠剪贴板，一份靠下载，长文档才不会卡住主线程。 */
async function exportPreviewText() {
  const jobId = previewState.jobId;
  if (!jobId) return;
  const btn = $('previewExportText');
  const label = btn ? btn.textContent : '';
  if (btn) {
    btn.disabled = true;
    btn.textContent = t('preview.exporting');
  }
  try {
    const res = await fetch(`/api/preview/export-text?id=${encodeURIComponent(jobId)}`);
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || t('common.error'));
    }
    const blob = await res.blob();
    const chars = Number(res.headers.get('X-Export-Chars') || 0);
    const pages = Number(res.headers.get('X-Export-Pages') || 0);
    const sheets = Number(res.headers.get('X-Export-Sheets') || 0);
    const cut = res.headers.get('X-Export-Truncated') === '1';
    // 文件名跟着产物走（PDF→PDF 全文.txt），下拉文件夹里一眼认得出是谁
    const stem = (previewState.name || 'export').replace(/\.[^.]+$/, '');
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `${stem}.txt`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    // 立刻 revoke 会让部分浏览器下到空文件，留给 GC 稍后处理
    setTimeout(() => URL.revokeObjectURL(url), 4000);
    if (cut) showToast(t('preview.exportPartial', { chars: num(chars) }));
    else if (sheets) showToast(t('preview.exportedSheets', { chars: num(chars), sheets: num(sheets) }));
    else if (pages > 1) showToast(t('preview.exportedPages', { chars: num(chars), pages: num(pages) }));
    else showToast(t('preview.exported', { chars: num(chars) }));
    if (previewState.exportNote) notePreview(t(previewState.exportNote));
  } catch (err) {
    showToast(`${t('preview.exportFailed')}${t('common.sep')}${err.message}`);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = label || t('preview.exportText');
    }
  }
}

/* 存页面：点按钮先展开一条范围条，而不是当场只存当前这页。
   一次只存一页时要发给人的场景很常见（一页页点 40 下），所以范围默认
   就是当前页，想全存或存 1-3 直接改数字。 */
const PREVIEW_SAVE_MAX = 60;

function saveBarOpen(force) {
  const bar = $('previewSaveBar');
  if (!bar) return;
  const open = force === undefined ? bar.hidden : force;
  bar.hidden = !open;
  const btn = $('previewSavePage');
  if (btn) btn.classList.toggle('active', open);
  if (!open) return;
  const total = previewState.pages || 1;
  const page = Math.min(Math.max(1, previewState.page || 1), total);
  const from = $('previewSaveFrom');
  const to = $('previewSaveTo');
  if (from) { from.max = total; from.value = page; }
  if (to) { to.max = total; to.value = page; }
  const hint = $('previewSaveHint');
  if (hint) hint.textContent = t('preview.saveHint', { pages: num(total) });
  const all = $('previewSaveAll');
  if (all) all.textContent = t('preview.saveAll', { pages: num(total) });
}

function saveBarInputs() {
  const total = previewState.pages || 1;
  const rawFrom = parseInt($('previewSaveFrom')?.value, 10);
  const rawTo = parseInt($('previewSaveTo')?.value, 10);
  let from = Number.isNaN(rawFrom) ? 1 : rawFrom;
  let to = Number.isNaN(rawTo) ? from : rawTo;
  if (from > to) [from, to] = [to, from];
  from = Math.max(1, Math.min(total, from));
  to = Math.max(1, Math.min(total, to));
  return { from, to };
}

/* 把当前这一页存成 PNG：预览翻页要的是快，用的是按屏宽的 JPEG；
   存下来是要发人、贴进文档的，所以重新按上限 2000 像素要一张无损 PNG。 */
async function saveOnePreviewPage(page) {
  const jobId = previewState.jobId;
  if (!jobId) return;
  const res = await fetch(`/api/preview/page?id=${encodeURIComponent(jobId)}`
                          + `&page=${page}&w=2000&fmt=png`);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.error || t('common.error'));
  }
  const blob = await res.blob();
  const stem = (previewState.name || 'page').replace(/\.[^.]+$/, '');
  // 文件名里的页码走原生数字：文件名跨平台、跨下载管理器都要认得出
  const file = `${stem}-${t('preview.pageFileSuffix', { page }, `第 ${page} 页`)}.png`;
  downloadBlob(blob, file);
  showToast(t('preview.savedPage', { name: file }, `已存 ${file}`));
}

function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  // 立刻 revoke 会让部分浏览器下到空文件，留给 GC 稍后处理
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

async function savePreviewPages(from, to) {
  const jobId = previewState.jobId;
  if (!jobId) return;
  const count = to - from + 1;
  if (count > PREVIEW_SAVE_MAX) {
    showToast(t('preview.saveTooMany', { max: num(PREVIEW_SAVE_MAX) }));
    return;
  }
  const busy = [$('previewSaveRange'), $('previewSaveAll'), $('previewSavePage')];
  const labels = busy.map((b) => (b ? b.textContent : ''));
  busy.forEach((b) => {
    if (!b) return;
    b.disabled = true;
  });
  const rangeBtn = $('previewSaveRange');
  if (rangeBtn && count > 1) rangeBtn.textContent = t('preview.packing', { pages: num(count) });
  try {
    // 只一页就走单页接口：文件名是「-第3页.png」，不用为一个图开一个 zip
    if (count === 1) {
      await saveOnePreviewPage(from);
      return;
    }
    const res = await fetch(`/api/preview/pages?id=${encodeURIComponent(jobId)}`
                            + `&pages=${from}-${to}&w=1600&fmt=png`);
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || t('common.error'));
    }
    const blob = await res.blob();
    // 服务端会把真正打包进去的页号回在头里（越界的页被夹掉时对得上账）
    const packed = (res.headers.get('X-Omni-Pages') || '')
      .split(',').filter(Boolean).length || count;
    const stem = (previewState.name || 'pages').replace(/\.[^.]+$/, '');
    const file = `${stem}-${t('preview.pagesFileSuffix', { from, to }, `第${from}-${to}页`)}.zip`;
    // 先说结果再起下载：有的浏览器一起下载就把页面焦点抢走，提示会看不见
    showToast(t('preview.savedPages', { pages: num(packed), name: file },
                `已存 ${packed} 页图`));
    downloadBlob(blob, file);
  } catch (err) {
    showToast(`${t('preview.savePageFailed')}${t('common.sep')}${err.message}`);
  } finally {
    busy.forEach((b, i) => {
      if (!b) return;
      b.disabled = false;
      if (labels[i]) b.textContent = labels[i];
    });
  }
}

/* 兼容旧入口：命令行/别处若还按「存本页」调用，存的就是当前页 */
async function savePreviewPage() {
  const page = previewState.page || 1;
  try {
    await saveOnePreviewPage(page);
  } catch (err) {
    showToast(`${t('preview.savePageFailed')}${t('common.sep')}${err.message}`);
  }
}

function previewSearchBarOpen() {
  const bar = $('previewSearchBar');
  bar.hidden = false;
  const input = $('previewSearchInput');
  if (input) {
    input.focus();
    input.select();
  }
}

function resetPreviewSearch() {
  const seq = previewState.search.seq || 0;
  previewState.search = {
    q: '', term: '', pages: [], flat: [], total: 0, index: -1,
    loading: false, truncated: false, seq,
  };
  previewState.pendingHit = null;
  const input = $('previewSearchInput');
  if (input) input.value = '';
  updatePreviewSearchUI();
}

function updatePreviewSearchUI() {
  const count = $('previewSearchCount');
  if (!count) return;
  const s = previewState.search;
  const prev = $('previewSearchPrev');
  const next = $('previewSearchNext');
  if (s.loading) count.textContent = t('preview.searchReading');
  else if (!s.term) count.textContent = '';
  else if (!s.total) count.textContent = t('preview.searchNone', { q: s.term });
  else {
    let text = t('preview.searchCount', { index: s.index + 1, total: num(s.total) });
    if (s.truncated) text += ` · ${t('preview.searchTruncated')}`;
    count.textContent = text;
  }
  const none = s.loading || !s.total;
  if (prev) prev.disabled = none;
  if (next) next.disabled = none;
}

let previewSearchTimer = null;

function schedulePreviewSearch() {
  clearTimeout(previewSearchTimer);
  previewSearchTimer = setTimeout(runPreviewSearch, 380);
}

async function runPreviewSearch() {
  if (previewState.kind !== 'pdf') return;
  const input = $('previewSearchInput');
  const term = (input?.value || '').trim();
  const s = previewState.search;
  if (!term) {
    s.term = '';
    s.pages = [];
    s.flat = [];
    s.total = 0;
    s.index = -1;
    s.truncated = false;
    updatePreviewSearchUI();
    repaintHits();
    $('previewStage').querySelectorAll('.preview-hit').forEach((el) => el.remove());
    return;
  }
  const seq = ++s.seq;
  s.term = term;
  s.loading = true;
  updatePreviewSearchUI();
  let data = null;
  try {
    const url = `/api/preview/search?id=${encodeURIComponent(previewState.jobId)}`
      + `&q=${encodeURIComponent(term)}`;
    const res = await fetch(url);
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || t('common.error'));
    }
    data = await res.json();
  } catch (err) {
    if (seq !== s.seq) return;
    s.loading = false;
    s.total = 0;
    s.flat = [];
    s.pages = [];
    s.index = -1;
    updatePreviewSearchUI();
    notePreview(`${t('preview.searchFailed')}（${err.message}）`);
    return;
  }
  if (seq !== s.seq) return;
  const flat = [];
  (data.pages || []).forEach((entry) => {
    (entry.rects || []).forEach((rect) => {
      flat.push({ page: entry.page, x: rect[0], y: rect[1], w: rect[2], h: rect[3] });
    });
  });
  s.pages = data.pages || [];
  s.flat = flat;
  s.total = data.total || flat.length;
  s.truncated = !!data.truncated;
  s.loading = false;
  s.index = flat.length ? 0 : -1;
  updatePreviewSearchUI();
  if (flat.length) gotoSearchHit(0);
  else repaintHits();
}

function gotoSearchHit(index) {
  const flat = previewState.search.flat || [];
  if (!flat.length) return;
  const idx = Math.max(0, Math.min(flat.length - 1, index));
  previewState.search.index = idx;
  const hit = flat[idx];
  previewState.pendingHit = hit;
  if (hit.page !== previewState.page) {
    goPage(hit.page);           // 换页会重画图，落下时再滚到命中处
  } else {
    repaintHits();
    requestAnimationFrame(() => scrollHitIntoView(hit));
  }
  updatePreviewSearchUI();
}

function stepPreviewSearch(delta) {
  const flat = previewState.search.flat || [];
  if (!flat.length) return;
  const total = flat.length;
  const next = (previewState.search.index + delta + total) % total;
  gotoSearchHit(next);
}

function showPreviewMedia(kind) {
  const stage = $('previewStage');
  stage.className = 'preview-stage media';
  stage.innerHTML = '';
  stage.onclick = null;
  const el = document.createElement(kind === 'audio' ? 'audio' : 'video');
  el.controls = true;
  el.preload = 'metadata';
  if (kind === 'video') {
    el.playsInline = true;
    el.setAttribute('playsinline', '');
  }
  el.src = previewPageUrl(1);
  stage.appendChild(el);
}

/* 缩略图导航条：宽屏是左侧竖排的一列小页面，手机上退化成底部横条。
   点哪页跳哪页，当前页高亮并自动滚到可见处；只在多页 PDF 时出现。 */
function clearPreviewThumbs() {
  if (previewThumbObserver) {
    previewThumbObserver.disconnect();
    previewThumbObserver = null;
  }
  const strip = $('previewThumbs');
  if (!strip) return;
  strip.innerHTML = '';
  strip.hidden = true;
}

function makePreviewThumbs(pages) {
  const strip = $('previewThumbs');
  if (!strip) return;
  clearPreviewThumbs();
  if (previewState.kind !== 'pdf' || !(pages > 1)) return;
  strip.hidden = false;
  strip.setAttribute('aria-label', t('preview.thumbs'));

  for (let i = 1; i <= pages; i += 1) {
    const cell = document.createElement('button');
    cell.type = 'button';
    cell.className = 'preview-thumb';
    cell.dataset.page = String(i);
    cell.setAttribute('role', 'tab');
    cell.title = `${i} / ${pages}`;
    const img = document.createElement('img');
    img.alt = '';
    img.decoding = 'async';
    img.dataset.src = previewPageUrl(i, 150);
    const num = document.createElement('span');
    num.textContent = String(i);
    cell.append(img, num);
    cell.addEventListener('click', () => goPage(i));
    strip.appendChild(cell);
  }

  const imgs = Array.from(strip.querySelectorAll('img'));
  if ('IntersectionObserver' in window) {
    previewThumbObserver = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        const img = entry.target;
        if (img.dataset.src && !img.getAttribute('src')) img.src = img.dataset.src;
        previewThumbObserver.unobserve(img);
      });
    }, { root: strip, rootMargin: '200px' });
    imgs.forEach((img) => previewThumbObserver.observe(img));
  } else {
    // 没有 IO 就只加载当前页附近，别一次打满整条
    imgs.forEach((img, idx) => {
      if (Math.abs(idx + 1 - previewState.page) <= 6) img.src = img.dataset.src;
    });
  }
  updateThumbActive();
}

function updateThumbActive() {
  const strip = $('previewThumbs');
  if (!strip || strip.hidden) return;
  strip.querySelectorAll('.preview-thumb').forEach((cell) => {
    const on = Number(cell.dataset.page) === previewState.page;
    cell.classList.toggle('active', on);
    cell.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  const active = strip.querySelector('.preview-thumb.active');
  if (active) {
    // 手算滚动位置，不用 scrollIntoView：那个会连外层页面一起滚，弹层里会「跳」
    const vertical = strip.scrollHeight > strip.clientHeight + 4;
    if (vertical) {
      strip.scrollTop = Math.max(0, active.offsetTop - strip.clientHeight / 2 + active.clientHeight / 2);
    } else {
      strip.scrollLeft = Math.max(0, active.offsetLeft - strip.clientWidth / 2 + active.clientWidth / 2);
    }
  }
  // 没有 IO 的兜底路径：翻到远处时补加载附近几张
  if (!('IntersectionObserver' in window)) {
    strip.querySelectorAll('.preview-thumb').forEach((cell, idx) => {
      const img = cell.querySelector('img');
      if (!img || img.getAttribute('src')) return;
      if (Math.abs(idx + 1 - previewState.page) <= 6) img.src = img.dataset.src;
    });
  }
}

/* 表格底部那行提示别撒谎：宽度够的时候根本没得滑，就别写「可以左右滑动」。 */
function updateSheetHint() {
  const scroll = document.querySelector('#previewStage .preview-scroll');
  if (!scroll) return;
  if (!scroll.querySelector('table.preview-sheet')) return;
  const wide = scroll.scrollWidth > scroll.clientWidth + 1;
  notePreview(t(wide ? 'preview.sheetScrollHint' : 'preview.sheetHint'));
}

/* 表格预览：按行列拼 HTML 表。值全部走 textContent，产物里的任何内容都当字符。 */
function showPreviewSheet() {
  const stage = $('previewStage');
  stage.className = 'preview-stage doc sheet';
  stage.onclick = null;
  const scroll = document.createElement('div');
  scroll.className = 'preview-scroll';
  stage.innerHTML = '';
  stage.appendChild(scroll);
  const hint = document.createElement('p');
  hint.className = 'hint';
  hint.textContent = t('common.loading');
  scroll.appendChild(hint);
  notePreview(t('preview.sheetHint'));

  fetch(`/api/preview?id=${encodeURIComponent(previewState.jobId)}`)
    .then((res) => (res.ok ? res.json() : res.json().then((e) => Promise.reject(new Error(e.error || t('common.error'))))))
    .then((data) => {
      scroll.innerHTML = '';
      const sheets = data.sheets || [];
      if (!sheets.length) {
        hint.textContent = t('preview.sheetNoData');
        scroll.appendChild(hint);
        return;
      }
      sheets.forEach((sheet) => {
        const title = document.createElement('h3');
        title.className = 'sheet-name';
        title.textContent = sheet.name || '';
        scroll.appendChild(title);
        if (!sheet.rows || !sheet.rows.length) {
          const empty = document.createElement('p');
          empty.className = 'hint';
          empty.textContent = t('preview.sheetNoData');
          scroll.appendChild(empty);
          return;
        }
        const wrap = document.createElement('div');
        wrap.className = 'sheet-wrap';
        const table = document.createElement('table');
        table.className = 'preview-sheet';
        const width = Math.max(...sheet.rows.map((r) => r.length));
        const thead = document.createElement('thead');
        const headRow = document.createElement('tr');
        headRow.appendChild(document.createElement('th'));   // 左上角空着给行号
        for (let c = 0; c < width; c += 1) {
          const th = document.createElement('th');
          th.textContent = c < 26
            ? String.fromCharCode(65 + c)
            : `${String.fromCharCode(65 + Math.floor(c / 26) - 1)}${String.fromCharCode(65 + (c % 26))}`;
          headRow.appendChild(th);
        }
        thead.appendChild(headRow);
        table.appendChild(thead);
        const tbody = document.createElement('tbody');
        sheet.rows.forEach((row, idx) => {
          const tr = document.createElement('tr');
          const num = document.createElement('th');
          num.className = 'row-no';
          num.textContent = String(idx + 1);
          tr.appendChild(num);
          for (let c = 0; c < width; c += 1) {
            const td = document.createElement('td');
            const text = row[c] == null ? '' : String(row[c]);
            td.textContent = text;
            // 数字、日期、英文短值整块显示，别在「2026-12-21」中间换行
            if (text && text.length <= 12 && !/[\u4e00-\u9fff]/.test(text)) {
              td.className = 'tight';
            }
            tr.appendChild(td);
          }
          tbody.appendChild(tr);
        });
        table.appendChild(tbody);
        wrap.appendChild(table);
        scroll.appendChild(wrap);
        if (sheet.truncated) {
          const cut = document.createElement('p');
          cut.className = 'hint';
          cut.textContent = t('preview.sheetTruncated', {
            rows: Math.min(sheet.rows_total || sheet.rows.length, sheet.rows.length),
            total: sheet.rows_total || sheet.rows.length,
            cols: width,
            colsTotal: sheet.cols_total || width,
          });
          scroll.appendChild(cut);
        }
      });
      if (data.truncated) notePreview(t('preview.truncated'));
      // 等一帧让表格真正排版落地，再决定提示里要不要提「左右滑动」
      requestAnimationFrame(() => requestAnimationFrame(updateSheetHint));
    })
    .catch((err) => {
      hint.textContent = `${t('common.error')}: ${err.message}`;
    });
}

function renderPreviewText() {
  const scroll = $('previewStage').querySelector('.preview-scroll');
  if (!scroll) return;
  scroll.innerHTML = '';
  if (previewState.kind === 'markdown' && previewState.html && !previewState.source) {
    const body = document.createElement('div');
    body.className = 'md-body';
    // 后端渲染时已把每个文本片段 html.escape 过，这里没有执行产物脚本的口子
    body.innerHTML = previewState.html;
    scroll.appendChild(body);
  } else {
    const pre = document.createElement('pre');
    pre.className = 'preview-plain';
    pre.textContent = previewState.text;
    scroll.appendChild(pre);
  }
}

async function showPreviewText() {
  const stage = $('previewStage');
  stage.className = 'preview-stage doc';
  stage.onclick = null;
  const scroll = document.createElement('div');
  scroll.className = 'preview-scroll';
  stage.innerHTML = '';
  stage.appendChild(scroll);
  const hint = document.createElement('p');
  hint.className = 'hint';
  hint.textContent = t('common.loading');
  scroll.appendChild(hint);
  const seq = ++previewState.reqSeq;
  let data = null;
  try {
    const res = await fetch(`/api/preview?id=${encodeURIComponent(previewState.jobId)}`);
    if (res.ok) data = await res.json();
    else {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || t('common.error'));
    }
  } catch (err) {
    if (seq === previewState.reqSeq) hint.textContent = `${t('common.error')}: ${err.message}`;
    return;
  }
  if (seq !== previewState.reqSeq) return; // 用户已经关掉或换了一份
  previewState.text = data.text || '';
  previewState.html = data.html || '';
  renderPreviewText();
  if (data.truncated) notePreview(t('preview.truncated'));
}

function notePreview(text) {
  const box = $('previewFallback');
  if (!box) return;
  box.textContent = text;
  box.hidden = false;
}

function updatePager() {
  const pages = previewState.pages || 1;
  const input = $('previewPageInput');
  if (input) input.value = String(previewState.page);
  const of = $('previewOf');
  if (of) of.textContent = `/ ${num(pages)}`;
  const prev = $('previewPrev');
  const next = $('previewNext');
  if (prev) prev.disabled = previewState.page <= 1;
  if (next) next.disabled = previewState.page >= pages;
  // 阿拉伯语从右往左读，「上一页」在视觉上就该在右边——靠 dir 让浏览器排
  const foot = $('previewFoot');
  if (foot) foot.hidden = previewState.kind !== 'pdf' || pages <= 1;
  updateThumbActive();
}

function updateFitLabel() {
  const btn = $('previewFitBtn');
  if (!btn) return;
  // 显示「当前是什么状态」，而不是「点了会变成什么」——后者读起来像已经处于那个状态
  btn.textContent = previewState.actual ? t('preview.actual') : t('preview.fit');
}

function goPage(page) {
  if (previewState.kind !== 'pdf') return;
  const pages = previewState.pages || 1;
  const next = Math.max(1, Math.min(pages, page));
  if (next === previewState.page) {
    updatePager();
    return;
  }
  previewState.page = next;
  updatePager();
  showPreviewImage(next);
  // 预取下一页：手机翻页最怕一页一停等白屏
  if (next < pages) {
    const img = new Image();
    img.src = previewPageUrl(next + 1);
  }
}

async function openPreview(jobId) {
  const modal = $('previewModal');
  jobId = serverJobId(jobId);          // 接回的卡片带的是本地占位 id
  if (!modal || !jobId) return;
  previewState.jobId = jobId;
  previewState.name = '';
  previewState.kind = '';
  previewState.layout = '';
  previewState.ext = '';
  previewState.pages = 0;
  previewState.page = 1;
  previewState.actual = false;
  previewState.source = false;
  previewState.text = '';
  previewState.html = '';
  previewState.reqSeq += 1;
  previewState.layerSeq += 1;
  previewState.layer = null;
  previewState.pendingHit = null;
  clearTimeout(previewSearchTimer);
  resetPreviewSearch();
  clearPreviewThumbs();

  $('previewName').textContent = '';
  $('previewFallback').hidden = true;
  $('previewFoot').hidden = true;
  $('previewSourceBtn').hidden = true;
  $('previewFitBtn').hidden = true;
  $('previewSearchBtn').hidden = true;
  $('previewCopyText').hidden = true;
  $('previewExportText').hidden = true;
  $('previewSavePage').hidden = true;
  $('previewSavePage').disabled = false;
  $('previewSavePage').textContent = t('preview.savePages');
  saveBarOpen(false);
  previewState.exportNote = '';
  $('previewSearchBar').hidden = true;
  const dl = $('previewDownload');
  if (dl) dl.href = `/api/download?id=${encodeURIComponent(jobId)}`;
  const stage = $('previewStage');
  stage.className = 'preview-stage';
  stage.onclick = null;
  previewLoading(t('common.loading'));
  modal.hidden = false;
  document.body.classList.add('preview-open');

  // Word 稿子第一次预览要现场排版，十几秒都可能；等超过一秒半就换成
  // 「正在排成页面」的说明，别让用户对着一个转不动的圈猜发生了什么
  const slow = setTimeout(() => {
    if (modal.hidden) return;
    const hint = $('previewStage').querySelector('.hint');
    if (hint) hint.textContent = t('preview.paginating');
  }, 1500);

  let meta = null;
  try {
    const res = await fetch(`/api/preview/meta?id=${encodeURIComponent(jobId)}`);
    if (res.ok) meta = await res.json();
    else {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || t('common.error'));
    }
  } catch (err) {
    clearTimeout(slow);
    stage.innerHTML = '';
    notePreview(`${t('preview.failed')}（${err.message}）`);
    return;
  }
  clearTimeout(slow);
  if (modal.hidden) return;
  previewState.name = meta.name || '';
  previewState.kind = meta.kind || 'none';
  previewState.layout = meta.layout || '';
  previewState.ext = meta.ext || '';
  previewState.pages = meta.pages || 0;
  $('previewName').textContent = meta.name || '';
  $('previewName').title = meta.name || '';
  // 「导出全文」只要有字可拿就给：PDF、文字、Markdown、表格都行；
  // 图片/音视频没有文本层，给了按钮只会点一次失望一次
  $('previewExportText').hidden = !['pdf', 'text', 'markdown', 'sheet'].includes(meta.kind);
  $('previewExportText').title = t('preview.exportHint');
  // 「存本页」只有页面图才有意义：PDF，以及 Word/PPT 排出来的页面（kind 报成 pdf）
  $('previewSavePage').hidden = meta.kind !== 'pdf';
  $('previewSavePage').title = t('preview.savePagesHint',
                                { max: num(PREVIEW_SAVE_MAX) });
  previewState.exportNote = meta.layout === 'text' ? 'preview.exportNoteText' : '';

  if (meta.kind === 'pdf' || meta.kind === 'image') {
    $('previewFitBtn').hidden = false;
    updateFitLabel();
    // 页面图上的字，浏览器自带的 Ctrl+F 找不到，得有自己的查找入口
    $('previewSearchBtn').hidden = meta.kind !== 'pdf';
    $('previewCopyText').hidden = meta.kind !== 'pdf';
    makePreviewThumbs(previewState.pages);
    updatePager();
    showPreviewImage(1);
    // Word / 演示文稿是现场排出来的版面，说一句来源，免得用户以为文件被改过
    if (meta.layout === 'pages' && meta.ext && meta.ext !== 'pdf') {
      const key = ['ppt', 'pptx', 'odp'].includes(meta.ext)
        ? 'preview.slideHint' : 'preview.docHint';
      notePreview(t(key));
    }
    return;
  }
  if (meta.kind === 'audio' || meta.kind === 'video') {
    showPreviewMedia(meta.kind);
    return;
  }
  if (meta.kind === 'sheet') {
    showPreviewSheet();
    return;
  }
  if (meta.kind === 'text' || meta.kind === 'markdown') {
    if (meta.kind === 'markdown') {
      $('previewSourceBtn').hidden = false;
      $('previewSourceBtn').textContent = t('preview.source');
    }
    showPreviewText();
    if (meta.layout === 'text') notePreview(t('preview.textFallback'));
    return;
  }
  // 不认识的产物（压缩包、字体、表格……）：说清怎么办，别给一片空白
  stage.innerHTML = '';
  notePreview(t('preview.unsupported'));
}

function closePreview() {
  const modal = $('previewModal');
  if (!modal || modal.hidden) return;
  modal.hidden = true;
  document.body.classList.remove('preview-open');
  previewState.reqSeq += 1;   // 让还在路上的文本请求作废，别再往关掉的弹层里写
  const stage = $('previewStage');
  // 音视频必须显式停掉，否则关上弹层声音还在放
  stage.querySelectorAll('audio, video').forEach(el => {
    el.pause();
    el.removeAttribute('src');
    el.load();
  });
  stage.innerHTML = '';
  stage.onclick = null;
  $('previewFallback').hidden = true;
  $('previewSearchBar').hidden = true;
  $('previewSearchBtn').hidden = true;
  $('previewCopyText').hidden = true;
  $('previewExportText').hidden = true;
  // 存页面可能停在「正在打包…」上被关掉：连禁用状态一起复位，范围条也收起
  const saveBtn = $('previewSavePage');
  if (saveBtn) {
    saveBtn.hidden = true;
    saveBtn.disabled = false;
    saveBtn.textContent = t('preview.savePages');
  }
  saveBarOpen(false);
  ['previewSaveRange', 'previewSaveAll'].forEach((id) => {
    const btn = $(id);
    if (btn) btn.disabled = false;
  });
  const rangeBtn = $('previewSaveRange');
  if (rangeBtn) rangeBtn.textContent = t('preview.saveRange');
  previewState.exportNote = '';
  clearTimeout(previewSearchTimer);
  resetPreviewSearch();
  previewState.layerSeq += 1;
  previewState.layer = null;
  clearPreviewThumbs();
}

function refreshPreviewLabels() {
  updatePager();
  updateFitLabel();
  const src = $('previewSourceBtn');
  if (src) src.textContent = previewState.source ? t('preview.rendered') : t('preview.source');
  const find = $('previewSearchBtn');
  if (find) find.textContent = t('preview.search');
  const copyBtn = $('previewCopyText');
  if (copyBtn) copyBtn.textContent = t('preview.copyPage');
  const exportBtn = $('previewExportText');
  if (exportBtn) {
    exportBtn.textContent = t('preview.exportText');
    exportBtn.title = t('preview.exportHint');
  }
  const saveBtn = $('previewSavePage');
  if (saveBtn) {
    saveBtn.textContent = t('preview.savePages');
    saveBtn.title = t('preview.savePagesHint', { max: num(PREVIEW_SAVE_MAX) });
  }
  const saveHint = $('previewSaveHint');
  if (saveHint && !$('previewSaveBar')?.hidden) {
    saveHint.textContent = t('preview.saveHint',
                             { pages: num(previewState.pages || 1) });
  }
  const saveAll = $('previewSaveAll');
  if (saveAll) saveAll.textContent = t('preview.saveAll',
                                       { pages: num(previewState.pages || 1) });
  const saveRange = $('previewSaveRange');
  if (saveRange) saveRange.textContent = t('preview.saveRange');
  const findInput = $('previewSearchInput');
  if (findInput) findInput.placeholder = t('preview.searchPlaceholder');
  updatePreviewSearchUI();
  const strip = $('previewThumbs');
  if (strip && !strip.hidden) {
    strip.setAttribute('aria-label', t('preview.thumbs'));
    const pages = previewState.pages || 1;
    strip.querySelectorAll('.preview-thumb').forEach((cell) => {
      cell.title = `${cell.dataset.page} / ${pages}`;
    });
  }
  if (previewState.kind === 'text' || previewState.kind === 'markdown') renderPreviewText();
  if (previewState.kind === 'sheet') updateSheetHint();
  if (previewState.kind === 'pdf' && !$('previewStage').querySelector('img')) {
    updatePager();
  }
}

function bindPreviewControls() {
  const modal = $('previewModal');
  if (!modal) return;
  $('previewClose')?.addEventListener('click', closePreview);
  $('previewPrev')?.addEventListener('click', () => goPage(previewState.page - 1));
  $('previewNext')?.addEventListener('click', () => goPage(previewState.page + 1));
  $('previewPageInput')?.addEventListener('change', (event) => {
    const value = parseInt(event.target.value, 10);
    if (!Number.isNaN(value)) goPage(value);
    else updatePager();
  });
  $('previewFitBtn')?.addEventListener('click', () => {
    previewState.actual = !previewState.actual;
    $('previewStage').classList.toggle('actual', previewState.actual);
    updateFitLabel();
  });
  $('previewSourceBtn')?.addEventListener('click', () => {
    previewState.source = !previewState.source;
    $('previewSourceBtn').textContent = previewState.source
      ? t('preview.rendered') : t('preview.source');
    renderPreviewText();
  });

  $('previewSearchBtn')?.addEventListener('click', previewSearchBarOpen);
  $('previewCopyText')?.addEventListener('click', copyPreviewPageText);
  $('previewExportText')?.addEventListener('click', exportPreviewText);
  // 「存页面」不再是当场存一页：先展开范围条，再选本页 / 这一段 / 全部
  $('previewSavePage')?.addEventListener('click', () => saveBarOpen());
  $('previewSaveRange')?.addEventListener('click', () => {
    const { from, to } = saveBarInputs();
    savePreviewPages(from, to);
  });
  $('previewSaveAll')?.addEventListener('click', () => {
    savePreviewPages(1, previewState.pages || 1);
  });
  // 数字框里回车等于点「存这一段」，手机上少一次点击
  ['previewSaveFrom', 'previewSaveTo'].forEach((id) => {
    $(id)?.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter') return;
      event.preventDefault();
      const { from, to } = saveBarInputs();
      savePreviewPages(from, to);
    });
  });
  $('previewSearchInput')?.addEventListener('input', schedulePreviewSearch);
  $('previewSearchInput')?.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    clearTimeout(previewSearchTimer);
    const typed = (event.target.value || '').trim();
    // 输完按回车：词变了就重找，词没变就跳到下一处
    if (typed !== previewState.search.term) runPreviewSearch();
    else stepPreviewSearch(event.shiftKey ? -1 : 1);
  });
  $('previewSearchPrev')?.addEventListener('click', () => stepPreviewSearch(-1));
  $('previewSearchNext')?.addEventListener('click', () => stepPreviewSearch(1));

  // 手机左右滑动翻页；只在「看得见整页」时有意义，文本与原始大小交给原生滚动
  const stage = $('previewStage');
  let startX = 0;
  let startY = 0;
  stage.addEventListener('touchstart', (event) => {
    if (event.touches.length !== 1) return;
    startX = event.touches[0].clientX;
    startY = event.touches[0].clientY;
  }, { passive: true });
  stage.addEventListener('touchend', (event) => {
    if (!event.changedTouches.length) return;
    if (previewState.kind !== 'pdf' || previewState.actual) return;
    if (stage.classList.contains('doc')) return;
    const dx = event.changedTouches[0].clientX - startX;
    const dy = event.changedTouches[0].clientY - startY;
    if (Math.abs(dx) < 64 || Math.abs(dy) > 56) return;
    const rtl = document.documentElement.dir === 'rtl';
    const forward = rtl ? dx > 0 : dx < 0;
    goPage(previewState.page + (forward ? 1 : -1));
  }, { passive: true });

  // 转屏 / 拉窗口后表格可能从「要滑」变成「不用滑」，提示跟着改
  window.addEventListener('resize', () => {
    if (modal.hidden) return;
    if (previewState.kind === 'sheet') updateSheetHint();
    // 图变了尺寸，文字层的字号也要跟着重算（坐标是百分比，不用动）
    syncPageMetrics($('previewStage').querySelector('.preview-page'));
  });

  document.addEventListener('keydown', (event) => {
    if (modal.hidden) return;
    // Ctrl+F / ⌘F：接管成「在这份文档里找」。页面图上的字，浏览器原生查找
    // 一个也找不到，不拦下来只会让人以为这份文件不可搜
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'f'
        && previewState.kind === 'pdf') {
      event.preventDefault();
      previewSearchBarOpen();
      return;
    }
    if (event.key === 'Escape') {
      closePreview();
      return;
    }
    if (previewState.kind !== 'pdf') return;
    if (event.target === $('previewSearchInput')) return;   // 输字时方向键归输入框
    const rtl = document.documentElement.dir === 'rtl';
    if (event.key === 'ArrowRight') goPage(previewState.page + (rtl ? -1 : 1));
    else if (event.key === 'ArrowLeft') goPage(previewState.page + (rtl ? 1 : -1));
  });
}


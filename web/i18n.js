/* 运行时语言包：内置/外部 JSON 词条，支持无刷新切换与回退。 */
(function () {
  const STORAGE_KEY = 'omniform.locale';
  const LEGACY_KEY = 'omniform.lang';
  const NUMERAL_KEY = 'omniform.numerals';
  const NUMERAL_MODES = new Set(['default', 'latn', 'arab']);
  const DEFAULT_CODE = 'zh-CN';
  const FALLBACK_CODES = ['en', 'zh-CN'];
  const ARABIC_DIGITS = ['٠', '١', '٢', '٣', '٤', '٥', '٦', '٧', '٨', '٩'];

  let registry = {
    default: DEFAULT_CODE,
    fallback: FALLBACK_CODES,
    languages: [
      { code: 'zh-CN', nativeName: '简体中文', englishName: 'Chinese (Simplified)', shortName: '中文', dir: 'ltr' },
      { code: 'en', nativeName: 'English', englishName: 'English', shortName: 'EN', dir: 'ltr' },
    ],
  };
  let current = DEFAULT_CODE;
  let dict = {};
  let fallbackDict = {};
  let autoMode = false;
  let numerals = 'default';
  const aliasMap = new Map();

  // 所有同源请求都带上当前语言：后端错误、任务失败原因按同一语言渲染。
  // 包一层 fetch，避免在每个业务调用点重复写 header，也避免漏掉轮询请求。
  const nativeFetch = window.fetch.bind(window);
  window.fetch = function localizedFetch(input, init) {
    const options = Object.assign({}, init || {});
    const baseHeaders = (typeof Request !== 'undefined' && input instanceof Request)
      ? input.headers
      : (init && init.headers);
    const headers = new Headers(baseHeaders || {});
    if (!headers.has('Accept-Language')) headers.set('Accept-Language', current);
    options.headers = headers;
    return nativeFetch(input, options);
  };

  const $ = (id) => document.getElementById(id);
  const readStorage = (key) => {
    try { return localStorage.getItem(key); } catch (err) { return null; }
  };
  const writeStorage = (key, value) => {
    try { localStorage.setItem(key, value); } catch (err) { /* 隐私模式忽略 */ }
  };

  function normalize(raw, allowAuto) {
    if (typeof raw !== 'string') return null;
    const value = raw.trim().replace(/_/g, '-');
    if (!value || value.length > 35) return null;
    if (value.toLowerCase() === 'auto') return allowAuto ? 'auto' : registry.default;
    const direct = aliasMap.get(value.toLowerCase());
    if (direct) return direct;
    const base = value.split('-')[0].toLowerCase();
    for (const [alias, code] of aliasMap.entries()) {
      if (alias.split('-')[0] === base) return code;
    }
    return null;
  }

  function rebuildAliases() {
    aliasMap.clear();
    for (const info of registry.languages || []) {
      aliasMap.set(String(info.code).toLowerCase(), info.code);
      for (const alias of info.aliases || []) {
        aliasMap.set(String(alias).toLowerCase(), info.code);
      }
    }
  }

  function languageInfo(code) {
    return (registry.languages || []).find((item) => item.code === code) || null;
  }

  function resolveAuto() {
    const preferred = [].concat(navigator.languages || [], navigator.language || []);
    for (const item of preferred) {
      const code = normalize(item, false);
      if (code) return code;
    }
    return normalize(registry.default, false) || DEFAULT_CODE;
  }

  function settingsLanguage(settings) {
    if (!settings) return null;
    const raw = settings.language;
    if (String(raw || '').toLowerCase() === 'auto') return 'auto';
    return normalize(raw, false);
  }

  async function fetchJson(url, timeoutMs) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs || 4000);
    try {
      const response = await fetch(url, { signal: controller.signal, cache: 'no-store' });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return await response.json();
    } finally {
      clearTimeout(timer);
    }
  }

  async function loadRegistry() {
    try {
      const data = await fetchJson('/api/locales', 3000);
      if (data && Array.isArray(data.languages) && data.languages.length) {
        registry = data;
      }
    } catch (err) { /* 静态打开或服务未就绪时使用内置默认 */ }
    rebuildAliases();
  }

  function baseLanguage(code) {
    return String(code || current).split('-')[0].toLowerCase();
  }

  // 数字样式是纯展示偏好：界面跟随语言时，阿拉伯语默认用阿拉伯-印度数字；
  // 用户也可以强制西式数字或阿拉伯-印度数字，互不改变语言与文件名。
  function effectiveNumerals() {
    if (numerals === 'latn' || numerals === 'arab') return numerals;
    return baseLanguage() === 'ar' ? 'arab' : 'latn';
  }

  function numeralLocale(code) {
    return `${code || current}-u-nu-${effectiveNumerals()}`;
  }

  function asciiToArabicDigits(value) {
    return String(value).replace(/[0-9]/g, (digit) => ARABIC_DIGITS[Number(digit)]);
  }

  function localizeDigits(value) {
    return effectiveNumerals() === 'arab'
      ? asciiToArabicDigits(value)
      : String(value);
  }

  function format(template, params) {
    if (!params) return template;
    return String(template).replace(/\{([A-Za-z_][A-Za-z0-9_]*)\}/g, (match, name) => {
      if (Object.prototype.hasOwnProperty.call(params, name)) {
        const value = params[name];
        // 只本地化真正的数字参数（count / mb 等）；版本号、文件名保持原样。
        if (typeof value === 'number' && Number.isFinite(value)) {
          return localizeDigits(value);
        }
        return String(value);
      }
      return match;
    });
  }

  async function loadDict(code) {
    try {
      const data = await fetchJson(`/locales/${encodeURIComponent(code)}/ui.json`, 4000);
      return data && typeof data === 'object' && !Array.isArray(data) ? data : {};
    } catch (err) {
      return {};
    }
  }

  async function loadFallbackDict(currentCode) {
    const codes = [...new Set([...(registry.fallback || []), registry.default])]
      .filter((code) => code && code !== currentCode);
    const dicts = await Promise.all(codes.map(loadDict));
    const merged = {};
    // 后面的优先级更高：fallback 数组靠前的语言先合并，默认语言最后兜底。
    for (let i = dicts.length - 1; i >= 0; i -= 1) Object.assign(merged, dicts[i]);
    return merged;
  }

  function pluralKey(key, params) {
    if (!params || !Object.prototype.hasOwnProperty.call(params, 'count')) return null;
    const count = Number(params.count);
    if (!Number.isFinite(count)) return null;
    let category = 'other';
    try {
      if (window.Intl && Intl.PluralRules) {
        category = new Intl.PluralRules(current).select(count);
      } else if (count === 1) {
        category = 'one';
      }
    } catch (err) {
      category = count === 1 ? 'one' : 'other';
    }
    return `${key}.${category}`;
  }

  function t(key, params, fallback) {
    if (!key) return fallback || '';
    const plural = pluralKey(key, params);
    const candidates = [];
    if (plural) candidates.push(plural, `${key}.other`);
    candidates.push(key);
    for (const candidate of candidates) {
      if (Object.prototype.hasOwnProperty.call(dict, candidate)) {
        return format(dict[candidate], params);
      }
      if (Object.prototype.hasOwnProperty.call(fallbackDict, candidate)) {
        return format(fallbackDict[candidate], params);
      }
    }
    return fallback !== undefined ? fallback : key;
  }

  function hasKey(key) {
    return Object.prototype.hasOwnProperty.call(dict, key)
      || Object.prototype.hasOwnProperty.call(fallbackDict, key);
  }

  // 日期/数字按当前语言与数字样式格式化，而不是跟随浏览器默认语言。
  function formatDateTime(sec, options) {
    const value = Number(sec);
    if (!Number.isFinite(value) || value <= 0) return '—';
    const date = new Date(value * 1000);
    if (Number.isNaN(date.getTime())) return '—';
    const opts = options || {
      year: 'numeric', month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit',
    };
    try {
      return new Intl.DateTimeFormat(numeralLocale(), opts).format(date);
    } catch (err) {
      return localizeDigits(date.toISOString().slice(0, 16).replace('T', ' '));
    }
  }

  function formatNumber(value, options) {
    const number = Number(value);
    if (!Number.isFinite(number)) return localizeDigits(value);
    try {
      return new Intl.NumberFormat(numeralLocale(), options || {}).format(number);
    } catch (err) {
      return localizeDigits(number);
    }
  }

  function applyAttributes() {
    document.querySelectorAll('[data-i18n]').forEach((el) => {
      const key = el.dataset.i18n;
      if (key) el.textContent = t(key);
    });
    document.querySelectorAll('[data-i18n-placeholder]').forEach((el) => {
      el.placeholder = t(el.dataset.i18nPlaceholder);
    });
    document.querySelectorAll('[data-i18n-title]').forEach((el) => {
      el.title = t(el.dataset.i18nTitle);
    });
    document.querySelectorAll('[data-i18n-aria-label]').forEach((el) => {
      el.setAttribute('aria-label', t(el.dataset.i18nAriaLabel));
    });
  }

  function applyI18n() {
    const info = languageInfo(current);
    document.documentElement.lang = current;
    document.documentElement.dir = (info && info.dir) || 'ltr';
    document.documentElement.dataset.numerals = effectiveNumerals();
    document.title = t('meta.title', null, document.title);
    applyAttributes();

    const langBtn = $('langBtn');
    if (langBtn) {
      langBtn.textContent = (info && info.shortName) || current.toUpperCase();
      langBtn.title = t('ui.language.switch');
      langBtn.setAttribute('aria-label', t('ui.language.switch'));
    }
    updateMenuState();
    updateSelectState();
    updateNumeralsState();
    document.documentElement.classList.remove('i18n-loading');
  }

  function menuItem(code, label, active) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'lang-item' + (active ? ' active' : '');
    button.dataset.code = code;
    button.setAttribute('role', 'menuitem');
    button.textContent = label;
    button.addEventListener('click', async (event) => {
      event.stopPropagation();
      closeMenu();
      await setLanguage(code);
    });
    return button;
  }

  function buildMenu() {
    const menu = $('langMenu');
    if (!menu) return;
    menu.innerHTML = '';
    menu.appendChild(menuItem('auto', t('ui.language.followSystem'), autoMode));
    for (const info of registry.languages || []) {
      const suffix = info.status && info.status !== 'stable' ? ` (${info.status})` : '';
      menu.appendChild(menuItem(info.code, `${info.nativeName}${suffix}`, !autoMode && info.code === current));
    }
  }

  function updateMenuState() {
    const menu = $('langMenu');
    if (!menu) return;
    if (!menu.childElementCount) buildMenu();
    menu.querySelectorAll('.lang-item').forEach((item) => {
      const code = item.dataset.code;
      const active = code === 'auto' ? autoMode : (!autoMode && code === current);
      item.classList.toggle('active', active);
      item.setAttribute('aria-current', active ? 'true' : 'false');
    });
  }

  function buildSelect() {
    const select = $('languageSelect');
    if (!select) return;
    select.innerHTML = '';
    const auto = document.createElement('option');
    auto.value = 'auto';
    auto.textContent = t('ui.language.followSystem');
    select.appendChild(auto);
    for (const info of registry.languages || []) {
      const option = document.createElement('option');
      option.value = info.code;
      option.textContent = info.nativeName;
      select.appendChild(option);
    }
  }

  function updateSelectState() {
    const select = $('languageSelect');
    if (!select) return;
    if (!select.options.length) buildSelect();
    select.value = autoMode ? 'auto' : current;
  }

  function updateNumeralsState() {
    const select = $('numeralsSelect');
    if (select) select.value = numerals;
  }

  function setNumerals(mode, options) {
    const requested = String(mode || '').toLowerCase();
    const next = NUMERAL_MODES.has(requested) ? requested : 'default';
    const opts = options || {};
    if (next === numerals && !opts.force) return true;
    numerals = next;
    if (opts.persist !== false) {
      writeStorage(NUMERAL_KEY, numerals);
      // 手动切换后去掉一次性 ?numerals=，避免刷新时 URL 又覆盖用户选择。
      try {
        const url = new URL(location.href);
        if (url.searchParams.has('numerals')) {
          url.searchParams.delete('numerals');
          history.replaceState(null, '', url);
        }
      } catch (err) { /* 静态文件协议下忽略 */ }
    }
    applyI18n();
    document.dispatchEvent(new CustomEvent('omniform:numeralschange', {
      detail: { mode: numerals, effective: effectiveNumerals() },
    }));
    return true;
  }

  function openMenu() {
    const menu = $('langMenu');
    const button = $('langBtn');
    if (!menu || !button) return;
    updateMenuState();
    menu.hidden = false;
    button.setAttribute('aria-expanded', 'true');
  }

  function closeMenu() {
    const menu = $('langMenu');
    const button = $('langBtn');
    if (menu) menu.hidden = true;
    if (button) button.setAttribute('aria-expanded', 'false');
  }

  function bindMenu() {
    const button = $('langBtn');
    if (!button) return;
    button.addEventListener('click', (event) => {
      event.stopPropagation();
      const menu = $('langMenu');
      if (menu && menu.hidden) openMenu();
      else closeMenu();
    });
    document.addEventListener('click', (event) => {
      const wrap = $('langWrap');
      if (wrap && !wrap.contains(event.target)) closeMenu();
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') closeMenu();
    });
    const select = $('languageSelect');
    if (select) {
      select.addEventListener('change', async (event) => {
        await setLanguage(event.target.value);
      });
    }
    const numeralSelect = $('numeralsSelect');
    if (numeralSelect) {
      numeralSelect.addEventListener('change', (event) => {
        setNumerals(event.target.value);
      });
    }
  }

  async function persistLanguage(code) {
    writeStorage(STORAGE_KEY, code);
    try { localStorage.removeItem(LEGACY_KEY); } catch (err) { /* 忽略 */ }
    // 手动切换后去掉一次性 ?lang=，避免刷新时 URL 又覆盖用户选择。
    try {
      const url = new URL(location.href);
      if (url.searchParams.has('lang')) {
        url.searchParams.delete('lang');
        history.replaceState(null, '', url);
      }
    } catch (err) { /* 静态文件协议下忽略 */ }
    try {
      await fetch('/api/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ language: code }),
      });
    } catch (err) { /* 纯静态运行没有接口，保留 localStorage */ }
  }

  async function setLanguage(code, options) {
    const opts = options || {};
    const requested = String(code || '').toLowerCase() === 'auto' ? 'auto' : normalize(code, false);
    if (!requested) return false;
    autoMode = requested === 'auto';
    const target = autoMode ? resolveAuto() : requested;
    const [nextDict, nextFallback] = await Promise.all([
      loadDict(target),
      loadFallbackDict(target),
    ]);
    current = target;
    dict = nextDict;
    fallbackDict = nextFallback;
    window.OMNI_LANG = current;
    window.OMNI_DICT = { [current]: dict };
    if (opts.persist !== false) await persistLanguage(autoMode ? 'auto' : current);
    applyI18n();
    document.dispatchEvent(new CustomEvent('omniform:languagechange', {
      detail: { code: current, auto: autoMode },
    }));
    return true;
  }

  async function init() {
    document.documentElement.classList.add('i18n-loading');
    await loadRegistry();

    let settings = null;
    try {
      settings = await fetchJson('/api/settings', 3000);
    } catch (err) { /* 静态运行时没有设置接口 */ }

    const urlLang = new URLSearchParams(location.search).get('lang');
    const stored = readStorage(STORAGE_KEY);
    const legacy = readStorage(LEGACY_KEY);
    const raw = urlLang || stored || legacy || settingsLanguage(settings);
    const urlNumerals = new URLSearchParams(location.search).get('numerals');
    const storedNumerals = readStorage(NUMERAL_KEY);
    numerals = NUMERAL_MODES.has(String(urlNumerals || '').toLowerCase())
      ? String(urlNumerals).toLowerCase()
      : (NUMERAL_MODES.has(String(storedNumerals || '').toLowerCase())
        ? String(storedNumerals).toLowerCase()
        : 'default');
    autoMode = String(raw || '').toLowerCase() === 'auto';
    const target = autoMode ? resolveAuto() : (normalize(raw, false) || resolveAuto());
    const [nextDict, nextFallback] = await Promise.all([
      loadDict(target),
      loadFallbackDict(target),
    ]);
    current = target;
    dict = nextDict;
    fallbackDict = nextFallback;
    window.OMNI_LANG = current;
    window.OMNI_DICT = { [current]: dict };
    // 旧版只有 omniform.lang；首次启动时迁移到新 key，后续不再读旧值。
    if (!stored && legacy) {
      writeStorage(STORAGE_KEY, String(legacy).toLowerCase() === 'auto'
        ? 'auto' : (normalize(legacy, false) || current));
      try { localStorage.removeItem(LEGACY_KEY); } catch (err) { /* 忽略 */ }
    }

    buildMenu();
    buildSelect();
    bindMenu();
    applyI18n();
    // 页面初始 HTML 仍是中文；语言包失败时也要解除隐藏，不能留下空白页。
    setTimeout(() => document.documentElement.classList.remove('i18n-loading'), 1200);
    return { code: current, auto: autoMode, registry };
  }

  // 兼容旧调用点：window.t(key)
  window.t = t;
  window.applyI18n = applyI18n;
  window.OMNI_LANG = current;
  window.OmniI18n = {
    init,
    setLanguage,
    setNumerals,
    t,
    applyI18n,
    normalize,
    resolveAuto,
    has: hasKey,
    formatDateTime,
    formatNumber,
    localizeDigits,
    get code() { return current; },
    get auto() { return autoMode; },
    get numerals() { return numerals; },
    get effectiveNumerals() { return effectiveNumerals(); },
    get registry() { return registry; },
    get languages() { return registry.languages || []; },
  };
  window.i18nReady = init().catch((err) => {
    // 任何语言包异常都不能让页面停留在 visibility:hidden。
    document.documentElement.classList.remove('i18n-loading');
    return { code: current, auto: autoMode, registry, error: String(err) };
  });
})();

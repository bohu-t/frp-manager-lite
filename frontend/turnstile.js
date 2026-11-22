/* 人机验证（Cloudflare Turnstile）前端封装 */
(function () {
  const state = { config: null, scriptPromise: null, widgets: new Map() };

  async function config() {
    if (state.config) return state.config;
    try {
      const res = await fetch('/api/security/turnstile', { headers: { 'Accept': 'application/json' } });
      state.config = await res.json();
    } catch (e) {
      state.config = { enabled: false };
    }
    return state.config || { enabled: false };
  }

  function loadScript() {
    if (window.turnstile) return Promise.resolve();
    if (state.scriptPromise) return state.scriptPromise;
    state.scriptPromise = new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
      script.async = true;
      script.defer = true;
      script.onload = () => resolve();
      script.onerror = () => reject(new Error('人机验证脚本加载失败'));
      document.head.appendChild(script);
    });
    return state.scriptPromise;
  }

  async function init(selector, action) {
    const box = document.querySelector(selector);
    if (!box) return { enabled: false };
    const cfg = await config();
    box.innerHTML = '';
    box.classList.add('turnstile-box');
    if (!cfg.enabled) {
      // 未配置密钥时不占位，保持页面干净
      box.style.display = 'none';
      return cfg;
    }
    box.style.display = '';
    try {
      await loadScript();
      const id = window.turnstile.render(box, {
        sitekey: cfg.site_key,
        action: action || 'submit',
        theme: document.documentElement.classList.contains('dark') ? 'dark' : 'light'
      });
      state.widgets.set(selector, id);
    } catch (e) {
      box.textContent = '人机验证加载失败，请刷新重试';
    }
    return cfg;
  }

  function token(selector) {
    const id = state.widgets.get(selector);
    if (id === undefined || !window.turnstile) return '';
    return window.turnstile.getResponse(id) || '';
  }

  function reset(selector) {
    const id = state.widgets.get(selector);
    if (id !== undefined && window.turnstile) window.turnstile.reset(id);
  }

  /* 把 token 塞进提交体；未启用返回 true，未完成验证返回 false */
  async function append(data, selector) {
    const cfg = await config();
    if (!cfg.enabled) return true;
    const value = token(selector);
    if (!value) return false;
    data.turnstile_token = value;
    return true;
  }

  function clearCache() { state.config = null; }

  window.FMLTurnstile = { config, init, token, reset, append, clearCache };
})();
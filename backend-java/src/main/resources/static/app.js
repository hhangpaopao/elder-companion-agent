/* 三页面共用：取演示 token、带 token 调接口、转义与时间格式化。
   演示 token 由 Java 的 /api/dev/token 模拟"上游网关"签发；真实环境由机构网关签发。 */
const App = {
  role: null,
  elderId: null,
  token: null,

  async login(role, elderId) {
    const res = await fetch('/api/dev/token', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ role, elder_id: elderId }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || ('签发 token 失败 HTTP ' + res.status));
    this.token = data.token;
    this.role = role;
    this.elderId = elderId;
    sessionStorage.setItem('token:' + role + ':' + (elderId || ''), data.token);
    return data.claims;
  },

  async call(path, opts = {}) {
    const { method = 'GET', body } = opts;
    const headers = { 'Content-Type': 'application/json' };
    if (this.token) headers.Authorization = 'Bearer ' + this.token;
    let res = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined });
    if (res.status === 401 && !opts._retried) {
      // token 过期/丢失：重新取一次演示 token 再试，不静默失败
      await this.login(this.role, this.elderId);
      return this.call(path, Object.assign({}, opts, { _retried: true }));
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(data.error || ('HTTP ' + res.status));
      err.status = res.status;
      err.type = data.type || '';
      throw err;
    }
    return data;
  },

  esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
    ));
  },

  fmtTime(iso) {
    if (!iso) return '';
    const m = String(iso).match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/);
    return m ? (m[2] + '-' + m[3] + ' ' + m[4] + ':' + m[5]) : String(iso);
  },

  toast(el, text, kind) {
    if (!el) return;
    el.className = 'notice' + (kind === 'info' ? ' info' : '');
    el.textContent = text;
    el.classList.remove('hidden');
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.add('hidden'), 6000);
  },
};

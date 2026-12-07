/* RoboCat API client for studio pages (bearer token from the unified login). */
window.mc = (() => {
  const token = () => document.querySelector('meta[name="mc-token"]')?.content || '';
  async function api(path, opts = {}) {
    const headers = { Accept: 'application/json', ...(opts.headers || {}) };
    if (token()) headers.Authorization = 'Bearer ' + token();
    let body = opts.body;
    if (body && !(body instanceof FormData) && typeof body !== 'string') { headers['Content-Type'] = 'application/json'; body = JSON.stringify(body); }
    const r = await fetch('/api/v1' + path, { method: opts.method || (body ? 'POST' : 'GET'), headers, body });
    if (r.status === 401) { ui.toast('Your session expired — please sign in again', 'bad'); setTimeout(() => { location.href = '/login'; }, 1200); throw new Error('Session expired'); }
    const ct = r.headers.get('content-type') || '';
    const data = ct.includes('json') ? await r.json() : await r.blob();
    if (!r.ok) {
      const d = data && data.detail;
      const err = new Error(typeof d === 'string' ? d : Array.isArray(d) ? d.map((x) => `${(x.loc || []).slice(-1)[0]}: ${x.msg}`).join('; ')
        : d && d.message ? d.message : `Request failed (${r.status})`);
      err.status = r.status; err.data = d;  // e.g. 409 with the numbers behind it
      throw err;
    }
    return data;
  }
  const role = () => document.body.dataset.role;
  async function guard(fn, btn, label) {
    if (btn) ui.busy(btn, true, label);
    try { return await fn(); } catch (e) { ui.toast(e.message, 'bad'); return undefined; } finally { if (btn) ui.busy(btn, false); }
  }
  let centersCache = null;
  async function centers() { if (!centersCache) centersCache = await api('/centers').catch(() => []); return centersCache; }
  const centerName = (list, id) => (list.find((c) => c.id === id) || {}).name || '—';
  const opts = (items, value, empty) => (empty !== undefined ? `<option value="">${ui.esc(empty)}</option>` : '') +
    items.map((i) => `<option value="${ui.esc(i.id)}" ${i.id === value ? 'selected' : ''}>${ui.esc(i.label)}</option>`).join('');
  const pill = (ok, yes, no) => `<span class="badge ${ok ? 'good' : ''}"><span class="dot"></span>${ok ? yes : no}</span>`;
  /* stat tiles: [[label, value, icon, tone], …] */
  const stats = (list) => list.map(([l, v, ic = 'grid', tone = '']) => `<div class="card stat ${tone}"><div class="ico">${ui.icon(ic)}</div>
    <div><div class="val">${ui.esc(v ?? '—')}</div><div class="lbl">${ui.esc(l)}</div></div></div>`).join('');
  const money = (n, cur = 'INR') => { try { return new Intl.NumberFormat(undefined, { style: 'currency', currency: cur, maximumFractionDigits: 2 }).format(n || 0); } catch (e) { return cur + ' ' + (n || 0); } };
  const when = (t) => { if (!t) return ''; const d = new Date(String(t).match(/Z|[+-]\d\d:?\d\d$/) ? t : t + 'Z'); return isNaN(d) ? String(t) : d.toLocaleString(); };
  /* fill a <select> with the parent's children (or visible students) and call fn on change */
  async function childPicker(sel, fn) {
    const kids = await api('/students'); sel.innerHTML = opts(kids.map((k) => ({ id: k.id, label: k.display_name })));
    sel.onchange = () => fn(sel.value).catch((e) => ui.toast(e.message, 'bad'));
    if (kids.length) await fn(sel.value); return kids;
  }
  return { api, role, guard, centers, centerName, opts, pill, stats, money, when, childPicker, resetCenters: () => { centersCache = null; } };
})();

/* unread notification badge in the top bar */
(() => {
  const el = document.getElementById('bellCount'); if (!el || !window.mc) return;
  async function tick() {
    try { const r = await mc.api('/notifications?limit=1'); el.hidden = !r.unread; el.textContent = r.unread > 99 ? '99+' : r.unread;
      document.querySelector('.bell')?.setAttribute('aria-label', `Notifications (${r.unread} unread)`); } catch (e) { /* offline */ }
  }
  window.mcBell = tick; tick(); setInterval(() => { if (!document.hidden) tick(); }, 60000);
})();

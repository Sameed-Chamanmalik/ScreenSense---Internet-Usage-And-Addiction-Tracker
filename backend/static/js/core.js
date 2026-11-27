/* ==========================================================================
   ScreenSense Core JS: State, Navigation, API Helpers, Charts & Modal System
   ========================================================================== */

window.SS = (function () {
  const C = {
    blue: '#6366f1',
    green: '#10b981',
    red: '#f43f5e',
    amber: '#f59e0b',
    purple: '#8b5cf6',
    teal: '#06b6d4',
    gray: '#94a3b8'
  };

  const TINT = {
    blue: 'rgba(99, 102, 241, 0.16)',
    green: 'rgba(16, 185, 129, 0.16)',
    red: 'rgba(244, 63, 94, 0.16)',
    amber: 'rgba(245, 158, 11, 0.16)',
    purple: 'rgba(139, 92, 246, 0.16)',
    teal: 'rgba(6, 182, 212, 0.16)',
    gray: 'rgba(148, 163, 184, 0.12)'
  };

  const PAGES = {
    dashboard:   { title: 'Dashboard',              sub: 'Live overview of your screen time & digital wellness', icon: '📊' },
    syncdash:    { title: 'Sync Dashboard',         sub: 'Holographic addiction score, sleep metrics & mindful habits telemetry', icon: '⚡' },
    screentime:  { title: 'Screen Time',            sub: 'Daily usage trends, sparklines & app breakdown',       icon: '⏱️' },
    sleep:       { title: 'Sleep Analysis',         sub: 'Nightly centroid-time sleep impact model',             icon: '🌙' },
    addiction:   { title: 'Addiction Score',        sub: 'Multi-factor behavioural risk evaluation',            icon: '🧠' },
    wellbeing:   { title: 'Digital Wellbeing',      sub: 'Habit milestones & evidence-based recommendations',   icon: '🌱' },
    parental:    { title: 'Parental Controls',      sub: 'Manage children, devices & application limits',      icon: '🛡️' },
    kids:        { title: 'Kids Addiction Control', sub: 'Real-time supervision, intervention & safety modes',  icon: '🧩' },
    aicoach:     { title: 'AI Coach',               sub: 'Smart Analysis & coaching from real telemetry',        icon: '🤖' },
    devices:     { title: 'Devices & Extension',    sub: 'Paired devices, collector extension & telemetry API', icon: '📱' },
    logs:        { title: 'Activity Stream',        sub: 'Real-time audit log, telemetry pings & SMS alerts',    icon: '📜' },
    admin:       { title: 'Admin Console',          sub: 'Platform user management & system telemetry',          icon: '⚙️' },
    child:       { title: 'My Daily Dashboard',     sub: 'Your screen time, app allowances & sleep rating',      icon: '🙂' },
    research:    { title: 'Research Overview',      sub: 'Aggregated telemetry datasets & anonymised exports',  icon: '🔬' },
    settings:    { title: 'Account Settings',       sub: 'Profile, goals, bedtime targets & notifications',     icon: '🔧' }
  };

  const NAV = {
    parent: ['dashboard', 'syncdash', 'screentime', 'sleep', 'addiction', 'wellbeing', 'parental', 'kids', 'aicoach', 'devices', 'logs', 'settings'],
    admin:  ['dashboard', 'syncdash', 'admin', 'devices', 'research', 'logs', 'settings'],
    child:  ['child', 'syncdash', 'screentime', 'sleep', 'wellbeing', 'logs', 'settings']
  };

  const NAV_LABEL = {
    parent: { syncdash: '⚡ Sync Dashboard' },
    child: { child: 'My Dashboard', syncdash: '⚡ Sync Dashboard', screentime: 'My Usage', sleep: 'Sleep Score', wellbeing: 'Tips & Goals', logs: 'Activity', settings: 'Account Settings' },
    admin: { syncdash: '⚡ Sync Dashboard', devices: 'All Devices', research: 'Telemetry Data' }
  };

  const user = window.SS_USER || {};
  let current = null;
  const charts = {};

  /* ---------- API Wrapper ---------- */
  async function api(path, opts) {
    opts = opts || {};
    const init = {
      method: opts.method || 'GET',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' }
    };
    if (opts.body) init.body = JSON.stringify(opts.body);
    const r = await fetch(path, init);
    if (r.status === 401) {
      window.location = '/login';
      throw new Error('Unauthorized');
    }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || ('Request failed (' + r.status + ')'));
    return j;
  }

  /* ---------- DOM & String Helpers ---------- */
  const $ = (s) => document.querySelector(s);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const spinner = (on) => { const el = $('#spinner'); if (el) el.classList.toggle('hidden', !on); };

  function toast(msg, kind) {
    const container = $('#toasts');
    if (!container) return;
    const el = document.createElement('div');
    el.className = 'toast ' + (kind || 'ok');
    el.textContent = msg;
    container.appendChild(el);
    setTimeout(() => el.remove(), 3800);
  }

  function modal(html) {
    const box = $('#modalBox');
    const root = $('#modalRoot');
    if (!box || !root) return;
    box.innerHTML = html;
    root.classList.remove('hidden');
  }

  function closeModal() {
    const root = $('#modalRoot');
    if (root) root.classList.add('hidden');
  }

  function copyText(text) {
    navigator.clipboard.writeText(text).then(
      () => toast('Copied to clipboard: ' + text, 'ok'),
      () => toast('Failed to copy', 'err')
    );
  }

  function hm(v) {
    if (v == null || isNaN(v) || v === 0) return '0h 00m';
    const h = Math.floor(v), m = Math.round((v - h) * 60);
    return h + 'h ' + String(m).padStart(2, '0') + 'm';
  }

  function mins(v) {
    if (v == null || isNaN(v) || v === 0) return '0 min';
    const h = Math.floor(v / 60), m = Math.round(v % 60);
    return h ? (h + 'h ' + m + 'm') : (m + 'm');
  }

  function clock(f) {
    if (f == null || isNaN(f)) return '00:00';
    let h = Math.floor(f) % 24, m = Math.round((f - Math.floor(f)) * 60);
    if (m === 60) { m = 0; h = (h + 1) % 24; }
    return String(h).padStart(2, '0') + ':' + String(m).padStart(2, '0');
  }

  const dayLabel = (iso) => {
    if (!iso) return '';
    try {
      return new Date(iso + 'T00:00:00').toLocaleDateString(undefined, { weekday: 'short', day: 'numeric' });
    } catch (e) {
      return iso;
    }
  };

  const when = (ts) => {
    if (!ts) return '—';
    try {
      return new Date(ts.replace(' ', 'T')).toLocaleString(undefined, {
        month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'
      });
    } catch (e) {
      return ts;
    }
  };

  const initials = (n) => (n || 'U').split(' ').map(x => x[0]).slice(0, 2).join('').toUpperCase();

  /* ---------- Component Templates ---------- */
  function statCard(accent, iconBg, emoji, label, value, sub, delta, deltaType) {
    const a = C[accent] || accent || C.blue;
    const bg = TINT[iconBg] || iconBg || TINT.blue;
    const d = delta ? '<div class="sd ' + (deltaType || 'flat') + '">' + esc(delta) + '</div>' : '';
    return '<div class="stat" style="--sc:' + a + '">' +
      '<div class="si" style="background:' + bg + '">' + emoji + '</div>' +
      '<div class="sl">' + esc(label) + '</div>' +
      '<div class="sv">' + esc(value) + '</div>' +
      '<div class="ss">' + esc(sub || '') + '</div>' + d + '</div>';
  }

  function appListHtml(apps) {
    if (!apps || !apps.length) {
      return '<div class="zero-state" style="padding:20px 10px">' +
             '<div class="zero-icon">📱</div>' +
             '<h4>No apps recorded yet</h4>' +
             '<p>Sessions tracked from your extension or manual entry will show up here.</p>' +
             '</div>';
    }
    const max = Math.max.apply(null, apps.map(a => a.minutes || 0)) || 1;
    return '<div class="app-list">' + apps.map(a =>
      '<div class="app-row">' +
        '<span class="ae">' + (a.emoji || '📱') + '</span>' +
        '<span>' +
          '<div style="display:flex;justify-content:space-between">' +
            '<span class="an">' + esc(a.name || a.app) + '</span>' +
            '<span class="ac">' + esc(a.category || '') + '</span>' +
          '</div>' +
          '<span class="bar"><i style="width:' + Math.min(100, Math.round((a.minutes / max) * 100)) + '%"></i></span>' +
        '</span>' +
        '<span class="amv">' + mins(a.minutes) + '</span>' +
      '</div>').join('') + '</div>';
  }

  function card(title, sub, body, action) {
    return '<section class="card">' +
      '<div class="card-head">' +
        '<div><h3>' + esc(title) + '</h3>' + (sub ? '<p>' + esc(sub) + '</p>' : '') + '</div>' +
        (action || '') +
      '</div>' + body +
    '</section>';
  }

  /* ---------- Chart Setup ---------- */
  function chart(id, cfg) {
    const el = document.getElementById(id);
    if (!el) return;
    if (charts[id]) charts[id].destroy();
    Chart.defaults.font.family = "'Plus Jakarta Sans', sans-serif";
    Chart.defaults.font.size = 11.5;
    Chart.defaults.color = '#94a3b8';
    charts[id] = new Chart(el, cfg);
  }

  function destroyCharts() {
    Object.keys(charts).forEach(k => {
      try { charts[k].destroy(); } catch (e) {}
      delete charts[k];
    });
  }

  const gridOpt = { grid: { color: 'rgba(255, 255, 255, 0.06)' }, border: { display: false } };
  const noGrid = { grid: { display: false }, border: { display: false } };

  /* ---------- Navigation Flow ---------- */
  function buildNav() {
    const items = NAV[user.role] || NAV.parent;
    const labels = NAV_LABEL[user.role] || {};
    const navEl = $('#nav');
    if (!navEl) return;
    navEl.innerHTML = items.map(k =>
      '<button class="nav-item" data-page="' + k + '">' +
        '<span class="ni">' + (PAGES[k] ? PAGES[k].icon : '📌') + '</span>' +
        esc(labels[k] || (PAGES[k] ? PAGES[k].title : k)) +
      '</button>').join('');

    navEl.querySelectorAll('.nav-item').forEach(b => {
      b.onclick = () => go(b.dataset.page);
    });
  }

  function allowed(page) {
    return (NAV[user.role] || NAV.parent).indexOf(page) !== -1;
  }

  async function go(page) {
    if (!allowed(page)) page = (NAV[user.role] || NAV.parent)[0];
    current = page;
    history.replaceState({}, '', '/app/' + page);
    $('#nav').querySelectorAll('.nav-item').forEach(b =>
      b.classList.toggle('active', b.dataset.page === page));

    const labels = NAV_LABEL[user.role] || {};
    $('#pageTitle').textContent = labels[page] || PAGES[page].title;
    $('#pageSub').textContent = PAGES[page].sub;

    destroyCharts();
    $('#page').innerHTML = '';
    spinner(true);
    try {
      const renderFn = SSPages['render_' + page];
      if (typeof renderFn === 'function') {
        await renderFn();
      } else {
        $('#page').innerHTML = '<div class="banner banner-amber">⚠️ Page renderer not found</div>';
      }
    } catch (e) {
      $('#page').innerHTML = '<div class="banner banner-red">⚠️ Error: ' + esc(e.message) + '</div>';
      toast(e.message, 'err');
    } finally {
      spinner(false);
    }
  }

  /* ---------- Notifications & Alert Poller ---------- */
  async function loadNotifs() {
    let d;
    try { d = await api('/api/notifications'); } catch (e) { return; }
    const badge = $('#bellCount');
    if (badge) {
      badge.textContent = d.unread;
      badge.classList.toggle('hidden', !d.unread);
    }
    const list = $('#notifList');
    if (list) {
      list.innerHTML = d.notifications && d.notifications.length
        ? d.notifications.map(n =>
            '<div class="np-item ' + (n.is_read ? '' : 'unread') + '" data-nid="' + n.id + '">' +
              '<span style="font-size:18px">' + (n.icon || '🔔') + '</span>' +
              '<div>' +
                '<b>' + esc(n.title) + '</b>' +
                '<p>' + esc(n.body) + '</p>' +
                '<time>' + when(n.created_at) + ' · ' + esc(n.ntype) + '</time>' +
              '</div>' +
            '</div>').join('')
        : '<div class="np-item"><span>✅</span><div><b>All caught up</b><p>No unread notifications.</p></div></div>';

      list.querySelectorAll('[data-nid]').forEach(el => el.onclick = async () => {
        await api('/api/notifications/read', { method: 'POST', body: { id: Number(el.dataset.nid) } });
        loadNotifs();
      });
    }
  }

  /* ---------- Interactive Modals ---------- */
  function logSessionModal() {
    modal('<h3>＋ Log a Browsing / App Session</h3>' +
      '<div class="stack">' +
        '<label>Application or Website Name<input id="msApp" placeholder="e.g. YouTube, Free Fire, Chrome"></label>' +
        '<label>Category<select id="msCat">' +
          ['Social Media', 'Video', 'Games', 'Productivity', 'Education', 'Other']
            .map(c => '<option value="' + c + '">' + c + '</option>').join('') +
        '</select></label>' +
        '<label>Duration (Minutes)<input id="msDur" type="number" min="1" max="1440" value="30"></label>' +
      '</div>' +
      '<div class="modal-actions">' +
        '<button class="btn" data-close="1">Cancel</button>' +
        '<button class="btn btn-primary" id="msSave">Save Session</button>' +
      '</div>');

    $('#msSave').onclick = async () => {
      const appName = $('#msApp').value.trim();
      const dur = Number($('#msDur').value);
      if (!appName) { toast('App name is required', 'err'); return; }
      if (dur <= 0) { toast('Duration must be greater than 0', 'err'); return; }

      try {
        await api('/api/session', {
          method: 'POST',
          body: {
            app_name: appName,
            category: $('#msCat').value,
            duration: dur
          }
        });
        closeModal();
        toast('Session recorded for ' + appName, 'ok');
        loadNotifs();
        go(current);
      } catch (e) {
        toast(e.message, 'err');
      }
    };
  }

  function showDevicePairModal(dev) {
    modal('<h3>📱 Device Pairing & Extension Setup</h3>' +
      '<div class="stack">' +
        '<div class="banner banner-green">✅ <div><b>Device Created: ' + esc(dev.device_name) + '</b><br>Use this token in your Chrome extension or telemetry client.</div></div>' +
        '<div>' +
          '<label>Pairing Device Token (Click to Copy)</label>' +
          '<div style="display:flex;gap:8px;align-items:center;margin-top:6px">' +
            '<span class="token" style="font-size:14px;flex:1" data-copy="' + esc(dev.device_token) + '">🔑 ' + esc(dev.device_token) + '</span>' +
            '<button class="btn btn-primary btn-sm" id="btnCopyToken">Copy</button>' +
          '</div>' +
        '</div>' +
        '<div class="tip" style="margin-top:6px">' +
          '<h4>Setup Steps:</h4>' +
          '<ol style="font-size:12.5px;color:var(--text-muted);padding-left:18px;display:grid;gap:6px;margin-top:6px">' +
            '<li>Open Chrome and navigate to <code>chrome://extensions</code></li>' +
            '<li>Enable <b>Developer mode</b> and click <b>Load unpacked</b> &rarr; select the <code>extension/</code> folder.</li>' +
            '<li>Click the ScreenSense puzzle icon in the toolbar, enter Token <code>' + esc(dev.device_token) + '</code> and URL <code>http://127.0.0.1:5000</code>.</li>' +
            '<li>Click <b>Save</b> &mdash; browsing telemetry will begin streaming live!</li>' +
          '</ol>' +
        '</div>' +
      '</div>' +
      '<div class="modal-actions">' +
        '<button class="btn btn-primary" data-close="1">Done</button>' +
      '</div>');

    $('#btnCopyToken').onclick = () => copyText(dev.device_token);
  }

  function pdfReport() {
    toast('Preparing printable report view…', 'ok');
    setTimeout(() => window.print(), 400);
  }

  /* ---------- Application Boot ---------- */
  function boot() {
    if ($('#userName')) $('#userName').textContent = user.name || 'User';
    if ($('#userRole')) $('#userRole').textContent = user.role || 'Guest';
    if ($('#userAvatar')) $('#userAvatar').textContent = initials(user.name);

    buildNav();

    if ($('#logoutBtn')) {
      $('#logoutBtn').onclick = async () => {
        await api('/api/auth/logout', { method: 'POST' });
        window.location = '/login';
      };
    }

    if ($('#logSessionBtn')) $('#logSessionBtn').onclick = logSessionModal;

    if ($('#bellBtn')) {
      $('#bellBtn').onclick = (e) => {
        e.stopPropagation();
        $('#notifPanel').classList.toggle('hidden');
      };
    }

    if ($('#markAll')) {
      $('#markAll').onclick = async () => {
        await api('/api/notifications/read', { method: 'POST', body: {} });
        loadNotifs();
        toast('All notifications marked read', 'ok');
      };
    }

    document.addEventListener('click', (e) => {
      if (!e.target.closest('.bell-wrap') && $('#notifPanel')) {
        $('#notifPanel').classList.add('hidden');
      }
      if (e.target.dataset && e.target.dataset.close) closeModal();
      if (e.target.dataset && e.target.dataset.copy) copyText(e.target.dataset.copy);
    });

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') closeModal();
    });

    loadNotifs();
    setInterval(loadNotifs, 40000);

    go(window.SS_START || (NAV[user.role] || NAV.parent)[0]);
  }

  return {
    api, go, boot, toast, modal, closeModal, spinner, statCard, appListHtml, card,
    chart, gridOpt, noGrid, C, TINT, esc, hm, mins, clock, dayLabel, when, initials,
    user, PAGES, loadNotifs, pdfReport, copyText, showDevicePairModal, logSessionModal, $
  };
})();

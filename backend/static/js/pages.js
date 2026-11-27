/* ==========================================================================
   ScreenSense Page Renderers: Real Telemetry Views, Parental & Child Flows
   ========================================================================== */

window.SSPages = (function () {
  const S = window.SS, $ = S.$, esc = S.esc, C = S.C;
  const P = () => document.getElementById('page');
  const set = (html) => { const p = P(); if (p) p.innerHTML = html; };

  /* ================= 1. DASHBOARD ================= */
  async function render_dashboard(cid) {
    if (cid !== undefined) window._selectedChildId = cid;
    const q = window._selectedChildId ? '?child_id=' + window._selectedChildId : '';
    const d = await S.api('/api/dashboard' + q);
    const st = d.stats;
    const diff = st.daily_avg - (st.daily_avg_prev || 0);
    const deltaTxt = (diff >= 0 ? '▲ ' : '▼ ') + Math.abs(diff).toFixed(1) + 'h vs last week';

    const childSelectorHtml = (d.children && d.children.length) ? (
      '<div class="flexwrap" style="align-items:center;gap:8px;margin-bottom:18px;background:rgba(255,255,255,0.04);border:1px solid var(--card-border);padding:10px 16px;border-radius:12px">' +
        '<span style="font-size:12px;font-weight:700;color:var(--text-muted);letter-spacing:0.5px">VIEW PROFILE:</span>' +
        '<button class="btn btn-sm ' + (!d.active_child ? 'btn-primary' : 'btn-ghost') + '" id="btnDashSelf">👤 My Personal Usage</button>' +
        d.children.map(c =>
          '<button class="btn btn-sm ' + (d.active_child && d.active_child.id === c.id ? 'btn-primary' : 'btn-ghost') + '" data-dashchild="' + c.id + '">' +
            c.avatar + ' ' + esc(c.name) + (d.active_child && d.active_child.id === c.id ? ' (Active)' : '') +
          '</button>'
        ).join('') +
      '</div>'
    ) : '';

    set(
      childSelectorHtml +
      '<div class="grid g4">' +
        S.statCard('blue', 'blue', '⏱️', 'Screen Time Today', S.hm(st.daily_avg),
                   'Daily Goal: ' + st.daily_goal + 'h', deltaTxt, diff >= 0 ? 'up' : 'down') +
        S.statCard('amber', 'amber', '👆', 'Pickups / Unlocks', st.pickups || 0,
                   'Tracked sessions', '', 'flat') +
        S.statCard('red', 'red', '🧠', 'Addiction Risk Index', (st.addiction_score || 0) + '/100',
                   (st.addiction_score < 40 ? 'Low risk' : st.addiction_score < 70 ? 'Moderate risk' : 'Elevated risk'), '', 'flat') +
        S.statCard('green', 'green', '🌙', 'Sleep Rating', (st.sleep_score || 85) + '/100',
                   'Centroid-based model', '', 'flat') +
      '</div>' +
      '<div class="grid g21">' +
        S.card('Weekly Screen Time Activity', 'Daily hours against target goal',
               '<div class="chart-box"><canvas id="cWeek"></canvas></div>') +
        S.card('Category Breakdown', 'Share of total active screen time',
               '<div class="chart-box"><canvas id="cCat"></canvas></div>') +
      '</div>' +
      '<div class="grid g21">' +
        S.card('Hourly Activity Distribution', 'Average screen minutes across 24 hours',
               '<div class="chart-box"><canvas id="cHour"></canvas></div>') +
        S.card('Top Applications & Sites', 'Last 7 days active usage',
               S.appListHtml(d.top_apps)) +
      '</div>');

    // Week Chart
    S.chart('cWeek', {
      type: 'bar',
      data: {
        labels: d.week.map(w => S.dayLabel(w.date)),
        datasets: [
          {
            label: 'Hours',
            data: d.week.map(w => w.hours),
            backgroundColor: d.week.map(w => w.hours > st.daily_goal ? 'rgba(244, 63, 94, 0.7)' : 'rgba(99, 102, 241, 0.75)'),
            hoverBackgroundColor: d.week.map(w => w.hours > st.daily_goal ? '#f43f5e' : '#6366f1'),
            borderRadius: 8,
            borderSkipped: false
          },
          {
            label: 'Goal Line',
            type: 'line',
            data: d.week.map(() => st.daily_goal),
            borderColor: C.green,
            borderDash: [6, 5],
            pointRadius: 0,
            borderWidth: 2
          }
        ]
      },
      options: {
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: { x: S.noGrid, y: Object.assign({ beginAtZero: true, suggestedMax: Math.max(5, st.daily_goal + 2) }, S.gridOpt) }
      }
    });

    // Category Donut
    const hasCatData = d.categories && d.categories.length > 0;
    const catLabels = hasCatData ? d.categories.map(c => c.category) : ['Productivity', 'Social Media', 'Other'];
    const catMins = hasCatData ? d.categories.map(c => c.minutes) : [1, 0, 0];

    S.chart('cCat', {
      type: 'doughnut',
      data: {
        labels: catLabels,
        datasets: [{
          data: catMins,
          backgroundColor: [C.blue, C.purple, C.amber, C.green, C.teal, C.red],
          borderWidth: 0,
          hoverOffset: 4
        }]
      },
      options: {
        maintainAspectRatio: false,
        cutout: '68%',
        plugins: {
          legend: { position: 'bottom', labels: { boxWidth: 10, padding: 12, color: '#94a3b8' } }
        }
      }
    });

    // Hourly Line
    S.chart('cHour', {
      type: 'line',
      data: {
        labels: d.hourly.map((_, i) => String(i).padStart(2, '0') + ':00'),
        datasets: [{
          data: d.hourly,
          borderColor: C.blue,
          backgroundColor: 'rgba(99, 102, 241, 0.15)',
          fill: true,
          tension: 0.4,
          pointRadius: 2,
          pointHoverRadius: 6,
          borderWidth: 2.5
        }]
      },
      options: {
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: { x: S.noGrid, y: Object.assign({ beginAtZero: true }, S.gridOpt) }
      }
    });

    const p = P();
    if (p) {
      const bSelf = p.querySelector('#btnDashSelf');
      if (bSelf) bSelf.onclick = () => render_dashboard(null);
      p.querySelectorAll('[data-dashchild]').forEach(btn => {
        btn.onclick = () => render_dashboard(parseInt(btn.dataset.dashchild));
      });
    }
  }

  /* ================= 2. SCREEN TIME ================= */
  function heatmapHtml(days, goal) {
    if (!days || !days.length) return '<p class="muted">No calendar data yet.</p>';
    const cells = days.map(d =>
      '<div class="hm-cell hm-l' + d.level + '" title="' + d.date + ' · ' +
      (d.hours == null || d.hours === 0 ? 'No activity' : d.hours.toFixed(1) + 'h') + '"></div>').join('');

    const months = [];
    let lastM = -1;
    days.forEach((d, i) => {
      const m = new Date(d.date + 'T00:00:00').getMonth();
      if (m !== lastM && i % 7 < 3) {
        months.push(new Date(d.date + 'T00:00:00').toLocaleDateString(undefined, { month: 'short' }));
        lastM = m;
      }
    });

    return '<div class="hm-wrap">' +
      '<div class="hm-months">' + months.map(m => '<span style="width:62px">' + m + '</span>').join('') + '</div>' +
      '<div class="hm-flex">' +
        '<div class="hm-days">' + ['S','M','T','W','T','F','S'].map(x => '<span>' + x + '</span>').join('') + '</div>' +
        '<div class="hm">' + cells + '</div>' +
      '</div>' +
      '<div class="hm-legend">' +
        '<span>Less</span>' +
        '<span class="hm-cell"></span>' +
        '<span class="hm-cell hm-l1"></span>' +
        '<span class="hm-cell hm-l2"></span>' +
        '<span class="hm-cell hm-l3"></span>' +
        '<span class="hm-cell hm-l4"></span>' +
        '<span>More &middot; Red = Above ' + goal + 'h Target</span>' +
      '</div>' +
    '</div>';
  }

  // ---- Screen Time tab state ----
  window._stTab = window._stTab || 'daily';   // 'daily' | 'weekly'
  window._stDate = window._stDate || new Date().toISOString().slice(0, 10);

  function _stTabBar(active) {
    return (
      '<div id="stTabBar" style="display:flex;gap:0;margin-bottom:20px;background:rgba(255,255,255,0.04);' +
      'border:1px solid var(--card-border);border-radius:12px;overflow:hidden;width:fit-content">' +
        '<button id="stTabDaily" class="btn btn-sm ' + (active === 'daily'  ? 'btn-primary' : 'btn-ghost') +
        '" style="border-radius:0;border:none;padding:9px 22px">📅 Daily</button>' +
        '<button id="stTabWeekly" class="btn btn-sm ' + (active === 'weekly' ? 'btn-primary' : 'btn-ghost') +
        '" style="border-radius:0;border-left:1px solid var(--card-border);border-right:none;border-top:none;border-bottom:none;padding:9px 22px">📆 Weekly</button>' +
      '</div>'
    );
  }

  function _stChildSelector(children, activeChild) {
    if (!children || !children.length) return '';
    return (
      '<div class="flexwrap" style="align-items:center;gap:8px;margin-bottom:18px;' +
      'background:rgba(255,255,255,0.04);border:1px solid var(--card-border);padding:10px 16px;border-radius:12px">' +
        '<span style="font-size:12px;font-weight:700;color:var(--text-muted);letter-spacing:0.5px">VIEW PROFILE:</span>' +
        '<button class="btn btn-sm ' + (!activeChild ? 'btn-primary' : 'btn-ghost') + '" id="btnScreenSelf">👤 My Usage</button>' +
        children.map(c =>
          '<button class="btn btn-sm ' + (activeChild && activeChild.id === c.id ? 'btn-primary' : 'btn-ghost') +
          '" data-screenchild="' + c.id + '">' +
          c.avatar + ' ' + esc(c.name) + (activeChild && activeChild.id === c.id ? ' (Active)' : '') +
          '</button>'
        ).join('') +
      '</div>'
    );
  }

  function _stPdfBtn(mode, dateStr, childId) {
    const q = '?mode=' + mode + '&date=' + dateStr + (childId ? '&child_id=' + childId : '');
    return (
      '<a href="/api/screentime/pdf' + q + '" target="_blank" rel="noopener" ' +
      'class="btn btn-sm btn-ghost" style="margin-left:auto;text-decoration:none" id="btnStPdf">' +
      '⬇️ Download PDF Report</a>'
    );
  }

  function _fmtMins(m) {
    m = Math.round(m || 0);
    if (m < 60) return m + ' min';
    return (m / 60).toFixed(1) + 'h (' + m + ' min)';
  }

  // -----------------------------------------------------------------------
  // DAILY TAB
  // -----------------------------------------------------------------------
  async function _renderStDaily(childId) {
    const dateVal = window._stDate;
    const q = '?date=' + dateVal + (childId ? '&child_id=' + childId : '');
    const d = await S.api('/api/screentime/daily' + q);

    const cid = d.active_child ? d.active_child.id : null;
    const totalHours = (d.total_minutes / 60).toFixed(2);
    const hasData = d.breakdown && d.breakdown.length > 0;

    const tableHtml = hasData
      ? '<div class="table-wrap"><table><thead><tr>' +
          '<th>App / Website</th><th>Category</th><th>Sessions</th>' +
          '<th>Duration</th><th style="width:36%">Proportion</th>' +
        '</tr></thead><tbody>' +
        d.breakdown.map(b =>
          '<tr>' +
            '<td><span style="font-size:16px;margin-right:8px">' + b.emoji + '</span><b>' + esc(b.app) + '</b></td>' +
            '<td class="muted">' + esc(b.category) + '</td>' +
            '<td>' + b.sessions + '</td>' +
            '<td><b>' + _fmtMins(b.minutes) + '</b></td>' +
            '<td><div class="row-between">' +
              '<span class="bar" style="flex:1;margin:0"><i style="width:' + Math.min(100, b.pct * 2.5) + '%"></i></span>' +
              '<span style="font-size:12px;width:44px;text-align:right">' + b.pct + '%</span>' +
            '</div></td>' +
          '</tr>'
        ).join('') +
        '</tbody></table></div>'
      : '<div class="zero-state"><div class="zero-icon">📊</div>' +
        '<h4>No Sessions on ' + dateVal + '</h4>' +
        '<p>No usage data was recorded for this child on the selected date.<br>' +
        'Try a different date or ensure the device is paired and sending telemetry.</p></div>';

    const p = P();
    if (!p) return;

    const contentEl = p.querySelector('#stContent');
    if (!contentEl) return;

    contentEl.innerHTML =
      _stChildSelector(d.children, d.active_child) +
      '<div style="display:flex;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:20px">' +
        _stTabBar('daily') +
        '<div style="display:flex;align-items:center;gap:8px;margin-left:8px">' +
          '<label style="font-size:13px;font-weight:600;color:var(--text-muted)">Date:</label>' +
          '<input type="date" id="stDatePicker" value="' + dateVal + '"' +
          (d.first_date ? ' min="' + d.first_date + '"' : '') +
          ' max="' + new Date().toISOString().slice(0,10) + '"' +
          ' style="background:rgba(255,255,255,0.07);border:1px solid var(--card-border);' +
          'border-radius:8px;padding:7px 12px;color:var(--text);font-size:13px;cursor:pointer">' +
        '</div>' +
        _stPdfBtn('daily', dateVal, cid) +
      '</div>' +

      (hasData
        ? '<div style="display:flex;gap:16px;flex-wrap:wrap;margin-bottom:20px">' +
            '<div class="card" style="flex:1;min-width:160px;padding:18px 24px">' +
              '<div style="font-size:12px;font-weight:700;color:var(--text-muted);letter-spacing:.5px;margin-bottom:6px">TOTAL TODAY</div>' +
              '<div style="font-size:28px;font-weight:800;color:var(--accent)">' + _fmtMins(d.total_minutes) + '</div>' +
            '</div>' +
            '<div class="card" style="flex:1;min-width:160px;padding:18px 24px">' +
              '<div style="font-size:12px;font-weight:700;color:var(--text-muted);letter-spacing:.5px;margin-bottom:6px">APPS / SITES</div>' +
              '<div style="font-size:28px;font-weight:800;color:#8b5cf6">' + d.breakdown.length + '</div>' +
            '</div>' +
            '<div class="card" style="flex:1;min-width:160px;padding:18px 24px">' +
              '<div style="font-size:12px;font-weight:700;color:var(--text-muted);letter-spacing:.5px;margin-bottom:6px">SESSIONS</div>' +
              '<div style="font-size:28px;font-weight:800;color:#06b6d4">' +
              d.breakdown.reduce((a, b) => a + b.sessions, 0) + '</div>' +
            '</div>' +
          '</div>'
        : '') +

      S.card('Daily App Usage — ' + dateVal,
             hasData ? 'Real telemetry from sessions_log · ' + totalHours + 'h total' : 'No data for selected date',
             tableHtml);

    // Wire up date picker
    const picker = p.querySelector('#stDatePicker');
    if (picker) {
      picker.onchange = () => {
        window._stDate = picker.value;
        _renderStDaily(window._selectedChildId || null);
      };
    }
    // Wire up tab buttons
    _stWireTabBtns(p);
    // Wire up child selectors
    _stWireChildBtns(p);
  }

  // -----------------------------------------------------------------------
  // WEEKLY TAB
  // -----------------------------------------------------------------------
  async function _renderStWeekly(childId) {
    const qChild = childId ? '&child_id=' + childId : '';
    const [d, hmap] = await Promise.all([
      S.api('/api/screentime?period=week' + qChild),
      S.api('/api/heatmap?days=84' + qChild)
    ]);

    const cid = d.active_child ? d.active_child.id : null;
    const today = new Date().toISOString().slice(0,10);

    const p = P();
    if (!p) return;
    const contentEl = p.querySelector('#stContent');
    if (!contentEl) return;

    contentEl.innerHTML =
      _stChildSelector(d.children, d.active_child) +
      '<div style="display:flex;align-items:center;flex-wrap:wrap;gap:12px;margin-bottom:20px">' +
        _stTabBar('weekly') +
        _stPdfBtn('weekly', today, cid) +
      '</div>' +

      S.card('84-Day Telemetry Calendar Heatmap', 'Calculated continuously from recorded sessions',
             heatmapHtml(hmap.days, hmap.goal)) +
      '<div class="grid g21">' +
        S.card('Daily Usage Trend Line', 'Real hours against goal',
               '<div class="chart-box"><canvas id="cTrend"></canvas></div>') +
        S.card('Category Sparklines (14 Days)', 'Daily active minutes per category',
               '<div class="stack">' + ['Social Media', 'Video', 'Productivity', 'Games'].map((c, i) =>
                 '<div><div class="row-between"><b style="font-size:13px">' + c + '</b>' +
                 '<span class="muted" style="font-size:12px">' +
                 S.mins((d.sparklines[c] || []).reduce((a, b) => a + b, 0)) + ' total</span></div>' +
                 '<div class="chart-sm"><canvas id="cSpark' + i + '"></canvas></div></div>').join('') +
               '</div>') +
      '</div>' +
      S.card('Application & Website Breakdown (7 Days)',
             'Total logged time: ' + S.mins(d.total_minutes) + ' this week',
             d.breakdown.length
               ? '<div class="table-wrap"><table><thead><tr>' +
                 '<th>App / Website</th><th>Category</th><th>Sessions</th>' +
                 '<th>Duration</th><th style="width:36%">Proportion</th>' +
                 '</tr></thead><tbody>' +
                 d.breakdown.map(b =>
                   '<tr><td><span style="font-size:16px;margin-right:8px">' + b.emoji + '</span><b>' + esc(b.app) + '</b></td>' +
                   '<td class="muted">' + esc(b.category) + '</td>' +
                   '<td>' + b.sessions + '</td>' +
                   '<td>' + S.mins(b.minutes) + '</td>' +
                   '<td><div class="row-between"><span class="bar" style="flex:1;margin:0"><i style="width:' +
                   Math.min(100, b.pct * 2.5) + '%"></i></span>' +
                   '<span style="font-size:12px;width:44px;text-align:right">' + b.pct + '%</span>' +
                   '</div></td></tr>').join('') +
                 '</tbody></table></div>'
               : '<div class="zero-state"><div class="zero-icon">📊</div><h4>No Sessions Recorded Yet</h4>' +
                 '<p>Use the ScreenSense extension or click "＋ Log session" to start collecting usage data.</p></div>');

    S.chart('cTrend', {
      type: 'line',
      data: {
        labels: d.trend.map(t => S.dayLabel(t.date)),
        datasets: [
          { label: 'Hours', data: d.trend.map(t => t.hours), borderColor: C.blue,
            tension: 0.38, backgroundColor: 'rgba(99,102,241,0.15)', fill: true,
            borderWidth: 2.5, pointRadius: 4, pointHoverRadius: 7 },
          { label: 'Goal', data: d.trend.map(() => d.goal), borderColor: C.green,
            borderDash: [6, 5], pointRadius: 0, borderWidth: 2 }
        ]
      },
      options: {
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: { x: S.noGrid, y: Object.assign({ beginAtZero: true }, S.gridOpt) }
      }
    });

    ['Social Media', 'Video', 'Productivity', 'Games'].forEach((c, i) => {
      const col = [C.purple, C.amber, C.teal, C.red][i];
      const dataArr = d.sparklines[c] || Array(14).fill(0);
      S.chart('cSpark' + i, {
        type: 'line',
        data: {
          labels: dataArr.map((_, k) => k),
          datasets: [{ data: dataArr, borderColor: col, backgroundColor: col + '22',
                       fill: true, tension: 0.4, pointRadius: 0, borderWidth: 2 }]
        },
        options: {
          maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: { x: { display: false }, y: { display: false } }
        }
      });
    });

    // Wire up tabs & child selector
    _stWireTabBtns(p);
    _stWireChildBtns(p);
  }

  // -----------------------------------------------------------------------
  // Wire helpers
  // -----------------------------------------------------------------------
  function _stWireTabBtns(p) {
    const tabDaily  = p.querySelector('#stTabDaily');
    const tabWeekly = p.querySelector('#stTabWeekly');
    if (tabDaily)  tabDaily.onclick  = () => { window._stTab = 'daily';  _renderStDaily(window._selectedChildId || null); };
    if (tabWeekly) tabWeekly.onclick = () => { window._stTab = 'weekly'; _renderStWeekly(window._selectedChildId || null); };
  }

  function _stWireChildBtns(p) {
    const bSelf = p.querySelector('#btnScreenSelf');
    if (bSelf) bSelf.onclick = () => { window._selectedChildId = null; render_screentime(null); };
    p.querySelectorAll('[data-screenchild]').forEach(btn => {
      btn.onclick = () => {
        window._selectedChildId = parseInt(btn.dataset.screenchild);
        render_screentime(window._selectedChildId);
      };
    });
  }

  // -----------------------------------------------------------------------
  // MAIN ENTRY — render_screentime
  // -----------------------------------------------------------------------
  async function render_screentime(cid) {
    if (cid !== undefined) window._selectedChildId = cid;
    // Scaffold the shell with a content slot
    set('<div id="stContent"></div>');
    if (window._stTab === 'weekly') {
      await _renderStWeekly(window._selectedChildId || null);
    } else {
      await _renderStDaily(window._selectedChildId || null);
    }
  }

  /* ================= 3. SLEEP ANALYSIS ================= */
  async function render_sleep() {
    const d = await S.api('/api/sleep');
    const m = d.metrics;
    const met = (l, v, sub) => '<div class="metric"><div class="ml">' + l + '</div><div class="mv">' +
      v + '</div><div class="md">' + sub + '</div></div>';

    set(
      '<div class="banner banner-blue">🌙 <div><b>Centroid-Time Sleep Model:</b> Usage centroid is the duration-weighted median hour of screen activity. ' +
      'When your centroid shifts past 22:00, melatonin suppression causes delayed sleep onset and reduces restorative sleep.</div></div>' +
      S.card('Sleep Quality Indicators', 'Calculated from nightly telemetry logs',
             '<div class="grid g3">' +
               met('Usage Centroid', m.centroid_label, m.centroid_time > 22 ? 'Late night &mdash; sleep delay risk' : 'Within healthy window') +
               met('Inferred Bedtime', m.bedtime_label, 'Detected from last screen session') +
               met('Sleep Duration', m.avg_sleep_hours + ' h', 'Standard target: 8.0 h') +
               met('Sleep Latency', m.sleep_latency_min + ' min', 'Estimated time to fall asleep') +
               met('Target Wake Time', m.wake_time, 'From account preferences') +
               met('Sleep Rating', m.sleep_score + '/100', m.sleep_score >= 75 ? 'Optimal sleep quality' : 'Needs earlier wind-down') +
             '</div>') +
      '<div class="grid g2">' +
        S.card('Late Phone Use vs Bedtime', 'Scatter correlation of evening usage after 21:00 vs bedtime',
               '<div class="chart-box"><canvas id="cScatter"></canvas></div>') +
        S.card('8-Week Sleep Duration Trend', 'Average sleep hours vs 8h target',
               '<div class="chart-box"><canvas id="cSleepTrend"></canvas></div>') +
      '</div>' +
      S.card('Scientific Methodology', d.research.method,
             '<p style="font-size:13.5px;line-height:1.75;margin:0" class="muted"><b>' + esc(d.research.title) + '</b><br>' +
             esc(d.research.finding) + '<br><br>ScreenSense continuously recalculates nightly centroid times from session timestamps. ' +
             'Late sessions directly impact the sleep rating to encourage healthy evening wind-down habits.</p>'));

    S.chart('cScatter', {
      type: 'scatter',
      data: {
        datasets: [{
          label: 'Nightly Record',
          data: d.scatter.map(p => ({ x: p.late_use, y: p.bedtime })),
          backgroundColor: 'rgba(139, 92, 246, 0.75)',
          pointRadius: 6,
          pointHoverRadius: 9
        }]
      },
      options: {
        maintainAspectRatio: false,
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              label: (c) => c.parsed.x.toFixed(1) + 'h late use &rarr; Bedtime: ' + S.clock(c.parsed.y)
            }
          }
        },
        scales: {
          x: Object.assign({ title: { display: true, text: 'Hours used after 21:00', color: '#94a3b8' }, beginAtZero: true }, S.gridOpt),
          y: Object.assign({ title: { display: true, text: 'Bedtime (24h clock)', color: '#94a3b8' }, ticks: { callback: (v) => S.clock(v) } }, S.gridOpt)
        }
      }
    });

    S.chart('cSleepTrend', {
      type: 'line',
      data: {
        labels: d.weekly.map(w => w.week),
        datasets: [
          {
            label: 'Sleep hours',
            data: d.weekly.map(w => w.sleep_hours),
            borderColor: C.teal,
            backgroundColor: 'rgba(6, 182, 212, 0.15)',
            fill: true,
            tension: 0.35,
            borderWidth: 2.5
          },
          {
            label: 'Recommended',
            data: d.weekly.map(() => 8),
            borderColor: C.green,
            borderDash: [6, 5],
            pointRadius: 0,
            borderWidth: 2
          }
        ]
      },
      options: {
        maintainAspectRatio: false,
        plugins: { legend: { position: 'bottom', labels: { boxWidth: 10, color: '#94a3b8' } } },
        scales: { x: S.noGrid, y: Object.assign({ suggestedMin: 4, suggestedMax: 10 }, S.gridOpt) }
      }
    });
  }

  /* ================= 4. ADDICTION SCORE ================= */
  function ringSvg(score, color) {
    const r = 64, circ = 2 * Math.PI * r, off = circ * (1 - Math.min(100, Math.max(0, score)) / 100);
    return '<svg width="180" height="180" viewBox="0 0 180 180">' +
      '<circle cx="90" cy="90" r="' + r + '" fill="none" stroke="rgba(255,255,255,0.08)" stroke-width="14"/>' +
      '<circle cx="90" cy="90" r="' + r + '" fill="none" stroke="' + color + '" stroke-width="14"' +
      ' stroke-linecap="round" stroke-dasharray="' + circ + '" stroke-dashoffset="' + circ + '"' +
      ' transform="rotate(-90 90 90)">' +
      '<animate attributeName="stroke-dashoffset" from="' + circ + '" to="' + off +
      '" dur="1.1s" fill="freeze" calcMode="spline" keySplines="0.16 1 0.3 1" keyTimes="0;1"/></circle>' +
      '<text x="90" y="94" text-anchor="middle" font-size="36" font-weight="800" fill="#ffffff"' +
      ' font-family="Outfit">' + score + '</text>' +
      '<text x="90" y="116" text-anchor="middle" font-size="12" font-weight="600" fill="#94a3b8"' +
      ' font-family="Plus Jakarta Sans">/ 100</text></svg>';
  }

  const riskColor = (s) => s < 35 ? C.green : s < 60 ? C.amber : C.red;

  function factorsHtml(factors) {
    return '<div class="stack">' + factors.map(f =>
      '<div><div class="row-between"><span style="font-size:13.5px"><b>' + esc(f.label) + '</b>' +
      (f.desc ? '<br><span class="muted" style="font-size:12px">' + esc(f.desc) + '</span>' : '') + '</span>' +
      '<span style="font-size:13.5px;font-weight:700;color:#fff">' + esc(f.value) + '</span></div>' +
      '<div class="bar"><i style="width:' + f.score + '%;background:' + riskColor(f.score) + '"></i></div></div>')
      .join('') + '</div>';
  }

  async function render_addiction() {
    const d = await S.api('/api/addiction');
    const color = riskColor(d.score);

    set(
      '<div class="grid g12">' +
        S.card('Addiction Risk Index', 'Composite behavioral telemetry score',
               '<div class="ring-wrap">' + ringSvg(d.score, color) +
               '<span class="pill pill-' + (d.score < 35 ? 'green' : d.score < 60 ? 'amber' : 'red') + '">' +
               d.level + ' Risk Profile</span><span class="ring-lab">Dynamically computed from actual usage patterns</span></div>') +
        S.card('Behavioral Risk Contributors', 'Weighted telemetry signals', factorsHtml(d.factors)) +
      '</div>' +
      '<div class="grid g2">' +
        S.card('8-Week Risk Score Trend', 'Weekly average index progression',
               '<div class="chart-box"><canvas id="cRisk"></canvas></div>') +
        S.card('Profile vs Healthy Benchmark', 'Radar comparison of usage axes',
               '<div class="chart-box"><canvas id="cRadar"></canvas></div>') +
      '</div>');

    S.chart('cRisk', {
      type: 'line',
      data: {
        labels: d.trend.map(t => t.week),
        datasets: [{
          data: d.trend.map(t => t.score),
          borderColor: color,
          backgroundColor: color + '22',
          fill: true,
          tension: 0.35,
          borderWidth: 2.5,
          pointRadius: 4
        }]
      },
      options: {
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: { x: S.noGrid, y: Object.assign({ beginAtZero: true, max: 100 }, S.gridOpt) }
      }
    });

    S.chart('cRadar', {
      type: 'radar',
      data: {
        labels: d.radar.labels,
        datasets: [
          {
            label: 'Your Score',
            data: d.radar.user,
            borderColor: color,
            backgroundColor: color + '33',
            borderWidth: 2.5
          },
          {
            label: 'Optimal Baseline',
            data: d.radar.benchmark,
            borderColor: C.green,
            backgroundColor: 'rgba(16, 185, 129, 0.15)',
            borderWidth: 2
          }
        ]
      },
      options: {
        maintainAspectRatio: false,
        plugins: { legend: { position: 'bottom', labels: { boxWidth: 10, color: '#94a3b8' } } },
        scales: {
          r: {
            beginAtZero: true,
            max: 100,
            grid: { color: 'rgba(255, 255, 255, 0.08)' },
            angleLines: { color: 'rgba(255, 255, 255, 0.08)' },
            pointLabels: { font: { size: 10.5 }, color: '#94a3b8' },
            ticks: { display: false }
          }
        }
      }
    });
  }

  /* ================= 5. WELLBEING & HABITS ================= */
  async function render_wellbeing() {
    const d = await S.api('/api/wellbeing');
    set(
      '<div class="banner banner-' + (d.streak ? 'green' : 'blue') + '">' + (d.streak ? '🔥' : '💡') +
      ' <div><b>' + esc(d.message) + '</b></div></div>' +
      S.card('Curated Digital Wellbeing Tips', 'Evidence-based cognitive and physical health habits',
             '<div class="grid g3">' + d.tips.map(t =>
               '<div class="tip"><div class="ti">' + t.icon + '</div><h4>' + esc(t.title) + '</h4>' +
               '<p>' + esc(t.body) + '</p><div style="margin-top:12px"><span class="pill pill-teal">' +
               esc(t.category) + '</span></div></div>').join('') + '</div>') +
      S.card('Weekly Target Milestone Progress', 'Live tracking against your goal parameters',
             '<div class="stack">' + d.goals.map(g => {
               const pct = Math.min(100, Math.round((g.current / Math.max(0.1, g.target)) * 100));
               const good = g.invert ? g.current <= g.target : g.current >= g.target;
               return '<div><div class="row-between"><b style="font-size:13.5px">' + esc(g.label) + '</b>' +
                 '<span style="font-size:13px;font-weight:700">' + g.current + g.unit + ' / ' + g.target + g.unit + '</span></div>' +
                 '<div class="bar"><i style="width:' + pct + '%;background:' + (good ? C.green : C.amber) + '"></i></div></div>';
             }).join('') + '</div>'));
  }

  /* ================= 6. PARENTAL CONTROLS ================= */
  async function render_parental() {
    const d = await S.api('/api/parental');
    const ctrl = d.controls || {};
    const ctrlDefs = [
      ['bedtime_lock', '🌙', 'Bedtime Device Lock'],
      ['content_filter', '🔞', 'Web Content & Age Filter'],
      ['screen_off', '⛔', 'Emergency Pause / Screen Off'],
      ['email_report', '📧', 'Weekly Household Email Digest']
    ];

    function makeRadialGauge(usedMins, maxMins) {
      usedMins = Math.round(usedMins || 0);
      maxMins = Math.max(60, maxMins || 180);
      const r = 26;
      const c = 2 * Math.PI * r;
      const pct = Math.min(100, Math.round((usedMins / maxMins) * 100));
      const offset = c - (pct / 100) * c;
      const strokeColor = pct >= 100 ? '#f43f5e' : (pct >= 75 ? '#f59e0b' : '#10b981');
      return '<div class="radial-gauge-wrap" style="width:68px;height:68px;flex-shrink:0" title="' + usedMins + 'm of ' + maxMins + 'm daily allowance">' +
        '<svg class="radial-gauge-svg" width="68" height="68" viewBox="0 0 68 68">' +
          '<circle class="radial-bg" cx="34" cy="34" r="' + r + '"/>' +
          '<circle class="radial-progress" cx="34" cy="34" r="' + r + '" stroke="' + strokeColor + '" stroke-dasharray="' + c + '" stroke-dashoffset="' + offset + '"/>' +
        '</svg>' +
        '<div class="radial-center-text">' +
          '<span class="radial-val" style="font-size:13px">' + usedMins + '<small style="font-size:8.5px">m</small></span>' +
          '<span class="radial-lbl">' + pct + '%</span>' +
        '</div></div>';
    }

    const pendingBanner = (() => {
      const allReqs = [];
      (d.children || []).forEach(c => {
        if (c.pending_requests && c.pending_requests.length) {
          c.pending_requests.forEach(r => allReqs.push(Object.assign({}, r, { child_name: c.name })));
        }
      });
      if (!allReqs.length) return '';
      return '<div class="banner" style="background:rgba(245,158,11,0.12);border:1px solid rgba(245,158,11,0.4);border-radius:10px;padding:12px 16px;margin-bottom:16px">' +
        '<h4 style="margin:0 0 8px 0;color:var(--amber);display:flex;align-items:center;gap:6px">✋ Pending Time Requests (' + allReqs.length + ')</h4>' +
        '<div class="stack">' + allReqs.map(r =>
          '<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;font-size:12.5px">' +
            '<div><b>' + esc(r.child_name) + '</b> requested <b>+' + r.requested_minutes + ' min</b> for <b>' + esc(r.app_name) + '</b> ' +
            (r.reason ? '<span class="muted">("' + esc(r.reason) + '")</span>' : '') + '</div>' +
            '<div style="display:flex;gap:6px">' +
              '<button class="btn btn-sm btn-primary" style="background:var(--green);font-size:11.5px;padding:3px 10px" data-approvereq="' + r.id + '" data-appname="' + esc(r.app_name) + '">✓ Approve (+15m)</button>' +
              '<button class="btn btn-sm btn-ghost" style="color:var(--rose);font-size:11.5px;padding:3px 10px" data-declinereq="' + r.id + '">✗ Decline</button>' +
            '</div>' +
          '</div>'
        ).join('') + '</div></div>';
    })();

    set(
      pendingBanner +
      (d.children.some(c => c.exceeded && c.exceeded.length)
        ? '<div class="banner banner-red">🚨 <div><b>App Limit Breached:</b><br>' +
          d.children.filter(c => c.exceeded && c.exceeded.length).map(c =>
            esc(c.name) + ' exceeded limit on ' + c.exceeded.map(esc).join(', ')).join(' &middot; ') + '</div></div>' : '') +
      '<div class="flexwrap" style="justify-content:space-between;align-items:center">' +
        '<div class="flexwrap">' +
          '<button class="btn btn-primary" id="pAddChild">＋ Add Child Profile</button>' +
          '<button class="btn btn-ghost" id="pAddDev">📱 Pair New Device</button>' +
        '</div>' +
        '<div class="flexwrap">' +
          '<button class="btn btn-ghost" id="pSms">📩 Run SMS Limit Check</button>' +
          '<button class="btn btn-ghost" id="pPdf">📄 PDF Report</button>' +
          '<button class="btn btn-ghost" id="pRefresh">↻ Refresh</button>' +
        '</div>' +
      '</div>' +
      (d.children.length
        ? '<div class="grid g2">' + d.children.map(c =>
            '<section class="card">' +
              '<div class="card-head" style="display:flex;gap:14px;align-items:flex-start">' +
                makeRadialGauge(c.combined_today_mins != null ? c.combined_today_mins : c.used_today, 180) +
                '<div style="flex:1">' +
                  '<h3><span style="font-size:22px;margin-right:8px">' + c.avatar + '</span>' + esc(c.name) +
                  ' <span class="pill pill-gray" style="margin-left:6px">' + c.age + ' yrs</span>' +
                  (c.child_email ? '<span class="pill pill-purple" style="margin-left:6px;font-size:10.5px">✉️ ' + esc(c.child_email) + '</span>' : '') + '</h3>' +
                  '<div style="margin:8px 0;display:flex;flex-wrap:wrap;gap:6px">' +
                  (c.devices && c.devices.length ? c.devices.map(dev =>
                    '<span class="pill ' + (dev.is_online ? 'pill-green' : 'pill-gray') + '" style="font-size:11px;display:inline-flex;align-items:center;gap:5px" title="Token: ' + esc(dev.device_token) + '">' +
                    (dev.is_online ? '<span class="pulse-dot"></span>' : '') +
                    (dev.device_type === 'phone' ? '📱' : '💻') + ' ' + esc(dev.device_name) +
                    ' (' + (dev.is_online ? 'Live' : 'Offline') + ' &middot; 🔋' + (dev.battery != null ? dev.battery : 100) + '%)' +
                    (dev.accessibility_enabled === 0 ? ' <b style="color:var(--rose)">[Blocker OFF]</b>' : '') +
                    '</span>'
                  ).join('') : '<span class="muted" style="font-size:11.5px">No devices paired</span>') +
                  '</div>' +
                  '<p style="font-size:12px;margin:4px 0">' +
                  '⏱️ Combined Today: <b>' + (c.combined_today_mins != null ? c.combined_today_mins : c.used_today) + ' min</b>' +
                  (c.active_app ? ' &middot; Active: ' + esc(c.active_app) : '') + '</p>' +
                '</div>' +
                '<div style="text-align:right">' +
                  '<div style="display:flex;flex-direction:column;gap:4px;align-items:flex-end">' +
                    '<span class="pill pill-' + (c.focus_score >= 80 ? 'green' : c.focus_score >= 50 ? 'amber' : 'red') + '" title="Productivity Score">🎯 Focus ' + (c.focus_score != null ? c.focus_score : 85) + '/100</span>' +
                    '<span class="pill pill-' + (c.risk < 40 ? 'green' : c.risk < 70 ? 'amber' : 'red') + '">Risk ' + c.risk + '/100</span>' +
                  '</div>' +
                  '<div style="margin-top:8px"><button class="btn btn-sm btn-primary" data-pairchild="' + c.id + '" data-cname="' + esc(c.name) + '">🔑 Pair Phone</button></div>' +
                '</div>' +
              '</div>' +
              '<div style="margin-bottom:14px;display:flex;justify-content:space-between;align-items:center">' +
                '<h4 style="font-size:13.5px;color:var(--text-muted)">App Daily Limits (' + (c.combined_today_mins != null ? c.combined_today_mins : c.used_today) + ' min today)</h4>' +
                '<button class="btn btn-sm btn-ghost" data-addlimit="' + c.id + '">＋ Add Limit</button>' +
              '</div>' +
              '<div class="stack">' + (c.limits.length ? c.limits.map(l => {
                const pct = Math.min(100, Math.round((l.used_today / Math.max(1, l.daily_limit)) * 100));
                const over = l.used_today >= l.daily_limit;
                return '<div>' +
                  '<div class="row-between">' +
                    '<span style="font-size:13px">' + l.emoji + ' <b>' + esc(l.app_name) + '</b> ' +
                    '<span class="muted">' + Math.round(l.used_today) + ' / ' + Math.round(l.daily_limit) + ' min</span></span>' +
                    '<div style="display:flex;align-items:center;gap:8px">' +
                      '<button class="switch ' + (l.is_active ? 'on' : '') + '" data-limit="' + l.id + '"></button>' +
                      '<button class="link" style="color:var(--rose);font-size:14px" data-dellimit="' + l.id + '" title="Remove limit">&times;</button>' +
                    '</div>' +
                  '</div>' +
                  '<div class="bar"><i style="width:' + pct + '%;background:' + (over ? C.red : C.blue) + '"></i></div>' +
                '</div>';
              }).join('') : '<p class="muted" style="font-size:12.5px">No specific app limits configured yet.</p>') +
              '</div>' +
              '<div style="margin-top:14px;background:' + (c.focus_mode && c.focus_mode.enabled ? 'rgba(99,102,241,0.12);border:1px solid rgba(99,102,241,0.35)' : 'rgba(255,255,255,0.03);border:1px solid var(--card-border)') + ';border-radius:10px;padding:12px 14px">' +
                '<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">' +
                  '<div>' +
                    '<h5 style="margin:0 0 4px 0;font-size:13px;display:flex;align-items:center;gap:6px">' +
                      '🎯 <b>Focus Mode</b> ' +
                      (c.focus_mode && c.focus_mode.enabled
                        ? '<span class="pill pill-purple" style="font-size:10.5px">Status: ON (until ' + (c.focus_mode.ends_at ? c.focus_mode.ends_at.substring(11, 16) : '') + ')</span>'
                        : '<span class="pill pill-gray" style="font-size:10.5px">Status: OFF</span>') +
                    '</h5>' +
                    (c.focus_mode && c.focus_mode.enabled
                      ? '<p class="muted" style="font-size:11.5px;margin:0">Restricted: <b>' + esc(c.focus_mode.selected_targets.join(', ') || 'All catalog targets') + '</b></p>'
                      : '<p class="muted" style="font-size:11.5px;margin:0">Restricts distracting apps & sites across phone & laptop.</p>') +
                  '</div>' +
                  '<div style="display:flex;gap:6px">' +
                    (c.focus_mode && c.focus_mode.enabled
                      ? '<button class="btn btn-sm btn-ghost" style="color:var(--rose);font-size:11.5px" data-stopfocus="' + c.id + '" data-cname="' + esc(c.name) + '">🛑 Stop Focus</button>'
                      : '<button class="btn btn-sm btn-primary" style="font-size:11.5px" data-startfocus="' + c.id + '" data-cname="' + esc(c.name) + '">🎯 Start Focus Mode</button>') +
                  '</div>' +
                '</div>' +
              '</div>' +
              (c.active_blocks && c.active_blocks.length ?
                '<div style="margin-top:14px;background:rgba(239,68,68,0.06);border:1px solid rgba(239,68,68,0.22);border-radius:8px;padding:10px 14px">' +
                '<h5 style="color:var(--rose);margin:0 0 8px 0;font-size:12px;font-weight:700">🚫 Hard Blocked Targets</h5>' +
                '<div class="stack">' + c.active_blocks.map(b =>
                  '<div style="display:flex;justify-content:space-between;align-items:center;font-size:12px">' +
                    '<div><b>' + esc(b.app_name) + '</b> <span class="pill pill-red" style="font-size:9.5px;margin-left:4px">BLOCKED</span> <span class="muted">(' + esc(b.target_device_name || 'All Devices') + ') — ' + esc(b.block_reason || 'Locked') + (b.unblock_at ? ' until ' + b.unblock_at.substring(11, 16) : '') + '</span></div>' +
                    '<button class="btn btn-sm btn-ghost" style="color:var(--green);font-size:11.5px;padding:3px 8px" data-unblockid="' + b.id + '" data-unblockapp="' + esc(b.app_name) + '">✓ Unblock</button>' +
                  '</div>'
                ).join('') + '</div>' +
                '</div>' : '') +
              '<div style="margin-top:16px;border-top:1px solid var(--card-border);padding-top:12px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">' +
                '<div style="display:flex;gap:6px;flex-wrap:wrap">' +
                  '<button class="btn btn-sm btn-ghost" data-startfocus="' + c.id + '" data-cname="' + esc(c.name) + '">🎯 Focus Mode</button>' +
                  '<button class="btn btn-sm btn-ghost" data-blockchild="' + c.id + '" data-cname="' + esc(c.name) + '">🚫 Hard Block</button>' +
                  '<button class="btn btn-sm btn-ghost" data-schedchild="' + c.id + '" data-cname="' + esc(c.name) + '">📅 Schedules (' + (c.focus_schedules ? c.focus_schedules.length : 0) + ')</button>' +
                  '<button class="btn btn-sm btn-ghost" data-emailchild="' + c.id + '" data-cname="' + esc(c.name) + '">📧 Weekly Digest</button>' +
                '</div>' +
                '<button class="btn btn-sm btn-ghost" style="color:var(--rose)" data-delchild="' + c.id + '">Remove Child</button>' +
              '</div>' +
            '</section>').join('') + '</div>'
        : '<div class="zero-state"><div class="zero-icon">🧒</div><h4>No Child Profiles Registered</h4><p>Click "＋ Add Child Profile" above to register your children and pair their devices.</p></div>') +
      S.card('Household Supervision Controls', 'Applies security & schedule policies to all supervised child devices',
             '<div class="grid g2">' + ctrlDefs.map(([k, ic, lab]) =>
               '<div class="row-between metric"><span style="font-size:13.5px">' + ic + ' <b>' + lab + '</b></span>' +
               '<button class="switch ' + (ctrl[k] ? 'on' : '') + '" data-ctrl="' + k + '"></button></div>').join('') +
             '</div>') +
      '<div class="floating-dock">' +
        '<button class="dock-btn dock-primary" id="btnDockDinner">🍽️ Dinner Pause (30m)</button>' +
        '<button class="dock-btn" id="btnDockCurfew">🌙 Bedtime Curfew</button>' +
        '<div class="dock-divider"></div>' +
        '<button class="dock-btn" id="btnDockSchedules">⏱️ Focus Schedules</button>' +
        '<button class="dock-btn" id="btnDockPair">📱 Pair Device</button>' +
      '</div>');

    // Bind Event Listeners
    $('#pAddChild').onclick = showAddChildModal;
    $('#pAddDev').onclick = showAddDeviceModal;

    P().querySelectorAll('[data-approvereq]').forEach(b => b.onclick = async () => {
      try {
        await S.api('/api/parental/request/respond', {
          method: 'POST',
          body: { request_id: Number(b.dataset.approvereq), action: 'approve', granted_minutes: 15 }
        });
        S.toast('Approved +15m for ' + (b.dataset.appname || 'app'), 'ok');
        S.go('parental');
      } catch (e) { S.toast(e.message, 'err'); }
    });

    P().querySelectorAll('[data-declinereq]').forEach(b => b.onclick = async () => {
      try {
        await S.api('/api/parental/request/respond', {
          method: 'POST',
          body: { request_id: Number(b.dataset.declinereq), action: 'reject' }
        });
        S.toast('Time request declined', 'ok');
        S.go('parental');
      } catch (e) { S.toast(e.message, 'err'); }
    });

    P().querySelectorAll('[data-startfocus]').forEach(b => b.onclick = () => {
      showFocusModeModal(Number(b.dataset.startfocus), b.dataset.cname || 'Child');
    });

    P().querySelectorAll('[data-stopfocus]').forEach(b => b.onclick = async () => {
      try {
        await S.api('/api/parental/child/' + Number(b.dataset.stopfocus) + '/focus/stop', { method: 'POST' });
        S.toast('Focus Mode stopped for ' + (b.dataset.cname || 'child'), 'ok');
        S.go('parental');
      } catch (e) { S.toast(e.message, 'err'); }
    });

    P().querySelectorAll('[data-schedchild]').forEach(b => b.onclick = () => {
      showFocusSchedulesModal(Number(b.dataset.schedchild), b.dataset.cname || 'Child');
    });

    P().querySelectorAll('[data-pairchild]').forEach(b => b.onclick = () => {
      showPairingCodeModal(Number(b.dataset.pairchild), b.dataset.cname || 'Child');
    });

    P().querySelectorAll('[data-emailchild]').forEach(b => b.onclick = () => {
      showWeeklyReportModal(Number(b.dataset.emailchild), b.dataset.cname || 'Child');
    });

    P().querySelectorAll('[data-blockchild]').forEach(b => b.onclick = () => {
      showBlockAppModal(Number(b.dataset.blockchild), b.dataset.cname || 'Child');
    });

    P().querySelectorAll('[data-unblockid]').forEach(b => b.onclick = async () => {
      try {
        await S.api('/api/parental/unblock', {
          method: 'POST',
          body: { block_id: Number(b.dataset.unblockid) }
        });
        S.toast((b.dataset.unblockapp || 'App') + ' unlocked successfully', 'ok');
        S.go('parental');
      } catch (e) { S.toast(e.message, 'err'); }
    });

    P().querySelectorAll('[data-limit]').forEach(b => b.onclick = async () => {
      try {
        const r = await S.api('/api/parental/toggle', { method: 'POST', body: { limit_id: Number(b.dataset.limit) } });
        b.classList.toggle('on', !!r.is_active);
        S.toast('Limit status updated', 'ok');
      } catch (e) { S.toast(e.message, 'err'); }
    });

    P().querySelectorAll('[data-dellimit]').forEach(b => b.onclick = async () => {
      if (!confirm('Remove this app limit?')) return;
      try {
        await S.api('/api/kids/limit/' + b.dataset.dellimit, { method: 'DELETE' });
        S.toast('App limit deleted', 'ok');
        S.go('parental');
      } catch (e) { S.toast(e.message, 'err'); }
    });

    P().querySelectorAll('[data-addlimit]').forEach(b => b.onclick = () => {
      showAddLimitModal(Number(b.dataset.addlimit));
    });

    P().querySelectorAll('[data-delchild]').forEach(b => b.onclick = async () => {
      if (!confirm('Are you sure you want to remove this child profile?')) return;
      try {
        await S.api('/api/parental/children/' + b.dataset.delchild, { method: 'DELETE' });
        S.toast('Child profile removed', 'ok');
        S.go('parental');
      } catch (e) { S.toast(e.message, 'err'); }
    });

    P().querySelectorAll('[data-ctrl]').forEach(b => b.onclick = async () => {
      const val = !b.classList.contains('on');
      try {
        await S.api('/api/parental/toggle', { method: 'POST', body: { control: b.dataset.ctrl, value: val } });
        b.classList.toggle('on', val);
        S.toast('Control updated', 'ok');
      } catch (e) { S.toast(e.message, 'err'); }
    });

    $('#pSms').onclick = async () => {
      const r = await S.api('/api/sms/check-limits', { method: 'POST' });
      S.toast(r.sent ? r.sent + ' SMS alert(s) dispatched' : 'All children within safety limits', r.sent ? 'warn' : 'ok');
      S.loadNotifs();
    };

    $('#pPdf').onclick = S.pdfReport;
    $('#pRefresh').onclick = () => S.go('parental');

    const btnDinner = $('#btnDockDinner');
    if (btnDinner) {
      btnDinner.onclick = async () => {
        try {
          if (!d.children || !d.children.length) {
            S.toast('Please add a child profile first', 'warn');
            return;
          }
          for (const c of d.children) {
            await S.api('/api/parental/block', {
              method: 'POST',
              body: { child_id: c.id, app_name: 'Social Media & Gaming', minutes: 30, reason: 'Family Dinner Time' }
            });
          }
          S.toast('🍽️ Dinner Pause activated: Apps locked for 30 mins across all devices', 'ok');
          S.go('parental');
        } catch (e) { S.toast(e.message, 'err'); }
      };
    }

    const btnCurfew = $('#btnDockCurfew');
    if (btnCurfew) {
      btnCurfew.onclick = () => {
        if (d.children && d.children.length) {
          showFocusSchedulesModal(d.children[0].id, d.children[0].name);
        } else {
          S.toast('Please register a child profile first', 'warn');
        }
      };
    }

    const btnSched = $('#btnDockSchedules');
    if (btnSched) {
      btnSched.onclick = () => {
        if (d.children && d.children.length) {
          showFocusSchedulesModal(d.children[0].id, d.children[0].name);
        } else {
          S.toast('Please register a child profile first', 'warn');
        }
      };
    }

    const btnDockPair = $('#btnDockPair');
    if (btnDockPair) btnDockPair.onclick = showAddDeviceModal;
  }

  /* ================= 7. KIDS ADDICTION & SAFETY MODES ================= */
  async function render_kids() {
    const d = await S.api('/api/kids');
    set(
      (d.children.length
        ? '<div class="grid g4">' + d.children.map(c =>
            S.statCard(c.risk < 40 ? 'green' : c.risk < 70 ? 'amber' : 'red',
                       c.risk < 40 ? 'green' : c.risk < 70 ? 'amber' : 'red',
                       c.avatar, c.name + ' Risk Index', c.risk + '/100',
                       c.used_today + ' min today', c.exceeded.length ? c.exceeded.length + ' app(s) over limit' : 'Under daily limits',
                       c.exceeded.length ? 'up' : 'down')).join('') + '</div>'
        : '<div class="banner banner-blue">ℹ️ <div>Add children in <b>Parental Controls</b> to enable live supervision.</div></div>') +
      S.card('Dynamic Addiction Control Modes', 'Instantly recalculates all child daily allowances',
             '<div class="flexwrap">' + ['strict', 'balanced', 'relaxed'].map(m =>
               '<button class="btn ' + (d.mode === m ? 'btn-primary' : 'btn-ghost') + '" data-mode="' + m + '">' +
               m.charAt(0).toUpperCase() + m.slice(1) + ' Mode</button>').join('') +
             '<span class="muted" style="font-size:12.5px;align-self:center;margin-left:8px">Strict (&minus;40%) &middot; Balanced (Optimal) &middot; Relaxed (+40%)</span></div>') +
      S.card('Immediate Parental Interventions', 'Send real-time commands to paired child devices',
             '<div class="flexwrap">' +
               '<button class="btn btn-primary" data-act="bedtime">🌙 Bedtime Lock</button>' +
               '<button class="btn btn-danger" data-act="pause">⏸️ Pause Screens (15m)</button>' +
               '<button class="btn btn-success" data-act="unlock">🔓 Grant 30m Bonus</button>' +
               '<button class="btn btn-purple" data-act="block_social">🚫 Block Social & Gaming</button>' +
               '<button class="btn btn-ghost" id="kSms">📩 Check SMS Thresholds</button>' +
             '</div>') +
      d.children.map(c =>
        '<section class="card">' +
          '<div class="card-head"><div><h3>' + c.avatar + ' ' + esc(c.name) + ' &mdash; Risk Analysis</h3>' +
          '<p>Age ' + c.age + ' &middot; Paired Device: ' + esc(c.device) + '</p></div></div>' +
          '<div class="grid g3">' +
            '<div class="ring-wrap">' + ringSvg(c.risk, riskColor(c.risk)) +
            '<span class="ring-lab">Addiction Risk Index</span></div>' +
            '<div>' + factorsHtml(c.factors) + '</div>' +
            '<div class="chart-box" style="height:220px"><canvas id="cKid' + c.id + '"></canvas></div>' +
          '</div>' +
          '<div style="margin-top:20px"><h4 style="font-size:14px;margin-bottom:12px">Adjust Per-App Limit Sliders</h4>' +
          '<div class="stack">' + c.limits.map(l =>
            '<div class="row-between">' +
              '<span style="font-size:13.5px;width:160px">' + l.emoji + ' ' + esc(l.app_name) + '</span>' +
              '<input class="slider" type="range" min="10" max="240" step="5" value="' + Math.round(l.daily_limit) +
              '" data-slider="' + l.id + '" style="flex:1">' +
              '<b style="font-size:13px;width:80px;text-align:right" id="sv' + l.id + '">' +
              Math.round(l.daily_limit) + ' min</b>' +
            '</div>').join('') + '</div></div>' +
        '</section>').join(''));

    d.children.forEach(c => {
      S.chart('cKid' + c.id, {
        type: 'line',
        data: {
          labels: c.trend.map(t => t.week),
          datasets: [{
            data: c.trend.map(t => t.score),
            borderColor: riskColor(c.risk),
            backgroundColor: riskColor(c.risk) + '22',
            fill: true,
            tension: 0.35,
            borderWidth: 2.5,
            pointRadius: 3
          }]
        },
        options: {
          maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: { x: S.noGrid, y: Object.assign({ beginAtZero: true, max: 100 }, S.gridOpt) }
        }
      });
    });

    P().querySelectorAll('[data-mode]').forEach(b => b.onclick = async () => {
      await S.api('/api/kids/mode', { method: 'POST', body: { mode: b.dataset.mode } });
      S.toast('Addiction control set to ' + b.dataset.mode, 'ok');
      S.go('kids');
    });

    P().querySelectorAll('[data-act]').forEach(b => b.onclick = async () => {
      const r = await S.api('/api/kids/action', { method: 'POST', body: { action: b.dataset.act } });
      S.toast(r.title, 'ok');
      S.loadNotifs();
    });

    P().querySelectorAll('[data-slider]').forEach(sl => {
      sl.oninput = () => {
        const valEl = document.getElementById('sv' + sl.dataset.slider);
        if (valEl) valEl.textContent = sl.value + ' min';
      };
      sl.onchange = async () => {
        await S.api('/api/kids/limit', {
          method: 'POST',
          body: { limit_id: Number(sl.dataset.slider), daily_limit: Number(sl.value) }
        });
        S.toast('Daily allowance updated', 'ok');
      };
    });

    if ($('#kSms')) {
      $('#kSms').onclick = async () => {
        const r = await S.api('/api/sms/check-limits', { method: 'POST' });
        S.toast(r.sent ? r.sent + ' SMS sent' : 'No limit breaches detected', r.sent ? 'warn' : 'ok');
        S.loadNotifs();
      };
    }
  }

  /* ================= 8. DEVICES & EXTENSION TELEMETRY ================= */
  async function render_devices() {
    const d = await S.api('/api/devices');
    set(
      '<div class="flexwrap" style="justify-content:space-between;align-items:center">' +
        '<button class="btn btn-primary" id="dNew">＋ Register & Pair Device</button>' +
        '<button class="btn btn-ghost" id="dRefresh">↻ Refresh Status</button>' +
      '</div>' +
      (d.devices.length
        ? '<div class="grid g3">' + d.devices.map(v =>
            '<section class="card">' +
              '<div class="card-head">' +
                '<div>' +
                  '<h3>' + (v.device_type === 'laptop' ? '💻' : v.device_type === 'tablet' ? '📱' : '📱') +
                  ' ' + esc(v.device_name) + '</h3>' +
                  '<p><span class="dot ' + (v.is_online ? 'on' : 'off') + '"></span> ' +
                  (v.is_online ? '🟢 Connected' : '⚪ Offline') + ' &middot; ' + esc(v.os_version || 'Chrome Extension') + '</p>' +
                '</div>' +
                '<span class="pill pill-' + (v.is_online ? 'green' : 'gray') + '">🔋' + v.battery + '%</span>' +
              '</div>' +
              '<p class="sr">Assigned to: <b>' + esc(v.child_name || v.owner) + '</b><br>Last Heartbeat: ' + S.when(v.last_seen) +
              (v.active_app ? '<br>Active Site/App: <code>' + esc(v.active_app) + '</code>' : '') + '</p>' +
              '<div style="margin:14px 0 16px">' +
                '<label style="font-size:11px;margin-bottom:4px">Device Pairing Token (Click to Copy):</label>' +
                '<span class="token" data-copy="' + esc(v.device_token) + '" title="Click to Copy Token">🔑 ' + esc(v.device_token) + '</span>' +
              '</div>' +
              '<div style="display:flex;gap:8px;justify-content:space-between">' +
                '<button class="btn btn-sm btn-ghost" data-pairguide="' + v.id + '">📖 Setup Guide</button>' +
                '<button class="btn btn-sm btn-ghost" style="color:var(--rose)" data-deldev="' + v.id + '">Unpair</button>' +
              '</div>' +
            '</section>').join('') + '</div>'
        : '<div class="zero-state"><div class="zero-icon">📱</div><h4>No Devices Paired Yet</h4><p>Click "＋ Register & Pair Device" to generate your first extension connection token.</p></div>') +
      S.card('Chrome Extension Collector & Telemetry API', 'The ScreenSense extension streams active tab domains with this token',
             '<div class="codepanel"># 1. Device Heartbeat Ping\n' +
             'POST /api/device/ping\n' +
             'Header: X-Device-Token: SS-DEV-XXXXXX\n' +
             '{ "battery": 92, "active_app": "youtube.com", "screen_on": true }\n\n' +
             '# 2. Real Telemetry Session Log\n' +
             'POST /api/device/session\n' +
             'Header: X-Device-Token: SS-DEV-XXXXXX\n' +
             '{ "app_name": "instagram.com", "category": "Social Media", "duration": 25.5 }\n\n' +
             '# 3. Query Active App Limits\n' +
             'GET  /api/device/limits\n' +
             'Header: X-Device-Token: SS-DEV-XXXXXX</div>'));

    $('#dNew').onclick = showAddDeviceModal;
    $('#dRefresh').onclick = () => S.go('devices');

    P().querySelectorAll('[data-pairguide]').forEach(b => b.onclick = () => {
      const dev = d.devices.find(x => x.id === Number(b.dataset.pairguide));
      if (dev) S.showDevicePairModal(dev);
    });

    P().querySelectorAll('[data-deldev]').forEach(b => b.onclick = async () => {
      if (!confirm('Unregister and delete this device?')) return;
      try {
        await S.api('/api/devices/' + b.dataset.deldev, { method: 'DELETE' });
        S.toast('Device unregistered', 'ok');
        S.go('devices');
      } catch (e) { S.toast(e.message, 'err'); }
    });
  }

  /* ================= 9. ACTIVITY STREAM & AUDIT LOG ================= */
  async function render_logs() {
    const d = await S.api('/api/logs');
    const isParent = ['parent', 'admin'].indexOf(S.user.role) !== -1;

    set(
      '<div class="grid g4">' +
        S.statCard('blue', 'blue', '📜', 'Telemetry Events', d.stats.events, 'Logged in session', '', 'flat') +
        S.statCard('amber', 'amber', '🌙', 'Late-Night Activity', d.stats.late_night, '23:00 to 05:00 window', '', 'flat') +
        S.statCard('purple', 'purple', '📩', 'SMS Alerts Fired', d.stats.sms, 'Simulated / Twilio', '', 'flat') +
        S.statCard('green', 'green', '🛡️', 'Parental Actions', d.stats.parental, 'Policy updates', '', 'flat') +
      '</div>' +
      '<div class="flexwrap"><button class="btn btn-ghost" id="lRefresh">↻ Refresh Stream</button></div>' +
      (isParent && d.sms && d.sms.length ? S.card('SMS Alert Dispatch Log', 'Triggered upon limit breaches',
        '<div class="table-wrap"><table><thead><tr><th>Timestamp</th><th>Recipient</th><th>Child</th>' +
        '<th>App / Site</th><th>Status</th><th>Message Body</th></tr></thead><tbody>' + d.sms.map(s =>
          '<tr><td class="muted">' + S.when(s.created_at) + '</td><td>' + esc(s.phone) + '</td>' +
          '<td>' + esc(s.related_child || '—') + '</td><td>' + esc(s.app_name || '—') + '</td>' +
          '<td><span class="pill pill-purple">' + esc(s.status) + '</span></td>' +
          '<td class="muted">' + esc(s.message) + '</td></tr>').join('') + '</tbody></table></div>') : '') +
      S.card('Real-Time Activity Audit Trail', 'Chronological system and telemetry events',
             d.logs && d.logs.length
               ? '<div class="tl">' + d.logs.map(l =>
                   '<div class="tl-item"><span class="tl-dot">' +
                   ({ auth: '🔑', session: '⏱️', limit: '🚨', parental: '🛡️', sms: '📩', device: '📱',
                      late_night: '🌙', export: '📤', admin: '⚙️', settings: '🔧' }[l.event_type] || 'ℹ️') + '</span>' +
                   '<span><b style="font-size:13.5px">' + esc(l.message) + '</b><br>' +
                   '<span class="muted" style="font-size:12px">' + esc(l.user_name || '') + ' &middot; ' +
                   esc(l.event_type) + '</span></span><time>' + S.when(l.timestamp) + '</time></div>').join('') +
                 '</div>'
               : '<div class="zero-state"><div class="zero-icon">📜</div><h4>No Activity Recorded Yet</h4><p>Events and alerts will appear in this feed in real-time.</p></div>'));

    $('#lRefresh').onclick = () => S.go('logs');
  }

  /* ================= 10. ADMIN CONSOLE ================= */
  async function render_admin() {
    const [d, u] = await Promise.all([S.api('/api/admin/dashboard'), S.api('/api/admin/users')]);

    const roleColor = { admin: 'purple', parent: 'blue', child: 'green', researcher: 'teal' };
    const addictionLevel = d.data.avg_addiction_score >= 70 ? 'red'
                         : d.data.avg_addiction_score >= 45 ? 'amber' : 'green';
    const sleepLevel = d.data.avg_sleep_score >= 70 ? 'green'
                     : d.data.avg_sleep_score >= 45 ? 'amber' : 'red';

    set(
      /* ── SECTION: System Overview Header ── */
      '<div class="card" style="margin-bottom:0;border-bottom:none;border-radius:12px 12px 0 0;background:linear-gradient(135deg,rgba(99,102,241,0.12),rgba(20,184,166,0.08))">' +
        '<div class="row-between" style="flex-wrap:wrap;gap:12px">' +
          '<div>' +
            '<h2 style="margin:0;font-size:20px">🛡️ Admin Console</h2>' +
            '<p class="muted" style="margin:4px 0 0;font-size:13px">System Overview — ' + d.system.server_time + ' · ' + d.system.engine + ' · Python ' + d.system.python + '</p>' +
          '</div>' +
          '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
            '<span class="pill pill-green">✅ ' + d.users.active + ' Active Users</span>' +
            '<span class="pill pill-' + (d.devices.online > 0 ? 'teal' : 'gray') + '">📡 ' + d.devices.online + ' Online Now</span>' +
            '<span class="pill pill-blue">🗄️ ' + d.system.engine + '</span>' +
          '</div>' +
        '</div>' +
      '</div>' +

      /* ── SECTION 1: User Breakdown ── */
      '<div class="card" style="margin-top:0;border-radius:0;border-top:none;border-bottom:none">' +
        '<div class="row-between" style="margin-bottom:12px"><span style="font-weight:600;font-size:13.5px">👥 User Breakdown</span>' +
        '<span class="muted" style="font-size:12px">' + d.users.total + ' total accounts</span></div>' +
        '<div class="grid g4">' +
          S.statCard('blue', 'blue', '👤', 'Total Users', d.users.total, d.users.active + ' active · ' + d.users.inactive + ' disabled', '', 'flat') +
          S.statCard('blue', 'blue', '👨‍👩‍👧', 'Parents', d.users.parents, 'Monitoring accounts', '', 'flat') +
          S.statCard('green', 'green', '🧒', 'Children', d.users.children, 'Supervised accounts', '', 'flat') +
          (d.users.admins > 0
            ? S.statCard('purple', 'purple', '🛡️', 'Admins', d.users.admins, 'Platform administrators', '', 'flat')
            : S.statCard('teal', 'teal', '🔬', 'Researchers', d.users.researchers, 'Analytics access', '', 'flat')) +
        '</div>' +
      '</div>' +

      /* ── SECTION 2: Device & Data Health ── */
      '<div class="card" style="margin-top:0;border-radius:0;border-top:none;border-bottom:none">' +
        '<div class="row-between" style="margin-bottom:12px"><span style="font-weight:600;font-size:13.5px">📡 Device & Data Health</span>' +
        '<span class="muted" style="font-size:12px">' + d.data.sessions + ' total sessions logged</span></div>' +
        '<div class="grid g4">' +
          S.statCard('teal', 'teal', '📱', 'Devices', d.devices.total, d.devices.online + ' online · ' + d.devices.offline + ' offline', '', 'flat') +
          S.statCard('red', 'red', '🌙', 'Late-Night', d.data.late_night, d.data.late_night_pct + '% of all sessions', '', 'flat') +
          S.statCard(addictionLevel, addictionLevel, '📊', 'Avg Addiction Score', d.data.avg_addiction_score + '/100',
            d.data.avg_addiction_score === 0 ? 'No data yet' : (d.data.avg_addiction_score < 45 ? 'Healthy range' : d.data.avg_addiction_score < 70 ? 'Moderate risk' : 'High risk'), '', 'flat') +
          S.statCard(sleepLevel, sleepLevel, '😴', 'Avg Sleep Score', d.data.avg_sleep_score + '/100',
            d.data.avg_sleep_score === 0 ? 'No data yet' : (d.data.avg_sleep_score >= 70 ? 'Good rest' : d.data.avg_sleep_score >= 45 ? 'Moderate' : 'Poor rest'), '', 'flat') +
        '</div>' +
      '</div>' +

      /* ── SECTION 3: Charts Row ── */
      '<div class="grid g2" style="margin-top:0">' +
        S.card('Account Distribution by Role', 'Platform demographics',
               '<div class="chart-box"><canvas id="cRoles"></canvas></div>') +
        S.card('Platform Event Stream', 'Live platform audit',
               '<div class="tl">' + d.recent.map(r =>
                 '<div class="tl-item"><span class="tl-dot">•</span><span><b style="font-size:13px">' +
                 esc(r.message) + '</b><br><span class="muted" style="font-size:11.5px">' +
                 esc(r.user_name) + '</span></span><time>' + S.when(r.timestamp) + '</time></div>').join('') +
               '</div>') +
      '</div>' +

      /* ── SECTION 4: Quick Stats Row ── */
      '<div class="grid g3">' +
        S.statCard('blue', 'blue', '⏱️', 'Avg Daily Screen Time', d.data.avg_daily_hours + 'h', 'Across all users with data', '', 'flat') +
        S.statCard('indigo', 'blue', '📋', 'Summary Records', d.data.summary_rows, 'Days with computed analytics', '', 'flat') +
        S.statCard('gray', 'gray', '📝', 'Audit Events', d.data.activity_events, 'Total platform activity log entries', '', 'flat') +
      '</div>' +

      /* ── SECTION 5: User Accounts Directory ── */
      S.card('User Accounts Directory', 'Manage and supervise platform accounts',
             '<div class="table-wrap"><table><thead><tr><th>Name</th><th>Email</th><th>Role</th>' +
             '<th>Devices</th><th>Daily Goal</th><th>Status</th><th>Action</th></tr></thead><tbody>' +
             u.users.map(x =>
               '<tr><td><b>' + esc(x.name) + '</b></td><td class="muted">' + esc(x.email) + '</td>' +
               '<td><span class="pill pill-' + (roleColor[x.role] || 'gray') + '">' + esc(x.role) + '</span></td>' +
               '<td>' + x.device_count + '</td><td>' + x.daily_goal + 'h</td>' +
               '<td><span class="pill pill-' + (x.is_active ? 'green' : 'red') + '">' +
               (x.is_active ? 'Active' : 'Disabled') + '</span></td>' +
               '<td><button class="btn btn-sm btn-ghost" data-toggle="' + x.id + '">' +
               (x.is_active ? 'Disable' : 'Enable') + '</button></td></tr>').join('') +
             '</tbody></table></div>'));

    S.chart('cRoles', {
      type: 'doughnut',
      data: {
        labels: d.roles.map(r => r.role.toUpperCase()),
        datasets: [{
          data: d.roles.map(r => r.c),
          backgroundColor: [C.purple, C.blue, C.green, C.teal, C.amber],
          borderWidth: 0
        }]
      },
      options: {
        maintainAspectRatio: false,
        cutout: '65%',
        plugins: { legend: { position: 'bottom', labels: { boxWidth: 10, color: '#94a3b8' } } }
      }
    });

    P().querySelectorAll('[data-toggle]').forEach(b => b.onclick = async () => {
      try {
        await S.api('/api/admin/users/' + b.dataset.toggle + '/toggle', { method: 'POST' });
        S.toast('User status updated', 'ok');
        S.go('admin');
      } catch (e) { S.toast(e.message, 'err'); }
    });
  }


  /* ================= 11. CHILD DASHBOARD ================= */
  async function render_child() {
    const [d, w, cs] = await Promise.all([
      S.api('/api/dashboard'),
      S.api('/api/wellbeing'),
      S.api('/api/child/status').catch(() => ({ linked: false, devices: [], limits: [] }))
    ]);
    const st = d.stats;
    const tip = (w.tips && w.tips[0]) || { icon: '💡', title: 'Take regular screen breaks', body: 'Rest your eyes every 20 minutes.' };
    const dev = (cs.devices && cs.devices[0]) || null;
    const limits = cs.limits || [];

    set(
      '<section class="card"><div class="row-between">' +
        '<div>' +
          '<h2 style="font-size:24px">Welcome, ' + esc(S.user.name.split(' ')[0]) + '! 👋</h2>' +
          '<p class="sub">' + (cs.linked && cs.parent
            ? '<span class="pill pill-green">🛡️ Supervised by: ' + esc(cs.parent.name) + ' (' + esc(cs.parent.email) + ')</span>'
            : '<span class="pill pill-amber">⚠️ Not linked to a parent yet</span>') + '</p>' +
        '</div>' +
        '<span class="avatar" style="width:54px;height:54px;font-size:20px">' +
        S.initials(S.user.name) + '</span>' +
      '</div></section>' +

      (!cs.linked
        ? S.card('🔗 Connect Account to Your Parent', 'Link your profile to receive parental guidance & customized daily limits',
            '<div class="stack">' +
              '<p class="muted" style="font-size:13px">Share your email <b>' + esc(S.user.email) + '</b> with your parent to link in their Parental Controls, or enter your parent’s email address below:</p>' +
              '<div class="flexwrap">' +
                '<input id="cpEmail" type="email" placeholder="parent@example.com" style="flex:1;min-width:220px">' +
                '<button class="btn btn-primary" id="cpLink">Connect to Parent</button>' +
              '</div>' +
            '</div>')
        : '') +

      (dev
        ? S.card('📱 Extension Pairing Token & Telemetry Status', 'Use this token to stream your browsing screen time automatically',
            '<div class="grid g2">' +
              '<div>' +
                '<label style="font-size:11px;margin-bottom:4px">Your Device Pairing Token (Click to Copy):</label>' +
                '<div style="display:flex;gap:8px;align-items:center;margin-top:6px">' +
                  '<span class="token" style="flex:1;font-size:13.5px" data-copy="' + esc(dev.device_token) + '" title="Click to Copy">🔑 ' + esc(dev.device_token) + '</span>' +
                  '<button class="btn btn-primary btn-sm" id="btnChildCopy">Copy</button>' +
                '</div>' +
              '</div>' +
              '<div style="display:flex;flex-direction:column;justify-content:center">' +
                '<p style="font-size:13px;margin:0"><span class="dot ' + (dev.is_online ? 'on' : 'off') + '"></span> ' +
                (dev.is_online ? '🟢 Connected & Streaming' : '⚪ Collector Extension Disconnected') +
                '<br><span class="muted" style="font-size:12px">Enter this token in your ScreenSense Chrome Extension popup.</span></p>' +
              '</div>' +
            '</div>')
        : '') +

      (limits.length
        ? S.card('🎯 Daily Application Allowances', 'Configured by your parent for healthy screen balance',
            '<div class="grid g2">' + limits.map(l => {
              const pct = Math.min(100, Math.round((l.used_today / Math.max(1, l.daily_limit)) * 100));
              const over = l.used_today >= l.daily_limit;
              return '<div class="metric">' +
                '<div class="row-between">' +
                  '<span style="font-size:13.5px">' + l.emoji + ' <b>' + esc(l.app_name) + '</b></span>' +
                  '<span class="muted" style="font-size:12.5px">' + Math.round(l.used_today) + ' / ' + Math.round(l.daily_limit) + ' min</span>' +
                '</div>' +
                '<div class="bar" style="margin-top:8px"><i style="width:' + pct + '%;background:' + (over ? C.red : C.green) + '"></i></div>' +
              '</div>';
            }).join('') + '</div>')
        : '') +

      '<div class="grid g3">' +
        S.statCard('blue', 'blue', '⏱️', 'Screen Time Today', S.hm(st.daily_avg), 'Daily Goal: ' + st.daily_goal + 'h', '', 'flat') +
        S.statCard('amber', 'amber', '👆', 'Device Pickups', st.pickups || 0, 'Session unlocks', '', 'flat') +
        S.statCard('green', 'green', '🌙', 'Sleep Rating', (st.sleep_score || 85) + '/100', 'Last night rest', '', 'flat') +
      '</div>' +
      '<div class="grid g2">' +
        S.card('Your Applications Today', 'Where your time went', S.appListHtml(d.top_apps)) +
        S.card('This Week Activity', 'Hours per day', '<div class="chart-box"><canvas id="cKidWeek"></canvas></div>') +
      '</div>' +
      '<div class="banner banner-green">' + tip.icon + ' <div><b>' + esc(tip.title) + '</b><br>' +
      esc(tip.body) + '</div></div>');

    if ($('#btnChildCopy') && dev) {
      $('#btnChildCopy').onclick = () => S.copyText(dev.device_token);
    }

    if ($('#cpLink')) {
      $('#cpLink').onclick = async () => {
        const email = $('#cpEmail').value.trim();
        if (!email) { S.toast('Please enter your parent\'s email address', 'err'); return; }
        try {
          const r = await S.api('/api/child/link-parent', {
            method: 'POST',
            body: { email }
          });
          S.toast(r.message || 'Connected to parent!', 'ok');
          S.go('child');
        } catch (e) {
          S.toast(e.message, 'err');
        }
      };
    }

    S.chart('cKidWeek', {
      type: 'bar',
      data: {
        labels: d.week.map(x => S.dayLabel(x.date)),
        datasets: [{
          data: d.week.map(x => x.hours),
          backgroundColor: 'rgba(99, 102, 241, 0.8)',
          borderRadius: 8
        }]
      },
      options: {
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: { x: S.noGrid, y: Object.assign({ beginAtZero: true }, S.gridOpt) }
      }
    });
  }

  /* ================= 12. RESEARCH OVERVIEW ================= */
  async function render_research() {
    const d = await S.api('/api/research/overview');
    set(
      '<div class="grid g4">' +
        S.statCard('teal', 'teal', '🧑‍🤝‍🧑', 'Total Participants', d.stats.participants, 'Users with summary rows', '', 'flat') +
        S.statCard('blue', 'blue', '📅', 'Observation Days', d.stats.days, 'Aggregated dataset points', '', 'flat') +
        S.statCard('green', 'green', '😴', 'Population Mean Sleep', d.stats.avg_sleep + ' h', 'Average sleep duration', '', 'flat') +
        S.statCard('red', 'red', '🌙', 'Late-Night Telemetry', d.stats.late_night, '23:00 to 05:00 sessions', '', 'flat') +
      '</div>' +
      '<div class="flexwrap">' +
        '<button class="btn btn-primary" id="rCsv">⬇ Export CSV Dataset</button>' +
        '<button class="btn btn-ghost" id="rJson">⬇ Export JSON Dataset</button>' +
      '</div>' +
      '<div class="grid g21">' +
        S.card('Usage Centroid Time Frequency Distribution', 'Frequency of median usage hour across all participant days',
               '<div class="chart-box"><canvas id="cDist"></canvas></div>') +
        S.card('Mean Addiction Index', 'Population average risk metric',
               '<div class="ring-wrap" style="padding:14px 0">' + ringSvg(d.stats.avg_addiction,
                 riskColor(d.stats.avg_addiction)) +
               '<span class="ring-lab">Aggregated across all participants</span></div>') +
      '</div>' +
      S.card('Anonymised Participant Sleep & Usage Correlation Dataset', 'Aggregated telemetry observations',
             d.table && d.table.length
               ? '<div class="table-wrap"><table><thead><tr><th>ID</th><th>Age Group</th><th>Role</th>' +
                 '<th>Centroid</th><th>Bedtime</th><th>Sleep (h)</th><th>Sleep Rating</th><th>Addiction Risk</th></tr></thead><tbody>' +
                 d.table.map(r =>
                   '<tr><td><b>P' + String(r.id).padStart(2, '0') + '</b></td>' +
                   '<td class="muted">' + esc(r.age_group) + '</td>' +
                   '<td><span class="pill pill-blue">' + esc(r.role || 'user') + '</span></td>' +
                   '<td>' + S.clock(r.centroid) + '</td>' +
                   '<td>' + S.clock(r.bedtime) + '</td>' +
                   '<td>' + r.sleep_hours + ' h</td>' +
                   '<td>' + r.sleep_score + '/100</td>' +
                   '<td><span class="pill pill-' + (r.addiction < 40 ? 'green' : r.addiction < 70 ? 'amber' : 'red') + '">' +
                   r.addiction + '</span></td></tr>').join('') +
                 '</tbody></table></div>'
               : '<div class="zero-state"><div class="zero-icon">🔬</div><h4>No Aggregated Research Data Yet</h4><p>As participants generate telemetry sessions, anonymised datasets will populate here.</p></div>'));

    S.chart('cDist', {
      type: 'bar',
      data: {
        labels: d.distribution.map(x => x.hour),
        datasets: [{
          data: d.distribution.map(x => x.count),
          backgroundColor: C.teal,
          borderRadius: 6
        }]
      },
      options: {
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: { x: S.noGrid, y: Object.assign({ beginAtZero: true }, S.gridOpt) }
      }
    });

    $('#rCsv').onclick = () => { window.location = '/api/research/export?format=csv'; S.toast('CSV export started', 'ok'); };
    $('#rJson').onclick = () => { window.location = '/api/research/export?format=json'; S.toast('JSON export started', 'ok'); };
  }

  /* ================= 13. ACCOUNT SETTINGS ================= */
  async function render_settings() {
    const d = await S.api('/api/settings');
    const u = d.user, n = d.notifications || {};
    set(
      '<div class="grid g2">' +
        S.card('Screen Time Goals & Sleep Schedule', 'Governs goal lines, heatmap thresholds and streaks',
               '<div class="stack">' +
               '<label>Daily Goal Allowance (Hours)<input id="sGoal" type="number" step="0.5" min="1" max="16" value="' + (u.daily_goal || 4.0) + '"></label>' +
               '<label>Weekly Target Allowance (Hours)<input id="sWeek" type="number" step="0.5" min="1" max="120" value="' + (u.weekly_goal || 28.0) + '"></label>' +
               '<div class="grid2"><label>Target Bedtime<input id="sBed" type="time" value="' + esc(u.bedtime || '23:00') + '"></label>' +
               '<label>Target Wake Time<input id="sWake" type="time" value="' + esc(u.wake_time || '07:00') + '"></label></div>' +
               '<button class="btn btn-primary" id="sSaveGoals">Save Goals & Schedule</button></div>') +
        S.card('User Profile & SMS Alert Settings', 'SMS alerts are sent to your mobile phone upon limit breaches',
               '<div class="stack">' +
               '<label>Full Name<input id="sName" value="' + esc(u.name) + '"></label>' +
               '<label>Email Address<input value="' + esc(u.email) + '" disabled style="opacity:0.6"></label>' +
               '<label>Phone Number (for Twilio SMS alerts)<input id="sPhone" value="' + esc(u.phone || '') + '" placeholder="+1234567890"></label>' +
               '<label>Age Group<select id="sAge">' + ['child', 'teen', 'adult'].map(a =>
                 '<option ' + (u.age_group === a ? 'selected' : '') + '>' + a + '</option>').join('') + '</select></label>' +
               '<button class="btn btn-primary" id="sSaveProfile">Save Profile Details</button></div>') +
      '</div>' +
      '<div class="grid g2">' +
        S.card('Notification Preferences', 'Configure real-time alert triggers',
               '<div class="stack">' + [
                 ['goal_alerts', 'Daily goal exceeded alerts'],
                 ['late_night_alerts', 'Late-night usage notifications'],
                 ['limit_alerts', 'App limit breach alerts'],
                 ['weekly_report', 'Weekly household progress summary']
               ].map(([k, lab]) =>
                 '<div class="row-between"><span style="font-size:13.5px">' + lab + '</span>' +
                 '<button class="switch ' + (n[k] ? 'on' : '') + '" data-np="' + k + '"></button></div>').join('') +
               '</div>') +
        S.card('System Information & Export', 'Runtime environment details',
               '<div class="stack">' +
               '<div class="row-between"><span class="muted" style="font-size:13px">Database</span><code>' +
                 esc(d.system.database) + '</code></div>' +
               '<div class="row-between"><span class="muted" style="font-size:13px">Framework</span><code>' +
                 esc(d.system.framework) + '</code></div>' +
               '<div class="row-between"><span class="muted" style="font-size:13px">Authentication</span><code>Flask ' +
                 esc(d.system.auth) + '</code></div>' +
               '<button class="btn btn-ghost" id="sPdf" style="margin-top:8px">📄 Print / Download PDF Report</button></div>') +
      '</div>' +
      '<div class="grid g2" style="margin-top:20px">' +
        S.card('Change Password', 'Update your account login password',
               '<div class="stack">' +
               '<label>Current Password<div class="pwd-input-wrap"><input id="sCurrPwd" type="password" placeholder="Current password"><button type="button" class="pwd-toggle-btn" onclick="const i=document.getElementById(\'sCurrPwd\');i.type=i.type===\'password\'?\'text\':\'password\';this.textContent=i.type===\'password\'?\'👁\':\'🙈\';">👁</button></div></label>' +
               '<label>New Password<div class="pwd-input-wrap"><input id="sNewPwd" type="password" placeholder="At least 6 characters"><button type="button" class="pwd-toggle-btn" onclick="const i=document.getElementById(\'sNewPwd\');i.type=i.type===\'password\'?\'text\':\'password\';this.textContent=i.type===\'password\'?\'👁\':\'🙈\';">👁</button></div></label>' +
               '<label>Confirm New Password<div class="pwd-input-wrap"><input id="sConfPwd" type="password" placeholder="Re-enter new password"><button type="button" class="pwd-toggle-btn" onclick="const i=document.getElementById(\'sConfPwd\');i.type=i.type===\'password\'?\'text\':\'password\';this.textContent=i.type===\'password\'?\'👁\':\'🙈\';">👁</button></div></label>' +
               '<button class="btn btn-primary" id="sChangePwd">Update Password</button></div>') +
        '<div></div>' +
      '</div>');

    $('#sSaveGoals').onclick = async () => {
      try {
        await S.api('/api/settings', {
          method: 'POST',
          body: {
            daily_goal: Number($('#sGoal').value),
            weekly_goal: Number($('#sWeek').value),
            bedtime: $('#sBed').value,
            wake_time: $('#sWake').value
          }
        });
        S.toast('Schedule and goals saved', 'ok');
      } catch (e) { S.toast(e.message, 'err'); }
    };

    $('#sSaveProfile').onclick = async () => {
      try {
        const r = await S.api('/api/settings', {
          method: 'POST',
          body: {
            name: $('#sName').value,
            phone: $('#sPhone').value,
            age_group: $('#sAge').value
          }
        });
        S.user.name = r.user.name;
        if ($('#userName')) $('#userName').textContent = r.user.name;
        if ($('#userAvatar')) $('#userAvatar').textContent = S.initials(r.user.name);
        S.toast('Profile updated', 'ok');
      } catch (e) { S.toast(e.message, 'err'); }
    };

    P().querySelectorAll('[data-np]').forEach(b => b.onclick = async () => {
      b.classList.toggle('on');
      const prefs = {};
      P().querySelectorAll('[data-np]').forEach(x => prefs[x.dataset.np] = x.classList.contains('on'));
      await S.api('/api/settings', { method: 'POST', body: { notifications: prefs } });
      S.toast('Notification preferences saved', 'ok');
    });

    $('#sChangePwd').onclick = async () => {
      const curr = $('#sCurrPwd').value;
      const np = $('#sNewPwd').value;
      const cp = $('#sConfPwd').value;
      if (!curr || !np) {
        S.toast('Current and new password are required', 'err');
        return;
      }
      if (np.length < 6) {
        S.toast('New password must be at least 6 characters', 'err');
        return;
      }
      if (np !== cp) {
        S.toast('New password and confirmation do not match', 'err');
        return;
      }
      try {
        await S.api('/api/auth/change-password', {
          method: 'POST',
          body: { current_password: curr, new_password: np, confirm_password: cp }
        });
        $('#sCurrPwd').value = '';
        $('#sNewPwd').value = '';
        $('#sConfPwd').value = '';
        S.toast('Password changed successfully', 'ok');
      } catch (e) {
        S.toast(e.message, 'err');
      }
    };

    $('#sPdf').onclick = S.pdfReport;
  }

  /* ================= 14. AI COACH (SMART TELEMETRY ANALYSIS) ================= */
  const AI_HIST = [];
  let aiChild = null;

  function aiArrow(r) {
    if (r.direction === 'flat') return '<span class="pill pill-gray">&ndash; 0%</span>';
    const arrow = r.direction === 'up' ? '▲' : '▼';
    return '<span class="pill pill-' + (r.good ? 'green' : 'red') + '">' + arrow + ' ' +
      r.change_pct.toFixed(0) + '%</span>';
  }

  const aiVal = (r) => (r.unit === 'h' ? r.this.toFixed(1) + 'h' : String(r.this));
  const aiPrev = (r) => (r.unit === 'h' ? r.last.toFixed(1) + 'h' : String(r.last));

  function aiSelector(children, current) {
    if (!children || children.length < 2) return '';
    return '<div class="flexwrap" style="align-items:center;margin-bottom:12px">' +
      '<b style="font-size:13.5px">Analyzing Profile:</b><select id="aiChild" style="max-width:260px">' +
      children.map(c => '<option value="' + c.id + '"' +
        (String(c.id) === String(current) ? ' selected' : '') + '>' + c.avatar + ' ' +
        esc(c.name) + '</option>').join('') + '</select></div>';
  }

  async function render_aicoach() {
    const q = aiChild ? ('?child_id=' + aiChild) : '';
    const [score, week, pat, rec] = await Promise.all([
      S.api('/api/ai/wellbeing-score' + q),
      S.api('/api/ai/weekly-analysis' + q),
      S.api('/api/ai/patterns' + q),
      S.api('/api/ai/recommendations' + q)
    ]);

    const cur = week.target.id;
    aiChild = cur || null;
    const ringColor = score.color === 'green' ? C.green : score.color === 'amber' ? C.amber : C.red;

    set(
      aiSelector(week.children, cur) +
      '<div class="grid g12">' +
        S.card('Digital Wellbeing Score', 'Derived from real weekly session patterns',
               '<div class="ring-wrap">' + ringSvg(score.score, ringColor) +
               '<span class="pill pill-' + score.color + '">' + esc(score.label) + '</span>' +
               '<span class="ring-lab">Subject: ' + esc(week.target.name) +
               ' &middot; Updated ' + esc(score.generated_on) + '</span></div>') +
        S.card('Score Component Breakdown', 'Behavioral health metrics',
               '<div class="stack">' + score.components.map(p => {
                 const pct = Math.round((p.score / Math.max(1, p.max)) * 100);
                 return '<div><div class="row-between"><span style="font-size:13px"><b>' + esc(p.label) +
                   '</b><br><span class="muted" style="font-size:12px">' + esc(p.detail) + '</span></span>' +
                   '<span style="font-size:13px;font-weight:700">' + p.score + ' / ' + p.max + '</span></div>' +
                   '<div class="bar"><i style="width:' + pct + '%;background:' +
                   (pct >= 75 ? C.green : pct >= 50 ? C.amber : C.red) + '"></i></div></div>';
               }).join('') + '</div>') +
      '</div>' +
      S.card('Week-Over-Week Telemetry Comparison', 'Last 7 days vs previous 7 days',
             '<div class="table-wrap"><table><thead><tr><th>Metric</th>' +
             '<th>This Week</th><th>Previous Week</th><th>Change</th></tr></thead><tbody>' +
             week.rows.map(r => '<tr><td><b>' + esc(r.label) + '</b></td><td>' + aiVal(r) +
               '</td><td class="muted">' + aiPrev(r) + '</td><td>' + aiArrow(r) + '</td></tr>').join('') +
             '</tbody></table></div>') +
      S.card('Telemetry Patterns Detected', 'Real-time heuristics analysis',
             '<div class="grid g3">' + pat.patterns.map(p =>
               '<div class="banner banner-' + p.tone + '" style="margin:0">' + p.icon +
               ' <div>' + esc(p.message) + '</div></div>').join('') + '</div>') +
      S.card('Suggested Adjustments & Goals', 'Adaptive limit suggestions',
             '<div class="grid g2">' +
               rec.recommendations.map((r, i) =>
                 '<div class="tip"><h4>' + esc(r.title) + '</h4><p>' + esc(r.detail) + '</p>' +
                 '<div class="banner banner-blue" style="margin:10px 0 0">💡 <div>' + esc(r.action) + '</div></div>' +
                 (r.apply ? '<button class="btn btn-sm btn-primary" style="margin-top:10px" data-airec="' + i +
                   '">Apply Suggested Limit</button>' : '') + '</div>').join('') +
             '</div>') +
      S.card('Ask AI Coach', 'Instant rule-based insights from your usage database',
             '<div class="flexwrap"><input id="aiQ" placeholder="Ask about usage trends, screen time, or late nights..." style="flex:1;min-width:220px">' +
             '<button class="btn btn-primary" id="aiSend">Ask</button></div>' +
             '<div class="flexwrap" style="margin-top:12px">' +
             ['Why did usage change?', 'How much gaming this week?', 'Any late night usage?', 'Peak activity hours']
               .map(x => '<button class="btn btn-sm btn-ghost" data-aiq="' + esc(x) + '">' + esc(x) + '</button>').join('') +
             '</div><div id="aiAnswers" class="stack" style="margin-top:16px">' + aiHistHtml() + '</div>'));

    const sel = document.getElementById('aiChild');
    if (sel) sel.onchange = () => { aiChild = Number(sel.value) || null; S.go('aicoach'); };

    const ask = async (question) => {
      if (!question) return;
      try {
        const r = await S.api('/api/ai/ask', {
          method: 'POST',
          body: { question, child_id: aiChild || undefined }
        });
        AI_HIST.unshift(r);
        if (AI_HIST.length > 5) AI_HIST.length = 5;
        $('#aiAnswers').innerHTML = aiHistHtml();
      } catch (e) { S.toast(e.message, 'err'); }
    };

    $('#aiSend').onclick = () => { const v = $('#aiQ').value.trim(); $('#aiQ').value = ''; ask(v); };
    $('#aiQ').onkeydown = (e) => { if (e.key === 'Enter') $('#aiSend').click(); };
    P().querySelectorAll('[data-aiq]').forEach(b => b.onclick = () => ask(b.dataset.aiq));
  }

  function aiHistHtml() {
    if (!AI_HIST.length) {
      return '<p class="muted" style="font-size:13px">Click a suggested question above to query your real usage data.</p>';
    }
    return AI_HIST.map(h =>
      '<div class="tip" style="text-align:left"><h4>🙋 ' + esc(h.question) + '</h4>' +
      '<p>🤖 ' + esc(h.answer) + '</p>' +
      '<span class="ring-lab">' + esc(h.subject) + ' &middot; ' + S.when(h.asked_at) + '</span></div>').join('');
  }

  /* ---------- Modals for Adding Child, Device & Limits ---------- */
  function showAddChildModal() {
    S.modal('<h3>🧒 Add or Connect Child Account</h3>' +
      '<div style="display:flex;gap:8px;margin-bottom:16px;border-bottom:1px solid var(--card-border);padding-bottom:10px">' +
        '<button class="btn btn-sm btn-primary" id="tabLinkChild" style="flex:1">🔗 Link Registered Child</button>' +
        '<button class="btn btn-sm btn-ghost" id="tabCreateChild" style="flex:1">🧒 Create New Profile</button>' +
      '</div>' +

      '<!-- Pane 1: Link by email -->' +
      '<div id="paneLinkChild" class="stack">' +
        '<div class="banner banner-blue">ℹ️ <div>If you already created a separate Child account (with email and password), enter their registered email address below to connect them immediately.</div></div>' +
        '<label>Child Account Email Address<input id="mlChildEmail" type="email" placeholder="child@example.com" autofocus></label>' +
        '<div class="modal-actions" style="margin-top:10px">' +
          '<button class="btn" data-close="1">Cancel</button>' +
          '<button class="btn btn-primary" id="mlLinkSave">Connect Child Account</button>' +
        '</div>' +
      '</div>' +

      '<!-- Pane 2: Create profile -->' +
      '<div id="paneCreateChild" class="stack hidden">' +
        '<label>Child Name<input id="mcName" placeholder="e.g. Aarav"></label>' +
        '<div class="grid2">' +
          '<label>Age<input id="mcAge" type="number" min="3" max="18" value="12"></label>' +
          '<label>Avatar Icon<select id="mcAvatar">' +
            ['🧒', '👦', '👧', '🧑', '👶', '🎮', '🚀', '⭐'].map(a => '<option value="' + a + '">' + a + '</option>').join('') +
          '</select></label>' +
        '</div>' +
        '<label>Screen Unlock PIN<input id="mcPin" type="text" maxlength="6" value="1234"></label>' +
        '<div style="border-top:1px solid var(--card-border);padding-top:10px">' +
          '<label style="color:var(--text-main)">Optional: Child Login Credentials</label>' +
          '<div class="grid2" style="margin-top:6px">' +
            '<input id="mcEmail" type="email" placeholder="Child Email (optional)">' +
            '<input id="mcPwd" type="password" placeholder="Password (optional)">' +
          '</div>' +
        '</div>' +
        '<div style="border-top:1px solid var(--card-border);padding-top:10px">' +
          '<label style="color:var(--text-main)">Optional: Pair a Device Now</label>' +
          '<div class="grid2" style="margin-top:6px">' +
            '<input id="mcDevName" placeholder="Device Name (e.g. Aarav Laptop)">' +
            '<select id="mcDevType"><option value="laptop">Laptop / Chrome</option><option value="phone">Phone</option><option value="tablet">Tablet</option></select>' +
          '</div>' +
        '</div>' +
        '<div class="modal-actions" style="margin-top:10px">' +
          '<button class="btn" data-close="1">Cancel</button>' +
          '<button class="btn btn-primary" id="mcSave">Create Child Profile</button>' +
        '</div>' +
      '</div>');

    const tabLink = document.getElementById('tabLinkChild');
    const tabCreate = document.getElementById('tabCreateChild');
    const paneLink = document.getElementById('paneLinkChild');
    const paneCreate = document.getElementById('paneCreateChild');

    tabLink.onclick = () => {
      tabLink.className = 'btn btn-sm btn-primary';
      tabCreate.className = 'btn btn-sm btn-ghost';
      paneLink.classList.remove('hidden');
      paneCreate.classList.add('hidden');
    };

    tabCreate.onclick = () => {
      tabCreate.className = 'btn btn-sm btn-primary';
      tabLink.className = 'btn btn-sm btn-ghost';
      paneCreate.classList.remove('hidden');
      paneLink.classList.add('hidden');
    };

    document.getElementById('mlLinkSave').onclick = async () => {
      const email = document.getElementById('mlChildEmail').value.trim();
      if (!email) { S.toast('Child email is required', 'err'); return; }
      try {
        const r = await S.api('/api/parental/children/link', {
          method: 'POST',
          body: { email }
        });
        S.closeModal();
        S.toast(r.message || 'Child account connected successfully!', 'ok');
        if (r.device_token) {
          S.showDevicePairModal({ device_name: (email.split('@')[0] + ' Device'), device_token: r.device_token });
        }
        S.go('parental');
      } catch (e) {
        S.toast(e.message, 'err');
      }
    };

    document.getElementById('mcSave').onclick = async () => {
      const name = document.getElementById('mcName').value.trim();
      if (!name) { S.toast('Child name is required', 'err'); return; }
      try {
        const r = await S.api('/api/parental/children', {
          method: 'POST',
          body: {
            name: name,
            email: document.getElementById('mcEmail').value.trim(),
            password: document.getElementById('mcPwd').value,
            age: Number(document.getElementById('mcAge').value),
            avatar: document.getElementById('mcAvatar').value,
            pin: document.getElementById('mcPin').value.trim() || '0000',
            device_name: document.getElementById('mcDevName').value.trim(),
            device_type: document.getElementById('mcDevType').value
          }
        });
        S.closeModal();
        S.toast('Child profile created for ' + name, 'ok');
        if (r.device_token) {
          S.showDevicePairModal({ device_name: document.getElementById('mcDevName').value.trim() || (name + ' Device'), device_token: r.device_token });
        }
        S.go('parental');
      } catch (e) {
        S.toast(e.message, 'err');
      }
    };
  }

  function showAddDeviceModal() {
    S.api('/api/parental').then(data => {
      const kids = data.children || [];
      S.modal('<h3>📱 Pair New Device & Generate Token</h3>' +
        '<div class="stack">' +
          '<label>Device Name<input id="mdName" placeholder="e.g. Rahul Work Laptop, Aarav Tablet"></label>' +
          '<div class="grid2">' +
            '<label>Device Type<select id="mdType"><option value="laptop">Laptop / Browser</option><option value="phone">Phone</option><option value="tablet">Tablet</option></select></label>' +
            '<label>Assign To Profile<select id="mdChild">' +
              '<option value="">Me (Parent / User)</option>' +
              kids.map(k => '<option value="' + k.id + '">' + k.avatar + ' ' + esc(k.name) + '</option>').join('') +
            '</select></label>' +
          '</div>' +
          '<label>OS Version<input id="mdOs" placeholder="Windows 11 / Chrome 120" value="Chrome Extension"></label>' +
        '</div>' +
        '<div class="modal-actions">' +
          '<button class="btn" data-close="1">Cancel</button>' +
          '<button class="btn btn-primary" id="mdSave">Generate Token</button>' +
        '</div>');

      $('#mdSave').onclick = async () => {
        const name = $('#mdName').value.trim();
        if (!name) { S.toast('Device name is required', 'err'); return; }
        const childId = $('#mdChild').value ? Number($('#mdChild').value) : null;
        try {
          const r = await S.api('/api/devices', {
            method: 'POST',
            body: {
              device_name: name,
              device_type: $('#mdType').value,
              os_version: $('#mdOs').value.trim(),
              child_id: childId
            }
          });
          S.closeModal();
          S.showDevicePairModal(r.device);
          S.go('devices');
        } catch (e) { S.toast(e.message, 'err'); }
      };
    });
  }

  function showAddLimitModal(childId) {
    S.modal('<h3>＋ Set Application Daily Limit</h3>' +
      '<div class="stack">' +
        '<label>Application or Website Name<input id="alName" placeholder="e.g. YouTube, Free Fire, Instagram"></label>' +
        '<div class="grid2">' +
          '<label>Category<select id="alCat"><option>Social Media</option><option>Video</option><option>Games</option><option>Productivity</option><option>Education</option><option>Other</option></select></label>' +
          '<label>Daily Limit (Minutes)<input id="alLimit" type="number" min="5" max="360" value="60"></label>' +
        '</div>' +
      '</div>' +
      '<div class="modal-actions">' +
        '<button class="btn" data-close="1">Cancel</button>' +
        '<button class="btn btn-primary" id="alSave">Save Limit</button>' +
      '</div>');

    $('#alSave').onclick = async () => {
      const name = $('#alName').value.trim();
      const limit = Number($('#alLimit').value);
      if (!name) { S.toast('App name is required', 'err'); return; }
      try {
        await S.api('/api/kids/limit', {
          method: 'POST',
          body: {
            child_id: childId,
            app_name: name,
            daily_limit: limit
          }
        });
        S.closeModal();
        S.toast('Limit added for ' + name, 'ok');
        S.go('parental');
      } catch (e) { S.toast(e.message, 'err'); }
    };
  }

  function showPairingCodeModal(childId, childName) {
    S.modal('<h3>🔑 Pair Android Phone / Device</h3>' +
      '<p class="muted" style="font-size:13.5px;margin-bottom:16px">Generating 6-digit numeric pairing code for <b>' + esc(childName) + '</b>...</p>' +
      '<div id="pairLoading" style="text-align:center;padding:24px"><div class="spinner"></div></div>' +
      '<div id="pairContent" style="display:none">' +
        '<div style="background:var(--bg-card);border:2px dashed var(--brand);border-radius:12px;padding:20px;text-align:center;margin:16px 0">' +
          '<div style="font-size:12px;color:var(--text-muted);text-transform:uppercase;letter-spacing:1px;font-weight:600">6-Digit Pairing Code</div>' +
          '<div id="pairDigits" style="font-size:42px;font-weight:bold;letter-spacing:8px;color:var(--brand);margin:10px 0;font-family:monospace">------</div>' +
          '<div id="pairTimer" style="font-size:12px;color:var(--text-muted)">Valid for 15 minutes</div>' +
        '</div>' +
        '<div style="font-size:13px;line-height:1.6;color:var(--text-main);background:rgba(99,102,241,0.06);padding:14px;border-radius:8px;margin-bottom:16px">' +
          '<b>How to connect:</b><br>' +
          '1. Open the <b>ScreenSense</b> app on the child\'s phone.<br>' +
          '2. Tap <b>🔗 Pair</b> on the top bar.<br>' +
          '3. Type the 6-digit code above and tap <b>Pair This Device</b>.<br>' +
          '<i>No copying or typing long device tokens required!</i>' +
        '</div>' +
        '<div id="pairSuccessNotice" style="display:none" class="banner banner-green">✅ Device successfully paired and connected!</div>' +
      '</div>' +
      '<div class="modal-actions">' +
        '<button class="btn" id="pairCloseBtn" data-close="1">Close</button>' +
      '</div>');

    let pollTimer = null;

    S.api('/api/pairing/generate', {
      method: 'POST',
      body: { child_id: childId, device_name: childName + "'s Phone", device_type: 'phone' }
    }).then(res => {
      const pl = document.getElementById('pairLoading');
      const pc = document.getElementById('pairContent');
      const pd = document.getElementById('pairDigits');
      if (pl) pl.style.display = 'none';
      if (pc) pc.style.display = 'block';
      if (pd) pd.innerText = res.code;

      pollTimer = setInterval(async () => {
        try {
          const st = await S.api('/api/pairing/status/' + res.code);
          if (st.used) {
            clearInterval(pollTimer);
            const sn = document.getElementById('pairSuccessNotice');
            if (sn) sn.style.display = 'block';
            S.toast('Device successfully linked to ' + childName + '!', 'ok');
            setTimeout(() => { S.closeModal(); S.go('parental'); }, 2000);
          }
        } catch (e) {}
      }, 3000);
    }).catch(e => {
      S.toast(e.message, 'err');
      S.closeModal();
    });

    const closeBtn = document.getElementById('pairCloseBtn');
    if (closeBtn) {
      closeBtn.onclick = () => {
        if (pollTimer) clearInterval(pollTimer);
        S.closeModal();
      };
    }
  }

  function showWeeklyReportModal(childId, childName) {
    S.modal('<h3>📊 Weekly Email Report — ' + esc(childName) + '</h3>' +
      '<div id="wrLoading" style="text-align:center;padding:24px"><div class="spinner"></div><p class="muted">Loading digest data...</p></div>' +
      '<div id="wrContent" style="display:none" class="stack">' +
        '<div class="grid2">' +
          '<div class="metric"><span class="muted" style="font-size:12px">Total Screen Time (7 Days)</span><h2 id="wrHours" style="margin:4px 0">0.0h</h2></div>' +
          '<div class="metric"><span class="muted" style="font-size:12px">Recipient Email</span><input id="wrEmail" style="margin-top:4px" value="' + esc((S.user && S.user.email) || '') + '"></div>' +
        '</div>' +
        '<h4 style="font-size:13.5px;color:var(--text-muted);margin-top:10px">Top Applications Tracked</h4>' +
        '<div id="wrApps" class="stack" style="gap:6px"></div>' +
        '<div style="margin-top:12px;max-height:220px;overflow-y:auto;border:1px solid var(--card-border);border-radius:8px;padding:12px;background:#fff">' +
          '<div style="font-size:11px;color:#888;margin-bottom:8px">EMAIL PREVIEW:</div>' +
          '<div id="wrPreview"></div>' +
        '</div>' +
      '</div>' +
      '<div class="modal-actions">' +
        '<button class="btn" data-close="1">Cancel</button>' +
        '<button class="btn btn-primary" id="wrSend">📧 Send Email Report</button>' +
      '</div>');

    S.api('/api/report/weekly/preview', {
      method: 'POST',
      body: { child_id: childId }
    }).then(res => {
      const wl = document.getElementById('wrLoading');
      const wc = document.getElementById('wrContent');
      const wh = document.getElementById('wrHours');
      const wp = document.getElementById('wrPreview');
      const wa = document.getElementById('wrApps');
      if (wl) wl.style.display = 'none';
      if (wc) wc.style.display = 'block';
      if (wh) wh.innerText = res.total_hours + 'h';
      if (wp) wp.innerHTML = res.preview_html;

      if (wa) {
        if (res.top_apps && res.top_apps.length) {
          wa.innerHTML = res.top_apps.map(a =>
            '<div class="row-between" style="font-size:13px;padding:4px 0;border-bottom:1px solid rgba(0,0,0,0.05)">' +
              '<span><b>' + esc(a.app) + '</b></span>' +
              '<span class="muted">' + a.minutes + ' min</span>' +
            '</div>'
          ).join('');
        } else {
          wa.innerHTML = '<p class="muted" style="font-size:12px">No usage sessions tracked this week.</p>';
        }
      }

      const sendBtn = document.getElementById('wrSend');
      if (sendBtn) {
        sendBtn.onclick = async () => {
          const rcpt = document.getElementById('wrEmail').value.trim();
          try {
            const sres = await S.api('/api/report/weekly/send', {
              method: 'POST',
              body: { child_id: childId, recipient: rcpt }
            });
            S.toast(sres.note || 'Weekly report dispatched to ' + rcpt, 'ok');
            S.closeModal();
          } catch (e) {
            S.toast(e.message, 'err');
          }
        };
      }
    }).catch(e => {
      S.toast(e.message, 'err');
      S.closeModal();
    });
  }

  async function showBlockAppModal(childId, childName) {
    let devices = [];
    try {
      const devRes = await S.api('/api/parental/child/' + childId + '/devices');
      devices = devRes.devices || [];
    } catch (e) {
      console.warn('Could not fetch child devices', e);
    }

    const deviceOptions = '<option value="">All Devices (Phone & Laptop)</option>' +
      devices.map(d => '<option value="' + d.id + '">📱 ' + esc(d.device_name) + ' (' + esc(d.device_type) + ')</option>').join('');

    S.modal('<h3>🚫 Immediate App Lock — ' + esc(childName) + '</h3>' +
      '<div class="stack">' +
        '<label>Target Device' +
          '<select id="baDevice">' + deviceOptions + '</select>' +
        '</label>' +
        '<label>Select or Type App Name' +
          '<input id="baName" placeholder="e.g. YouTube, Instagram, Free Fire, Chrome" list="baAppList">' +
          '<datalist id="baAppList">' +
            '<option value="YouTube">' +
            '<option value="Instagram">' +
            '<option value="Free Fire">' +
            '<option value="WhatsApp">' +
            '<option value="Chrome">' +
            '<option value="Netflix">' +
            '<option value="Snapchat">' +
            '<option value="TikTok">' +
            '<option value="Roblox">' +
            '<option value="Spotify">' +
          '</datalist>' +
        '</label>' +
        '<div class="grid2">' +
          '<label>Lock Duration' +
            '<select id="baDuration">' +
              '<option value="10m">10 Minutes (Quick Test)</option>' +
              '<option value="30m">30 Minutes</option>' +
              '<option value="1h">1 Hour</option>' +
              '<option value="2h">2 Hours</option>' +
              '<option value="4h">4 Hours</option>' +
              '<option value="24h" selected>24 Hours (Rest of day)</option>' +
              '<option value="168h">7 Days</option>' +
            '</select>' +
          '</label>' +
          '<label>Reason' +
            '<select id="baReason">' +
              '<option value="Daily limit exceeded">Daily limit exceeded</option>' +
              '<option value="Study time / Focus hours">Study time / Focus hours</option>' +
              '<option value="Bedtime restriction">Bedtime restriction</option>' +
              '<option value="Parental decision">Parental decision</option>' +
            '</select>' +
          '</label>' +
        '</div>' +
        '<p class="muted" style="font-size:12px;margin-top:4px">' +
          'Locks the app on the selected device. The ScreenSense app on the phone will detect the lock and show the full-screen block overlay.' +
        '</p>' +
      '</div>' +
      '<div class="modal-actions">' +
        '<button class="btn" data-close="1">Cancel</button>' +
        '<button class="btn btn-danger" id="baSave">🚫 Enforce Lock</button>' +
      '</div>');

    document.getElementById('baSave').onclick = async () => {
      const appName = document.getElementById('baName').value.trim();
      if (!appName) { S.toast('App name is required', 'err'); return; }
      
      const dur = document.getElementById('baDuration').value;
      const devVal = document.getElementById('baDevice').value;
      const body = {
        child_id: childId,
        app_name: appName,
        reason: document.getElementById('baReason').value,
        device_id: devVal ? Number(devVal) : null
      };

      if (dur.endsWith('m')) {
        body.minutes = parseInt(dur, 10);
      } else {
        body.hours = parseInt(dur, 10);
      }

      try {
        await S.api('/api/parental/block', {
          method: 'POST',
          body: body
        });
        S.closeModal();
        S.toast(appName + ' locked for ' + childName, 'ok');
        S.go('parental');
      } catch (e) {
        S.toast(e.message, 'err');
      }
    };
  }

  async function showFocusModeModal(childId, childName) {
    let currentFocus = { enabled: false, duration_minutes: 60, selected_targets: [] };
    try {
      const res = await S.api('/api/parental/child/' + childId + '/focus');
      if (res && res.ok) currentFocus = res;
    } catch (e) {
      console.warn('Could not fetch child focus', e);
    }

    const targetList = ['YouTube', 'Instagram', 'Netflix', 'Facebook', 'Snapchat', 'Free Fire', 'TikTok', 'Roblox', 'Chrome'];
    const activeTargets = new Set((currentFocus.selected_targets || []).map(t => t.toLowerCase()));

    const checkboxes = targetList.map(t => {
      const checked = (!currentFocus.selected_targets || !currentFocus.selected_targets.length || activeTargets.has(t.toLowerCase())) ? 'checked' : '';
      return '<label style="display:inline-flex;align-items:center;gap:6px;font-size:12.5px;padding:4px 8px;background:rgba(255,255,255,0.04);border-radius:6px;cursor:pointer">' +
        '<input type="checkbox" name="fmTarget" value="' + esc(t) + '" ' + checked + '> ' + esc(t) +
      '</label>';
    }).join('');

    S.modal('<h3>🎯 Focus Mode — ' + esc(childName) + '</h3>' +
      '<div class="stack">' +
        '<div style="font-size:13px;color:var(--text-muted)">' +
          'Status: ' + (currentFocus.enabled
            ? '<b style="color:var(--purple)">ON (until ' + (currentFocus.ends_at ? currentFocus.ends_at.substring(11, 16) : '') + ')</b>'
            : '<b class="muted">OFF</b>') +
        '</div>' +
        '<label>Select Duration' +
          '<div style="display:flex;gap:8px;margin-top:6px;flex-wrap:wrap">' +
            '<button type="button" class="btn btn-sm fm-dur-btn btn-primary" data-mins="30">30 min</button>' +
            '<button type="button" class="btn btn-sm fm-dur-btn btn-ghost" data-mins="60">1 hour</button>' +
            '<button type="button" class="btn btn-sm fm-dur-btn btn-ghost" data-mins="120">2 hours</button>' +
            '<button type="button" class="btn btn-sm fm-dur-btn btn-ghost" data-mins="custom">Custom</button>' +
          '</div>' +
        '</label>' +
        '<div id="fmCustomDiv" style="display:none;margin-top:6px">' +
          '<label>Custom Minutes' +
            '<input type="number" id="fmCustomMins" value="45" min="5" max="1440" style="margin-top:4px">' +
          '</label>' +
        '</div>' +
        '<label style="margin-top:8px">Restricted Targets' +
          '<div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:6px">' + checkboxes + '</div>' +
        '</label>' +
        '<p class="muted" style="font-size:12px;margin-top:4px">' +
          'Applies immediately across all child devices (Android phone & Chrome browser). Other apps and sites remain available.' +
        '</p>' +
      '</div>' +
      '<div class="modal-actions" style="margin-top:16px">' +
        '<button class="btn" data-close="1">Cancel</button>' +
        (currentFocus.enabled
          ? '<button class="btn btn-ghost" style="color:var(--rose)" id="fmStop">🛑 Stop Focus Mode</button>'
          : '') +
        '<button class="btn btn-primary" id="fmStart">🎯 ' + (currentFocus.enabled ? 'Update Focus Mode' : 'Start Focus Mode') + '</button>' +
      '</div>');

    let selectedMinutes = 30;
    document.querySelectorAll('.fm-dur-btn').forEach(btn => {
      btn.onclick = () => {
        document.querySelectorAll('.fm-dur-btn').forEach(b => {
          b.className = 'btn btn-sm fm-dur-btn btn-ghost';
        });
        btn.className = 'btn btn-sm fm-dur-btn btn-primary';
        const m = btn.dataset.mins;
        if (m === 'custom') {
          document.getElementById('fmCustomDiv').style.display = 'block';
          selectedMinutes = parseInt(document.getElementById('fmCustomMins').value, 10) || 60;
        } else {
          document.getElementById('fmCustomDiv').style.display = 'none';
          selectedMinutes = parseInt(m, 10);
        }
      };
    });

    const stopBtn = document.getElementById('fmStop');
    if (stopBtn) {
      stopBtn.onclick = async () => {
        try {
          await S.api('/api/parental/child/' + childId + '/focus/stop', { method: 'POST' });
          S.closeModal();
          S.toast('Focus Mode stopped for ' + childName, 'ok');
          S.go('parental');
        } catch (e) {
          S.toast(e.message, 'err');
        }
      };
    }

    document.getElementById('fmStart').onclick = async () => {
      const customDiv = document.getElementById('fmCustomDiv');
      if (customDiv && customDiv.style.display !== 'none') {
        selectedMinutes = parseInt(document.getElementById('fmCustomMins').value, 10) || 60;
      }
      const targets = [];
      document.querySelectorAll('input[name="fmTarget"]:checked').forEach(cb => targets.push(cb.value));

      try {
        await S.api('/api/parental/child/' + childId + '/focus', {
          method: 'POST',
          body: {
            duration_minutes: selectedMinutes,
            targets: targets
          }
        });
        S.closeModal();
        S.toast('Focus Mode active for ' + childName + ' (' + selectedMinutes + 'm)', 'ok');
        S.go('parental');
      } catch (e) {
        S.toast(e.message, 'err');
      }
    };
  }

  async function showFocusSchedulesModal(childId, childName) {
    let schedules = [];
    let devices = [];
    try {
      const [sRes, dRes] = await Promise.all([
        S.api('/api/parental/child/' + childId + '/schedules'),
        S.api('/api/parental/child/' + childId + '/devices')
      ]);
      schedules = sRes.schedules || [];
      devices = dRes.devices || [];
    } catch (e) {
      console.warn(e);
    }

    const schedListHtml = schedules.length ? schedules.map(s => {
      const dayNames = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
      const daysStr = (s.days_of_week || '').split(',').map(d => dayNames[parseInt(d, 10)] || d).join(', ');
      return '<div style="background:var(--card-bg, #fff);border:1px solid var(--card-border, #e2e8f0);border-radius:8px;padding:10px 12px;margin-bottom:8px">' +
        '<div class="row-between">' +
          '<div>' +
            '<b style="font-size:13.5px">⏰ ' + esc(s.name) + '</b> ' +
            '<span class="pill pill-purple" style="font-size:11px">' + esc(s.start_time) + ' – ' + esc(s.end_time) + '</span> ' +
            '<span class="pill pill-gray" style="font-size:10.5px">' + esc(s.target_device_name || 'All Devices') + '</span>' +
          '</div>' +
          '<div style="display:flex;align-items:center;gap:8px">' +
            '<button class="switch ' + (s.is_active ? 'on' : '') + '" data-schedtoggle="' + s.id + '"></button>' +
            '<button class="link" style="color:var(--rose);font-size:15px" data-delsched="' + s.id + '">&times;</button>' +
          '</div>' +
        '</div>' +
        '<div style="font-size:11.5px;color:var(--text-muted);margin-top:4px">' +
          'Days: ' + esc(daysStr) + ' &middot; Restricts: <b>' + esc(s.restricted_categories) + '</b>' +
        '</div>' +
      '</div>';
    }).join('') : '<p class="muted" style="font-size:12.5px;padding:8px 0">No focus schedules configured yet.</p>';

    const devOpts = '<option value="">All Devices</option>' +
      devices.map(d => '<option value="' + d.id + '">📱 ' + esc(d.device_name) + '</option>').join('');

    S.modal('<h3>📅 Focus Schedules & Curfew — ' + esc(childName) + '</h3>' +
      '<div class="stack" style="max-height:70vh;overflow-y:auto">' +
        '<div style="margin-bottom:10px">' +
          '<h4 style="font-size:13px;color:var(--text-muted);margin-bottom:6px">Active Schedules</h4>' +
          '<div id="fsList">' + schedListHtml + '</div>' +
        '</div>' +
        '<div style="background:var(--bg-subtle, #f8fafc);border:1px dashed var(--card-border, #cbd5e1);border-radius:10px;padding:12px">' +
          '<h4 style="font-size:13px;margin:0 0 8px 0">＋ Add New Schedule</h4>' +
          '<div style="display:flex;gap:6px;margin-bottom:8px;flex-wrap:wrap">' +
            '<button class="btn btn-sm btn-ghost" id="btnPresetStudy" style="font-size:11px">📚 Study Hours (4–7 PM)</button>' +
            '<button class="btn btn-sm btn-ghost" id="btnPresetBed" style="font-size:11px">🌙 Bedtime Curfew (10 PM–6:30 AM)</button>' +
          '</div>' +
          '<div class="grid2">' +
            '<label>Schedule Name<input id="fsName" placeholder="e.g. Study Hours"></label>' +
            '<label>Target Device<select id="fsDevice">' + devOpts + '</select></label>' +
          '</div>' +
          '<div class="grid2">' +
            '<label>Start Time (24h)<input id="fsStart" type="time" value="16:00"></label>' +
            '<label>End Time (24h)<input id="fsEnd" type="time" value="19:00"></label>' +
          '</div>' +
          '<label>Restricted Categories<input id="fsCats" value="Social Media,Games,Video" placeholder="Social Media,Games,Video"></label>' +
          '<label>Allowed Whitelist Apps<input id="fsAllowed" placeholder="e.g. Google Classroom, Zoom, Chrome (optional)"></label>' +
          '<button class="btn btn-primary btn-sm" id="fsSaveBtn" style="margin-top:8px">Save Schedule</button>' +
        '</div>' +
      '</div>' +
      '<div class="modal-actions">' +
        '<button class="btn" data-close="1">Close</button>' +
      '</div>');

    const pStudy = document.getElementById('btnPresetStudy');
    if (pStudy) {
      pStudy.onclick = () => {
        document.getElementById('fsName').value = 'Study Hours';
        document.getElementById('fsStart').value = '16:00';
        document.getElementById('fsEnd').value = '19:00';
        document.getElementById('fsCats').value = 'Social Media,Games';
        document.getElementById('fsAllowed').value = 'Google Classroom,Zoom,Chrome';
      };
    }
    const pBed = document.getElementById('btnPresetBed');
    if (pBed) {
      pBed.onclick = () => {
        document.getElementById('fsName').value = 'Bedtime Curfew';
        document.getElementById('fsStart').value = '22:00';
        document.getElementById('fsEnd').value = '06:30';
        document.getElementById('fsCats').value = 'Social Media,Games,Video,Other';
        document.getElementById('fsAllowed').value = '';
      };
    }

    const saveBtn = document.getElementById('fsSaveBtn');
    if (saveBtn) {
      saveBtn.onclick = async () => {
        const name = document.getElementById('fsName').value.trim();
        if (!name) { S.toast('Schedule name required', 'err'); return; }
        const st = document.getElementById('fsStart').value;
        const et = document.getElementById('fsEnd').value;
        const devVal = document.getElementById('fsDevice').value;
        try {
          await S.api('/api/parental/schedule/save', {
            method: 'POST',
            body: {
              child_id: childId,
              name: name,
              start_time: st,
              end_time: et,
              days_of_week: '0,1,2,3,4,5,6',
              restricted_categories: document.getElementById('fsCats').value,
              allowed_apps: document.getElementById('fsAllowed').value,
              device_id: devVal ? Number(devVal) : null
            }
          });
          S.toast('Schedule saved!', 'ok');
          showFocusSchedulesModal(childId, childName);
        } catch (e) { S.toast(e.message, 'err'); }
      };
    }

    document.querySelectorAll('[data-schedtoggle]').forEach(b => b.onclick = async () => {
      try {
        const r = await S.api('/api/parental/schedule/toggle', {
          method: 'POST',
          body: { id: Number(b.dataset.schedtoggle) }
        });
        b.classList.toggle('on', !!r.is_active);
        S.toast('Schedule ' + (r.is_active ? 'enabled' : 'paused'), 'ok');
      } catch (e) { S.toast(e.message, 'err'); }
    });

    document.querySelectorAll('[data-delsched]').forEach(b => b.onclick = async () => {
      if (!confirm('Delete this focus schedule?')) return;
      try {
        await S.api('/api/parental/schedule/delete', {
          method: 'POST',
          body: { id: Number(b.dataset.delsched) }
        });
        S.toast('Schedule deleted', 'ok');
        showFocusSchedulesModal(childId, childName);
      } catch (e) { S.toast(e.message, 'err'); }
    });
  }

  /* ==========================================================================
     Sync Dashboard: Holographic Telemetry & Mindful Habit Sync
     ========================================================================== */
  async function render_syncdash() {
    const root = S.$('#page');
    if (!root) return;

    // Fetch dashboard summary and sleep telemetry
    const summary = await S.api('/api/dashboard/summary').catch(() => ({}));
    const sleep = await S.api('/api/sleep/analysis').catch(() => ({}));

    let score = summary.addiction_score != null ? Math.round(summary.addiction_score) : 68;
    if (isNaN(score) || score <= 0) score = 68;

    let status = 'MODERATE';
    if (score >= 75) status = 'ELEVATED';
    else if (score < 40) status = 'OPTIMAL';

    const avgSleep = (sleep && sleep.avg_duration_formatted) ? sleep.avg_duration_formatted : '7H 15M';

    // SVG arc calculation for score out of 100
    const radius = 115;
    const circumference = 2 * Math.PI * radius;
    const strokeDash = Math.min(circumference, Math.max(0, (score / 100) * circumference));

    root.innerHTML =
      '<div class="sync-page-wrap">' +
        '<div class="sync-view-toggles">' +
          '<button class="sync-toggle-btn active" id="btnSyncInteractive">⚡ Holographic Dashboard</button>' +
          '<button class="sync-toggle-btn" id="btnSyncPhoto">🖼️ Master UI Photo</button>' +
        '</div>' +

        '<!-- Interactive Holographic Card -->' +
        '<div class="sync-card" id="syncInteractiveCard">' +
          '<div class="sync-card-header">' +
            '<div>' +
              '<div class="sync-title"><span>⚡</span> SYNC DASHBOARD</div>' +
            '</div>' +
            '<div style="display:flex;align-items:center;gap:24px">' +
              '<div class="sync-sleep-badge">' +
                '<div class="sync-moon-icon">🌙</div>' +
                '<div class="sync-sleep-meta">' +
                  '<small>AVG. SLEEP</small>' +
                  '<b>' + S.esc(avgSleep) + '</b>' +
                '</div>' +
              '</div>' +
              '<div class="sync-brand-tech">TECH</div>' +
            '</div>' +
          '</div>' +

          '<div class="sync-body-grid">' +
            '<!-- Category Breakdowns -->' +
            '<div class="sync-cats">' +
              '<!-- Cluster 1 -->' +
              '<div class="sync-cat-group">' +
                '<div class="sync-cat-row sync-bar-social">' +
                  '<div class="sync-cat-header">' +
                    '<span class="sync-cat-name"><span class="sync-cat-icon" style="background:rgba(0,240,255,0.15);color:#00f0ff">💬</span> SOCIAL</span>' +
                    '<span class="sync-cat-val">2h 29m</span>' +
                  '</div>' +
                  '<div class="sync-bar-track"><div class="sync-bar-fill" style="width:72%"></div></div>' +
                  '<span class="sync-cat-period">WEEKLY</span>' +
                '</div>' +

                '<div class="sync-cat-row sync-bar-video">' +
                  '<div class="sync-cat-header">' +
                    '<span class="sync-cat-name"><span class="sync-cat-icon" style="background:rgba(59,130,246,0.15);color:#38bdf8">▶</span> VIDEO</span>' +
                    '<span class="sync-cat-val">3h 43m</span>' +
                  '</div>' +
                  '<div class="sync-bar-track"><div class="sync-bar-fill" style="width:84%"></div></div>' +
                  '<span class="sync-cat-period">WEEKLY</span>' +
                '</div>' +

                '<div class="sync-cat-row sync-bar-habits">' +
                  '<div class="sync-cat-header">' +
                    '<span class="sync-cat-name"><span class="sync-cat-icon" style="background:rgba(168,85,247,0.15);color:#c084fc">🏋️</span> HABITS</span>' +
                    '<span class="sync-cat-val">1h 23m</span>' +
                  '</div>' +
                  '<div class="sync-bar-track"><div class="sync-bar-fill" style="width:45%"></div></div>' +
                  '<span class="sync-cat-period">DAILY</span>' +
                '</div>' +
              '</div>' +

              '<!-- Cluster 2 -->' +
              '<div class="sync-cat-group" style="border-top:1px dashed rgba(255,255,255,0.08);padding-top:16px">' +
                '<div class="sync-cat-row sync-bar-social">' +
                  '<div class="sync-cat-header">' +
                    '<span class="sync-cat-name"><span class="sync-cat-icon" style="background:rgba(0,240,255,0.15);color:#00f0ff">💬</span> SOCIAL</span>' +
                    '<span class="sync-cat-val">2h 3m</span>' +
                  '</div>' +
                  '<div class="sync-bar-track"><div class="sync-bar-fill" style="width:58%"></div></div>' +
                '</div>' +

                '<div class="sync-cat-row sync-bar-video">' +
                  '<div class="sync-cat-header">' +
                    '<span class="sync-cat-name"><span class="sync-cat-icon" style="background:rgba(59,130,246,0.15);color:#38bdf8">▶</span> VIDEO</span>' +
                    '<span class="sync-cat-val">2h 5m</span>' +
                  '</div>' +
                  '<div class="sync-bar-track"><div class="sync-bar-fill" style="width:62%"></div></div>' +
                '</div>' +

                '<div class="sync-cat-row sync-bar-habits">' +
                  '<div class="sync-cat-header">' +
                    '<span class="sync-cat-name"><span class="sync-cat-icon" style="background:rgba(168,85,247,0.15);color:#c084fc">🏋️</span> HABITS</span>' +
                    '<span class="sync-cat-val">7h 4m</span>' +
                  '</div>' +
                  '<div class="sync-bar-track"><div class="sync-bar-fill" style="width:88%"></div></div>' +
                '</div>' +
              '</div>' +
            '</div>' +

            '<!-- Central Holographic Dial -->' +
            '<div class="sync-dial-container">' +
              '<div class="sync-dial-halo">' +
                '<svg class="sync-dial-svg" viewBox="0 0 320 320">' +
                  '<defs>' +
                    '<linearGradient id="syncGrad" x1="0%" y1="0%" x2="100%" y2="100%">' +
                      '<stop offset="0%" stop-color="#00f0ff" />' +
                      '<stop offset="60%" stop-color="#38bdf8" />' +
                      '<stop offset="100%" stop-color="#3b82f6" />' +
                    '</linearGradient>' +
                    '<filter id="syncGlow" x="-20%" y="-20%" width="140%" height="140%">' +
                      '<feGaussianBlur stdDeviation="6" result="blur" />' +
                      '<feMerge>' +
                        '<feMergeNode in="blur" />' +
                        '<feMergeNode in="SourceGraphic" />' +
                      '</feMerge>' +
                    '</filter>' +
                  '</defs>' +

                  '<!-- Outer tick marks ring -->' +
                  '<circle cx="160" cy="160" r="148" fill="none" stroke="rgba(56,189,248,0.15)" stroke-width="1.5" stroke-dasharray="3 8" />' +

                  '<!-- Track background ring -->' +
                  '<circle cx="160" cy="160" r="' + radius + '" fill="none" stroke="rgba(15,23,42,0.9)" stroke-width="26" />' +
                  '<circle cx="160" cy="160" r="' + radius + '" fill="none" stroke="rgba(56,189,248,0.15)" stroke-width="24" />' +

                  '<!-- Glowing active arc -->' +
                  '<circle cx="160" cy="160" r="' + radius + '" fill="none" stroke="url(#syncGrad)" stroke-width="24"' +
                    ' stroke-dasharray="' + strokeDash + ' ' + (circumference - strokeDash) + '"' +
                    ' stroke-linecap="round" filter="url(#syncGlow)"' +
                    ' transform="rotate(-90 160 160)" />' +

                  '<!-- Inner subtle ring -->' +
                  '<circle cx="160" cy="160" r="88" fill="none" stroke="rgba(56,189,248,0.25)" stroke-width="1.5" stroke-dasharray="4 6" />' +
                '</svg>' +

                '<div class="sync-dial-center">' +
                  '<div class="sync-dial-score" id="syncScoreVal">' + score + '</div>' +
                  '<div class="sync-dial-label">ADDICTION SCORE</div>' +
                  '<div class="sync-dial-status" id="syncScoreTag">' + status + '</div>' +
                '</div>' +
              '</div>' +
            '</div>' +
          '</div>' +

          '<!-- Bottom Mindful Habits Tracker -->' +
          '<div class="sync-habits-row">' +
            '<div class="sync-habit-item active" data-habit="meditation">' +
              '<div class="sync-habit-check">✓</div>' +
              '<span class="sync-habit-icon">🧘</span>' +
              '<span class="sync-habit-text">MEDITATION</span>' +
            '</div>' +

            '<div class="sync-habit-item active" data-habit="nature">' +
              '<div class="sync-habit-check">✓</div>' +
              '<span class="sync-habit-icon">🌱</span>' +
              '<span class="sync-habit-text">NATURE BREAKS</span>' +
            '</div>' +

            '<div class="sync-habit-item active" data-habit="reading">' +
              '<div class="sync-habit-check">✓</div>' +
              '<span class="sync-habit-icon">📖</span>' +
              '<span class="sync-habit-text">READING</span>' +
            '</div>' +
          '</div>' +
        '</div>' +

        '<!-- Master Photo View (Initially Hidden) -->' +
        '<div class="sync-photo-view hidden" id="syncPhotoCard">' +
          '<div class="sync-photo-frame">' +
            '<img src="/static/img/sync_dashboard.jpg" alt="ScreenSense Sync Dashboard Original Master">' +
          '</div>' +
          '<div style="color:var(--text-muted);font-size:13px;display:flex;gap:12px;align-items:center">' +
            '<span>📐 Ultra-HD 1024x1024 Master Asset</span>' +
            '<span>&bull;</span>' +
            '<a href="/static/img/sync_dashboard.jpg" target="_blank" class="link">🔍 Open Full Resolution</a>' +
          '</div>' +
        '</div>' +
      '</div>';

    // Wire view toggle buttons
    const btnInteractive = S.$('#btnSyncInteractive');
    const btnPhoto = S.$('#btnSyncPhoto');
    const cardInteractive = S.$('#syncInteractiveCard');
    const cardPhoto = S.$('#syncPhotoCard');

    if (btnInteractive && btnPhoto) {
      btnInteractive.onclick = () => {
        btnInteractive.classList.add('active');
        btnPhoto.classList.remove('active');
        cardInteractive.classList.remove('hidden');
        cardPhoto.classList.add('hidden');
      };
      btnPhoto.onclick = () => {
        btnPhoto.classList.add('active');
        btnInteractive.classList.remove('active');
        cardInteractive.classList.add('hidden');
        cardPhoto.classList.remove('hidden');
      };
    }

    // Wire interactive habit toggle chips
    document.querySelectorAll('.sync-habit-item').forEach(chip => {
      chip.onclick = () => {
        const isActive = chip.classList.toggle('active');
        const habitName = chip.querySelector('.sync-habit-text').textContent;
        if (isActive) {
          S.toast('Recorded habit: ' + habitName + ' (+5 Focus Points)', 'ok');
        } else {
          S.toast(habitName + ' habit unchecked', 'info');
        }
      };
    });
  }

  return {
    render_dashboard, render_syncdash, render_screentime, render_sleep, render_addiction, render_wellbeing,
    render_parental, render_kids, render_devices, render_logs, render_admin, render_child,
    render_research, render_settings, render_aicoach
  };
})();

/* =========================================================
   scanner.js — 信号扫描器页
   数据源：GET /api/screener/dates
           GET /api/screener/scan?date=&force=
           GET /api/extras/status → GET /api/extras/lhb（可选卡片）
   契约：ARCHITECTURE.md 第13节（扫描器）、第17节（龙虎榜）
   ========================================================= */
(function () {
  'use strict';

  const STORAGE_KEY = 'quant_box_scanner_state_v1';

  function readScannerState() {
    try {
      const saved = JSON.parse(sessionStorage.getItem(STORAGE_KEY) || '{}');
      return saved && typeof saved === 'object' ? saved : {};
    } catch (e) {
      return {};
    }
  }

  function saveScannerState(patch) {
    try {
      const next = Object.assign({}, readScannerState(), patch || {});
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    } catch (e) { /* 浏览器禁用存储时静默降级 */ }
  }

  // HTML 转义
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  // /api/screener/dates 兼容 ["YYYY-MM-DD",...] 或 {"dates":[...]}
  function normDates(d) {
    const arr = Array.isArray(d) ? d : ((d && Array.isArray(d.dates)) ? d.dates : []);
    return arr.map(String).sort();
  }

  // extra：信号专属明细（标量或对象），动态渲染
  function fmtExtra(v) {
    if (v === null || v === undefined || v === '') return '<span class="dim">-</span>';
    if (typeof v === 'number') return Q.fmt.num(v, 2);
    if (typeof v === 'object') {
      const parts = [];
      Object.keys(v).forEach(function (k) {
        const val = v[k];
        parts.push(esc(k) + ': ' +
          (typeof val === 'number' ? Q.fmt.num(val, 2) : esc(val)));
      });
      return parts.length ? parts.join('<span class="dim">，</span>') : '<span class="dim">-</span>';
    }
    return esc(v);
  }

  // 单个信号的股票表格
  function stockTable(stocks) {
    if (!stocks || !stocks.length) {
      return '<div class="dim" style="padding:20px;text-align:center">该信号当日无命中股票</div>';
    }
    const hasExtra = stocks.some(function (s) {
      return s && s.extra !== null && s.extra !== undefined && s.extra !== '';
    });
    let html = '<div class="table-wrap"><table><thead><tr>' +
      '<th>代码</th><th>名称</th><th>收盘</th><th>涨跌幅</th><th>成交额</th>' +
      (hasExtra ? '<th>信号明细</th>' : '') +
      '</tr></thead><tbody>';
    stocks.forEach(function (s) {
      html += '<tr class="clickable" data-code="' + esc(s.code) + '">' +
        '<td>' + esc(s.code) + '</td>' +
        '<td style="text-align:left">' + esc(s.name || '') + '</td>' +
        '<td>' + Q.fmt.num(s.close) + '</td>' +
        '<td>' + Q.fmt.pct(s.ret) + '</td>' +
        '<td>' + Q.fmt.amt(s.amount) + '</td>' +
        (hasExtra ? '<td>' + fmtExtra(s.extra) + '</td>' : '') +
        '</tr>';
    });
    html += '</tbody></table></div>';
    return html;
  }

  // 渲染信号卡片网格 + 展开表格
  function renderSignals(body, d) {
    const signals = (d && d.signals) || {};
    const counts = (d && d.counts) || {};
    const wshfOrder = [
      'wshf_bbi_touch',
      'wshf_target_hit',
      'wshf_pierce'
    ];
    const keys = Object.keys(signals).sort(function (a, b) {
      const ai = wshfOrder.indexOf(a);
      const bi = wshfOrder.indexOf(b);
      if (ai >= 0 || bi >= 0) {
        return (ai >= 0 ? ai : wshfOrder.length) -
          (bi >= 0 ? bi : wshfOrder.length);
      }
      return 0;
    });

    if (!keys.length) {
      body.innerHTML = '<div class="card"><div class="dim" style="padding:20px;text-align:center">' +
        '暂无信号数据，可点击「重新扫描」生成</div></div>';
      return;
    }

    let cards = '';
    keys.forEach(function (k) {
      const sig = signals[k] || {};
      const stocks = sig.stocks || [];
      const n = (counts[k] !== null && counts[k] !== undefined) ? counts[k] : stocks.length;
      cards += '<div class="card sig-card" data-key="' + esc(k) + '" ' +
        'style="margin:0;cursor:pointer">' +
        '<div class="card-title">' + esc(sig.name || k) +
        '<span class="badge' + (n > 0 ? ' badge-warn' : '') + '">' + esc(n) + '</span></div>' +
        '<div class="dim" style="font-size:12px;line-height:1.5">' + esc(sig.desc || '') + '</div>' +
        '</div>';
    });

    body.innerHTML =
      '<div id="sc-cards" style="display:grid;' +
      'grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:12px;margin-bottom:16px">' +
      cards + '</div>' +
      '<div id="sc-detail"></div>';

    const cardBox = body.querySelector('#sc-cards');
    const detail = body.querySelector('#sc-detail');
    const savedActive = readScannerState().activeKey;
    let activeKey = keys.indexOf(savedActive) >= 0 ? savedActive : null;

    function showDetail(key) {
      cardBox.querySelectorAll('.sig-card').forEach(function (c) {
        c.style.borderColor = (c.dataset.key === key) ? 'var(--accent)' : '';
      });
      if (!key) { detail.innerHTML = ''; return; }
      const sig = signals[key] || {};
      const stocks = sig.stocks || [];
      const n = (counts[key] !== null && counts[key] !== undefined) ? counts[key] : stocks.length;
      const sub = stocks.length < n
        ? ('显示前 ' + stocks.length + ' 条 / 共 ' + n + ' 只，按成交额降序')
        : (stocks.length ? ('共 ' + stocks.length + ' 只，点击行查看个股') : '');
      detail.innerHTML =
        '<div class="card"><div class="card-title">' + esc(sig.name || key) +
        (sub ? '<span class="sub">' + esc(sub) + '</span>' : '') + '</div>' +
        stockTable(stocks) + '</div>';
    }

    cardBox.addEventListener('click', function (ev) {
      const card = ev.target && ev.target.closest ? ev.target.closest('.sig-card') : null;
      if (!card) return;
      activeKey = (activeKey === card.dataset.key) ? null : card.dataset.key;
      saveScannerState({ activeKey: activeKey });
      showDetail(activeKey);
      if (activeKey && detail.firstElementChild) {
        detail.firstElementChild.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      }
    });

    detail.addEventListener('click', function (ev) {
      const tr = ev.target && ev.target.closest ? ev.target.closest('tr[data-code]') : null;
      if (tr && tr.dataset.code) {
        Q.navigate('#/stock?code=' + encodeURIComponent(tr.dataset.code));
      }
    });

    // 默认展开第一个有命中的信号
    if (activeKey) {
      showDetail(activeKey);
    } else {
      const first = keys.find(function (k) {
        return signals[k] && signals[k].stocks && signals[k].stocks.length;
      });
      if (first) {
        activeKey = first;
        saveScannerState({ activeKey: first });
        showDetail(first);
      }
    }
  }

  // ---------- 龙虎榜卡片（extras 模块可选，出错静默跳过） ----------
  function fmtLhbCell(v) {
    if (v === null || v === undefined || v === '') return '<span class="dim">-</span>';
    if (typeof v === 'number') {
      return Math.abs(v) >= 1e6 ? Q.fmt.amt(v) : Q.fmt.num(v, 2);
    }
    return esc(v);
  }

  async function loadLhb(box) {
    let st;
    try {
      st = await Q.api('/extras/status');
    } catch (e) {
      return; // 404/报错 → extras 尚无数据，静默跳过
    }
    if (!st || !st.lhb) return;

    let rows;
    try {
      rows = await Q.api('/extras/lhb');
    } catch (e) {
      return; // 同样静默跳过
    }
    if (!box.isConnected) return;
    rows = Array.isArray(rows) ? rows : ((rows && (rows.rows || rows.data)) || []);

    if (!rows.length) {
      box.innerHTML = '<div class="card"><div class="card-title">今日龙虎榜</div>' +
        '<div class="dim" style="padding:16px;text-align:center">暂无龙虎榜数据</div></div>';
      return;
    }

    // 列名未知 → 动态取第一行 keys，最多8列
    const cols = Object.keys(rows[0]).slice(0, 8);
    const codeCol = cols.find(function (c) { return /code/i.test(c); }) || null;

    let html = '<div class="table-wrap"><table><thead><tr>';
    cols.forEach(function (c) { html += '<th>' + esc(c) + '</th>'; });
    html += '</tr></thead><tbody>';
    rows.forEach(function (r) {
      let code = '';
      if (codeCol && r[codeCol] !== null && r[codeCol] !== undefined) {
        const m = String(r[codeCol]).match(/\d{6}/);
        if (m) code = m[0];
      }
      html += '<tr' + (code ? ' class="clickable" data-code="' + esc(code) + '"' : '') + '>';
      cols.forEach(function (c, i) {
        html += '<td' + (i === 0 ? '' : '') + '>' + fmtLhbCell(r[c]) + '</td>';
      });
      html += '</tr>';
    });
    html += '</tbody></table></div>';

    box.innerHTML = '<div class="card"><div class="card-title">今日龙虎榜' +
      '<span class="sub">共 ' + rows.length + ' 条' + (codeCol ? '，点击行查看个股' : '') + '</span></div>' +
      html + '</div>';

    box.addEventListener('click', function (ev) {
      const tr = ev.target && ev.target.closest ? ev.target.closest('tr[data-code]') : null;
      if (tr && tr.dataset.code) {
        Q.navigate('#/stock?code=' + encodeURIComponent(tr.dataset.code));
      }
    });
  }

  // ---------- 页面 ----------
  async function mount(el, params) {
    el.innerHTML = '<div class="loading"><div class="spinner"></div><span>加载扫描器…</span></div>';

    let dates = [];
    try {
      dates = normDates(await Q.api('/screener/dates'));
    } catch (e) {
      // 日期列表失败不致命，仍可直接扫描最新日
      Q.toast('获取扫描日期列表失败: ' + ((e && e.message) || e), 'warn');
    }
    if (!el.isConnected) return;

    const saved = readScannerState();
    let initDate = '';
    if (params && /^\d{4}-\d{2}-\d{2}$/.test(params.date || '')) {
      initDate = params.date;
    } else if (/^\d{4}-\d{2}-\d{2}$/.test(saved.date || '')) {
      initDate = saved.date;
    } else if (dates.length) {
      initDate = dates[dates.length - 1]; // 默认最新
    }

    el.innerHTML =
      '<div class="page-head"><h2>扫描器</h2>' +
      '<span class="dim" id="sc-asof"></span></div>' +
      '<div class="card"><div class="form-row">' +
      '<label for="sc-date">信号日期</label>' +
      '<input id="sc-date" type="date" value="' + esc(initDate) + '" ' +
      'title="可选择任意日期；非交易日自动使用此前最近交易日">' +
      '<label style="display:flex;align-items:center;gap:5px;white-space:nowrap;">' +
      '<input id="sc-realtime" type="checkbox">盘中实时扫描</label>' +
      '<label style="display:flex;align-items:center;gap:5px;white-space:nowrap;" ' +
      'title="仅过滤一阳穿多线：收盘位于自适应MA89/144/233上方，且趋势线5日斜率向上">' +
      '<input id="sc-bbi-trend" type="checkbox">BBI趋势线过滤</label>' +
      '<button id="sc-rescan" class="btn-primary">重新扫描</button>' +
      '<span class="dim" id="sc-hint"></span>' +
      '</div></div>' +
      '<div id="sc-body"></div>' +
      '<div id="sc-lhb"></div>';

    const sel = el.querySelector('#sc-date');
    const realtime = el.querySelector('#sc-realtime');
    const bbiTrend = el.querySelector('#sc-bbi-trend');
    const btn = el.querySelector('#sc-rescan');
    const hint = el.querySelector('#sc-hint');
    const asof = el.querySelector('#sc-asof');
    const body = el.querySelector('#sc-body');
    const lhbBox = el.querySelector('#sc-lhb');
    realtime.checked = !!saved.realtime;
    bbiTrend.checked = !!saved.bbiTrend;
    sel.disabled = realtime.checked;
    bbiTrend.disabled = realtime.checked;
    let busy = false;

    async function loadScan(date, force, useRealtime) {
      if (busy) return;
      busy = true;
      sel.disabled = true;
      realtime.disabled = true;
      bbiTrend.disabled = true;
      btn.disabled = true;
      if (force || useRealtime) {
        btn.textContent = useRealtime ? '获取盘中行情…' : '扫描中…';
        hint.textContent = useRealtime
          ? '正在通过银河API获取全市场当前快照并计算核心买卖点…'
          : '正在重新扫描信号，可能需要一些时间，请稍候…';
        Q.toast(useRealtime ? '正在进行盘中实时扫描' : '已开始重新扫描，完成后自动刷新', 'info');
      }
      body.innerHTML = '<div class="loading"><div class="spinner"></div><span>' +
        (useRealtime ? '盘中实时扫描中…' : (force ? '重新扫描中…' : '加载扫描结果…')) +
        '</span></div>';

      let d = null;
      try {
        const qs = [];
        if (!useRealtime && date) qs.push('date=' + encodeURIComponent(date));
        if (!useRealtime && force) qs.push('force=true');
        if (useRealtime) qs.push('realtime=true');
        if (!useRealtime && bbiTrend.checked) qs.push('bbi_trend_filter=true');
        d = await Q.api('/screener/scan' + (qs.length ? '?' + qs.join('&') : ''));
      } catch (e) {
        const msg = (e && e.message) ? e.message : String(e);
        Q.toast('扫描失败: ' + msg, 'error');
        if (body.isConnected) {
          body.innerHTML = '<div class="error-block">扫描失败: ' + esc(msg) +
            '<br/><span class="dim">若 Panel 尚未构建，请先到「数据管理」页重建 Panel</span></div>';
        }
      }
      busy = false;
      sel.disabled = false;
      realtime.disabled = false;
      bbiTrend.disabled = !!realtime.checked;
      sel.disabled = !!realtime.checked;
      btn.disabled = false;
      btn.textContent = '重新扫描';
      hint.textContent = '';
      if (!d || !body.isConnected) return;

      asof.textContent = d.as_of
        ? ((d.realtime ? '盘中预判 · ' : '截至 ') + d.as_of)
        : '';
      if (d.realtime && d.warning) {
        hint.textContent = d.warning;
      }
      renderSignals(body, d);

      // 非交易日会解析到此前最近交易日；用实际扫描日期回填并保存。
      if (!d.realtime && d.as_of && /^\d{4}-\d{2}-\d{2}$/.test(d.as_of)) {
        sel.value = d.as_of;
        saveScannerState({ date: d.as_of });
      }
    }

    sel.addEventListener('change', function () {
      saveScannerState({ date: sel.value });
      loadScan(sel.value, false, false);
    });
    realtime.addEventListener('change', function () {
      sel.disabled = realtime.checked;
      bbiTrend.disabled = realtime.checked;
      saveScannerState({ realtime: realtime.checked, date: sel.value });
      loadScan(realtime.checked ? '' : sel.value, realtime.checked, realtime.checked);
    });
    bbiTrend.addEventListener('change', function () {
      saveScannerState({ bbiTrend: bbiTrend.checked, date: sel.value });
      loadScan(sel.value, true, false);
    });
    btn.addEventListener('click', function () {
      loadScan(realtime.checked ? '' : sel.value, true, realtime.checked);
    });

    // 扫描结果与龙虎榜并行加载
    loadLhb(lhbBox);
    await loadScan(realtime.checked ? '' : initDate, realtime.checked, realtime.checked);
  }

  Q.pages.scanner = { title: '扫描器', mount: mount };
})();

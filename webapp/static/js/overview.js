/* =========================================================
   overview.js — 市场总览页
   数据源：GET /api/market/overview
   契约：ARCHITECTURE.md 第9节
   ========================================================= */
(function () {
  'use strict';

  // HTML 转义（防止名称中出现特殊字符破坏结构）
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  // 统计卡片
  function statCard(label, valueHtml, sub) {
    return '<div class="stat-card">' +
      '<div class="stat-label">' + esc(label) + '</div>' +
      '<div class="stat-value">' + valueHtml + '</div>' +
      (sub ? '<div class="stat-sub">' + sub + '</div>' : '') +
      '</div>';
  }

  // 榜单表格（涨幅榜/成交额榜），点击行跳个股页
  function rankTable(rows) {
    if (!rows || !rows.length) {
      return '<div class="dim" style="padding:20px;text-align:center">暂无数据</div>';
    }
    let html = '<div class="table-wrap"><table><thead><tr>' +
      '<th>代码</th><th>名称</th><th>涨跌幅</th><th>成交额</th>' +
      '</tr></thead><tbody>';
    rows.forEach(function (r) {
      html += '<tr class="clickable" data-code="' + esc(r.code) + '">' +
        '<td>' + esc(r.code) + '</td>' +
        '<td>' + esc(r.name || '') + '</td>' +
        '<td>' + Q.fmt.pct(r.ret) + '</td>' +
        '<td>' + Q.fmt.amt(r.amount) + '</td>' +
        '</tr>';
    });
    html += '</tbody></table></div>';
    return html;
  }

  function render(root, d) {
    const adv = d.adv == null ? '-' : d.adv;
    const dec = d.dec == null ? '-' : d.dec;
    const flat = d.flat == null ? '-' : d.flat;

    root.innerHTML =
      '<div class="page-head"><h2>市场总览</h2>' +
      '<span class="dim">截至 ' + esc(d.as_of || '-') + '</span></div>' +

      '<div class="stat-row">' +
      statCard('上涨 / 下跌 / 平',
        '<span class="up">' + adv + '</span><span class="dim"> / </span>' +
        '<span class="down">' + dec + '</span><span class="dim"> / </span>' +
        '<span class="dim">' + flat + '</span>') +
      statCard('涨停约 / 跌停约',
        '<span class="up">' + (d.limit_up_approx == null ? '-' : d.limit_up_approx) + '</span>' +
        '<span class="dim"> / </span>' +
        '<span class="down">' + (d.limit_down_approx == null ? '-' : d.limit_down_approx) + '</span>',
        '按 |涨幅|≥9.5% 估算') +
      statCard('中位涨幅', Q.fmt.pct(d.median_ret)) +
      statCard('总成交额', '<span>' + Q.fmt.amt(d.total_amount) + '</span>') +
      statCard('站上MA20占比',
        d.up_ma20_ratio == null ? '<span class="dim">-</span>'
          : '<span>' + (d.up_ma20_ratio * 100).toFixed(1) + '%</span>') +
      '</div>' +

      '<div class="grid-2">' +
      '<div class="card"><div class="card-title">近60日成交额</div>' +
      '<div class="chart" id="ov-chart-amt"></div></div>' +
      '<div class="card"><div class="card-title">近60日上涨家数占比</div>' +
      '<div class="chart" id="ov-chart-breadth"></div></div>' +
      '</div>' +

      '<div class="grid-2">' +
      '<div class="card"><div class="card-title">涨幅榜 <span class="sub">点击行查看个股</span></div>' +
      '<div id="ov-gainers">' + rankTable(d.top_gainers) + '</div></div>' +
      '<div class="card"><div class="card-title">成交额榜 <span class="sub">点击行查看个股</span></div>' +
      '<div id="ov-amount">' + rankTable(d.top_amount) + '</div></div>' +
      '</div>';

    // 成交额柱状图
    const amtS = d.amount_series || { dates: [], values: [] };
    Q.chart(document.getElementById('ov-chart-amt'), {
      tooltip: {
        trigger: 'axis',
        formatter: function (ps) {
          const p = ps[0];
          return p.axisValue + '<br/>成交额: ' + Q.fmt.amt(p.value);
        }
      },
      xAxis: { type: 'category', data: amtS.dates || [] },
      yAxis: {
        type: 'value',
        axisLabel: { formatter: function (v) { return (v / 1e8).toFixed(0) + '亿'; } },
        scale: true
      },
      series: [{
        type: 'bar',
        name: '成交额',
        data: amtS.values || [],
        itemStyle: { color: '#4a9eff' },
        barMaxWidth: 14
      }]
    });

    // 上涨家数占比折线图
    const brS = d.breadth_series || { dates: [], adv_ratio: [] };
    Q.chart(document.getElementById('ov-chart-breadth'), {
      tooltip: {
        trigger: 'axis',
        formatter: function (ps) {
          const p = ps[0];
          const v = (p.value == null) ? '-' : (p.value * 100).toFixed(1) + '%';
          return p.axisValue + '<br/>上涨占比: ' + v;
        }
      },
      xAxis: { type: 'category', data: brS.dates || [] },
      yAxis: {
        type: 'value',
        min: 0, max: 1,
        axisLabel: { formatter: function (v) { return (v * 100).toFixed(0) + '%'; } }
      },
      series: [{
        type: 'line',
        name: '上涨占比',
        data: brS.adv_ratio || [],
        lineStyle: { color: '#e0a03c', width: 2 },
        itemStyle: { color: '#e0a03c' },
        areaStyle: { color: 'rgba(224,160,60,0.12)' },
        markLine: {
          silent: true,
          symbol: 'none',
          label: { color: '#8b98a8' },
          lineStyle: { color: '#3d4a5c', type: 'dashed' },
          data: [{ yAxis: 0.5 }]
        }
      }]
    });

    // 榜单点击 → 个股页（事件委托）
    ['ov-gainers', 'ov-amount'].forEach(function (id) {
      const box = document.getElementById(id);
      if (!box) return;
      box.addEventListener('click', function (ev) {
        const tr = ev.target && ev.target.closest ? ev.target.closest('tr[data-code]') : null;
        if (tr && tr.dataset.code) {
          Q.navigate('#/stock?code=' + encodeURIComponent(tr.dataset.code));
        }
      });
    });
  }

  async function mount(el, params) {
    el.innerHTML = '<div class="loading"><div class="spinner"></div><span>加载市场总览…</span></div>';
    let d;
    try {
      d = await Q.api('/market/overview');
    } catch (e) {
      const msg = (e && e.message) ? e.message : String(e);
      Q.toast('市场总览加载失败: ' + msg, 'error');
      if (el.isConnected) {
        el.innerHTML = '<div class="page-head"><h2>市场总览</h2></div>' +
          '<div class="error-block">加载失败: ' + esc(msg) +
          '<br/><span class="dim">若 Panel 尚未构建，请到「数据管理」页重建 Panel</span></div>';
      }
      return;
    }
    if (!el.isConnected) return; // 用户已切走
    render(el, d || {});
  }

  Q.pages.overview = { title: '市场总览', mount: mount };
})();

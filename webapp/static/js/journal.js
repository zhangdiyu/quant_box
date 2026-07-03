/* -*- coding: utf-8 -*- */
/*
 * journal.js —— 交易日志页（v2 契约：ARCHITECTURE.md 第18节）
 * 接口：GET/POST /api/journal/trades、DELETE /api/journal/trades/{tid}、
 *       GET /api/journal/stats、GET /api/codes（录入表单代码搜索）
 * 页面范式参照 overview.js / stock.js。
 */
(function () {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function n2(v, d) {
    if (v == null || isNaN(v)) return '-';
    return Number(v).toFixed(d == null ? 2 : d);
  }

  // 盈亏金额（元）带红涨绿跌色
  function pnlAmt(v) {
    if (v == null || isNaN(v)) return '<span class="dim">-</span>';
    var cls = Q.fmt.signColor(v);
    var s = (v > 0 ? '+' : '') + Q.fmt.num(v, 2);
    return '<span class="' + cls + '">' + s + '</span>';
  }

  function codeLink(code) {
    return '<a href="#/stock?code=' + encodeURIComponent(code) + '" ' +
      'style="color:#4a9eff;text-decoration:none;">' + esc(code) + '</a>';
  }

  function statCard(label, valueHtml, sub) {
    return '<div class="stat-card">' +
      '<div class="stat-label">' + esc(label) + '</div>' +
      '<div class="stat-value">' + valueHtml + '</div>' +
      (sub ? '<div class="stat-sub">' + sub + '</div>' : '') +
      '</div>';
  }

  function emptyHTML(msg) {
    return '<div class="dim" style="padding:20px;text-align:center;">' + esc(msg || '暂无数据') + '</div>';
  }

  var state = { root: null, seq: 0 };

  // ---------- 表格渲染 ----------

  function openTable(rows) {
    if (!rows || !rows.length) return emptyHTML('当前无持仓');
    var html = '<div class="table-wrap"><table><thead><tr>' +
      '<th>代码</th><th>名称</th><th>买入日</th><th>成本</th><th>数量</th>' +
      '<th>最新价</th><th>浮动盈亏</th><th>浮盈%</th>' +
      '</tr></thead><tbody>';
    rows.forEach(function (r) {
      html += '<tr>' +
        '<td>' + codeLink(r.code) + '</td>' +
        '<td>' + esc(r.name || '') + '</td>' +
        '<td>' + esc(r.entry_date) + '</td>' +
        '<td>' + n2(r.entry_price) + '</td>' +
        '<td>' + Q.fmt.num(r.shares, 0) + '</td>' +
        '<td>' + n2(r.last_close) + '</td>' +
        '<td>' + pnlAmt(r.float_pnl) + '</td>' +
        '<td>' + Q.fmt.pct(r.float_pnl_pct) + '</td>' +
        '</tr>';
    });
    return html + '</tbody></table></div>';
  }

  function closedTable(rows) {
    if (!rows || !rows.length) return emptyHTML('暂无已平仓交易');
    var html = '<div class="table-wrap"><table><thead><tr>' +
      '<th>代码</th><th>名称</th><th>买入日</th><th>卖出日</th><th>买价</th>' +
      '<th>卖价</th><th>数量</th><th>盈亏</th><th>收益率</th><th>持仓天数</th>' +
      '</tr></thead><tbody>';
    rows.slice().reverse().forEach(function (r) { // 最近平仓在前
      html += '<tr>' +
        '<td>' + codeLink(r.code) + '</td>' +
        '<td>' + esc(r.name || '') + '</td>' +
        '<td>' + esc(r.entry_date) + '</td>' +
        '<td>' + esc(r.exit_date) + '</td>' +
        '<td>' + n2(r.entry_price) + '</td>' +
        '<td>' + n2(r.exit_price) + '</td>' +
        '<td>' + Q.fmt.num(r.shares, 0) + '</td>' +
        '<td>' + pnlAmt(r.pnl) + '</td>' +
        '<td>' + Q.fmt.pct(r.pnl_pct) + '</td>' +
        '<td>' + (r.hold_days == null ? '-' : r.hold_days) + '</td>' +
        '</tr>';
    });
    return html + '</tbody></table></div>';
  }

  // 交易流水（原始记录，带删除按钮——持仓/平仓是FIFO派生结果，删除作用于流水）
  function tradesTable(rows) {
    if (!rows || !rows.length) return emptyHTML('暂无交易记录，请在上方录入');
    var html = '<div class="table-wrap"><table><thead><tr>' +
      '<th>#</th><th>日期</th><th>代码</th><th>方向</th><th>价格</th>' +
      '<th>数量</th><th>备注</th><th></th>' +
      '</tr></thead><tbody>';
    rows.slice().reverse().forEach(function (r) { // 最新在前
      var side = r.side === 'buy'
        ? '<span class="up">买入</span>'
        : '<span class="down">卖出</span>';
      html += '<tr>' +
        '<td class="dim">' + esc(r.id) + '</td>' +
        '<td>' + esc(r.date) + '</td>' +
        '<td>' + codeLink(r.code) + '</td>' +
        '<td>' + side + '</td>' +
        '<td>' + n2(r.price) + '</td>' +
        '<td>' + Q.fmt.num(r.shares, 0) + '</td>' +
        '<td class="dim" style="max-width:200px;overflow:hidden;text-overflow:ellipsis;">' + esc(r.note || '') + '</td>' +
        '<td><button class="jn-del" data-id="' + esc(r.id) + '" ' +
          'style="background:none;border:1px solid #2a3340;color:#e05555;border-radius:4px;' +
          'padding:2px 10px;cursor:pointer;font-size:12px;">删除</button></td>' +
        '</tr>';
    });
    return html + '</tbody></table></div>';
  }

  // ---------- 数据加载 + 渲染 ----------

  async function refresh() {
    var root = state.root;
    var seq = ++state.seq;
    var statsP = Q.api('/journal/stats');
    var tradesP = Q.api('/journal/trades');
    var st, trades;
    try {
      st = await statsP;
      trades = await tradesP;
    } catch (e) {
      Q.toast('交易日志加载失败: ' + e.message, 'error');
      if (root.isConnected && seq === state.seq) {
        root.querySelector('#jn-body').innerHTML =
          '<div class="error-block">加载失败: ' + esc(e.message) + '</div>';
      }
      return;
    }
    if (!root.isConnected || seq !== state.seq) return;

    var sm = (st && st.summary) || {};
    var cum = (st && st.cum_pnl_series) || { dates: [], values: [] };

    // 统计卡片
    root.querySelector('#jn-stats').innerHTML =
      statCard('胜率', sm.win_rate == null ? '<span class="dim">-</span>'
        : '<span>' + (sm.win_rate * 100).toFixed(1) + '%</span>') +
      statCard('盈亏比', sm.profit_factor == null ? '<span class="dim">-</span>'
        : '<span>' + n2(sm.profit_factor) + '</span>', '总盈利 / 总亏损') +
      statCard('总盈亏(已实现)', pnlAmt(sm.total_pnl)) +
      statCard('平均持仓天数', sm.avg_hold_days == null ? '<span class="dim">-</span>'
        : '<span>' + sm.avg_hold_days + '</span>') +
      statCard('平仓笔数', '<span>' + (sm.n_closed == null ? '-' : sm.n_closed) + '</span>',
        sm.avg_win_pct == null ? '' :
          '均盈 ' + Q.fmt.pct(sm.avg_win_pct) + ' / 均亏 ' + Q.fmt.pct(sm.avg_loss_pct));

    // 累计已实现盈亏折线
    var chartBox = root.querySelector('#jn-chart');
    if (cum.dates && cum.dates.length) {
      chartBox.innerHTML = '';
      Q.chart(chartBox, {
        animation: false,
        tooltip: {
          trigger: 'axis',
          formatter: function (ps) {
            var p = ps[0];
            return p.axisValue + '<br/>累计已实现盈亏: ' + Q.fmt.num(p.value, 2);
          }
        },
        xAxis: { type: 'category', data: cum.dates },
        yAxis: { type: 'value', scale: true },
        series: [{
          type: 'line', name: '累计盈亏', data: cum.values,
          lineStyle: { color: '#e0a03c', width: 2 },
          itemStyle: { color: '#e0a03c' },
          areaStyle: { color: 'rgba(224,160,60,0.12)' },
          markLine: {
            silent: true, symbol: 'none',
            lineStyle: { color: '#3d4a5c', type: 'dashed' },
            label: { color: '#8b98a8' },
            data: [{ yAxis: 0 }]
          }
        }]
      });
    } else {
      chartBox.innerHTML = emptyHTML('暂无平仓记录，累计盈亏曲线待生成');
    }

    root.querySelector('#jn-open').innerHTML = openTable(st.open);
    root.querySelector('#jn-closed').innerHTML = closedTable(st.closed);
    root.querySelector('#jn-trades').innerHTML = tradesTable(trades);
  }

  // ---------- 删除（事件委托） ----------

  async function onDelete(id) {
    if (!window.confirm('确认删除交易记录 #' + id + '？删除后统计将重新计算。')) return;
    try {
      await Q.api('/journal/trades/' + encodeURIComponent(id), { method: 'DELETE' });
      Q.toast('已删除记录 #' + id, 'success');
    } catch (e) {
      Q.toast('删除失败: ' + e.message, 'error');
      return;
    }
    refresh();
  }

  // ---------- 录入表单 ----------

  function setupForm(root) {
    var input = root.querySelector('#jn-code');
    var dd = root.querySelector('#jn-dd');

    function hide() { dd.style.display = 'none'; }
    function show() { dd.style.display = 'block'; }

    // 代码搜索下拉（复用 /api/codes，写法同 stock.js）
    var doSearch = Q.debounce(async function () {
      var q = input.value.trim();
      if (!q) { hide(); return; }
      var items;
      try {
        items = await Q.api('/codes?q=' + encodeURIComponent(q) + '&kind=all&limit=20');
      } catch (e) {
        Q.toast('搜索失败: ' + e.message, 'error');
        return;
      }
      if (input.value.trim() !== q) return; // 输入已变化，丢弃过期结果
      if (!items || !items.length) {
        dd.innerHTML = '<div style="padding:8px 10px;color:#8b98a8;font-size:12px;">无匹配结果</div>';
        show();
        return;
      }
      dd.innerHTML = items.map(function (it) {
        return '<div class="jn-dd-item" data-code="' + esc(it.code) + '" ' +
          'style="padding:6px 10px;cursor:pointer;font-size:13px;display:flex;justify-content:space-between;gap:8px;">' +
          '<span>' + esc(it.code) + ' ' + esc(it.name || '') + '</span>' +
          '<span style="color:#8b98a8;">' + esc(it.type || '') + '</span></div>';
      }).join('');
      dd.querySelectorAll('.jn-dd-item').forEach(function (item) {
        item.addEventListener('mouseenter', function () { item.style.background = '#243040'; });
        item.addEventListener('mouseleave', function () { item.style.background = ''; });
        item.addEventListener('mousedown', function (ev) { // mousedown 先于 blur
          ev.preventDefault();
          hide();
          input.value = item.dataset.code;
        });
      });
      show();
    }, 300);

    input.addEventListener('input', doSearch);
    input.addEventListener('focus', function () { if (dd.innerHTML) show(); });
    input.addEventListener('blur', function () { setTimeout(hide, 150); });

    // 提交
    root.querySelector('#jn-submit').addEventListener('click', async function () {
      var btn = this;
      var side = root.querySelector('input[name="jn-side"]:checked');
      var body = {
        code: input.value.trim(),
        side: side ? side.value : 'buy',
        date: root.querySelector('#jn-date').value,
        price: parseFloat(root.querySelector('#jn-price').value),
        shares: parseFloat(root.querySelector('#jn-shares').value),
        note: root.querySelector('#jn-note').value.trim()
      };
      if (!body.code) { Q.toast('请输入代码', 'warn'); return; }
      if (!body.date) { Q.toast('请选择日期', 'warn'); return; }
      if (!(body.price > 0)) { Q.toast('价格必须大于0', 'warn'); return; }
      if (!(body.shares > 0)) { Q.toast('数量必须大于0', 'warn'); return; }
      btn.disabled = true;
      try {
        var rec = await Q.api('/journal/trades', { method: 'POST', body: body });
        Q.toast('已录入 #' + rec.id + ' ' + rec.code + ' ' +
          (rec.side === 'buy' ? '买入' : '卖出') + ' ' + rec.shares + '股 @' + rec.price, 'success');
        root.querySelector('#jn-price').value = '';
        root.querySelector('#jn-shares').value = '';
        root.querySelector('#jn-note').value = '';
        refresh();
      } catch (e) {
        Q.toast('录入失败: ' + e.message, 'error');
      } finally {
        btn.disabled = false;
      }
    });
  }

  // ---------- 挂载 ----------

  function mount(el, params) {
    state.root = el;
    state.seq++;

    var today = new Date();
    var todayStr = today.getFullYear() + '-' +
      String(today.getMonth() + 1).padStart(2, '0') + '-' +
      String(today.getDate()).padStart(2, '0');

    var inputStyle = 'background:#0f1419;border:1px solid #2a3340;color:#d8dee6;' +
      'border-radius:4px;padding:6px 8px;font-size:13px;';

    el.appendChild(Q.el(
      '<div class="journal-page">' +
        '<div class="page-head"><h2>交易日志</h2>' +
          '<span class="dim">买卖点会同步标注到个股页K线图</span></div>' +

        // 录入表单
        '<div class="card" style="padding:12px 14px;margin-bottom:12px;">' +
          '<div class="card-title">录入交易</div>' +
          '<div style="display:flex;flex-wrap:wrap;gap:12px;align-items:flex-end;">' +
            '<div style="position:relative;">' +
              '<label class="dim" style="display:block;font-size:12px;margin-bottom:3px;">代码</label>' +
              '<input id="jn-code" placeholder="代码 / 名称搜索" autocomplete="off" style="width:180px;' + inputStyle + '">' +
              '<div id="jn-dd" style="display:none;position:absolute;top:100%;left:0;right:0;z-index:100;' +
                'max-height:280px;overflow:auto;background:#1a2129;border:1px solid #2a3340;border-radius:4px;"></div>' +
            '</div>' +
            '<div style="display:flex;gap:10px;align-items:center;padding-bottom:6px;font-size:13px;">' +
              '<label style="cursor:pointer;"><input type="radio" name="jn-side" value="buy" checked> <span class="up">买入</span></label>' +
              '<label style="cursor:pointer;"><input type="radio" name="jn-side" value="sell"> <span class="down">卖出</span></label>' +
            '</div>' +
            '<div><label class="dim" style="display:block;font-size:12px;margin-bottom:3px;">日期</label>' +
              '<input id="jn-date" type="date" value="' + todayStr + '" style="' + inputStyle + '"></div>' +
            '<div><label class="dim" style="display:block;font-size:12px;margin-bottom:3px;">价格</label>' +
              '<input id="jn-price" type="number" step="0.01" min="0" placeholder="成交价" style="width:100px;' + inputStyle + '"></div>' +
            '<div><label class="dim" style="display:block;font-size:12px;margin-bottom:3px;">数量(股)</label>' +
              '<input id="jn-shares" type="number" step="100" min="0" placeholder="如 1000" style="width:100px;' + inputStyle + '"></div>' +
            '<div style="flex:1 1 160px;"><label class="dim" style="display:block;font-size:12px;margin-bottom:3px;">备注</label>' +
              '<input id="jn-note" placeholder="可选" style="width:100%;box-sizing:border-box;' + inputStyle + '"></div>' +
            '<button id="jn-submit" style="background:#4a9eff;border:none;color:#fff;border-radius:4px;' +
              'padding:8px 22px;cursor:pointer;font-size:13px;">提交</button>' +
          '</div>' +
        '</div>' +

        '<div id="jn-body">' +
          '<div class="stat-row" id="jn-stats"></div>' +
          '<div class="card" style="margin-bottom:12px;"><div class="card-title">累计已实现盈亏</div>' +
            '<div class="chart" id="jn-chart" style="height:240px;"></div></div>' +
          '<div class="grid-2">' +
            '<div class="card"><div class="card-title">持仓中 <span class="sub">最新价按不复权收盘</span></div>' +
              '<div id="jn-open">' + emptyHTML('加载中…') + '</div></div>' +
            '<div class="card"><div class="card-title">已平仓 <span class="sub">FIFO配对</span></div>' +
              '<div id="jn-closed">' + emptyHTML('加载中…') + '</div></div>' +
          '</div>' +
          '<div class="card"><div class="card-title">交易流水 <span class="sub">删除后持仓/平仓统计自动重算</span></div>' +
            '<div id="jn-trades">' + emptyHTML('加载中…') + '</div></div>' +
        '</div>' +
      '</div>'
    ));

    setupForm(el);

    // 删除按钮（事件委托，refresh 重渲染后依旧生效）
    el.querySelector('#jn-trades').addEventListener('click', function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest('.jn-del') : null;
      if (btn && btn.dataset.id) onDelete(btn.dataset.id);
    });

    refresh();
  }

  Q.pages.journal = { title: '交易日志', mount: mount };
})();

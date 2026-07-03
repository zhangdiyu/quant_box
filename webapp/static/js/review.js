/* =========================================================
   review.js — 每日复盘页
   数据源：GET /api/review?date=&force=
   契约：ARCHITECTURE.md 第14节
   内容：情绪温度计、20日情绪分折线、涨停/连板统计、炸板率、
         板块轮动升降列表、涨停梯队。近似口径指标带 ≈ 角标。
   ========================================================= */
(function () {
  'use strict';

  // HTML 转义
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  // 后端字段名容错读取：依次尝试候选 key
  function pick(o, keys, dflt) {
    if (o) {
      for (let i = 0; i < keys.length; i++) {
        const v = o[keys[i]];
        if (v !== undefined && v !== null) return v;
      }
    }
    return dflt;
  }

  // "近似口径" 角标
  const APPROX = '<sup class="dim" title="按板别涨幅阈值近似估算，非交易所口径" ' +
    'style="cursor:help">≈</sup>';

  // 情绪分 0-100 → 颜色（绿→黄→红 两段线性插值）
  function scoreColor(s) {
    const lerp = function (a, b, t) { return Math.round(a + (b - a) * t); };
    const rgb = function (c1, c2, t) {
      return 'rgb(' + lerp(c1[0], c2[0], t) + ',' + lerp(c1[1], c2[1], t) + ',' +
        lerp(c1[2], c2[2], t) + ')';
    };
    const G = [76, 175, 125], Y = [224, 160, 60], R = [224, 85, 85];
    const v = Math.max(0, Math.min(100, s));
    return v <= 50 ? rgb(G, Y, v / 50) : rgb(Y, R, (v - 50) / 50);
  }

  function scoreLabel(s) {
    if (s < 20) return '冰点';
    if (s < 40) return '低迷';
    if (s < 60) return '中性';
    if (s < 80) return '活跃';
    return '亢奋';
  }

  // 带符号数字（非收益率，如得分变化），红涨绿跌
  function signedNum(v, d) {
    if (v === null || v === undefined || isNaN(v) || !isFinite(v)) {
      return '<span class="dim">-</span>';
    }
    const cls = Q.fmt.signColor(v);
    const s = (v > 0 ? '+' : '') + Number(v).toFixed(d === undefined ? 2 : d);
    return '<span class="' + cls + '">' + s + '</span>';
  }

  // 连板数 badge：2板以上高亮
  function streakBadge(n) {
    n = Number(n) || 0;
    let style = '';
    if (n >= 3) {
      style = 'color:#fff;background:var(--up);border-color:var(--up)';
    } else if (n === 2) {
      style = 'color:var(--up);border-color:rgba(224,85,85,0.65)';
    }
    return '<span class="badge" style="' + style + '">' + n + '连板</span>';
  }

  // 情绪温度计：大数字 + 绿→红色带 + 指针
  function thermometer(score) {
    if (score === null || score === undefined || isNaN(score)) {
      return '<div class="dim" style="padding:30px;text-align:center">暂无情绪分数据</div>';
    }
    const v = Math.max(0, Math.min(100, Number(score)));
    const color = scoreColor(v);
    return '' +
      '<div style="text-align:center;padding:6px 4px 2px">' +
      '<span style="font-size:46px;font-weight:bold;line-height:1.1;color:' + color + '">' +
      v.toFixed(0) + '</span>' +
      '<span class="dim" style="font-size:14px"> / 100</span>' +
      '<div style="font-size:14px;margin-top:2px;color:' + color + '">' +
      esc(scoreLabel(v)) + '</div></div>' +
      '<div style="position:relative;height:14px;border-radius:7px;margin:14px 6px 6px;' +
      'background:linear-gradient(90deg,#4caf7d 0%,#e0a03c 50%,#e05555 100%)">' +
      '<div style="position:absolute;top:-4px;left:calc(' + v.toFixed(1) + '% - 3px);' +
      'width:6px;height:22px;background:#fff;border-radius:3px;' +
      'box-shadow:0 0 5px rgba(0,0,0,0.7)"></div></div>' +
      '<div class="dim" style="display:flex;justify-content:space-between;' +
      'font-size:12px;margin:0 6px 4px"><span>0 冰点</span><span>50</span><span>100 亢奋</span></div>';
  }

  // 连板高度分布：{"1板":N,"2板":N,"3板+":N}（key 可能不带"板"字）
  function distBadges(dist) {
    const keys = Object.keys(dist || {});
    if (!keys.length) return '<span class="dim">暂无分布数据</span>';
    keys.sort(function (a, b) { return (parseInt(a, 10) || 0) - (parseInt(b, 10) || 0); });
    return keys.map(function (k) {
      const label = k.indexOf('板') >= 0 ? k : (k + '板');
      const n = dist[k];
      const hot = (parseInt(k, 10) || 0) >= 2 && n > 0;
      return '<span class="badge" style="font-size:13px;padding:3px 12px;' +
        (hot ? 'color:var(--up);border-color:rgba(224,85,85,0.65)' : '') + '">' +
        esc(label) + ' <b>' + esc(n) + '</b></span>';
    }).join(' ');
  }

  // 板块轮动升/降表
  function rotationTable(rows, riser) {
    if (!rows || !rows.length) {
      return '<div class="dim" style="padding:16px;text-align:center">暂无数据</div>';
    }
    let html = '<div class="table-wrap"><table><thead><tr>' +
      '<th>板块</th><th>当前得分</th><th>5日变化</th>' +
      '</tr></thead><tbody>';
    rows.forEach(function (r) {
      const name = pick(r, ['industry_name', 'name', 'sector'], '-');
      const score = pick(r, ['score', 'score_now'], null);
      const chg = pick(r, ['change', 'delta', 'chg', 'score_change', 'diff'], null);
      html += '<tr>' +
        '<td>' + esc(name) + '</td>' +
        '<td>' + (score === null ? '-' : Q.fmt.num(score, 2)) + '</td>' +
        '<td>' + signedNum(chg) + '</td>' +
        '</tr>';
    });
    html += '</tbody></table></div>';
    return html;
  }

  // 涨停梯队表
  function ladderTable(rows) {
    if (!rows || !rows.length) {
      return '<div class="dim" style="padding:20px;text-align:center">当日无涨停梯队数据</div>';
    }
    let html = '<div class="table-wrap"><table><thead><tr>' +
      '<th>代码</th><th>名称</th><th>连板</th><th>收盘</th><th>成交额</th>' +
      '</tr></thead><tbody>';
    rows.forEach(function (r) {
      const streak = Number(pick(r, ['streak', 'consec', 'boards'], 0)) || 0;
      const hl = streak >= 2 ? ' style="background:rgba(224,85,85,0.06)"' : '';
      html += '<tr class="clickable" data-code="' + esc(r.code) + '"' + hl + '>' +
        '<td>' + esc(r.code) + '</td>' +
        '<td style="text-align:left">' + esc(r.name || '') + '</td>' +
        '<td>' + streakBadge(streak) + '</td>' +
        '<td>' + Q.fmt.num(r.close) + '</td>' +
        '<td>' + Q.fmt.amt(r.amount) + '</td>' +
        '</tr>';
    });
    html += '</tbody></table></div>';
    return html;
  }

  function render(root, d) {
    // 后端把情绪指标嵌套在 sentiment{} 里，先展平到顶层再走候选字段提取
    // （顶层已有字段优先；删掉 sentiment 键防止 score 的 pick 命中对象本身）
    if (d && d.sentiment && typeof d.sentiment === 'object') {
      d = Object.assign({}, d.sentiment, d);
      delete d.sentiment;
    }
    // ---- 字段容错提取 ----
    const asOf = pick(d, ['as_of', 'date'], '-');
    const score = pick(d, ['sentiment_score', 'sentiment', 'score'], null);
    const limitUp = pick(d, ['limit_up', 'limit_up_count', 'n_limit_up'], null);
    const limitDown = pick(d, ['limit_down', 'limit_down_count', 'n_limit_down'], null);
    const brokenRate = pick(d, ['broken_rate', 'broken_limit_rate', 'blow_rate'], null);
    const adv = pick(d, ['adv', 'up_count'], null);
    const dec = pick(d, ['dec', 'down_count'], null);
    let advDecRatio = pick(d, ['adv_dec_ratio', 'updown_ratio', 'ratio_adv_dec'], null);
    if (advDecRatio === null && adv !== null && dec !== null && dec > 0) {
      advDecRatio = adv / dec;
    }
    const totalAmount = pick(d, ['total_amount', 'amount'], null);
    let amtPct = pick(d, ['amount_pctile', 'amount_quantile', 'amount_percentile', 'amount_rank'], null);
    if (amtPct !== null && amtPct <= 1) amtPct = amtPct * 100;
    const dist = pick(d, ['streak_dist', 'consec_dist', 'height_dist', 'ladder_dist', 'board_dist'], {});
    const series = pick(d, ['sentiment_series', 'score_series', 'sentiment_history'], null);
    const rotation = pick(d, ['rotation', 'sector_rotation'], {});
    const risers = pick(rotation, ['risers', 'up'], []);
    const fallers = pick(rotation, ['fallers', 'down'], []);
    const ladder = pick(d, ['ladder', 'limit_up_ladder', 'limit_ladder'], []);

    root.innerHTML =
      '<div class="page-head"><h2>每日复盘</h2>' +
      '<span class="dim">截至 ' + esc(asOf) + '</span>' +
      '<span class="dim" style="font-size:12px">带 ≈ 的指标为按板别涨幅阈值的近似口径</span>' +
      '</div>' +

      '<div class="grid-2">' +
      '<div class="card"><div class="card-title">市场情绪温度计' +
      '<span class="sub">涨停数40% + 涨跌比30% + 成交额30%（250日分位加权）</span></div>' +
      thermometer(score) + '</div>' +
      '<div class="card"><div class="card-title">近20日情绪分</div>' +
      '<div class="chart-sm" id="rv-chart-senti"></div></div>' +
      '</div>' +

      '<div class="stat-row">' +
      '<div class="stat-card"><div class="stat-label">涨停家数' + APPROX + '</div>' +
      '<div class="stat-value up">' + (limitUp === null ? '-' : esc(limitUp)) + '</div></div>' +
      '<div class="stat-card"><div class="stat-label">跌停家数' + APPROX + '</div>' +
      '<div class="stat-value down">' + (limitDown === null ? '-' : esc(limitDown)) + '</div></div>' +
      '<div class="stat-card"><div class="stat-label">涨跌家数比</div>' +
      '<div class="stat-value">' + (advDecRatio === null ? '-' : Q.fmt.num(advDecRatio, 2)) + '</div>' +
      (adv !== null && dec !== null
        ? '<div class="stat-sub"><span class="up">' + esc(adv) + '</span> 涨 / ' +
          '<span class="down">' + esc(dec) + '</span> 跌</div>'
        : '') + '</div>' +
      '<div class="stat-card"><div class="stat-label">炸板率' + APPROX + '</div>' +
      '<div class="stat-value">' +
      (brokenRate === null ? '-' : (Number(brokenRate) * 100).toFixed(1) + '%') +
      '</div><div class="stat-sub">炸板 / (封板+炸板)</div></div>' +
      '<div class="stat-card"><div class="stat-label">总成交额</div>' +
      '<div class="stat-value">' + Q.fmt.amt(totalAmount) + '</div>' +
      (amtPct === null ? '' :
        '<div class="stat-sub">近250日分位 ' + Number(amtPct).toFixed(0) + '%</div>') +
      '</div>' +
      '</div>' +

      '<div class="card"><div class="card-title">连板高度分布' + APPROX +
      '<span class="sub">连板 = 连续涨停天数</span></div>' +
      '<div style="display:flex;gap:10px;flex-wrap:wrap;padding:4px 2px 6px">' +
      distBadges(dist) + '</div></div>' +

      '<div class="grid-2">' +
      '<div class="card"><div class="card-title">板块轮动 · 走强' +
      '<span class="sub">得分5日变化 前列</span></div>' +
      rotationTable(risers, true) + '</div>' +
      '<div class="card"><div class="card-title">板块轮动 · 走弱' +
      '<span class="sub">得分5日变化 后列</span></div>' +
      rotationTable(fallers, false) + '</div>' +
      '</div>' +

      '<div class="card"><div class="card-title">涨停梯队' + APPROX +
      '<span class="sub">按连板数降序，点击行查看个股</span></div>' +
      '<div id="rv-ladder">' + ladderTable(ladder) + '</div></div>';

    // ---- 情绪分折线 ----
    const chartDom = root.querySelector('#rv-chart-senti');
    const sDates = pick(series, ['dates'], []);
    const sVals = pick(series, ['values', 'scores', 'series'], []);
    if (sDates.length && sVals.length) {
      Q.chart(chartDom, {
        tooltip: {
          trigger: 'axis',
          formatter: function (ps) {
            const p = ps[0];
            return p.axisValue + '<br/>情绪分: ' +
              (p.value == null ? '-' : Number(p.value).toFixed(1));
          }
        },
        grid: { left: 40, right: 16, top: 20, bottom: 26 },
        xAxis: { type: 'category', data: sDates },
        yAxis: { type: 'value', min: 0, max: 100 },
        series: [{
          type: 'line',
          name: '情绪分',
          data: sVals,
          lineStyle: { color: '#e0a03c', width: 2 },
          itemStyle: { color: '#e0a03c' },
          areaStyle: { color: 'rgba(224,160,60,0.12)' },
          markLine: {
            silent: true,
            symbol: 'none',
            label: { color: '#8b98a8' },
            lineStyle: { color: '#3d4a5c', type: 'dashed' },
            data: [{ yAxis: 50 }]
          }
        }]
      });
    } else if (chartDom) {
      chartDom.innerHTML = '<div class="dim" style="padding:40px;text-align:center">' +
        '暂无情绪分时序数据</div>';
    }

    // ---- 涨停梯队行点击 → 个股页 ----
    const ladderBox = root.querySelector('#rv-ladder');
    if (ladderBox) {
      ladderBox.addEventListener('click', function (ev) {
        const tr = ev.target && ev.target.closest ? ev.target.closest('tr[data-code]') : null;
        if (tr && tr.dataset.code) {
          Q.navigate('#/stock?code=' + encodeURIComponent(tr.dataset.code));
        }
      });
    }
  }

  async function mount(el, params) {
    el.innerHTML = '<div class="loading"><div class="spinner"></div><span>加载每日复盘…</span></div>';
    let d;
    try {
      const qs = (params && params.date)
        ? ('?date=' + encodeURIComponent(params.date)) : '';
      d = await Q.api('/review' + qs);
    } catch (e) {
      const msg = (e && e.message) ? e.message : String(e);
      Q.toast('每日复盘加载失败: ' + msg, 'error');
      if (el.isConnected) {
        el.innerHTML = '<div class="page-head"><h2>每日复盘</h2></div>' +
          '<div class="error-block">加载失败: ' + esc(msg) +
          '<br/><span class="dim">若 Panel 尚未构建，请先到「数据管理」页重建 Panel</span></div>';
      }
      return;
    }
    if (!el.isConnected) return; // 用户已切走
    render(el, d || {});
  }

  Q.pages.review = { title: '每日复盘', mount: mount };
})();

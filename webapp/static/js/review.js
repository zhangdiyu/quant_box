/* =========================================================
   review.js — 每日复盘页（v5 机构级复盘动线）
   数据源：GET /api/review?date=&force=
   契约：ARCHITECTURE.md 第37节
   动线：① 周期badge顶栏 ② 赚钱效应四联卡 ③ 大盘温度
         ④ 主线板块卡片 ⑤ 涨停梯队+龙虎榜透视 ⑥ 风格罗盘+两融
         ⑦ 明日关注表
   各区块独立降级：单块数据缺失/渲染异常不影响其他区块。
   近似口径指标带 ≈ 角标；指标解读用 .q-tip。
   ========================================================= */
(function () {
  'use strict';

  // HTML 转义
  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  // "近似口径" 角标
  var APPROX = '<sup class="dim" title="按板别涨幅阈值近似估算，非交易所口径" ' +
    'style="cursor:help">≈</sup>';

  // 指标解读统一文案（配合 style.css 的 .q-tip）
  var TIP = {
    premium: '涨停溢价=昨日涨停的股票今日平均收益。>0 说明昨日打板今天有钱赚，' +
      '<0 说明追涨停平均亏损，是打板赚钱效应最直接的度量',
    p12: '1进2晋级率=昨日首板股今日继续涨停的比例。越高说明市场愿意给连板接力，' +
      '卡位首板的胜率越高',
    p2p: '2板+晋级率=昨日2连板及以上的股票今日继续涨停的比例，反映高位接力意愿与空间预期',
    maxStreak: '当日市场最高连续涨停天数（情绪高度/空间板）。高度打开通常对应情绪高潮',
    cycle: '按规则判定的短线情绪周期：冰点(涨停少且溢价为负)→启动(溢价转正回暖)→' +
      '发酵(轮动加速)→高潮(高度+涨停数+溢价共振)→退潮(溢价转负/炸板剧增)。' +
      '优先级：冰点>退潮>高潮>启动>发酵',
    score: '情绪分=涨停数近250日分位×40% + 涨跌家数比分位×30% + 总成交额分位×30%',
    flowRatio: '资金流强度=板块5日净流入(clv资金流代理)/板块20日日均成交额',
    margin: '沪深两市融资融券余额合计，趋势上行代表杠杆资金持续入场',
    size: '按 收盘价×总股本 把全市场分成大/中/小盘三组的等权收益（股本来自财报，近似口径）'
  };

  function tip(key) {
    var t = TIP[key];
    return t ? ' <span class="q-tip" data-tip="' + esc(t) + '">?</span>' : '';
  }

  // 情绪周期五色（冰点蓝/启动青/发酵黄/高潮红/退潮紫）
  var CYCLE_COLOR = {
    '冰点期': '#4c9aff',
    '启动期': '#2dd4bf',
    '发酵期': '#e0a03c',
    '高潮期': '#e2504c',
    '退潮期': '#8b7cf6'
  };

  function cycleColor(stage) {
    return CYCLE_COLOR[stage] || '#7c8ba1';
  }

  // 情绪分 0-100 → 颜色（绿→黄→红）
  function scoreColor(s) {
    var lerp = function (a, b, t) { return Math.round(a + (b - a) * t); };
    var rgb = function (c1, c2, t) {
      return 'rgb(' + lerp(c1[0], c2[0], t) + ',' + lerp(c1[1], c2[1], t) + ',' +
        lerp(c1[2], c2[2], t) + ')';
    };
    var G = [76, 175, 125], Y = [224, 160, 60], R = [224, 85, 85];
    var v = Math.max(0, Math.min(100, s));
    return v <= 50 ? rgb(G, Y, v / 50) : rgb(Y, R, (v - 50) / 50);
  }

  function scoreLabel(s) {
    if (s < 20) return '冰点';
    if (s < 40) return '低迷';
    if (s < 60) return '中性';
    if (s < 80) return '活跃';
    return '亢奋';
  }

  // 连板数 badge
  function streakBadge(n) {
    n = Number(n) || 0;
    var style = '';
    if (n >= 3) {
      style = 'color:#fff;background:var(--up);border-color:var(--up)';
    } else if (n === 2) {
      style = 'color:var(--up);border-color:rgba(224,85,85,0.65)';
    }
    return '<span class="badge" style="' + style + '">' + n + '连板</span>';
  }

  // 空块占位
  function emptyBox(msg) {
    return '<div class="dim" style="padding:18px;text-align:center">' +
      esc(msg || '暂无数据') + '</div>';
  }

  // 区块级独立降级：渲染函数抛异常只坏当前块
  function safeSection(fn, fallbackMsg) {
    try {
      return fn();
    } catch (e) {
      return emptyBox((fallbackMsg || '该区块渲染失败') + ': ' +
        ((e && e.message) ? e.message : e));
    }
  }

  /* ------------------------------------------------------
     ① 顶栏：日期 + 情绪周期大 badge + evidence
     ------------------------------------------------------ */
  function sectionHead(d) {
    var s = d.sentiment || {};
    var stage = s.cycle_stage || null;
    var evid = s.cycle_evidence || [];
    var color = cycleColor(stage);
    var badge = stage
      ? '<span style="display:inline-block;font-size:18px;font-weight:bold;' +
        'padding:5px 18px;border-radius:18px;color:#fff;background:' + color +
        ';box-shadow:0 0 14px ' + color + '55">' + esc(stage) + '</span>' + tip('cycle')
      : '<span class="dim">周期未判定</span>';
    var evHtml = evid.length
      ? '<div class="dim" style="font-size:12px;margin-top:6px;line-height:1.7">' +
        evid.map(function (t) { return '· ' + esc(t); }).join('&nbsp;&nbsp;') + '</div>'
      : '';
    return '<div class="page-head" style="align-items:center;flex-wrap:wrap">' +
      '<h2>每日复盘</h2>' +
      '<span class="dim">截至 ' + esc(d.as_of || '-') + '</span>' +
      badge +
      '<button class="btn" id="rv-ai-btn" style="font-size:12px;padding:3px 12px">' +
      'AI战法点评</button>' +
      '<span class="dim" style="font-size:12px">带 ≈ 的指标为板别涨幅阈值近似口径</span>' +
      '</div>' + evHtml;
  }

  /* ------------------------------------------------------
     AI战法点评（POST /api/ai/advise {type:"review"}）
     结果渲染在页顶可折叠卡片，带关闭按钮与 prompt 查看链接
     ------------------------------------------------------ */
  function renderAiCard(slot, r) {
    var meta = esc(r.model || '');
    if (r.usage && r.usage.completion_tokens != null) {
      meta += ' · ' + esc(r.usage.completion_tokens) + ' tokens';
    }
    slot.innerHTML =
      '<div class="card"><details open>' +
      '<summary style="cursor:pointer;font-weight:bold;font-size:14px">AI战法点评 ' +
      '<span class="dim" style="font-weight:normal;font-size:12px">' + meta + '</span>' +
      '<span style="float:right">' +
      '<a id="rv-ai-prompts" class="dim" style="font-size:12px;cursor:pointer;' +
      'margin-right:14px;text-decoration:underline">查看战法prompt</a>' +
      '<a id="rv-ai-close" class="dim" style="font-size:12px;cursor:pointer;' +
      'text-decoration:underline">关闭</a></span></summary>' +
      '<div style="white-space:pre-wrap;line-height:1.75;font-size:13px;' +
      'padding:10px 2px 4px">' + esc(r.text || '') + '</div>' +
      '<div id="rv-ai-prompts-box" class="dim" style="display:none;white-space:pre-wrap;' +
      'font-size:12px;line-height:1.6;border-top:1px dashed var(--border,#1e2937);' +
      'margin-top:8px;padding-top:8px"></div>' +
      '</details></div>';

    var closeBtn = slot.querySelector('#rv-ai-close');
    if (closeBtn) {
      closeBtn.addEventListener('click', function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        slot.innerHTML = '';
      });
    }
    var promptLink = slot.querySelector('#rv-ai-prompts');
    if (promptLink) {
      promptLink.addEventListener('click', async function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        var box = slot.querySelector('#rv-ai-prompts-box');
        if (!box) return;
        if (box.style.display !== 'none') {
          box.style.display = 'none';
          return;
        }
        box.style.display = 'block';
        if (!box.textContent) {
          box.textContent = '加载 prompt…';
          try {
            var p = await Q.api('/ai/prompts');
            box.textContent = '── 战法系统提示词 ──\n' + (p.strategy_prompt || '') +
              '\n\n── 输出指导提示词 ──\n' + (p.advisor_instructions || '');
          } catch (e) {
            box.textContent = 'prompt 加载失败: ' + ((e && e.message) || e);
          }
        }
      });
    }
  }

  function bindAiButton(root, d) {
    var btn = root.querySelector('#rv-ai-btn');
    var slot = root.querySelector('#rv-ai-slot');
    if (!btn || !slot) return;
    btn.addEventListener('click', async function (ev) {
      ev.stopPropagation();
      btn.disabled = true;
      btn.textContent = 'AI分析中…';
      slot.innerHTML = '<div class="card"><div class="loading"><div class="spinner">' +
        '</div><span>调用大模型分析中，约10-30秒…</span></div></div>';
      var r = null, err = null;
      try {
        r = await Q.api('/ai/advise', { body: { type: 'review', date: d.as_of || null } });
      } catch (e) {
        err = (e && e.message) ? e.message : String(e);
      }
      if (!root.isConnected) return;
      btn.disabled = false;
      btn.textContent = 'AI战法点评';
      if (err) {
        slot.innerHTML = '';
        Q.toast('AI点评失败: ' + err, 'error');
        return;
      }
      if (!r || !r.ok) {
        var reason = (r && r.reason) ? String(r.reason) : '未知错误';
        if (/未配置/.test(reason)) {
          Q.toast(reason, 'warn');
          slot.innerHTML = '<div class="card"><span class="dim">' + esc(reason) +
            '　</span><a href="#/data" style="font-size:13px">前往数据管理页配置 →</a></div>';
        } else {
          Q.toast('AI点评失败: ' + reason, 'error');
          slot.innerHTML = '<div class="card"><span class="up">AI点评失败: ' +
            esc(reason) + '</span></div>';
        }
        return;
      }
      renderAiCard(slot, r);
    });
  }

  /* ------------------------------------------------------
     ② 赚钱效应四联卡
     ------------------------------------------------------ */
  function sectionMoneyCards(d) {
    var s = d.sentiment || {};
    var prem = s.limit_premium;
    var premColor = (prem == null) ? 'var(--dim,#7c8ba1)'
      : (prem > 0 ? 'var(--up)' : (prem < 0 ? 'var(--down)' : '#7c8ba1'));
    var premTxt = (prem == null) ? '-'
      : ((prem > 0 ? '+' : '') + (prem * 100).toFixed(2) + '%');
    function rateTxt(v) {
      return v == null ? '-' : (v * 100).toFixed(1) + '%';
    }
    return '<div class="stat-row">' +
      '<div class="stat-card"><div class="stat-label">涨停溢价' + APPROX + tip('premium') +
      '</div><div class="stat-value" style="color:' + premColor + '">' + premTxt +
      '</div><div class="stat-sub">昨日涨停股今日平均收益</div></div>' +
      '<div class="stat-card"><div class="stat-label">1进2晋级率' + APPROX + tip('p12') +
      '</div><div class="stat-value">' + rateTxt(s.promote_rate_1to2) +
      '</div><div class="stat-sub">昨日首板今日续板占比</div></div>' +
      '<div class="stat-card"><div class="stat-label">2板+晋级率' + APPROX + tip('p2p') +
      '</div><div class="stat-value">' + rateTxt(s.promote_rate_2plus) +
      '</div><div class="stat-sub">昨日2板及以上今日晋级</div></div>' +
      '<div class="stat-card"><div class="stat-label">最高连板' + APPROX + tip('maxStreak') +
      '</div><div class="stat-value up">' +
      (s.max_streak == null ? '-' : esc(s.max_streak) + '板') +
      '</div><div class="stat-sub">' +
      '涨停 <span class="up">' + esc(s.limit_up == null ? '-' : s.limit_up) + '</span> / ' +
      '跌停 <span class="down">' + esc(s.limit_down == null ? '-' : s.limit_down) + '</span>' +
      (s.broken_rate == null ? '' :
        ' / 炸板率 ' + (Number(s.broken_rate) * 100).toFixed(1) + '%') +
      '</div></div>' +
      '</div>';
  }

  /* ------------------------------------------------------
     ③ 大盘温度：温度计 + 20日情绪分/涨停溢价双轴折线
     ------------------------------------------------------ */
  function thermometer(score) {
    if (score == null || isNaN(score)) return emptyBox('暂无情绪分数据');
    var v = Math.max(0, Math.min(100, Number(score)));
    var color = scoreColor(v);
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

  function sectionTemperature(d) {
    var s = d.sentiment || {};
    return '<div class="grid-2">' +
      '<div class="card"><div class="card-title">市场情绪温度计' + tip('score') +
      '<span class="sub">涨停数40% + 涨跌比30% + 成交额30%</span></div>' +
      thermometer(s.score) +
      '<div class="dim" style="font-size:12px;padding:2px 6px 4px">' +
      '涨 <span class="up">' + esc(s.adv == null ? '-' : s.adv) + '</span> / ' +
      '跌 <span class="down">' + esc(s.dec == null ? '-' : s.dec) + '</span>' +
      '　总成交 ' + Q.fmt.amt(s.total_amount) +
      (s.amount_pctile == null ? '' :
        '（近250日 ' + (Number(s.amount_pctile) * 100).toFixed(0) + '% 分位）') +
      '</div></div>' +
      '<div class="card"><div class="card-title">20日情绪分 × 涨停溢价' + APPROX +
      '<span class="sub">左轴情绪分 / 右轴溢价%</span></div>' +
      '<div class="chart-sm" id="rv-chart-senti"></div></div>' +
      '</div>';
  }

  function drawTemperatureChart(root, d) {
    var dom = root.querySelector('#rv-chart-senti');
    if (!dom) return;
    var ss = d.sentiment_series || {};
    var dates = ss.dates || [];
    var scores = ss.scores || [];
    var prems = (ss.limit_premium || []).map(function (v) {
      return v == null ? null : Number((v * 100).toFixed(2));
    });
    var counts = ss.limit_counts || [];
    if (!dates.length || !scores.length) {
      dom.innerHTML = emptyBox('暂无情绪时序数据');
      return;
    }
    Q.chart(dom, {
      tooltip: {
        trigger: 'axis',
        formatter: function (ps) {
          var out = ps[0].axisValue;
          ps.forEach(function (p) {
            var v = p.value;
            if (p.seriesName === '涨停溢价') {
              out += '<br/>' + p.marker + '涨停溢价: ' + (v == null ? '-' : v + '%');
            } else {
              out += '<br/>' + p.marker + '情绪分: ' + (v == null ? '-' : v);
            }
          });
          var i = ps[0].dataIndex;
          if (counts[i] != null) out += '<br/>涨停家数: ' + counts[i];
          return out;
        }
      },
      grid: { left: 40, right: 46, top: 26, bottom: 26 },
      legend: { top: 0, data: ['情绪分', '涨停溢价'] },
      xAxis: { type: 'category', data: dates },
      yAxis: [
        { type: 'value', min: 0, max: 100, name: '情绪分' },
        { type: 'value', name: '溢价%', axisLabel: { formatter: '{value}%' },
          splitLine: { show: false } }
      ],
      series: [
        {
          type: 'line', name: '情绪分', data: scores,
          lineStyle: { color: '#e0a03c', width: 2 },
          itemStyle: { color: '#e0a03c' },
          areaStyle: { color: 'rgba(224,160,60,0.10)' }
        },
        {
          type: 'line', name: '涨停溢价', yAxisIndex: 1, data: prems,
          lineStyle: { color: '#e2504c', width: 2 },
          itemStyle: { color: '#e2504c' },
          markLine: {
            silent: true, symbol: 'none',
            label: { show: false },
            lineStyle: { color: '#3d4a5c', type: 'dashed' },
            data: [{ yAxis: 0 }]
          }
        }
      ]
    });
  }

  /* ------------------------------------------------------
     ④ 主线板块卡片行
     ------------------------------------------------------ */
  function sectionMainLines(d) {
    var mls = d.main_lines || [];
    var body;
    if (!mls.length) {
      body = emptyBox('暂无主线板块数据（行业成分缺失时按板块近似）');
    } else {
      body = '<div style="display:flex;gap:10px;flex-wrap:wrap">' +
        mls.map(function (m) {
          var days = Number(m.days_as_leader) || 0;
          var daysBadge = days > 0
            ? '<span class="badge" style="color:#fff;background:#e2504c;' +
              'border-color:#e2504c">主线 ' + days + ' 天</span>'
            : '';
          var ls = m.leader_stock;
          var leader = ls && ls.code
            ? '<div class="clickable" data-code="' + esc(ls.code) + '" ' +
              'style="margin-top:6px;font-size:13px;cursor:pointer">龙头 ' +
              '<b>' + esc(ls.name || ls.code) + '</b> ' + streakBadge(ls.streak) + '</div>'
            : '<div class="dim" style="margin-top:6px;font-size:12px">今日无在板龙头</div>';
          return '<div class="card" style="flex:1 1 210px;min-width:200px;margin:0">' +
            '<div style="display:flex;justify-content:space-between;align-items:center">' +
            '<b style="font-size:14px">' + esc(m.industry_name) + '</b>' + daysBadge +
            '</div>' +
            '<div style="margin-top:6px;font-size:13px">' +
            '今日涨停 <b class="up">' + esc(m.limit_up_today) + '</b> 家' +
            '<span class="dim">（5日 ' + esc(m.limit_up_5d) + ' 家）</span></div>' +
            '<div style="font-size:13px">5日涨幅 ' + Q.fmt.pct(m.ret_5d) +
            '　<span class="dim">资金' + tip('flowRatio') + '</span> ' +
            (m.flow_ratio == null ? '-' : Q.fmt.num(m.flow_ratio, 2)) + '</div>' +
            leader +
            '</div>';
        }).join('') + '</div>';
    }
    return '<div class="card"><div class="card-title">主线板块' + APPROX +
      '<span class="sub">涨停聚集 + 5日涨幅 + 资金流综合排序 top5，点击龙头跳个股</span></div>' +
      '<div id="rv-mainlines">' + body + '</div></div>';
  }

  /* ------------------------------------------------------
     ⑤ 涨停梯队 + 龙虎榜透视
     ------------------------------------------------------ */
  function ladderTable(rows) {
    if (!rows || !rows.length) return emptyBox('当日无涨停梯队数据');
    var html = '<div class="table-wrap"><table><thead><tr>' +
      '<th>代码</th><th>名称</th><th>行业</th><th>连板</th><th>收盘</th><th>成交额</th>' +
      '</tr></thead><tbody>';
    rows.forEach(function (r) {
      var streak = Number(r.streak) || 0;
      var hl = streak >= 2 ? ' style="background:rgba(224,85,85,0.06)"' : '';
      html += '<tr class="clickable" data-code="' + esc(r.code) + '"' + hl + '>' +
        '<td>' + esc(r.code) + '</td>' +
        '<td style="text-align:left">' + esc(r.name || '') + '</td>' +
        '<td style="text-align:left" class="dim">' + esc(r.industry_name || '-') + '</td>' +
        '<td>' + streakBadge(streak) + '</td>' +
        '<td>' + Q.fmt.num(r.close) + '</td>' +
        '<td>' + Q.fmt.amt(r.amount) + '</td>' +
        '</tr>';
    });
    html += '</tbody></table></div>';
    return html;
  }

  function lhbTables(li) {
    if (!li) {
      return emptyBox('暂无龙虎榜数据（extras 未拉取或当日未披露）');
    }
    var html = '';
    var nb = li.net_buy_top || [];
    html += '<div style="font-weight:bold;font-size:13px;margin:2px 0 4px">席位净买入 TOP</div>';
    if (!nb.length) {
      html += emptyBox('无净买入数据');
    } else {
      html += '<div class="table-wrap"><table><thead><tr>' +
        '<th>名称</th><th>净买入</th><th>上榜原因</th></tr></thead><tbody>';
      nb.forEach(function (r) {
        var cls = (r.net_buy || 0) >= 0 ? 'up' : 'down';
        html += '<tr class="clickable" data-code="' + esc(r.code) + '">' +
          '<td style="text-align:left">' + esc(r.name || r.code) + '</td>' +
          '<td class="' + cls + '">' + Q.fmt.amt(r.net_buy) + '</td>' +
          '<td style="text-align:left" class="dim">' + esc(r.reason || '-') + '</td></tr>';
      });
      html += '</tbody></table></div>';
    }
    var inst = li.institution_active || [];
    html += '<div style="font-weight:bold;font-size:13px;margin:10px 0 4px">机构动向</div>';
    if (!inst.length) {
      html += emptyBox('今日无机构专用席位上榜');
    } else {
      html += '<div class="table-wrap"><table><thead><tr>' +
        '<th>名称</th><th>机构买席</th><th>机构卖席</th><th>机构净额</th></tr></thead><tbody>';
      inst.forEach(function (r) {
        var cls = (r.inst_net || 0) >= 0 ? 'up' : 'down';
        html += '<tr class="clickable" data-code="' + esc(r.code) + '">' +
          '<td style="text-align:left">' + esc(r.name || r.code) + '</td>' +
          '<td class="up">' + esc(r.inst_buy_seats) + '</td>' +
          '<td class="down">' + esc(r.inst_sell_seats) + '</td>' +
          '<td class="' + cls + '">' + Q.fmt.amt(r.inst_net) + '</td></tr>';
      });
      html += '</tbody></table></div>';
    }
    if (li.as_of_note) {
      html += '<div class="dim" style="font-size:12px;margin-top:6px">' +
        esc(li.as_of_note) + '</div>';
    }
    return html;
  }

  function sectionLadderLhb(d) {
    return '<div class="grid-2">' +
      '<div class="card"><div class="card-title">涨停梯队' + APPROX +
      '<span class="sub">按连板数降序，点击行查看个股</span></div>' +
      '<div id="rv-ladder">' +
      safeSection(function () { return ladderTable(d.ladder); }, '涨停梯队') +
      '</div></div>' +
      '<div class="card"><div class="card-title">龙虎榜透视' +
      '<span class="sub">席位买卖金额汇总（机构=机构专用席位）</span></div>' +
      '<div id="rv-lhb">' +
      safeSection(function () { return lhbTables(d.lhb_insight); }, '龙虎榜') +
      '</div></div>' +
      '</div>';
  }

  /* ------------------------------------------------------
     ⑥ 风格罗盘 + 两融余额
     ------------------------------------------------------ */
  function styleGrid(sc) {
    if (!sc || !sc.size) {
      return emptyBox('暂无市值分组数据（需先在数据管理构建股本缓存）');
    }
    var labels = { large: '大盘', mid: '中盘', small: '小盘' };
    var html = '<div style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px">';
    ['large', 'mid', 'small'].forEach(function (k) {
      var g = sc.size[k] || {};
      html += '<div style="border:1px solid var(--border,#1e2937);border-radius:8px;' +
        'padding:8px;text-align:center">' +
        '<div class="dim" style="font-size:12px">' + labels[k] + '</div>' +
        '<div style="font-size:16px;margin-top:2px">' + Q.fmt.pct(g.ret_1d) + '</div>' +
        '<div class="dim" style="font-size:12px">5日 ' + Q.fmt.pct(g.ret_5d) + '</div>' +
        '</div>';
    });
    html += '</div>';
    var tops = (sc.industry_top || []), bots = (sc.industry_bottom || []);
    if (tops.length || bots.length) {
      var chip = function (r, up) {
        return '<span class="badge" style="' +
          (up ? 'color:var(--up);border-color:rgba(224,85,85,0.5)'
              : 'color:var(--down);border-color:rgba(53,180,126,0.5)') + '">' +
          esc(r.industry_name) + ' ' +
          (r.ret_1d == null ? '-' : ((r.ret_1d > 0 ? '+' : '') +
            (r.ret_1d * 100).toFixed(2) + '%')) + '</span>';
      };
      html += '<div style="margin-top:8px;font-size:12px;display:flex;gap:6px;' +
        'flex-wrap:wrap;align-items:center"><span class="dim">行业强</span>' +
        tops.map(function (r) { return chip(r, true); }).join('') +
        '<span class="dim" style="margin-left:8px">弱</span>' +
        bots.map(function (r) { return chip(r, false); }).join('') +
        '</div>';
    }
    return html;
  }

  function sectionStyleMargin(d) {
    var mt = d.margin_trend;
    var marginHead = '两融余额（20日）' + tip('margin');
    var marginSub = mt && mt.chg_1d != null
      ? '<span class="sub">最新 ' + Q.fmt.amt(mt.balance && mt.balance[mt.balance.length - 1]) +
        '，日变化 ' + Q.fmt.pct(mt.chg_1d) + '</span>'
      : '';
    return '<div class="grid-2">' +
      '<div class="card"><div class="card-title">风格罗盘' + tip('size') +
      '<span class="sub">市值三分组等权收益（1日/5日）</span></div>' +
      safeSection(function () { return styleGrid(d.style_compass); }, '风格罗盘') +
      '</div>' +
      '<div class="card"><div class="card-title">' + marginHead + marginSub + '</div>' +
      '<div class="chart-sm" id="rv-chart-margin"></div></div>' +
      '</div>';
  }

  function drawMarginChart(root, d) {
    var dom = root.querySelector('#rv-chart-margin');
    if (!dom) return;
    var mt = d.margin_trend;
    if (!mt || !(mt.dates || []).length) {
      dom.innerHTML = emptyBox('暂无两融数据（extras 未拉取）');
      return;
    }
    Q.chart(dom, {
      tooltip: {
        trigger: 'axis',
        formatter: function (ps) {
          var p = ps[0];
          return p.axisValue + '<br/>两融余额: ' + Q.fmt.amt(p.value);
        }
      },
      grid: { left: 60, right: 16, top: 20, bottom: 26 },
      xAxis: { type: 'category', data: mt.dates },
      yAxis: {
        type: 'value', scale: true,
        axisLabel: { formatter: function (v) { return (v / 1e12).toFixed(2) + '万亿'; } }
      },
      series: [{
        type: 'line', name: '两融余额', data: mt.balance,
        lineStyle: { color: '#4c9aff', width: 2 },
        itemStyle: { color: '#4c9aff' },
        areaStyle: { color: 'rgba(76,154,255,0.10)' }
      }]
    });
  }

  /* ------------------------------------------------------
     ⑦ 明日关注表
     ------------------------------------------------------ */
  var REASON_STYLE = {
    '主线龙头': 'color:#fff;background:#e2504c;border-color:#e2504c',
    '首板卡位': 'color:#e0a03c;border-color:rgba(224,160,60,0.6)',
    '放量突破': 'color:#4c9aff;border-color:rgba(76,154,255,0.6)'
  };

  function watchTable(rows) {
    if (!rows || !rows.length) return emptyBox('暂无明日关注（主线板块无数据时不生成）');
    var html = '<div class="table-wrap"><table><thead><tr>' +
      '<th>代码</th><th>名称</th><th>行业</th><th>入选理由</th><th>连板</th><th>收盘</th>' +
      '</tr></thead><tbody>';
    rows.forEach(function (r) {
      var style = REASON_STYLE[r.reason] || '';
      html += '<tr class="clickable" data-code="' + esc(r.code) + '">' +
        '<td>' + esc(r.code) + '</td>' +
        '<td style="text-align:left">' + esc(r.name || '') + '</td>' +
        '<td style="text-align:left" class="dim">' + esc(r.industry_name || '-') + '</td>' +
        '<td><span class="badge" style="' + style + '">' + esc(r.reason || '-') + '</span></td>' +
        '<td>' + (Number(r.streak) > 0 ? streakBadge(r.streak) : '<span class="dim">-</span>') + '</td>' +
        '<td>' + Q.fmt.num(r.close) + '</td>' +
        '</tr>';
    });
    html += '</tbody></table></div>';
    return html;
  }

  function sectionWatch(d) {
    return '<div class="card"><div class="card-title">明日关注' + APPROX +
      '<span class="sub">主线龙头 / 首板卡位 / 放量突破 自动生成，非投资建议</span>' +
      '<button class="btn" id="rv-copy-codes" style="float:right;font-size:12px;' +
      'padding:2px 10px">复制代码列表</button></div>' +
      '<div id="rv-watch">' +
      safeSection(function () { return watchTable(d.watch_tomorrow); }, '明日关注') +
      '</div></div>';
  }

  function sectionFactors(d) {
    var snap = d.factor_snapshot || {};
    var adj = d.adjustment_factor || {};
    var items = snap.items || [];
    var errors = snap.errors || [];
    if (!items.length) {
      return '<div class="card"><div class="card-title">全部量化因子</div>' +
        emptyBox('暂无因子快照' + (errors.length ? '（' + errors.length + ' 个计算失败）' : '')) +
        '</div>';
    }
    var rows = items.map(function (f) {
      var fmtStocks = function (xs) {
        return (xs || []).map(function (x) {
          return '<span class="clickable" data-code="' + esc(x.code) + '">' +
            esc(x.name || x.code) + ' ' + Q.fmt.num(x.value) + '</span>';
        }).join('、') || '-';
      };
      return '<tr><td style="text-align:left"><a href="#/factor?factor=' +
        encodeURIComponent(f.name) + '">' + esc(f.name) + '</a></td>' +
        '<td>' + esc(f.category || '-') + '</td><td>' + esc(f.coverage || 0) + '</td>' +
        '<td>' + Q.fmt.num(f.mean) + '</td><td>' + Q.fmt.num(f.std) + '</td>' +
        '<td style="text-align:left;font-size:11px">' + fmtStocks(f.top) + '</td>' +
        '<td style="text-align:left;font-size:11px">' + fmtStocks(f.bottom) + '</td></tr>';
    }).join('');
    return '<div class="card"><div class="dim" style="font-size:12px;margin-bottom:7px;">银河后复权因子覆盖 ' +
      esc(adj.covered == null ? '-' : adj.covered) + ' / ' +
      esc(adj.total == null ? '-' : adj.total) +
      (adj.coverage_ratio == null ? '' : '（' + (Number(adj.coverage_ratio) * 100).toFixed(1) + '%）') +
      ' · ' + esc(adj.price_basis || '') + '</div><details><summary style="cursor:pointer;font-weight:bold">' +
      '全部量化因子快照（' + esc(snap.count || items.length) + '）' +
      (errors.length ? '<span class="dim"> · 失败 ' + errors.length + '</span>' : '') +
      '<span class="dim" style="font-weight:normal">　点击因子名进入回测</span></summary>' +
      '<div style="overflow:auto;max-height:560px;margin-top:8px"><table><thead><tr>' +
      '<th>因子</th><th>类别</th><th>覆盖</th><th>均值</th><th>标准差</th><th>Top 3</th><th>Bottom 3</th>' +
      '</tr></thead><tbody>' + rows + '</tbody></table></div></details></div>';
  }

  /* ------------------------------------------------------
     组装 + 交互
     ------------------------------------------------------ */
  function render(root, d) {
    d = d || {};
    root.innerHTML =
      safeSection(function () { return sectionHead(d); }, '顶栏') +
      '<div id="rv-ai-slot"></div>' +
      safeSection(function () { return sectionMoneyCards(d); }, '赚钱效应') +
      safeSection(function () { return sectionTemperature(d); }, '大盘温度') +
      safeSection(function () { return sectionMainLines(d); }, '主线板块') +
      safeSection(function () { return sectionLadderLhb(d); }, '梯队/龙虎榜') +
      safeSection(function () { return sectionStyleMargin(d); }, '风格/两融') +
      safeSection(function () { return sectionFactors(d); }, '量化因子') +
      safeSection(function () { return sectionWatch(d); }, '明日关注');

    // 图表（各自独立降级）
    try { drawTemperatureChart(root, d); } catch (e) { /* 单图失败不影响页面 */ }
    try { drawMarginChart(root, d); } catch (e) { /* 单图失败不影响页面 */ }

    // AI战法点评按钮（失败仅提示，不影响页面）
    try { bindAiButton(root, d); } catch (e) { /* 忽略 */ }

    // 行/卡片点击 → 个股页（事件委托，覆盖全部区块）
    root.addEventListener('click', function (ev) {
      var t = ev.target;
      var node = t && t.closest ? t.closest('[data-code]') : null;
      if (node && node.dataset.code) {
        Q.navigate('#/stock?code=' + encodeURIComponent(node.dataset.code));
      }
    });

    // 复制明日关注代码列表
    var copyBtn = root.querySelector('#rv-copy-codes');
    if (copyBtn) {
      copyBtn.addEventListener('click', function (ev) {
        ev.stopPropagation();
        var codes = (d.watch_tomorrow || []).map(function (r) { return r.code; })
          .filter(Boolean);
        if (!codes.length) {
          Q.toast('无可复制的代码', 'warn');
          return;
        }
        var text = codes.join(',');
        var done = function () { Q.toast('已复制 ' + codes.length + ' 个代码', 'success'); };
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).then(done, function () {
            fallbackCopy(text); done();
          });
        } else {
          fallbackCopy(text); done();
        }
      });
    }
  }

  function fallbackCopy(text) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); } catch (e) { /* 忽略 */ }
    ta.remove();
  }

  async function mount(el, params) {
    el.innerHTML = '<div class="loading"><div class="spinner"></div><span>加载每日复盘…</span></div>';
    var d;
    try {
      var qs = (params && params.date)
        ? ('?date=' + encodeURIComponent(params.date)) : '';
      d = await Q.api('/review' + qs);
    } catch (e) {
      var msg = (e && e.message) ? e.message : String(e);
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

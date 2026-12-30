/* -*- coding: utf-8 -*- */
/*
 * stock.js —— 个股分析页（Agent F2）
 * 契约：ARCHITECTURE.md 第9节。依赖 common.js 提供的 window.Q 工具集，
 * 本文件只按契约签名调用 Q.api / Q.el / Q.fmt / Q.chart / Q.debounce / Q.toast / Q.pages / Q.navigate。
 * 接口：GET /api/codes、GET /api/kline/{code}、GET /api/analysis/{code}
 */
(function () {
  "use strict";

  var UP = "#e05555";    // A股：红涨
  var DOWN = "#4caf7d";  // A股：绿跌
  var SUP_COLOR = "#3f8fd0";   // 支撑线（蓝，避免与涨跌色混淆）
  var RES_COLOR = "#d08a3f";   // 压力线（橙）
  var GAP_COLOR = "rgba(230, 200, 80, 0.16)"; // 未回补缺口 markArea 半透明黄
  var SIG_BUY = "#e2504c";   // 信号买入类（红涨语义，契约第22节）
  var SIG_SELL = "#35b47e";  // 信号卖出类（绿跌语义）
  var SIG_NEUTRAL = "#8b98a8"; // 中性

  // v7 王绍涵形态（契约§45/46）：主图标记与卡片阶段badge配色
  var WSHF_MARK = {
    washout: "#2fa8a8", pierce: "#d08a3f", bbi_touch: "#e8c46b",
    target_hit: "#f59e0b"
  }; // 洗/穿/踩/倍
  var WSHF_TARGET = "#e8c46b";  // 回本位(2×低点) 金色虚线
  var WSHF_FLOOR = "#8b98a8";   // 形态低点 灰色虚线
  var WSHF_STAGE_COLOR = { 0: "#5a6675", 1: "#2fa8a8", 2: "#2fa8a8", 3: "#e8c46b", 4: "#e05555", 5: "#d08a3f" };
  var WSHF_INVALID_COLOR = "#a55bd8"; // 失效 紫
  var BBI_MAIN_MARK = { start_520: "#e05555", bbi_touch: "#e8c46b", sell: "#35b47e" };

  // §24 统一 TIP 文案（择时 stats 卡片 .q-tip 用，与 factor.js/portfolio.js 同一份）
  var TIP = {
    ic_mean: "因子值与次日收益的秩相关均值。|IC|>0.02可用，>0.04优秀，符号代表方向",
    ic_ir: "IC均值/IC标准差，预测稳定性。>0.3稳定，>0.5优秀",
    nw_t: "Newey-West调整t值，|t|>2统计显著（排除自相关虚增）",
    sharpe: "夏普比率=年化收益/年化波动。>1良好，>2优秀",
    max_dd: "最大回撤：净值从峰值的最大跌幅，衡量最坏情况",
    calmar: "卡玛比率=年化收益/最大回撤，>1良好",
    win_rate: "胜率：盈利交易占比。需结合盈亏比看",
    profit_factor: "盈亏比=总盈利/总亏损。>1.5良好",
    turnover: "换手率：持仓变动比例，越高成本侵蚀越大",
    excess: "相对基准的年化超额收益",
    ann_ret: "年化收益率（复利）",
    ann_vol: "年化波动率",
    exposure: "持仓时间占比"
  };

  // 指标定义：osc=true 的为震荡指标，只能在副图显示一个（互斥）
  var IND_DEFS = [
    { key: "ma",   label: "MA",   osc: false },
    { key: "bbi",  label: "BBI",  osc: false },
    { key: "boll", label: "BOLL", osc: false },
    { key: "macd", label: "MACD", osc: true },
    { key: "kdj",  label: "KDJ",  osc: true },
    { key: "rsi",  label: "RSI",  osc: true }
  ];

  var KIND_CN = { pivot: "分型", gap: "缺口", volume: "量密", ma: "均线", prev_low: "前低", prev_high: "前高" };

  // ---------- 小工具（页面私有，不属于 Q 契约） ----------

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function n2(v, d) {
    if (v == null || isNaN(v)) return "-";
    return Number(v).toFixed(d == null ? 2 : d);
  }

  // 大数字紧凑显示（量/额通用）
  function cnum(v) {
    if (v == null || isNaN(v)) return "-";
    var a = Math.abs(v);
    if (a >= 1e8) return (v / 1e8).toFixed(2) + "亿";
    if (a >= 1e4) return (v / 1e4).toFixed(2) + "万";
    return Number(v).toFixed(0);
  }

  function loadingHTML(msg) {
    return '<div class="loading" style="display:flex;align-items:center;justify-content:center;gap:10px;padding:40px;color:#8b98a8;">' +
      '<div class="spinner"></div><span>' + esc(msg || "加载中…") + "</span></div>";
  }

  function emptyHTML(msg) {
    return '<div class="empty" style="padding:32px;text-align:center;color:#8b98a8;">' + esc(msg || "暂无数据") + "</div>";
  }

  // 安全的轻量 Markdown：先整体转义HTML，再处理常用排版，不执行模型返回的标签/脚本。
  function renderMarkdown(text) {
    var source = String(text == null ? "" : text).replace(/\r\n?/g, "\n");
    var codeBlocks = [];
    source = source.replace(/```[^\n]*\n([\s\S]*?)```/g, function (_, code) {
      var token = "@@AI_CODE_" + codeBlocks.length + "@@";
      codeBlocks.push("<pre><code>" + esc(code.replace(/\n$/, "")) + "</code></pre>");
      return token;
    });
    function inline(value) {
      var out = esc(value);
      out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
      out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      out = out.replace(/__([^_]+)__/g, "<strong>$1</strong>");
      out = out.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
      return out;
    }
    var lines = source.split("\n"), html = [], listType = null;
    function closeList() {
      if (listType) { html.push("</" + listType + ">"); listType = null; }
    }
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i], trimmed = line.trim();
      if (/^@@AI_CODE_\d+@@$/.test(trimmed)) {
        closeList(); html.push(trimmed); continue;
      }
      var tableNext = i + 1 < lines.length &&
        /^\s*\|?[\s:|-]+\|[\s:|-]*\|?\s*$/.test(lines[i + 1]);
      if (trimmed.indexOf("|") >= 0 && tableNext) {
        closeList();
        var headers = trimmed.replace(/^\||\|$/g, "").split("|");
        i += 2;
        var rows = [];
        while (i < lines.length && lines[i].indexOf("|") >= 0 && lines[i].trim()) {
          rows.push(lines[i].trim().replace(/^\||\|$/g, "").split("|")); i++;
        }
        i--;
        html.push('<div class="ai-md-table-wrap"><table><thead><tr>' +
          headers.map(function (cell) { return "<th>" + inline(cell.trim()) + "</th>"; }).join("") +
          "</tr></thead><tbody>" + rows.map(function (row) {
            return "<tr>" + row.map(function (cell) {
              return "<td>" + inline(cell.trim()) + "</td>";
            }).join("") + "</tr>";
          }).join("") + "</tbody></table></div>");
        continue;
      }
      var heading = trimmed.match(/^(#{1,4})\s+(.+)$/);
      if (heading) {
        closeList();
        var level = heading[1].length + 2;
        html.push("<h" + level + ">" + inline(heading[2]) + "</h" + level + ">");
        continue;
      }
      var bullet = trimmed.match(/^[-*+]\s+(.+)$/);
      var ordered = trimmed.match(/^\d+[.)]\s+(.+)$/);
      if (bullet || ordered) {
        var wanted = ordered ? "ol" : "ul";
        if (listType !== wanted) { closeList(); listType = wanted; html.push("<" + wanted + ">"); }
        html.push("<li>" + inline((bullet || ordered)[1]) + "</li>");
        continue;
      }
      closeList();
      if (!trimmed) continue;
      if (/^---+$/.test(trimmed)) { html.push("<hr>"); continue; }
      if (/^>\s?/.test(trimmed)) {
        html.push("<blockquote>" + inline(trimmed.replace(/^>\s?/, "")) + "</blockquote>");
      } else {
        html.push("<p>" + inline(trimmed) + "</p>");
      }
    }
    closeList();
    var result = html.join("");
    codeBlocks.forEach(function (block, index) {
      result = result.replace("@@AI_CODE_" + index + "@@", block);
    });
    return result;
  }

  function stars(n) {
    n = Math.max(1, Math.min(5, Math.round(n || 1)));
    var s = "";
    for (var i = 0; i < 5; i++) s += i < n ? "★" : "☆";
    return s;
  }

  // ---------- 页面状态 ----------

  var state = {
    root: null,        // 页面根元素
    code: null,        // 当前标的
    adjust: "qfq",     // 复权方式
    selected: { ma: true, macd: true }, // 已勾选指标 key -> bool
    showSignals: true, // 主图信号B/S箭头开关（契约第22节，默认开）
    mainChart: null,   // 主图 echarts 实例
    vpChart: null,     // 量价密集区小图实例
    timingChart: null, // 择时回测净值图实例
    timingSeq: 0,      // 常规回测与稳健性验证互不覆盖
    validationSeq: 0,
    strategies: null,  // /api/timing/strategies 缓存
    lastData: null,    // 最近一次加载的 {kline, analysis, trades, signal}（信号开关重绘用）
    loadSeq: 0,        // 加载序号，防止过期响应覆盖
    // ---- v6 实时数据整合（契约第43节）----
    liveStatus: null,     // GET /api/live/status 结果缓存 {available, reason}
    liveKlineBusy: false, // 「⟳更新最新」请求进行中
    fundSeq: 0,           // 基本面速览请求序号（loadSeq 同族守卫，换股/重渲染时递增作废旧响应）
    fundFull: false,      // 基本面速览当前是否为「全部90项」视图
    techSeq: 0,           // 官方技术指标请求序号（同上守卫）
    techExpanded: false,  // 官方技术指标面板展开状态
    techLoaded: false,    // 官方技术指标已发起过懒加载（换股时重置）
    aiHistory: [],        // 当前股票AI对话历史 [{role,content}]
    aiBusy: false,
    rtOn: false,          // 「实时模式」开关（每60秒自动 refresh+重绘）
    rtTimer: null         // 实时模式 setInterval 句柄
  };

  function disposeCharts(keys) {
    (keys || ["mainChart", "vpChart", "timingChart"]).forEach(function (k) {
      if (state[k]) { try { state[k].dispose(); } catch (e) { /* 忽略 */ } state[k] = null; }
    });
  }

  // 窗口尺寸变化时自适应；页面被卸载（DOM 脱离）后自动解绑
  function bindResize(rootEl) {
    var handler = function () {
      if (!rootEl.isConnected) { window.removeEventListener("resize", handler); return; }
      ["mainChart", "vpChart", "timingChart"].forEach(function (k) {
        if (state[k]) { try { state[k].resize(); } catch (e) { /* 忽略 */ } }
      });
    };
    window.addEventListener("resize", handler);
  }

  // ---------- 主图 option 构建 ----------

  function buildOption(kline, analysis, trades, signal, wshfRep, bbiRep) {
    var dates = kline.dates || [];
    var ohlc = kline.ohlc || [];
    var inds = kline.indicators || {};
    // API 给的是 [open, high, low, close]，ECharts candlestick 需要 [open, close, low, high]
    var candles = ohlc.map(function (a) { return [a[0], a[3], a[2], a[1]]; });
    var finitePrices = [];
    ohlc.forEach(function (a) {
      (a || []).forEach(function (v) { if (v != null && isFinite(v)) finitePrices.push(Number(v)); });
    });
    var pMin = finitePrices.length ? Math.min.apply(null, finitePrices) : NaN;
    var pMax = finitePrices.length ? Math.max.apply(null, finitePrices) : NaN;
    var pMid = isFinite(pMin) && isFinite(pMax) ? (pMin + pMax) / 2 : NaN;
    // 货币ETF等锚定价格品种：真实波幅只有万分之几，蜡烛实体肉眼不可见。
    var isFlatPrice = isFinite(pMid) && pMid > 0 && (pMax - pMin) / pMid < 0.005;
    var volData = (kline.volume || []).map(function (v, i) {
      var up = ohlc[i] && ohlc[i][3] >= ohlc[i][0];
      return { value: v, itemStyle: { color: up ? UP : DOWN } };
    });

    // 震荡指标副图：MACD / KDJ / RSI 三者互斥，取当前勾选者
    var osc = null;
    IND_DEFS.forEach(function (d) { if (d.osc && state.selected[d.key]) osc = d.key; });
    var hasOsc = !!osc;

    // 网格布局：主图 + 成交量 +（可选）震荡指标
    var grids, xCount;
    if (hasOsc) {
      grids = [
        { left: 64, right: 20, top: 34, height: "44%" },
        { left: 64, right: 20, top: "56%", height: "13%" },
        { left: 64, right: 20, top: "73%", height: "13%" }
      ];
      xCount = 3;
    } else {
      grids = [
        { left: 64, right: 20, top: 34, height: "56%" },
        { left: 64, right: 20, top: "68%", height: "18%" }
      ];
      xCount = 2;
    }

    var xAxes = [], yAxes = [], zoomIdx = [];
    for (var gi = 0; gi < xCount; gi++) {
      xAxes.push({
        type: "category", gridIndex: gi, data: dates, boundaryGap: true,
        axisLine: { lineStyle: { color: "#2a3340" } },
        axisLabel: { show: gi === xCount - 1, color: "#8b98a8" },
        axisTick: { show: false }, splitLine: { show: false },
        min: "dataMin", max: "dataMax"
      });
      zoomIdx.push(gi);
    }
    yAxes.push({
      gridIndex: 0, scale: true,
      splitLine: { lineStyle: { color: "#232c38" } },
      axisLabel: { color: "#8b98a8" }
    });
    yAxes.push({
      gridIndex: 1, scale: true, splitNumber: 2,
      splitLine: { show: false },
      axisLabel: { color: "#8b98a8", formatter: function (v) { return cnum(v); } }
    });
    if (hasOsc) {
      yAxes.push({
        gridIndex: 2, scale: true, splitNumber: 2,
        splitLine: { show: false }, axisLabel: { color: "#8b98a8" }
      });
    }

    // ---- 支撑/压力 markLine + 未回补缺口 markArea ----
    var markLineData = [], markAreaData = [];
    if (analysis && analysis.levels) {
      var compactLevels = function (items, side) {
        var valid = (items || []).filter(function (l) {
          return l && Number.isFinite(Number(l.price));
        }).map(function (l) {
          return Object.assign({}, l, { price: Number(l.price), merged: 1 });
        }).sort(function (a, b) { return a.price - b.price; });
        var clusters = [];
        valid.forEach(function (level) {
          var last = clusters[clusters.length - 1];
          var tolerance = Math.max(Math.abs(level.price) * 0.006, 0.0001);
          if (last && Math.abs(level.price - last.price) <= tolerance) {
            var total = last.merged + 1;
            last.price = (last.price * last.merged + level.price) / total;
            last.merged = total;
            if (!last.label && level.label) last.label = level.label;
          } else {
            clusters.push(level);
          }
        });
        var close = ohlc.length && ohlc[ohlc.length - 1] ? Number(ohlc[ohlc.length - 1][3]) : 0;
        clusters.sort(function (a, b) {
          var strengthDiff = (Number(b.strength) || b.merged) - (Number(a.strength) || a.merged);
          if (strengthDiff) return strengthDiff;
          return Math.abs(a.price - close) - Math.abs(b.price - close);
        });
        return clusters.slice(0, 3).sort(function (a, b) {
          return side === "support" ? b.price - a.price : a.price - b.price;
        });
      };
      var mk = function (l, color, shortName) {
        var source = l.label || KIND_CN[l.kind] || l.kind || shortName;
        var suffix = l.merged > 1 ? " ×" + l.merged : "";
        return {
          yAxis: l.price, symbol: "none",
          lineStyle: { color: color, type: "dashed", width: l.merged > 1 ? 1.5 : 1, opacity: 0.82 },
          label: {
            show: true, position: "insideEndTop", color: color, fontSize: 10,
            backgroundColor: "rgba(15,20,25,0.82)", padding: [2, 4], borderRadius: 2,
            formatter: shortName + " " + n2(l.price) + suffix + (source ? " · " + source : "")
          }
        };
      };
      compactLevels(analysis.levels.supports, "support")
        .forEach(function (l) { markLineData.push(mk(l, SUP_COLOR, "撑")); });
      compactLevels(analysis.levels.resistances, "resistance")
        .forEach(function (l) { markLineData.push(mk(l, RES_COLOR, "压")); });
    }
    if (analysis && analysis.gaps && dates.length) {
      analysis.gaps.forEach(function (g) {
        if (g.filled) return; // 只画未回补缺口
        var xi = dates.indexOf(g.date);
        var x0 = xi >= 0 ? dates[xi] : dates[0];
        markAreaData.push([
          { xAxis: x0, yAxis: g.low, itemStyle: { color: GAP_COLOR } },
          { xAxis: dates[dates.length - 1], yAxis: g.high }
        ]);
      });
    }

    // ---- 交易日志买卖点 markPoint（v2 第18节）：只标注当前K线日期范围内的交易 ----
    var markPointData = [];
    if (trades && trades.length && dates.length) {
      var dateIdx = {};
      dates.forEach(function (d, i) { dateIdx[d] = i; });
      trades.forEach(function (t) {
        if (!t || t.price == null || dateIdx[t.date] === undefined) return;
        var isBuy = t.side === "buy";
        markPointData.push({
          coord: [t.date, t.price],
          symbol: "pin",
          symbolSize: 32,
          symbolRotate: isBuy ? 0 : 180, // 买=向上pin，卖=倒转向下pin
          itemStyle: { color: isBuy ? UP : DOWN, borderColor: "#0f1419", borderWidth: 1 },
          label: {
            show: true, position: "inside", color: "#fff", fontSize: 9,
            formatter: (isBuy ? "B " : "S ") + n2(t.price)
          }
        });
      });
    }

    // ---- v7 王绍涵形态标注（契约§46）：洗/穿/踩 圆点文字 + 回本位/形态低点虚线 ----
    // circle+文字，与交易日志 pin、信号 B/S 箭头视觉区分；wshfRep 为 null 时静默跳过
    if (!isFlatPrice && wshfRep && wshfRep.markers && wshfRep.markers.length && dates.length) {
      var wIdx = {};
      dates.forEach(function (d, i) { wIdx[d] = i; });
      wshfRep.markers.forEach(function (m) {
        if (!m || m.price == null || wIdx[m.date] === undefined) return;
        markPointData.push({
          coord: [m.date, m.price],
          symbol: "circle",
          symbolSize: 16,
          itemStyle: { color: WSHF_MARK[m.kind] || SIG_NEUTRAL, borderColor: "#0f1419", borderWidth: 1 },
          label: {
            show: true, position: "inside", fontSize: 10,
            color: m.kind === "bbi_touch" ? "#1a2129" : "#fff",
            formatter: m.label || ""
          }
        });
      });
    }
    if (wshfRep && wshfRep.lines && wshfRep.lines.length) {
      wshfRep.lines.forEach(function (l) {
        if (!l || l.price == null) return;
        var wc = l.kind === "target" ? WSHF_TARGET : WSHF_FLOOR;
        markLineData.push({
          yAxis: l.price, symbol: "none",
          lineStyle: { color: wc, type: "dashed", width: l.kind === "target" ? 1.4 : 1 },
          label: {
            show: true, position: "insideEndBottom", color: wc, fontSize: 10,
            formatter: n2(l.price) + " " + (l.label || "")
          }
        });
      });
    }

    if (!isFlatPrice && bbiRep && bbiRep.markers && bbiRep.markers.length && dates.length) {
      var bmIdx = {};
      dates.forEach(function (d, i) { bmIdx[d] = i; });
      bbiRep.markers.forEach(function (m) {
        if (!m || m.price == null || bmIdx[m.date] === undefined) return;
        var isSell = m.kind === "sell";
        markPointData.push({
          coord: [m.date, m.price],
          symbol: isSell ? "triangle" : "diamond",
          symbolRotate: isSell ? 180 : 0,
          symbolSize: m.kind === "start_520" ? 24 : 20,
          itemStyle: { color: BBI_MAIN_MARK[m.kind] || SIG_NEUTRAL, borderColor: "#0f1419", borderWidth: 1 },
          label: {
            show: true, position: "inside",
            color: m.kind === "bbi_touch" ? "#1a2129" : "#fff",
            fontSize: 9, formatter: m.label || ""
          }
        });
      });
    }

    // ---- 个股信号 B/S 箭头（v3 第22节）：arrow symbol，与交易日志 pin 视觉区分 ----
    // 买=红色向上箭头标在当日 low 下方；卖=绿色向下箭头标在当日 high 上方
    var sigBuyPts = [], sigSellPts = [];
    if (!isFlatPrice && state.showSignals && signal && signal.history_markers && signal.history_markers.length && dates.length) {
      var sigIdx = {};
      dates.forEach(function (d, i) { sigIdx[d] = i; });
      signal.history_markers.forEach(function (m) {
        if (!m || sigIdx[m.date] === undefined) return;
        var bar = ohlc[sigIdx[m.date]];
        if (!bar) return;
        if (m.side === "buy") {
          sigBuyPts.push({ value: [m.date, bar[2]], score: m.score, px: m.price });
        } else {
          sigSellPts.push({ value: [m.date, bar[1]], score: m.score, px: m.price });
        }
      });
    }

    // ---- 系列 ----
    var legendNames = [];
    var series = [{
      name: "K线", type: "candlestick", data: candles,
      xAxisIndex: 0, yAxisIndex: 0,
      itemStyle: {
        color: UP, color0: DOWN, borderColor: UP, borderColor0: DOWN,
        borderWidth: isFlatPrice ? 2 : 1, opacity: isFlatPrice ? 0.55 : 1
      },
      markLine: markLineData.length ? { silent: true, symbol: "none", data: markLineData } : undefined,
      markArea: markAreaData.length ? { silent: true, data: markAreaData } : undefined,
      markPoint: markPointData.length ? { silent: true, z: 10, data: markPointData } : undefined
    }];
    if (sigBuyPts.length) {
      series.push({
        name: "信号B", type: "scatter", xAxisIndex: 0, yAxisIndex: 0, z: 9,
        symbol: "arrow", symbolSize: 11, symbolOffset: [0, 8], itemStyle: { color: SIG_BUY },
        data: sigBuyPts
      });
    }
    if (sigSellPts.length) {
      series.push({
        name: "信号S", type: "scatter", xAxisIndex: 0, yAxisIndex: 0, z: 9,
        symbol: "arrow", symbolRotate: 180, symbolSize: 11, symbolOffset: [0, -8], itemStyle: { color: SIG_SELL },
        data: sigSellPts
      });
    }
    if (isFlatPrice) {
      series.push({
        name: "收盘走势", type: "line",
        data: ohlc.map(function (a) { return a ? a[3] : null; }),
        xAxisIndex: 0, yAxisIndex: 0, symbol: "circle", symbolSize: 4,
        showSymbol: true, z: 8,
        lineStyle: { color: "#7dd3fc", width: 3 },
        areaStyle: { color: "rgba(125,211,252,0.13)" },
        itemStyle: { color: "#e0f2fe", borderColor: "#0284c7", borderWidth: 1 }
      });
      legendNames.push("收盘走势");
    }
    function addLine(name, data, color, gridIndex, width, lineType) {
      if (!data) return;
      series.push({
        name: name, type: "line", data: data, symbol: "none",
        xAxisIndex: gridIndex, yAxisIndex: gridIndex,
        lineStyle: {
          width: width || 1.8, color: color, type: lineType || "solid",
          shadowColor: "rgba(0,0,0,0.45)", shadowBlur: gridIndex === 0 ? 2 : 0
        },
        emphasis: { lineStyle: { width: (width || 1.8) + 1.5 } },
        itemStyle: { color: color }, z: 5
      });
      if (gridIndex === 0) legendNames.push(name);
    }

    // 主图叠加线：MA / BBI / BOLL
    if (state.selected.ma) {
      var maStyle = {
        MA5: { color: "#ffd54f", width: 2.8, type: "solid" },
        MA10: { color: "#42a5f5", width: 2.5, type: "dashed" },
        MA20: { color: "#ce7bea", width: 2.4, type: "dotted" },
        MA60: { color: "#34d399", width: 2.5, type: "solid" }
      };
      var fallbackColors = ["#ffd54f", "#42a5f5", "#ce7bea", "#34d399", "#ff8a65"];
      var mi = 0;
      Object.keys(inds).filter(function (k) { return /^MA\d+$/.test(k); })
        .sort(function (a, b) { return parseInt(a.slice(2), 10) - parseInt(b.slice(2), 10); })
        .forEach(function (k) {
          var st = maStyle[k] || { color: fallbackColors[mi++ % fallbackColors.length], width: 2, type: "solid" };
          addLine(k, inds[k], st.color, 0, st.width, st.type);
        });
    }
    if (state.selected.bbi) addLine("BBI", inds.BBI, "#f5f7fa", 0, 2.8, "solid");
    if (bbiRep && bbiRep.lines && bbiRep.lines.dates) {
      var bbiDateIndex = {};
      bbiRep.lines.dates.forEach(function (date, index) { bbiDateIndex[date] = index; });
      var alignStrategyLine = function (key) {
        var values = bbiRep.lines[key] || [];
        return dates.map(function (date) {
          var index = bbiDateIndex[date];
          return index === undefined ? null : values[index];
        });
      };
      addLine("策略BBI", alignStrategyLine("bbi"), "#ff8a65", 0, 3, "solid");
      addLine("BBI趋势线", alignStrategyLine("adaptive_long"), "#22d3ee", 0, 2.2, "dashed");
    }
    if (state.selected.boll) {
      addLine("MID", inds.MID, "#c77bd8", 0, 2, "solid");
      addLine("UPPER", inds.UPPER, "#8b98a8", 0, 1.5, "dashed");
      addLine("LOWER", inds.LOWER, "#8b98a8", 0, 1.5, "dashed");
    }

    // 成交量副图（涨红跌绿）
    series.push({
      name: "成交量", type: "bar", data: volData,
      xAxisIndex: 1, yAxisIndex: 1, barWidth: "60%"
    });

    // 震荡指标副图
    if (osc === "macd") {
      series.push({
        name: "MACD", type: "bar", xAxisIndex: 2, yAxisIndex: 2, barWidth: "60%",
        data: (inds.MACD || []).map(function (v) {
          return { value: v, itemStyle: { color: v != null && v >= 0 ? UP : DOWN } };
        })
      });
      addLine("DIF", inds.DIF, "#e8c46b", 2);
      addLine("DEA", inds.DEA, "#5bb1e8", 2);
    } else if (osc === "kdj") {
      addLine("K", inds.K, "#e8c46b", 2);
      addLine("D", inds.D, "#5bb1e8", 2);
      addLine("J", inds.J, "#c77bd8", 2);
    } else if (osc === "rsi") {
      addLine("RSI6", inds.RSI6, "#e8c46b", 2);
      addLine("RSI12", inds.RSI12, "#5bb1e8", 2);
      addLine("RSI24", inds.RSI24, "#c77bd8", 2);
    }

    // 默认显示最近约120根K线
    var zoomStart = dates.length > 120 ? Math.max(0, 100 * (1 - 120 / dates.length)) : 0;

    return {
      animation: false,
      legend: {
        top: 3, left: 64, data: legendNames, selectedMode: true,
        itemWidth: 28, itemHeight: 4, itemGap: 16, padding: [5, 9],
        backgroundColor: "rgba(12,18,24,0.72)", borderRadius: 5,
        textStyle: { color: "#d8dee6", fontSize: 12, fontWeight: "bold" },
        formatter: function (name) {
          var labels = {
            MA5: "MA5 短线", MA10: "MA10", MA20: "MA20 中线",
            MA60: "MA60 趋势", BBI: "BBI 多空", "收盘走势": "收盘走势（低波动增强）"
          };
          return labels[name] || name;
        }
      },
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross" },
        backgroundColor: "rgba(26,33,41,0.95)",
        borderColor: "#2a3340",
        textStyle: { color: "#d8dee6", fontSize: 12 },
        formatter: function (params) {
          if (!params || !params.length) return "";
          var out = ["<b>" + esc(params[0].axisValueLabel || params[0].axisValue) + "</b>"];
          params.forEach(function (p) {
            if (p.seriesType === "candlestick") {
              // data 为原始 [o,c,l,h]；value 可能带前置索引，做兼容
              var d = (p.data && p.data.length >= 4) ? p.data : (p.value || []).slice(1);
              out.push("开:" + n2(d[0]) + " 收:" + n2(d[1]) + " 低:" + n2(d[2]) + " 高:" + n2(d[3]));
            } else if (p.seriesName === "信号B" || p.seriesName === "信号S") {
              var sd = p.data || {};
              out.push(p.marker + (p.seriesName === "信号B" ? "买入信号" : "卖出信号") +
                " score " + n2(sd.score, 1) + " @ " + n2(sd.px));
            } else {
              var v = p.value;
              if (v && typeof v === "object" && "value" in v) v = v.value;
              if (Array.isArray(v)) v = v[v.length - 1];
              if (v == null || isNaN(v)) return;
              var txt = p.seriesName === "成交量" ? cnum(v) : n2(v, 3);
              out.push(p.marker + esc(p.seriesName) + ": " + txt);
            }
          });
          return out.join("<br>");
        }
      },
      axisPointer: { link: [{ xAxisIndex: "all" }] },
      grid: grids,
      xAxis: xAxes,
      yAxis: yAxes,
      dataZoom: [
        { type: "inside", xAxisIndex: zoomIdx, start: zoomStart, end: 100 },
        { type: "slider", xAxisIndex: zoomIdx, start: zoomStart, end: 100, bottom: 6, height: 18,
          borderColor: "#2a3340", textStyle: { color: "#8b98a8" } }
      ],
      series: series
    };
  }

  // ---------- 今日信号卡片（契约第22节） ----------

  function verdictColor(verdict) {
    var v = String(verdict || "");
    if (v.indexOf("买入") >= 0 || v.indexOf("偏多") >= 0) return SIG_BUY;
    if (v.indexOf("卖出") >= 0 || v.indexOf("偏空") >= 0) return SIG_SELL;
    return SIG_NEUTRAL;
  }

  function renderSignal(sig) {
    var box = state.root.querySelector("#stk-signal");
    if (!box) return;
    if (!sig || !sig.verdict) {
      box.innerHTML = emptyHTML("信号计算失败");
      return;
    }
    var vc = verdictColor(sig.verdict);
    var html = [];
    html.push('<div style="display:flex;align-items:center;gap:10px;margin-bottom:6px;flex-wrap:wrap;">' +
      '<span style="display:inline-block;padding:3px 12px;border-radius:4px;font-size:16px;font-weight:bold;color:#fff;background:' + vc + ';">' +
      esc(sig.verdict) + "</span>" +
      '<span style="color:#8b98a8;font-size:12px;">score <b style="color:#d8dee6;">' + n2(sig.score, 1) + "</b> · " + esc(sig.as_of || "") + "</span></div>");
    (sig.rules || []).forEach(function (r) {
      var c = r.triggered
        ? (r.direction === "buy" ? SIG_BUY : (r.direction === "sell" ? SIG_SELL : SIG_NEUTRAL))
        : "#5a6675";
      var w = r.triggered ? ((r.weight > 0 ? "+" : "") + r.weight) : "—";
      html.push('<div title="' + esc(r.desc || "") + '" style="display:flex;justify-content:space-between;gap:6px;padding:2px 0;font-size:12px;color:' + c + ';">' +
        "<span>" + (r.triggered ? "●" : "○") + " " + esc(r.name) + "</span><span>" + w + "</span></div>");
    });
    var a = sig.advice || {};
    html.push('<div style="margin-top:6px;padding-top:6px;border-top:1px solid #232c38;font-size:12px;color:#d8dee6;display:flex;flex-wrap:wrap;gap:4px 14px;">' +
      "<span>入场 <b>" + n2(a.entry) + "</b></span>" +
      '<span>止损 <b style="color:' + SIG_SELL + ';">' + n2(a.stop) + "</b></span>" +
      '<span>目标 <b style="color:' + SIG_BUY + ';">' + n2(a.target) + "</b></span>" +
      "<span>盈亏比 <b>" + (a.rr_ratio == null ? "-" : n2(a.rr_ratio, 2)) + "</b></span></div>");
    html.push('<div style="margin-top:6px;font-size:11px;color:#5a6675;">' + esc(sig.disclaimer || "") + "</div>");
    box.innerHTML = html.join("");
  }

  // ---------- v7 王绍涵形态卡片（契约§45/46） ----------
  // 接口失败/无数据 → 整卡静默隐藏，不影响其余功能

  function renderWshf(rep) {
    var card = state.root.querySelector("#stk-wshf-card");
    var box = state.root.querySelector("#stk-wshf");
    if (!card || !box) return;
    if (!rep || rep.stage === undefined) {
      card.style.display = "none";
      box.innerHTML = "";
      return;
    }
    var ev = rep.events || {};
    var invalid = !!ev.invalidated;
    var bc = invalid ? WSHF_INVALID_COLOR : (WSHF_STAGE_COLOR[rep.stage] || "#5a6675");
    var badgeTxt = invalid ? "形态失效" : (rep.stage_name || "无形态");
    var badgeFg = (rep.stage === 3 && !invalid) ? "#1a2129" : "#fff"; // ③金底配深字高亮
    var html = [];
    html.push('<div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap;">' +
      '<span style="display:inline-block;padding:3px 10px;border-radius:4px;font-size:14px;font-weight:bold;color:' + badgeFg + ';background:' + bc + ';">' +
      esc(badgeTxt) + "</span>" +
      '<span style="color:#8b98a8;font-size:11px;">' + esc(rep.as_of || "") + "</span></div>");
    html.push('<div style="font-size:12px;color:#8b98a8;margin-bottom:6px;">' + esc(rep.stage_desc || "") + "</div>");

    // ③ BBI 校验证据（用户核对用）：回踩日BBI值 / 收盘价 / 回踩前连续站上BBI天数
    if (ev.bbi_touch_date) {
      html.push('<div style="font-size:12px;color:' + WSHF_TARGET + ';margin-bottom:6px;">' +
        "回踩日 " + esc(ev.bbi_touch_date) + "：BBI <b>" + n2(ev.bbi_value_at_touch) +
        "</b> / 收盘 <b>" + n2(ev.close_at_touch) + "</b>" +
        (ev.days_above_bbi_before_touch != null ? "（回踩前连续站上BBI " + ev.days_above_bbi_before_touch + " 日）" : "") +
        "</div>");
    }

    // 关键事件时间价格表
    var evRow = function (tag, color, date, price) {
      if (!date) return "";
      return '<div style="display:flex;justify-content:space-between;gap:6px;padding:2px 0;border-bottom:1px solid #232c38;font-size:12px;">' +
        '<span style="color:' + color + ';">' + esc(tag) + "</span>" +
        '<span style="color:#8b98a8;">' + esc(date) + "</span>" +
        '<span style="color:#d8dee6;">' + n2(price) + "</span></div>";
    };
    html.push(evRow("① 洗盘破位(低)", WSHF_MARK.washout, ev.washout_date, ev.washout_low));
    html.push(evRow("② 一阳穿多线", WSHF_MARK.pierce, ev.pierce_date, ev.pierce_price));
    html.push(evRow("③ 首踩BBI(收)", WSHF_MARK.bbi_touch, ev.bbi_touch_date, ev.close_at_touch));
    if (ev.wave_high != null) html.push(evRow("阶段高点", "#d8dee6", "—", ev.wave_high));
    if (invalid) html.push(evRow("失效日", WSHF_INVALID_COLOR, ev.invalid_date, null));

    // 回本位与距回本位空间
    if (rep.target_2x != null) {
      var up = rep.upside_to_target;
      var upHtml = up == null ? "-" :
        '<b style="color:' + (up > 0 ? SIG_BUY : SIG_SELL) + ';">' + (up > 0 ? "+" : "") + (up * 100).toFixed(1) + "%</b>";
      html.push('<div style="margin-top:6px;font-size:12px;color:#d8dee6;display:flex;flex-wrap:wrap;gap:4px 14px;">' +
        '<span>回本位(2×低点) <b style="color:' + WSHF_TARGET + ';">' + n2(rep.target_2x) + "</b></span>" +
        "<span>距回本位 " + upHtml + "</span></div>");
    }

    if (rep.advice_note) {
      html.push('<div style="margin-top:6px;padding-top:6px;border-top:1px solid #232c38;font-size:11px;color:#8b98a8;">' + esc(rep.advice_note) + "</div>");
    }
    html.push('<div style="margin-top:4px;font-size:11px;color:#5a6675;">' + esc(rep.disclaimer || "") + "</div>");
    card.style.display = "";
    box.innerHTML = html.join("");
  }

  function renderBbiMain(rep) {
    var card = state.root.querySelector("#stk-bbi-main-card");
    var box = state.root.querySelector("#stk-bbi-main");
    if (!card || !box) return;
    if (!rep || !rep.latest_signal_name) {
      card.style.display = "none";
      box.innerHTML = "";
      return;
    }
    var v = rep.values || {}, c = rep.counts || {};
    var kind = rep.latest_signal || "none";
    var color = BBI_MAIN_MARK[kind] || "#5a6675";
    var fg = kind === "bbi_touch" ? "#1a2129" : "#fff";
    var html = [];
    html.push('<div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;flex-wrap:wrap;">' +
      '<span style="padding:3px 10px;border-radius:4px;font-size:14px;font-weight:bold;background:' + color +
      ';color:' + fg + ';">' + esc(rep.latest_signal_name) + "</span>" +
      '<span style="color:#8b98a8;font-size:11px;">' + esc(rep.as_of || "") + "</span></div>");
    html.push('<div style="font-size:12px;display:grid;grid-template-columns:1fr 1fr;gap:4px 10px;">' +
      "<span>收盘 <b>" + n2(v.close) + "</b></span><span>BBI <b>" + n2(v.bbi) + "</b></span>" +
      "<span>MA89 <b>" + n2(v.ma89) + "</b></span><span>MA144 <b>" + n2(v.ma144) + "</b></span>" +
      "<span>波动强弱 <b>" + n2(v.oscillator) + "</b></span></div>");
    html.push('<div style="margin-top:6px;font-size:11px;color:#8b98a8;">近窗信号：520启动 ' +
      (c.start_520 || 0) + " 次 · BBI回踩 " + (c.bbi_touch || 0) + " 次 · 卖点 " + (c.sell || 0) + " 次</div>");
    html.push('<div style="margin-top:6px;font-size:11px;color:#8b98a8;">' + esc(rep.description || "") + "</div>");
    html.push('<div style="margin-top:4px;font-size:11px;color:#5a6675;">' + esc(rep.disclaimer || "") + "</div>");
    card.style.display = "";
    box.innerHTML = html.join("");
  }

  // ---------- v6 实时数据整合（契约第43节，接口结构见第41节） ----------
  // 全部防御式：/api/live/* 返回 ok:false 或 404（live模块未部署）时显示占位/禁用，不影响主功能。

  function fmtLiveVal(v) {
    if (v == null || v === "") return "-";
    if (typeof v === "number") {
      if (!isFinite(v)) return "-";
      if (Math.abs(v) >= 1e4) return cnum(v);
      if (Number.isInteger(v)) return String(v);
      return v.toFixed(Math.abs(v) < 1 ? 4 : 2);
    }
    return String(v);
  }

  function livePlaceholder(reason) {
    return '<div style="padding:18px 8px;text-align:center;color:#8b98a8;font-size:12px;">' +
      '<div style="color:#e8a838;margin-bottom:5px;">基本面暂不可用</div>' +
      '<div style="word-break:break-word;">' + esc(reason || "实时通道不可用") + "</div></div>";
  }

  // 换股时重置 基本面速览 / 官方技术指标 两块状态（递增序号作废在途请求）
  function resetLivePanels() {
    var root = state.root;
    state.fundSeq++;
    state.techSeq++;
    state.fundFull = false;
    state.techLoaded = false;
    state.techExpanded = false;
    state.aiHistory = [];
    state.aiBusy = false;
    if (!root) return;
    var fd = root.querySelector("#stk-fund-date");
    if (fd) fd.textContent = "";
    var fb = root.querySelector("#stk-fund");
    if (fb) fb.innerHTML = emptyHTML("请先选择标的");
    var arrow = root.querySelector("#stk-tech-arrow");
    if (arrow) arrow.textContent = "▸";
    var asof = root.querySelector("#stk-tech-asof");
    if (asof) asof.textContent = "";
    var tb = root.querySelector("#stk-tech-body");
    if (tb) { tb.style.display = "none"; tb.innerHTML = ""; }
    var aiMessages = root.querySelector("#stk-ai-messages");
    if (aiMessages) aiMessages.innerHTML = emptyHTML("可以直接提问，系统会自动附带当前股票的K线、代码和基本面信息");
  }

  // 「⟳更新最新」「实时模式」按钮可用性：GET /api/live/status，available 才启用，否则 disabled + title 原因
  async function setupLiveStatus(root) {
    var btn = root.querySelector("#stk-live-refresh");
    var rtBtn = root.querySelector("#stk-rt-toggle");
    if (!btn && !rtBtn) return;
    var st = null;
    try {
      st = await Q.api("/live/status");
    } catch (e) {
      st = { available: false, reason: (e && e.message) || "实时通道不可用" };
    }
    if (!root.isConnected) return;
    state.liveStatus = st;
    if (st && st.available) {
      if (btn) {
        btn.disabled = state.liveKlineBusy;
        btn.title = "从实时接口获取最新K线并合并入本地数据";
      }
      if (rtBtn) {
        rtBtn.disabled = false;
        rtBtn.title = "开启后立即刷新并每60秒自动从实时接口合并最新K线、重绘全部指标/信号";
      }
    } else {
      var reason = "实时通道不可用：" + ((st && st.reason) || "live模块未部署");
      if (btn) { btn.disabled = true; btn.title = reason; }
      if (rtBtn) { rtBtn.disabled = true; rtBtn.title = reason; }
    }
  }

  // 点击「⟳更新最新」：POST /api/live/kline/{code}/refresh → 成功 toast(已合并N行) 并重新加载K线
  async function refreshLiveKline(root) {
    if (!state.code) { Q.toast("请先选择标的", "info"); return; }
    if (state.liveKlineBusy) return;
    var btn = root.querySelector("#stk-live-refresh");
    var code = state.code;
    state.liveKlineBusy = true;
    if (btn) { btn.disabled = true; btn.textContent = "更新中…"; }
    var res = null, err = null;
    try {
      res = await Q.api("/live/kline/" + encodeURIComponent(code) + "/refresh", { method: "POST", body: { days: 30 } });
    } catch (e) {
      err = e;
    }
    state.liveKlineBusy = false;
    if (!root.isConnected) return;
    if (btn) {
      btn.textContent = "⟳ 更新最新";
      btn.disabled = !(state.liveStatus && state.liveStatus.available);
    }
    if (err) { Q.toast("实时更新失败：" + err.message, "warn"); return; }
    if (!res || res.ok === false) {
      Q.toast("实时更新失败：" + ((res && (res.reason || res.error)) || "未知原因"), "warn");
      return;
    }
    Q.toast("已合并 " + (res.merged_rows != null ? res.merged_rows : 0) + " 行" +
      (res.live_last ? "（最新 " + res.live_last + "）" : ""), "success");
    if (state.code === code) loadStock(code); // 合并成功后重新加载当前K线视图
  }

  // ---- 实时模式（本地模式 vs 实时模式核心交互）----
  // 开启：立即 refresh → 成功后走既有 loadStock 重绘路径（指标/信号自动基于合并后数据重算），
  // 之后每60秒 rtTick 一次；切股/离开页面/标签页不可见 → 自动关闭并清 interval。

  function rtStop() {
    if (state.rtTimer) { clearInterval(state.rtTimer); state.rtTimer = null; }
    state.rtOn = false;
    var root = state.root;
    if (!root) return;
    var btn = root.querySelector("#stk-rt-toggle");
    if (btn) { btn.textContent = "实时模式"; btn.style.color = ""; btn.style.borderColor = ""; }
    var badge = root.querySelector("#stk-rt-badge");
    if (badge) { badge.style.display = "none"; badge.textContent = ""; badge.title = ""; }
  }

  async function rtTick(root, isFirst) {
    if (!state.rtOn) { rtStop(); return; }
    // 守卫：根元素脱离文档 / 标签页不可见 / 无标的 → 关闭实时模式并清 interval
    if (!root.isConnected || document.visibilityState !== "visible" || !state.code) { rtStop(); return; }
    if (state.liveKlineBusy) return; // 防重入：上一次 refresh 未返回则跳过本轮
    var code = state.code;
    state.liveKlineBusy = true;
    var res = null, err = null;
    try {
      res = await Q.api("/live/kline/" + encodeURIComponent(code) + "/refresh", { method: "POST", body: { days: 30 } });
    } catch (e) {
      err = e;
    }
    state.liveKlineBusy = false;
    if (!state.rtOn) return;
    if (!root.isConnected || state.code !== code) { rtStop(); return; }
    var badge = root.querySelector("#stk-rt-badge");
    if (err || !res || res.ok === false) {
      var reason = err ? err.message : ((res && (res.reason || res.error)) || "未知原因");
      if (isFirst) Q.toast("实时刷新失败：" + reason, "warn");
      if (badge) { badge.style.display = ""; badge.textContent = "实时 · 更新失败"; badge.title = reason; }
      return;
    }
    var ts = new Date().toTimeString().slice(0, 8);
    if (badge) {
      badge.style.display = "";
      // rt_bar=true：当日K线为盘中快照合成、未收盘
      badge.textContent = (res.rt_bar ? "实时(盘中) · " : "实时 · ") + ts + "已更新";
      badge.title = res.merged_rows != null ? "本轮合并 " + res.merged_rows + " 行" : "";
    }
    loadStock(code); // 重新加载K线（既有渲染路径，指标/信号全部自动重算）
  }

  function rtToggle(root) {
    if (state.rtOn) { rtStop(); return; }
    if (!state.code) { Q.toast("请先选择标的", "info"); return; }
    if (!(state.liveStatus && state.liveStatus.available)) return; // 按钮本应 disabled，双保险
    state.rtOn = true;
    var btn = root.querySelector("#stk-rt-toggle");
    if (btn) { btn.textContent = "实时模式 ●"; btn.style.color = "#e8c46b"; btn.style.borderColor = "#e8c46b"; }
    rtTick(root, true); // 立即刷新一次
    state.rtTimer = setInterval(function () { rtTick(root, false); }, 60000);
  }

  // 基本面 categories → 扁平 [{cat,name,value,date}]，估值类优先（速览取前10用）
  function flattenFundItems(categories) {
    var items = [];
    var cats = Object.keys(categories || {});
    cats.sort(function (a, b) { return (a === "估值" ? 0 : 1) - (b === "估值" ? 0 : 1); });
    cats.forEach(function (cat) {
      var arr = categories[cat];
      (Array.isArray(arr) ? arr : []).forEach(function (it) {
        if (it && it.name != null) items.push({ cat: cat, name: it.name, value: it.value, date: it.date });
      });
    });
    return items;
  }

  function fundRowsHTML(items) {
    return (items || []).map(function (it) {
      return '<div class="fund-metric">' +
        '<span class="fund-metric-name" title="' + esc(it.name) + '">' + esc(it.name) + "</span>" +
        '<span class="fund-metric-value">' + esc(fmtLiveVal(it.value)) + "</span></div>";
    }).join("");
  }

  /**
   * 基本面速览：opts.full=false → GET /api/live/fundamental/{code}?category=估值（前10项小表）；
   * opts.full=true → 无 category 全量请求，按 categories 分组折叠渲染；opts.force=true 绕过当日缓存。
   * fundSeq + code 双守卫防过期响应；失败静默占位「实时通道不可用」。
   */
  async function loadFundamental(opts) {
    opts = opts || {};
    var root = state.root, code = state.code;
    if (!root || !code) return;
    var box = root.querySelector("#stk-fund");
    var dateEl = root.querySelector("#stk-fund-date");
    if (!box) return;
    var fseq = ++state.fundSeq;
    state.fundFull = !!opts.full;
    box.innerHTML = loadingHTML(opts.full ? "加载全部90项…" : "基本面加载中…");
    var qs = opts.full ? "" : "?category=" + encodeURIComponent("估值");
    if (opts.force) qs += (qs ? "&" : "?") + "force=true";
    var data = null, err = null;
    try {
      data = await Q.api("/live/fundamental/" + encodeURIComponent(code) + qs);
    } catch (e) {
      err = e;
    }
    if (fseq !== state.fundSeq || code !== state.code || !root.isConnected) return; // 过期响应丢弃
    if (err || !data || data.ok === false || !data.categories) {
      box.innerHTML = livePlaceholder(err ? err.message : ((data && (data.reason || data.error)) || "无数据"));
      if (dateEl) dateEl.textContent = "";
      return;
    }
    var items = flattenFundItems(data.categories);
    if (!items.length) {
      box.innerHTML = livePlaceholder("返回数据为空");
      if (dateEl) dateEl.textContent = "";
      return;
    }
    var html = [];
    if (data.not_applicable) {
      html.push('<div style="padding:7px 9px;margin-bottom:7px;border:1px solid #334254;' +
        'background:#17212c;color:#9fb0c3;border-radius:4px;font-size:12px;">' +
        '当前标的是ETF，不适用上市公司三大财务报表。下方显示ETF数据口径说明。</div>');
    }
    if (data.degraded) {
      html.push('<div style="padding:6px 8px;margin-bottom:7px;border:1px solid #5b4721;' +
        'background:#2a2418;color:#e8c46b;border-radius:4px;font-size:12px;">' +
        '银河实时通道当前不可用，已回退本地PIT财报。' +
        (data.live_reason ? '<div style="color:#a99b7a;margin-top:3px;">原因：' + esc(data.live_reason) + "</div>" : "") +
        "</div>");
    }
    if (!opts.full) {
      html.push(fundRowsHTML(items.slice(0, 10)));
      html.push('<div style="margin-top:6px;text-align:right;"><button id="stk-fund-all" style="font-size:12px;padding:2px 8px;">全部90项</button></div>');
    } else {
      Object.keys(data.categories).forEach(function (cat, catIndex) {
        var arr = data.categories[cat];
        if (!Array.isArray(arr)) arr = [];
        html.push('<details class="fund-group"' + (catIndex < 2 ? " open" : "") +
          '><summary><span>' + esc(cat) + '</span><b>' + arr.length +
          '</b></summary><div class="fund-grid">' +
          fundRowsHTML(arr) + "</div></details>");
      });
      html.push('<div style="margin-top:6px;text-align:right;"><button id="stk-fund-brief" style="font-size:12px;padding:2px 8px;">收起速览</button></div>');
    }
    box.innerHTML = html.join("");
    var allBtn = box.querySelector("#stk-fund-all");
    if (allBtn) allBtn.addEventListener("click", function () { loadFundamental({ full: true }); });
    var briefBtn = box.querySelector("#stk-fund-brief");
    if (briefBtn) briefBtn.addEventListener("click", function () { loadFundamental({ full: false }); });
    if (dateEl) {
      var d = data.as_of || data.date || data.cache_date || (items[0] && items[0].date) || "";
      dateEl.textContent = d ? "数据 " + d : "";
    }
  }

  function techCell(name, value) {
    return '<div style="display:flex;justify-content:space-between;gap:6px;padding:2px 6px;border-bottom:1px solid #1b232e;font-size:12px;min-width:0;">' +
      '<span style="color:#8b98a8;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="' + esc(name) + '">' + esc(name) + "</span>" +
      '<span style="color:#d8dee6;white-space:nowrap;">' + esc(fmtLiveVal(value)) + "</span></div>";
  }

  // 指标值为对象（多子字段，如 MACD:{DIF,DEA,MACD}）时展开为 NAME.sub
  function techCellsOf(name, value) {
    if (value && typeof value === "object" && !Array.isArray(value)) {
      return Object.keys(value).map(function (k) { return techCell(name + "." + k, value[k]); }).join("");
    }
    return techCell(name, value);
  }

  // 官方技术指标渲染：优先按返回的分组（categories/groups）渲染，否则平铺 indicators 网格
  function renderTechnicalHTML(data) {
    var gridOpen = '<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:2px 14px;">';
    var html = [];
    var groups = data.categories || data.groups;
    if (groups && typeof groups === "object" && !Array.isArray(groups)) {
      Object.keys(groups).forEach(function (g) {
        var v = groups[g], cells = "";
        if (Array.isArray(v)) {
          cells = v.map(function (it) {
            if (typeof it === "string") return techCellsOf(it, (data.indicators || {})[it]);
            return (it && it.name != null)
              ? techCellsOf(it.name, it.values != null ? it.values : it.value)
              : "";
          }).join("");
        } else if (v && typeof v === "object") {
          cells = Object.keys(v).map(function (k) { return techCellsOf(k, v[k]); }).join("");
        }
        html.push('<div style="margin:8px 0 4px;font-size:12px;color:#e8c46b;">' + esc(g) + "</div>");
        html.push(gridOpen + cells + "</div>");
      });
      if (html.length) return html.join("");
    }
    var inds = data.indicators || {};
    var keys = Object.keys(inds);
    if (!keys.length) return emptyHTML("无指标数据");
    return gridOpen + keys.map(function (k) { return techCellsOf(k, inds[k]); }).join("") + "</div>";
  }

  // 官方技术指标(56项)：懒加载，首次展开才 GET /api/live/technical/{code}；techSeq+code 守卫
  async function loadTechnical(root) {
    var body = root.querySelector("#stk-tech-body");
    var asof = root.querySelector("#stk-tech-asof");
    if (!body) return;
    if (!state.code) { body.innerHTML = emptyHTML("请先选择标的"); return; }
    var tseq = ++state.techSeq;
    var code = state.code;
    state.techLoaded = true;
    body.innerHTML = loadingHTML("官方技术指标计算中…");
    var data = null, err = null;
    try {
      data = await Q.api("/live/technical/" + encodeURIComponent(code));
    } catch (e) {
      err = e;
    }
    if (tseq !== state.techSeq || code !== state.code || !root.isConnected) return; // 过期响应丢弃
    if (err || !data || data.ok === false) {
      body.innerHTML = livePlaceholder(err ? err.message : ((data && (data.reason || data.error)) || "无数据"));
      return;
    }
    if (asof) asof.textContent = data.as_of ? "as_of " + data.as_of : "";
    body.innerHTML = renderTechnicalHTML(data);
  }

  // ---------- 右侧栏渲染 ----------

  function renderSide(analysis) {
    var lv = state.root.querySelector("#stk-levels");
    var gp = state.root.querySelector("#stk-gaps");
    var vp = state.root.querySelector("#stk-vp");
    if (!analysis) {
      lv.innerHTML = emptyHTML("分析数据不可用");
      gp.innerHTML = emptyHTML("分析数据不可用");
      vp.innerHTML = emptyHTML("分析数据不可用");
      return;
    }

    // 支撑/压力列表（strength 用 ★，压力按价格从近到远、支撑同理）
    var levels = analysis.levels || {};
    var res = (levels.resistances || []).slice().sort(function (a, b) { return a.price - b.price; });
    var sup = (levels.supports || []).slice().sort(function (a, b) { return b.price - a.price; });
    var rows = [];
    rows.push('<div style="color:#8b98a8;font-size:12px;margin-bottom:4px;">最新收盘：<b style="color:#d8dee6;">' +
      n2(levels.last_close != null ? levels.last_close : analysis.last_close) + "</b></div>");
    var lvRow = function (l, color, tag) {
      return '<div style="display:flex;justify-content:space-between;gap:6px;padding:3px 0;border-bottom:1px solid #232c38;font-size:12px;">' +
        '<span style="color:' + color + ';">' + tag + " " + n2(l.price) + "</span>" +
        '<span style="color:#e8c46b;">' + stars(l.strength) + "</span>" +
        '<span style="color:#8b98a8;">' + esc(l.label || KIND_CN[l.kind] || l.kind || "") + "</span></div>";
    };
    res.slice().reverse().forEach(function (l) { rows.push(lvRow(l, RES_COLOR, "压")); }); // 压力从高到低
    sup.forEach(function (l) { rows.push(lvRow(l, SUP_COLOR, "撑")); });
    lv.innerHTML = (res.length || sup.length) ? rows.join("") : emptyHTML("无支撑压力数据");

    // 缺口列表
    var gaps = analysis.gaps || [];
    if (!gaps.length) {
      gp.innerHTML = emptyHTML("近期无缺口");
    } else {
      gp.innerHTML = gaps.map(function (g) {
        var dir = g.kind === "up" ? '<span class="up" style="color:' + UP + ';">向上</span>'
                                  : '<span class="down" style="color:' + DOWN + ';">向下</span>';
        var st = g.filled
          ? '<span style="color:#8b98a8;">已回补' + (g.filled_date ? " " + esc(g.filled_date) : "") + "</span>"
          : '<span style="color:#e8c46b;">未回补</span>';
        return '<div style="padding:3px 0;border-bottom:1px solid #232c38;font-size:12px;display:flex;justify-content:space-between;gap:6px;flex-wrap:wrap;">' +
          "<span>" + esc(g.date) + " " + dir + "</span>" +
          '<span style="color:#8b98a8;">' + n2(g.low) + "~" + n2(g.high) + " (" + n2((g.pct || 0) * 100) + "%)</span>" +
          st + "</div>";
      }).join("");
    }

    // 量价密集区横向条形图（小 echarts）
    var prof = analysis.volume_profile || [];
    if (!prof.length) {
      vp.innerHTML = emptyHTML("无量价数据");
      return;
    }
    vp.innerHTML = "";
    var cats = prof.map(function (b) { return n2((b.price_low + b.price_high) / 2); });
    var vals = prof.map(function (b) { return b.amount; });
    var maxV = Math.max.apply(null, vals.map(function (v) { return v || 0; }));
    state.vpChart = Q.chart(vp, {
      animation: false,
      grid: { left: 56, right: 10, top: 6, bottom: 6 },
      tooltip: {
        trigger: "axis", axisPointer: { type: "shadow" },
        formatter: function (ps) {
          var i = ps && ps[0] ? ps[0].dataIndex : 0;
          var b = prof[i] || {};
          return n2(b.price_low) + " ~ " + n2(b.price_high) + "<br>成交额: " + cnum(b.amount);
        }
      },
      xAxis: { type: "value", show: false },
      yAxis: {
        type: "category", data: cats,
        axisLine: { show: false }, axisTick: { show: false },
        axisLabel: { color: "#8b98a8", fontSize: 10 }
      },
      series: [{
        type: "bar", data: vals, barWidth: "65%",
        itemStyle: {
          color: function (p) { return p.value === maxV ? "#e8c46b" : "#4c7ea8"; }
        }
      }]
    });
  }

  // ---------- 个股择时回测（契约第23节） ----------

  function resetTiming() {
    state.timingSeq++;
    disposeCharts(["timingChart"]);
    var root = state.root;
    root.querySelector("#stk-tm-result").innerHTML = emptyHTML("选择策略参数后点击「运行」");
    var run = root.querySelector("#stk-tm-run");
    run.disabled = root.querySelector("#stk-tm-strategy").disabled;
    run.textContent = "运行";
    resetValidation(root);
  }

  function resetValidation(root) {
    state.validationSeq++;
    var strategy = root.querySelector("#stk-tm-strategy").value;
    var unsupported = strategy === "factor" || /^event_/.test(strategy);
    var btn = root.querySelector("#stk-tm-validate");
    btn.disabled = !strategy || unsupported;
    btn.textContent = "稳健性验证";
    root.querySelector("#stk-tm-validation").textContent = unsupported
      ? "因子和事件驱动策略暂不支持稳健性验证，仍可运行普通回测。" : "";
  }

  // 带符号收益着色（A股红涨绿跌）
  function retHTML(v, d) {
    if (v == null || isNaN(v)) return '<span style="color:#8b98a8;">-</span>';
    var c = v > 0 ? UP : (v < 0 ? DOWN : "#d8dee6");
    return '<span style="color:' + c + ';">' + (v > 0 ? "+" : "") + (v * 100).toFixed(d == null ? 2 : d) + "%</span>";
  }

  function tmCard(label, valHtml, tip) {
    return '<div style="flex:1 1 96px;min-width:96px;background:#141a21;border:1px solid #232c38;border-radius:4px;padding:6px 8px;">' +
      '<div style="font-size:11px;color:#8b98a8;white-space:nowrap;">' + esc(label) +
      (tip ? ' <span class="q-tip" data-tip="' + esc(tip) + '">?</span>' : "") + "</div>" +
      '<div style="font-size:14px;margin-top:2px;">' + valHtml + "</div></div>";
  }

  async function setupTiming(root) {
    var sel = root.querySelector("#stk-tm-strategy");
    var runBtn = root.querySelector("#stk-tm-run");
    var paramsBox = root.querySelector("#stk-tm-params");

    function renderParams() {
      var st = (state.strategies || []).filter(function (s) { return s.key === sel.value; })[0];
      paramsBox.innerHTML = ((st && st.params_schema) || []).map(function (p) {
        var isNum = typeof p.default === "number";
        return '<label style="display:flex;flex-direction:column;gap:2px;">' + esc(p.label) +
          '<input class="stk-tm-param" data-key="' + esc(p.key) + '" data-num="' + (isNum ? "1" : "0") +
          '" value="' + esc(p.default) + '"' + (isNum ? ' type="number" step="any"' : '') + ' style="width:80px;"></label>';
      }).join("");
    }

    if (!state.strategies) {
      try {
        state.strategies = await Q.api("/timing/strategies");
      } catch (e) {
        // 静默降级：择时区块不可用，不影响K线主功能
        sel.innerHTML = "<option>策略加载失败</option>";
        sel.disabled = true;
        runBtn.disabled = true;
        return;
      }
    }
    if (!sel.isConnected || !Array.isArray(state.strategies) || !state.strategies.length) return;
    sel.innerHTML = state.strategies.map(function (s) {
      return '<option value="' + esc(s.key) + '" title="' + esc(s.desc || "") + '">' + esc(s.name) + "</option>";
    }).join("");
    sel.addEventListener("change", function () { renderParams(); resetTiming(); });
    renderParams();
    resetValidation(root);
    root.querySelector("#stk-tm-form").addEventListener("input", function (e) {
      if (e.target !== sel) resetTiming();
    });
    root.querySelector("#stk-tm-windows").addEventListener("input", function () {
      resetValidation(root);
    });
    runBtn.addEventListener("click", function () { runTiming(root); });
    root.querySelector("#stk-tm-validate").addEventListener("click", function () {
      runValidation(root);
    });
  }

  function timingPayload(root) {
    // 防止错误的费率、滑点或策略参数被 parseFloat 静默转成零或默认值。
    for (var input of root.querySelectorAll('#stk-tm-form input[type="number"]')) {
      if (!input.reportValidity()) return null;
    }
    var sel = root.querySelector("#stk-tm-strategy");
    var params = {};
    root.querySelectorAll(".stk-tm-param").forEach(function (inp) {
      var v = inp.value.trim();
      if (!v) return;
      params[inp.dataset.key] = inp.dataset.num === "1" ? parseFloat(v) : v;
    });
    return {
      code: state.code,
      strategy: sel.value,
      params: params,
      start: root.querySelector("#stk-tm-start").value.trim() || null,
      end: root.querySelector("#stk-tm-end").value.trim() || null,
      cost_bps: parseFloat(root.querySelector("#stk-tm-cost").value) || 0,
      slippage_bps: parseFloat(root.querySelector("#stk-tm-slip").value) || 0
    };
  }

  async function runTiming(root) {
    if (!state.code) { Q.toast("请先选择标的", "info"); return; }
    var runBtn = root.querySelector("#stk-tm-run");
    var box = root.querySelector("#stk-tm-result");
    var payload = timingPayload(root);
    if (!payload) return;
    var seq = ++state.timingSeq;
    runBtn.disabled = true;
    runBtn.textContent = "运行中…";
    disposeCharts(["timingChart"]);
    box.innerHTML = loadingHTML("回测运行中…");
    var res = null, err = null;
    try {
      res = await Q.api("/timing/backtest", { method: "POST", body: payload });
    } catch (e) {
      err = e;
    }
    if (!box.isConnected || seq !== state.timingSeq) return;
    runBtn.disabled = false;
    runBtn.textContent = "运行";
    if (err || !res) {
      box.innerHTML = emptyHTML("回测失败：" + (err ? err.message : "无返回"));
      return;
    }
    renderTimingResult(box, res);
  }

  async function runValidation(root, previous) {
    if (!state.code) { Q.toast("请先选择标的", "info"); return; }
    var btn = root.querySelector("#stk-tm-validate");
    if (btn.disabled) return;
    var box = root.querySelector("#stk-tm-validation");
    var payload = timingPayload(root);
    if (!payload) return;
    for (var inp of root.querySelectorAll("#stk-tm-windows input")) {
      if (!inp.reportValidity()) return;
      payload[inp.name] = inp.valueAsNumber;
    }
    // 查看留出结果时，必须沿用上次验证的标的、参数、成本及窗口。
    if (previous && JSON.stringify(previous.payload) !== JSON.stringify(payload)) {
      resetValidation(root);
      box.textContent = "输入已变化，请重新验证后再查看留出期。";
      return;
    }
    var seq = ++state.validationSeq;
    btn.disabled = true;
    btn.textContent = "验证中…";
    box.innerHTML = loadingHTML(previous ? "计算留出期结果…" : "检查历史信号，滚动验证样本外表现…");
    try {
      var res = await Q.api("/timing/validate", {
        method: "POST", body: Object.assign({}, payload, { evaluate_holdout: !!previous },
          previous ? { end: previous.end, expected_snapshot: previous.snapshot } : {})
      });
      if (!box.isConnected || seq !== state.validationSeq) return;
      box.innerHTML = validationHTML(res, !!previous);
      var reveal = box.querySelector("#stk-tm-reveal");
      if (reveal) reveal.addEventListener("click", function () {
        runValidation(root, { payload: payload, end: res.holdout_end, snapshot: res.snapshot });
      });
    } catch (e) {
      if (box.isConnected && seq === state.validationSeq) {
        box.innerHTML = emptyHTML("验证失败：" + e.message);
      }
    } finally {
      if (box.isConnected && seq === state.validationSeq) {
        btn.disabled = false;
        btn.textContent = "稳健性验证";
      }
    }
  }

  function validationHTML(res, revealed) {
    var strategy = state.strategies.find(function (s) { return s.key === res.strategy; });
    function paramsText(params) {
      return Object.keys(params || {}).map(function (k) {
        var field = ((strategy && strategy.params_schema) || []).find(function (p) { return p.key === k; });
        return (field ? field.label : k) + " " + params[k];
      }).join(" / ") || "默认参数";
    }
    function pct(v) { return Number.isFinite(v) ? n2(v * 100) + "%" : "—"; }
    function points(v) {
      return Number.isFinite(v) ? (v > 0 ? "+" : "") + n2(v * 100) : "—";
    }
    function statsRow(label, s) {
      return "<tr><td>" + esc(label) + "</td><td>" + retHTML(s.total_return) +
        "</td><td>" + pct(s.max_dd) + "</td><td>" + points(s.excess_return) +
        "</td><td>" + points(s.dd_reduction) + "</td><td>" + pct(s.exposure) +
        "</td><td>" + n2(s.n_trades, 0) + "</td><td>" + n2(s.worst_losing_streak, 0) + "</td></tr>";
    }
    function table(headers, rows) {
      return '<div class="table-wrap"><table><thead><tr>' +
        headers.map(function (h) { return "<th>" + esc(h) + "</th>"; }).join("") +
        "</tr></thead><tbody>" + rows + "</tbody></table></div>";
    }
    function comparison(rows) {
      return table(["方案", "累计收益", "最大回撤", "超额", "回撤改善", "持仓占比", "开仓数", "最长连亏"], rows);
    }
    function detail(title, items, content) {
      return '<details class="fund-group"><summary><span>' + esc(title) + "</span><b>" +
        items.length + "</b></summary>" + content + "</details>";
    }
    function benchmark(s) {
      return "买入持有收益 " + retHTML(s.bh_return) + "，最大回撤 " + pct(s.bh_max_dd);
    }
    var folds = res.folds, cases = res.sensitivity, rules = res.ablation || [];
    var html = [
      "<b>" + esc(res.code) + " · " + esc(strategy ? strategy.name : res.strategy) + " · 样本外对比</b>",
      '<div class="dim">' + esc(folds[0].start) + " 至 " + esc(res.development_end) +
      " · 训练 " + n2(res.train_days, 0) + " 日，测试 " + n2(res.test_days, 0) +
      " 日 · 抽查 " + n2(res.checks.prefix_count, 0) + " 个历史截点，比较截断前后信号。</div>",
      (res.warnings || []).map(function (w) { return '<div style="color:var(--warn);">' + esc(w) + "</div>"; }).join(""),
      comparison(statsRow("固定参数", res.baseline) + statsRow("固定参数 · 双倍成本", res.stressed) +
        statsRow("滚动选参", res.walk_forward)),
      '<div class="dim">' + benchmark(res.baseline) + "。超额和回撤改善均相对买入持有，单位为百分点，正值表示更好。</div>",
      detail("逐段测试区间与所选参数", folds, comparison(folds.map(function (f) {
        return statsRow(f.start + " 至 " + f.end + " · " + paramsText(f.params), f.stats);
      }).join("")))
    ];
    if (cases.length > 1) {
      html.push(detail("参数敏感性 · 单项上下调整 10%，整数周期至少变动 1 日", cases, comparison(cases.map(function (c, i) {
        return statsRow((i === 0 ? "基准 · " : "") + paramsText(c.params), c.stats);
      }).join(""))));
    }
    if (res.surface && res.surface.length) {
      var grid = res.surface, keys = Object.keys(res.params);
      function values(key) {
        return Array.from(new Set(grid.map(function (cell) { return cell.params[key]; })))
          .sort(function (a, b) { return a - b; });
      }
      var xs = values(keys[0]), ys = values(keys[1]);
      var scale = Math.max.apply(null, grid.map(function (cell) { return Math.abs(cell.total_return); })) || 1;
      var labels = keys.map(function (key) {
        var field = ((strategy && strategy.params_schema) || []).find(function (p) { return p.key === key; });
        return field ? field.label : key;
      });
      var heat = table([labels[1] + " ↓ / " + labels[0] + " →"].concat(xs.map(String)), ys.map(function (y) {
        return "<tr><td>" + esc(String(y)) + "</td>" + xs.map(function (x) {
          var cell = grid.find(function (c) { return c.params[keys[0]] === x && c.params[keys[1]] === y; });
          if (!cell) return "<td>—</td>";
          var r = cell.total_return, rgb = r > 0 ? "234,76,76" : "29,178,124";
          var opacity = (Math.abs(r) / scale * 0.45).toFixed(3);
          var fixed = x === res.params[keys[0]] && y === res.params[keys[1]];
          return '<td style="background:rgba(' + rgb + ',' + opacity + ');">' +
            (fixed ? "<b>基准</b> " : "") + pct(r) + "<br>回撤 " + pct(cell.max_dd) + "</td>";
        }).join("") + "</tr>";
      }).join(""));
      html.push(detail("参数热力图 · 固定参数的样本外累计收益和最大回撤", grid,
        '<div class="dim">红涨绿跌，颜色越深代表收益绝对值越大。两项同时变化的组合仅供对照，不参与滚动选参。</div>' + heat));
    }
    if (rules.length) {
      html.push(detail("逐项去掉信号 · 正数表示该信号有助于提升收益或降低回撤", rules,
        table(["信号", "收益贡献（百分点）", "回撤改善（百分点）"], rules.map(function (r) {
          return "<tr><td>" + esc(r.label || r.rule) + "</td><td>" + points(r.return_contribution) +
            "</td><td>" + points(r.dd_reduction) + "</td></tr>";
        }).join(""))));
    }
    html.push('<div style="margin-top:12px;"><b>留出期 · ' + esc(res.holdout_start) + " 至 " +
      esc(res.holdout_end) + "</b> · " + esc(paramsText(res.selected_params)) + "</div>");
    if (revealed && res.holdout) {
      html.push(comparison(statsRow("留出期", res.holdout)), '<div class="dim">' + benchmark(res.holdout) + "</div>");
    } else {
      html.push('<div class="form-row"><span style="color:var(--warn);">查看后再调参，这段数据就不能用于独立验证。</span>' +
        '<button id="stk-tm-reveal" class="btn-sm">查看留出期结果</button></div>');
    }
    return html.join("");
  }

  function renderTimingResult(box, res) {
    var st = res.stats || {};
    var holding = res.position === "holding";
    var html = [];
    html.push('<div style="font-size:12px;color:#8b98a8;margin-bottom:8px;">' +
      esc(res.name || "") + " " + esc(res.code || "") + " · " + esc(res.strategy_name || res.strategy || "") +
      " · " + (res.dates && res.dates.length ? esc(res.dates[0]) + " ~ " + esc(res.dates[res.dates.length - 1]) : "") +
      ' · <span style="color:' + (holding ? UP : "#8b98a8") + ';">' + (holding ? "持仓中" : "空仓") + "</span></div>");

    // stats 卡片行（q-tip 文案与契约第24节 TIP 表一致）
    html.push('<div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:10px;">' +
      tmCard("年化收益", retHTML(st.ann_ret), TIP.ann_ret) +
      tmCard("买入持有年化", retHTML(st.bh_ann_ret), "同区间买入持有对照的年化收益，衡量择时是否跑赢") +
      tmCard("夏普", '<span>' + n2(st.sharpe, 2) + "</span>", TIP.sharpe) +
      tmCard("最大回撤", '<span>' + (st.max_dd == null ? "-" : (st.max_dd * 100).toFixed(2) + "%") + "</span>", TIP.max_dd) +
      tmCard("胜率", '<span>' + (st.win_rate == null ? "-" : (st.win_rate * 100).toFixed(1) + "%") + "</span>", TIP.win_rate) +
      tmCard("盈亏比", '<span>' + n2(st.profit_factor, 2) + "</span>", TIP.profit_factor) +
      tmCard("交易次数", '<span>' + (st.n_trades == null ? "-" : st.n_trades) + "</span>", "回测区间内的开仓次数（含未平仓）") +
      tmCard("平均持有", '<span>' + (st.avg_hold_days == null ? "-" : n2(st.avg_hold_days, 1) + "天") + "</span>", "已平仓交易的平均持有交易日数") +
      tmCard("持仓占比", '<span>' + (st.exposure == null ? "-" : (st.exposure * 100).toFixed(1) + "%") + "</span>", TIP.exposure) +
      "</div>");

    html.push('<div id="stk-tm-chart" style="height:260px;"></div>');

    // 交易明细表
    var trades = res.trades || [];
    if (trades.length) {
      var rows = trades.map(function (t) {
        return "<tr>" +
          "<td>" + esc(t.entry_date || "-") + "</td><td>" + n2(t.entry_price, 3) + "</td>" +
          "<td>" + esc(t.exit_date || "持仓中") + "</td><td>" + (t.exit_price == null ? "-" : n2(t.exit_price, 3)) + "</td>" +
          "<td>" + retHTML(t.ret) + "</td>" +
          "<td>" + (t.hold_days == null ? "-" : t.hold_days) + "</td></tr>";
      }).join("");
      html.push('<div style="max-height:240px;overflow:auto;margin-top:10px;">' +
        '<table style="width:100%;border-collapse:collapse;font-size:12px;">' +
        '<thead><tr style="color:#8b98a8;text-align:left;">' +
        "<th>买入日</th><th>买入价</th><th>卖出日</th><th>卖出价</th><th>收益率</th><th>持有天数</th></tr></thead>" +
        "<tbody>" + rows + "</tbody></table></div>");
    } else {
      html.push(emptyHTML("区间内无交易"));
    }
    box.innerHTML = html.join("");

    // 净值 vs 买入持有 双线图
    var chartDom = box.querySelector("#stk-tm-chart");
    state.timingChart = Q.chart(chartDom, {
      animation: false,
      legend: { top: 0, textStyle: { color: "#8b98a8" } },
      tooltip: {
        trigger: "axis",
        valueFormatter: function (v) { return v == null ? "-" : Number(v).toFixed(4); }
      },
      grid: { left: 56, right: 16, top: 28, bottom: 24 },
      xAxis: { type: "category", data: res.dates || [], boundaryGap: false },
      yAxis: { type: "value", scale: true },
      series: [
        { name: "策略净值", type: "line", data: res.equity || [], symbol: "none",
          lineStyle: { width: 1.6, color: "#e8c46b" }, itemStyle: { color: "#e8c46b" } },
        { name: "买入持有", type: "line", data: res.buyhold || [], symbol: "none",
          lineStyle: { width: 1.2, color: "#4c9aff" }, itemStyle: { color: "#4c9aff" } }
      ]
    });
  }

  function renderMaReadout(kline) {
    var box = state.root && state.root.querySelector("#stk-ma-readout");
    if (!box) return;
    var inds = (kline && kline.indicators) || {};
    var ohlc = (kline && kline.ohlc) || [];
    var lastClose = ohlc.length ? Number(ohlc[ohlc.length - 1][3]) : NaN;
    var defs = [
      { key: "MA5", label: "短线", color: "#ffd54f", type: "实线" },
      { key: "MA10", label: "短中", color: "#42a5f5", type: "虚线" },
      { key: "MA20", label: "中线", color: "#ce7bea", type: "点线" },
      { key: "MA60", label: "趋势", color: "#34d399", type: "实线" }
    ];
    var cards = defs.map(function (d) {
      var arr = inds[d.key] || [];
      var value = arr.length ? Number(arr[arr.length - 1]) : NaN;
      var prev = arr.length > 1 ? Number(arr[arr.length - 2]) : NaN;
      if (!isFinite(value)) return "";
      var arrow = !isFinite(prev) ? "→" : (value > prev ? "↑" : (value < prev ? "↓" : "→"));
      var pos = isFinite(lastClose) ? (lastClose >= value ? "价在线上" : "价在线下") : "";
      return '<div style="display:flex;align-items:center;gap:6px;padding:4px 9px;border:1px solid ' +
        d.color + '55;border-radius:5px;background:' + d.color + '10;font-size:12px;">' +
        '<span style="width:24px;border-top:3px ' + (d.type === "点线" ? "dotted" : (d.type === "虚线" ? "dashed" : "solid")) +
        " " + d.color + ';"></span><b style="color:' + d.color + ';">' + d.key + " " + d.label + "</b>" +
        '<span style="color:#d8dee6;">' + n2(value, 3) + " " + arrow + "</span>" +
        '<span style="color:' + (pos === "价在线上" ? UP : DOWN) + ';">' + pos + "</span></div>";
    }).filter(Boolean);
    box.style.display = cards.length ? "flex" : "none";
    box.innerHTML = cards.join("");
  }

  // ---------- 数据加载 ----------

  function selectedIndicatorParam() {
    var keys = IND_DEFS.filter(function (d) { return state.selected[d.key]; })
      .map(function (d) { return d.key; });
    return keys.join(",");
  }

  async function loadStock(code) {
    if (!code) return;
    var codeChanged = state.code !== code;
    state.code = code;
    var seq = ++state.loadSeq;
    var root = state.root;
    var chartBox = root.querySelector("#stk-chart");
    var titleEl = root.querySelector("#stk-title");
    disposeCharts(["mainChart", "vpChart"]); // 择时图与代码绑定，仅换标的时重置
    if (codeChanged) {
      resetTiming();
      rtStop();          // v6：切换股票自动关闭实时模式并清 interval
      resetLivePanels(); // v6：换股重置 基本面速览 / 官方技术指标 状态
    loadFundamental({ full: true }); // 默认展示完整分类；折叠组避免90项信息同时铺满
    }
    chartBox.innerHTML = loadingHTML("加载 " + code + " 行情…");
    titleEl.innerHTML = esc(code);
    var sigBox = root.querySelector("#stk-signal");
    if (sigBox) sigBox.innerHTML = loadingHTML("信号计算中…");
    var wshfCard = root.querySelector("#stk-wshf-card"); // v7：加载期间先隐藏，响应到达再渲染
    if (wshfCard) wshfCard.style.display = "none";
    var bbiCard = root.querySelector("#stk-bbi-main-card");
    if (bbiCard) bbiCard.style.display = "none";

    var kline = null, analysis = null, klineErr = null, trades = null, signal = null, wshfRep = null, bbiRep = null;
    // 交易日志买卖点（v2 第18节）：并行请求，失败静默忽略（不影响K线渲染）
    var tradesPromise = Q.api("/journal/trades?code=" + encodeURIComponent(code))
      .then(function (r) { return Array.isArray(r) ? r : null; })
      .catch(function () { return null; });
    // 今日信号（v3 第22节）：并行请求，失败静默降级（卡片显示"信号计算失败"）
    var signalPromise = Q.api("/signals/" + encodeURIComponent(code) + "?lookback=250")
      .then(function (r) { return (r && r.verdict !== undefined) ? r : null; })
      .catch(function () { return null; });
    // 王绍涵形态（v7 §46）：并行请求，失败/无数据 → 卡片静默隐藏
    var wshfPromise = Q.api("/wshf/" + encodeURIComponent(code) + "?lookback=500")
      .then(function (r) { return (r && r.stage !== undefined) ? r : null; })
      .catch(function () { return null; });
    var bbiPromise = Q.api("/bbi-main/" + encodeURIComponent(code) + "?lookback=500")
      .then(function (r) { return (r && r.latest_signal_name) ? r : null; })
      .catch(function () { return null; });
    try {
      kline = await Q.api("/kline/" + encodeURIComponent(code) +
        "?adjust=" + encodeURIComponent(state.adjust) +
        "&limit=500&indicators=" + encodeURIComponent(selectedIndicatorParam()));
    } catch (e) {
      klineErr = e;
    }
    try {
      analysis = await Q.api("/analysis/" + encodeURIComponent(code) +
        "?lookback=250&adjust=" + encodeURIComponent(state.adjust)); // 与K线复权模式一致，保证缺口/压力位价位对齐
    } catch (e) {
      analysis = null;
      if (!klineErr) Q.toast("分析数据加载失败：" + e.message, "error");
    }
    trades = await tradesPromise; // 已在上方并行发起，失败已兜底为 null
    signal = await signalPromise; // 失败已兜底为 null（信号卡片降级显示）
    wshfRep = await wshfPromise;  // 失败已兜底为 null（王绍涵卡片静默隐藏）
    bbiRep = await bbiPromise;
    if (seq !== state.loadSeq || !root.isConnected) return; // 已被更新的请求取代

    if (klineErr) {
      Q.toast("行情加载失败：" + klineErr.message, "error");
      chartBox.innerHTML = emptyHTML("行情加载失败：" + klineErr.message);
      renderSide(null);
      renderSignal(signal);
      renderWshf(wshfRep);
      renderBbiMain(bbiRep);
      return;
    }
    if (!kline || !kline.dates || !kline.dates.length) {
      renderMaReadout(null);
      chartBox.innerHTML = emptyHTML("该标的暂无K线数据（可能尚未拉取）");
      renderSide(analysis);
      renderSignal(signal);
      renderWshf(wshfRep);
      renderBbiMain(bbiRep);
      return;
    }

    // 标题：名称 代码 + 最新收盘涨跌幅
    var t = esc(kline.name || "") + " <span style='color:#8b98a8;'>" + esc(kline.code || code) + "</span>";
    var oh = kline.ohlc;
    if (oh.length >= 2) {
      var last = oh[oh.length - 1][3], prev = oh[oh.length - 2][3];
      if (prev) t += " &nbsp;<b>" + n2(last) + "</b> " + Q.fmt.pct(last / prev - 1);
    } else if (oh.length === 1) {
      t += " &nbsp;<b>" + n2(oh[0][3]) + "</b>";
    }
    titleEl.innerHTML = t;
    renderMaReadout(kline);

    chartBox.innerHTML = "";
    state.lastData = { kline: kline, analysis: analysis, trades: trades, signal: signal, wshf: wshfRep, bbi: bbiRep };
    state.mainChart = Q.chart(chartBox, buildOption(kline, analysis, trades, signal, wshfRep, bbiRep));
    renderSide(analysis);
    renderSignal(signal);
    renderWshf(wshfRep);
    renderBbiMain(bbiRep);
  }

  // ---------- 搜索下拉 ----------

  function setupSearch(root) {
    var input = root.querySelector("#stk-search");
    var dd = root.querySelector("#stk-dropdown");

    function hide() { dd.style.display = "none"; }
    function show() { dd.style.display = "block"; }

    var doSearch = Q.debounce(async function () {
      var q = input.value.trim();
      if (!q) { hide(); return; }
      var items;
      try {
        items = await Q.api("/codes?q=" + encodeURIComponent(q) + "&kind=all&limit=20");
      } catch (e) {
        Q.toast("搜索失败：" + e.message, "error");
        return;
      }
      if (input.value.trim() !== q) return; // 输入已变化，丢弃过期结果
      if (!items || !items.length) {
        dd.innerHTML = '<div style="padding:8px 10px;color:#8b98a8;font-size:12px;">无匹配结果</div>';
        show();
        return;
      }
      dd.innerHTML = items.map(function (it) {
        return '<div class="stk-dd-item" data-code="' + esc(it.code) + '" ' +
          'style="padding:6px 10px;cursor:pointer;font-size:13px;display:flex;justify-content:space-between;gap:8px;">' +
          "<span>" + esc(it.code) + " " + esc(it.name || "") + "</span>" +
          '<span style="color:#8b98a8;">' + esc(it.type || "") + "</span></div>";
      }).join("");
      dd.querySelectorAll(".stk-dd-item").forEach(function (item) {
        item.addEventListener("mouseenter", function () { item.style.background = "#243040"; });
        item.addEventListener("mouseleave", function () { item.style.background = ""; });
        // mousedown 先于 input 的 blur 触发，保证点击可用
        item.addEventListener("mousedown", function (ev) {
          ev.preventDefault();
          hide();
          input.value = item.dataset.code;
          loadStock(item.dataset.code);
        });
      });
      show();
    }, 300); // 契约要求 debounce 300ms

    input.addEventListener("input", doSearch);
    input.addEventListener("focus", function () { if (dd.innerHTML) show(); });
    input.addEventListener("blur", function () { setTimeout(hide, 150); });
    input.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") {
        var first = dd.querySelector(".stk-dd-item");
        var code = first ? first.dataset.code : input.value.trim();
        if (code) { hide(); loadStock(code); }
      }
    });
  }

  // ---------- 挂载 ----------

  function mount(el, params) {
    params = params || {};
    rtStop(); // v6：离开/重进页面时清掉上一实例的实时模式 interval
    state.root = el;
    state.code = null;
    state.loadSeq++;
    disposeCharts();
    // v6：重挂载时重置实时数据面板状态（DOM 已重建，序号作废在途请求）
    state.fundSeq++;
    state.techSeq++;
    state.fundFull = false;
    state.techExpanded = false;
    state.techLoaded = false;
    state.liveKlineBusy = false;

    var indBoxes = IND_DEFS.map(function (d) {
      var checked = state.selected[d.key] ? "checked" : "";
      return '<label style="display:flex;align-items:center;gap:4px;font-size:13px;cursor:pointer;">' +
        '<input type="checkbox" class="stk-ind" value="' + d.key + '" ' + checked + "> " + d.label + "</label>";
    }).join("");

    el.appendChild(Q.el(
      '<div class="stock-page">' +
        '<div class="card" style="display:flex;flex-wrap:wrap;gap:14px;align-items:center;padding:10px 14px;margin-bottom:12px;">' +
          '<div style="position:relative;">' +
            '<input id="stk-search" placeholder="代码 / 名称 / 拼音首字母" autocomplete="off" style="width:240px;">' +
            '<div id="stk-dropdown" style="display:none;position:absolute;top:100%;left:0;right:0;z-index:100;' +
              'max-height:320px;overflow:auto;background:#1a2129;border:1px solid #2a3340;border-radius:4px;"></div>' +
          "</div>" +
          '<div id="stk-title" style="font-size:15px;"></div>' +
          '<span id="stk-rt-badge" style="display:none;font-size:12px;color:#e8c46b;border:1px solid #3a4656;border-radius:3px;padding:1px 8px;white-space:nowrap;"></span>' +
          '<div style="display:flex;gap:10px;align-items:center;font-size:13px;">' +
            '<label style="cursor:pointer;"><input type="radio" name="stk-adjust" value="qfq" checked> 前复权</label>' +
            '<label style="cursor:pointer;"><input type="radio" name="stk-adjust" value="none"> 不复权</label>' +
          "</div>" +
          '<div style="display:flex;gap:10px;flex-wrap:wrap;">' + indBoxes + "</div>" +
          '<label style="display:flex;align-items:center;gap:4px;font-size:13px;cursor:pointer;">' +
            '<input type="checkbox" id="stk-sig-toggle" ' + (state.showSignals ? "checked" : "") + "> 信号标记</label>" +
          '<span style="display:flex;gap:6px;align-items:center;">' +
            '<button id="stk-live-refresh" disabled title="检查实时通道状态…" style="font-size:12px;">⟳ 更新最新</button>' +
            '<button id="stk-rt-toggle" disabled title="检查实时通道状态…" style="font-size:12px;">实时模式</button>' +
          "</span>" +
        "</div>" +
        '<div style="display:flex;gap:12px;align-items:flex-start;flex-wrap:wrap;">' +
          '<div style="flex:1 1 620px;min-width:0;display:flex;flex-direction:column;gap:12px;">' +
            '<div class="card" style="padding:8px;">' +
              '<div id="stk-ma-readout" style="display:none;flex-wrap:wrap;gap:6px;padding:2px 4px 8px;"></div>' +
              '<div id="stk-chart" style="height:640px;">' + emptyHTML("请在上方搜索并选择标的") + "</div>" +
            "</div>" +
            '<div class="card" style="padding:12px 14px;">' +
              '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">' +
                '<h3 style="margin:0;font-size:15px;">基本面速览</h3>' +
                '<span style="display:flex;align-items:center;gap:6px;">' +
                  '<span id="stk-fund-date" style="font-size:11px;color:#5a6675;"></span>' +
                  '<button id="stk-fund-refresh" title="强制刷新；实时不可用时显示具体原因" style="font-size:12px;padding:3px 10px;">刷新</button>' +
                "</span>" +
              "</div>" +
              '<div id="stk-fund">' + emptyHTML("请先选择标的") + "</div>" +
            "</div>" +
            '<div class="card" style="padding:12px 14px;">' +
              '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">' +
                '<h3 style="margin:0;font-size:15px;">AI战法顾问</h3>' +
                '<button id="stk-ai-btn" class="btn-primary" style="font-size:12px;padding:4px 12px;">生成完整分析</button>' +
              "</div>" +
              '<div id="stk-ai-messages" style="min-height:180px;max-height:420px;overflow:auto;' +
                'font-size:13px;line-height:1.7;padding:8px;border:1px solid #263140;border-radius:5px;">' +
                emptyHTML("可以直接提问，系统会自动附带当前股票的K线、代码和基本面信息") + "</div>" +
              '<div style="display:flex;gap:8px;margin-top:8px;align-items:flex-end;">' +
                '<textarea id="stk-ai-input" rows="3" placeholder="例如：这个位置适合追吗？止损应该放在哪里？" ' +
                  'style="flex:1;resize:vertical;min-height:58px;"></textarea>' +
                '<button id="stk-ai-send" class="btn-primary" style="height:34px;min-width:72px;">发送</button>' +
              "</div>" +
              '<div class="dim" style="font-size:11px;margin-top:5px;">每次对话自动附带当前个股复权K线、股票代码、形态与基本面快照。</div>' +
            "</div>" +
            '<div class="card" style="padding:10px 12px;">' +
              '<div id="stk-tech-head" style="display:flex;align-items:center;gap:8px;cursor:pointer;user-select:none;">' +
                '<span id="stk-tech-arrow" style="font-size:12px;color:#8b98a8;">▸</span>' +
                '<h3 style="margin:0;font-size:14px;">官方技术指标(56项)</h3>' +
                '<span id="stk-tech-asof" style="font-size:11px;color:#5a6675;"></span>' +
              "</div>" +
              '<div id="stk-tech-body" style="display:none;margin-top:8px;"></div>' +
            "</div>" +
            '<div class="card" style="padding:10px 12px;">' +
              '<h3 style="margin:0 0 8px;font-size:14px;">个股择时回测</h3>' +
              '<div id="stk-tm-form" style="display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end;font-size:12px;color:#8b98a8;">' +
                '<label style="display:flex;flex-direction:column;gap:2px;">策略<select id="stk-tm-strategy" style="min-width:130px;"></select></label>' +
                '<span id="stk-tm-params" style="display:flex;gap:10px;flex-wrap:wrap;"></span>' +
                '<label style="display:flex;flex-direction:column;gap:2px;">开始<input id="stk-tm-start" value="20220101" placeholder="YYYYMMDD" style="width:92px;"></label>' +
                '<label style="display:flex;flex-direction:column;gap:2px;">结束<input id="stk-tm-end" placeholder="至今" style="width:92px;"></label>' +
                '<label style="display:flex;flex-direction:column;gap:2px;">成本bps<input id="stk-tm-cost" type="number" step="any" min="0" required value="15" style="width:80px;"></label>' +
                '<label style="display:flex;flex-direction:column;gap:2px;">滑点bps<input id="stk-tm-slip" type="number" step="any" min="0" required value="10" style="width:80px;"></label>' +
                '<button id="stk-tm-run">运行</button>' +
                '<button id="stk-tm-validate" class="btn-primary" disabled>稳健性验证</button>' +
              "</div>" +
              '<div id="stk-tm-windows" class="form-row" style="margin:10px 0 0;">' +
                '<span class="dim">验证窗口（交易日）</span>' +
                '<label>训练 <input name="train_days" type="number" min="60" max="10000" value="504" required style="width:88px;"></label>' +
                '<label>测试 <input name="test_days" type="number" min="20" max="2500" value="126" required style="width:80px;"></label>' +
                '<label>留出 <input name="holdout_days" type="number" min="20" max="2500" value="252" required style="width:80px;"></label>' +
              "</div>" +
              '<div class="dim" style="font-size:12px;margin-top:6px;">稳健性验证默认不看留出期。普通回测覆盖整个所选区间，可能提前看到留出结果。历史不足可清空开始日期。</div>' +
              '<div id="stk-tm-validation" aria-live="polite" style="margin-top:10px;font-size:12px;line-height:1.8;"></div>' +
              '<div id="stk-tm-result" style="margin-top:10px;">' + emptyHTML("选择策略参数后点击「运行」") + "</div>" +
            "</div>" +
          "</div>" +
          '<div style="width:300px;flex:0 0 300px;display:flex;flex-direction:column;gap:12px;">' +
            '<div class="card" style="padding:10px 12px;"><h3 style="margin:0 0 6px;font-size:14px;">今日信号</h3><div id="stk-signal">' + emptyHTML("请先选择标的") + "</div></div>" +
            '<div class="card" id="stk-wshf-card" style="padding:10px 12px;display:none;"><h3 style="margin:0 0 6px;font-size:14px;">王绍涵形态</h3><div id="stk-wshf"></div></div>' +
            '<div class="card" id="stk-bbi-main-card" style="padding:10px 12px;display:none;"><h3 style="margin:0 0 6px;font-size:14px;">BBI主图策略</h3><div id="stk-bbi-main"></div></div>' +
            '<div class="card" style="padding:10px 12px;"><h3 style="margin:0 0 6px;font-size:14px;">支撑 / 压力</h3><div id="stk-levels">' + emptyHTML("") + "</div></div>" +
            '<div class="card" style="padding:10px 12px;"><h3 style="margin:0 0 6px;font-size:14px;">缺口</h3><div id="stk-gaps">' + emptyHTML("") + "</div></div>" +
            '<div class="card" style="padding:10px 12px;"><h3 style="margin:0 0 6px;font-size:14px;">量价密集区</h3><div id="stk-vp" style="height:230px;">' + emptyHTML("") + "</div></div>" +
          "</div>" +
        "</div>" +
      "</div>"
    ));

    setupSearch(el);
    bindResize(el);
    setupTiming(el); // 异步加载策略列表并渲染动态参数表单（失败静默降级）

    // ---- v6：实时数据整合 事件绑定 ----
    setupLiveStatus(el); // 异步探测实时通道 →「⟳更新最新」「实时模式」按钮可用性
    el.querySelector("#stk-live-refresh").addEventListener("click", function () { refreshLiveKline(el); });
    el.querySelector("#stk-rt-toggle").addEventListener("click", function () { rtToggle(el); });
    el.querySelector("#stk-fund-refresh").addEventListener("click", function () {
      if (!state.code) { Q.toast("请先选择标的", "info"); return; }
      loadFundamental({ full: state.fundFull, force: true });
    });
    el.querySelector("#stk-tech-head").addEventListener("click", function () {
      state.techExpanded = !state.techExpanded;
      el.querySelector("#stk-tech-arrow").textContent = state.techExpanded ? "▾" : "▸";
      var body = el.querySelector("#stk-tech-body");
      body.style.display = state.techExpanded ? "" : "none";
      if (state.techExpanded && !state.techLoaded) loadTechnical(el); // 懒加载：首次展开才请求
    });

    // AI战法顾问：连续对话；后端每次自动补充当前股票代码、K线与基本面上下文。
    function renderAiMessages() {
      var box = el.querySelector("#stk-ai-messages");
      if (!box) return;
      if (!state.aiHistory.length) {
        box.innerHTML = emptyHTML("可以直接提问，系统会自动附带当前股票的K线、代码和基本面信息");
        return;
      }
      box.innerHTML = state.aiHistory.map(function (item) {
        var user = item.role === "user";
        return '<div style="display:flex;justify-content:' + (user ? "flex-end" : "flex-start") +
          ';margin:7px 0;"><div style="max-width:88%;padding:7px 10px;border-radius:7px;' +
          "word-break:break-word;background:" +
          (user ? "#17456f;color:#e8f3ff;" : "#1a222d;color:#d8dee6;border:1px solid #2a3543;") +
          '"' + (user ? ' class="ai-user-message">' : ' class="ai-markdown">') +
          (user ? esc(item.content) : renderMarkdown(item.content)) + "</div></div>";
      }).join("");
      box.scrollTop = box.scrollHeight;
    }

    async function askAi(question) {
      if (!state.code) { Q.toast("请先选择标的", "info"); return; }
      if (state.aiBusy) return;
      var code = state.code;
      var text = String(question || "").trim();
      var shownQuestion = text || "请生成完整的战法分析与买卖点";
      var prior = state.aiHistory.slice(-8);
      state.aiHistory.push({ role: "user", content: shownQuestion });
      renderAiMessages();
      state.aiBusy = true;
      aiBtn.disabled = true;
      aiSend.disabled = true;
      aiBtn.textContent = "分析中…";
      try {
        var r = await Q.api("/ai/advise", {
          method: "POST",
          body: {
            type: "stock",
            code: code,
            message: text || null,
            history: prior
          }
        });
        if (!el.isConnected || state.code !== code) return;
        if (r && r.ok && r.text) {
          state.aiHistory.push({ role: "assistant", content: r.text });
        } else {
          state.aiHistory.push({
            role: "assistant",
            content: "分析失败：" + ((r && r.reason) || "未知原因")
          });
        }
      } catch (e) {
        if (el.isConnected && state.code === code) {
          state.aiHistory.push({
            role: "assistant",
            content: "请求失败：" + ((e && e.message) || e)
          });
        }
      } finally {
        state.aiBusy = false;
        aiBtn.disabled = false;
        aiSend.disabled = false;
        aiBtn.textContent = "生成完整分析";
        renderAiMessages();
      }
    }

    var aiBtn = el.querySelector("#stk-ai-btn");
    var aiSend = el.querySelector("#stk-ai-send");
    var aiInput = el.querySelector("#stk-ai-input");
    aiBtn.addEventListener("click", function () { askAi(""); });
    aiSend.addEventListener("click", function () {
      var value = aiInput.value;
      if (!value.trim()) return;
      aiInput.value = "";
      askAi(value);
    });
    aiInput.addEventListener("keydown", function (event) {
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        aiSend.click();
      }
    });

    // 信号B/S标记开关：用缓存数据就地重绘主图，不重新请求
    var sigToggle = el.querySelector("#stk-sig-toggle");
    sigToggle.addEventListener("change", function () {
      state.showSignals = sigToggle.checked;
      if (state.mainChart && state.lastData) {
        var d = state.lastData;
        state.mainChart.setOption(buildOption(d.kline, d.analysis, d.trades, d.signal, d.wshf, d.bbi), true);
      }
    });

    // 复权切换 → 重新加载
    el.querySelectorAll('input[name="stk-adjust"]').forEach(function (r) {
      r.checked = r.value === state.adjust;
      r.addEventListener("change", function () {
        if (r.checked) {
          state.adjust = r.value;
          if (state.code) loadStock(state.code);
        }
      });
    });

    // 指标勾选：震荡指标互斥（副图一次只显示一个）
    el.querySelectorAll(".stk-ind").forEach(function (cb) {
      cb.addEventListener("change", function () {
        var def = IND_DEFS.filter(function (d) { return d.key === cb.value; })[0];
        if (cb.checked && def && def.osc) {
          IND_DEFS.forEach(function (d) {
            if (d.osc && d.key !== def.key) {
              state.selected[d.key] = false;
              var other = el.querySelector('.stk-ind[value="' + d.key + '"]');
              if (other) other.checked = false;
            }
          });
        }
        state.selected[cb.value] = cb.checked;
        if (state.code) loadStock(state.code);
      });
    });

    // URL 参数 code= 直接加载
    if (params.code) {
      el.querySelector("#stk-search").value = params.code;
      loadStock(params.code);
    }
  }

  Q.pages.stock = { title: "个股分析", mount: mount };
})();

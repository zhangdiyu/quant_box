/* =========================================================
   common.js — window.Q 全局工具集
   契约：ARCHITECTURE.md 第9节。其他页面 js 直接调用这些接口，
   接口签名/行为不得更改。
   ========================================================= */
(function () {
  'use strict';

  // ---------- ECharts 深色主题（专业交易终端配色） ----------
  const AXIS_LINE = '#1e2937';   // 轴线色（同 --border）
  const AXIS_TEXT = '#7c8ba1';   // 轴文字色
  const SPLIT_LINE = '#1b2430';  // 分隔线色（虚线）

  const axisCommon = {
    axisLine: { show: true, lineStyle: { color: AXIS_LINE } },
    axisTick: { show: false },
    axisLabel: { color: AXIS_TEXT, fontSize: 11 },
    splitLine: { show: true, lineStyle: { color: SPLIT_LINE, type: 'dashed' } },
    splitArea: { show: false }
  };

  const DARK_THEME = {
    color: ['#4c9aff', '#8b7cf6', '#35b47e', '#e8a838', '#e2504c',
            '#38bdf0', '#f472b6', '#a3e635'],
    backgroundColor: 'rgba(0,0,0,0)',            // 透明背景
    textStyle: { color: AXIS_TEXT },
    title: { textStyle: { color: '#e2e8f0', fontSize: 14 }, subtextStyle: { color: AXIS_TEXT } },
    legend: { textStyle: { color: '#94a3b8', fontSize: 12 }, inactiveColor: '#465366' },
    tooltip: {
      backgroundColor: 'rgba(16,22,31,0.96)',    // 深色 tooltip
      borderColor: '#2a3646',
      borderWidth: 1,
      borderRadius: 8,
      padding: [8, 12],
      textStyle: { color: '#e2e8f0', fontSize: 12 },
      extraCssText: 'box-shadow:0 8px 24px rgba(0,0,0,0.55);border-radius:8px;',
      axisPointer: {
        lineStyle: { color: '#33415380' },
        crossStyle: { color: '#33415380' },
        label: { backgroundColor: '#18202c', color: '#e2e8f0', borderColor: '#2a3646', borderWidth: 1 }
      }
    },
    categoryAxis: Object.assign({}, axisCommon, { splitLine: { show: false } }),
    valueAxis: axisCommon,
    timeAxis: axisCommon,
    logAxis: axisCommon,
    // A股约定：涨=红 跌=绿
    candlestick: {
      itemStyle: {
        color: '#e2504c', color0: '#35b47e',
        borderColor: '#e2504c', borderColor0: '#35b47e'
      }
    },
    line: { symbolSize: 0, smooth: false },
    dataZoom: {
      backgroundColor: 'rgba(0,0,0,0)',
      dataBackgroundColor: 'rgba(76,154,255,0.15)',
      fillerColor: 'rgba(76,154,255,0.12)',
      handleColor: '#4c9aff',
      borderColor: AXIS_LINE,
      textStyle: { color: AXIS_TEXT }
    }
  };

  if (window.echarts) {
    echarts.registerTheme('qdark', DARK_THEME);
  }

  // 所有活跃 echarts 实例（用于 window resize 时统一 resize）
  const _charts = new Set();

  // 清理已脱离文档的实例（路由切换/重渲染后调用；resize 时也会自动清理）
  function pruneCharts() {
    _charts.forEach(function (c) {
      try {
        const dom = c.getDom && c.getDom();
        if (!dom || !dom.isConnected || (c.isDisposed && c.isDisposed())) {
          if (!(c.isDisposed && c.isDisposed())) c.dispose();
          _charts.delete(c);
        }
      } catch (e) {
        _charts.delete(c);
      }
    });
  }

  // ---------- window.Q ----------
  const Q = {

    /**
     * Q.api(path, opts) —— fetch('/api'+path) 封装
     * 自动 JSON；opts.body 为对象时自动 stringify + Content-Type；
     * 非 2xx 或返回体含 error 字段时 throw Error(msg)。
     */
    api: async function (path, opts) {
      opts = opts || {};
      const init = {
        method: opts.method || (opts.body !== undefined ? 'POST' : 'GET'),
        headers: Object.assign({}, opts.headers || {})
      };
      if (opts.body !== undefined) {
        init.body = (typeof opts.body === 'string') ? opts.body : JSON.stringify(opts.body);
        if (!init.headers['Content-Type']) init.headers['Content-Type'] = 'application/json';
      }
      let res;
      try {
        res = await fetch('/api' + path, init);
      } catch (e) {
        throw new Error('网络请求失败: ' + (e && e.message ? e.message : e));
      }
      let data = null;
      try { data = await res.json(); } catch (e) { /* 非JSON响应 */ }
      if (!res.ok) {
        const msg = (data && (data.error || data.detail))
          ? String(data.error || data.detail)
          : ('HTTP ' + res.status + ' ' + (res.statusText || ''));
        throw new Error(msg);
      }
      if (data && typeof data === 'object' && !Array.isArray(data) && data.error) {
        throw new Error(String(data.error));
      }
      return data;
    },

    /** Q.el(html) —— 模板字符串转 DOM（返回第一个元素节点） */
    el: function (html) {
      const t = document.createElement('template');
      t.innerHTML = String(html).trim();
      return t.content.firstElementChild;
    },

    /** 格式化工具 */
    fmt: {
      /**
       * pct(v, d=2) —— 小数收益率 → 带色 span 字符串
       * 0.0123 → '<span class="up">+1.23%</span>'（A股：涨红 up / 跌绿 down）
       */
      pct: function (v, d) {
        if (d === undefined) d = 2;
        if (v === null || v === undefined || isNaN(v) || !isFinite(v)) {
          return '<span class="dim">-</span>';
        }
        const cls = Q.fmt.signColor(v);
        const s = (v > 0 ? '+' : '') + (v * 100).toFixed(d) + '%';
        return '<span class="' + cls + '">' + s + '</span>';
      },

      /** num(v, d=2) —— 数字，千分位分隔 */
      num: function (v, d) {
        if (d === undefined) d = 2;
        if (v === null || v === undefined || isNaN(v) || !isFinite(v)) return '-';
        const s = Number(v).toFixed(d);
        const parts = s.split('.');
        parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ',');
        return parts.join('.');
      },

      /** amt(v) —— 金额（元）自动换算为 万/亿 */
      amt: function (v) {
        if (v === null || v === undefined || isNaN(v) || !isFinite(v)) return '-';
        const sign = v < 0 ? '-' : '';
        const a = Math.abs(v);
        if (a >= 1e12) return sign + (a / 1e12).toFixed(2) + '万亿';
        if (a >= 1e8) return sign + (a / 1e8).toFixed(2) + '亿';
        if (a >= 1e4) return sign + (a / 1e4).toFixed(2) + '万';
        return sign + a.toFixed(2);
      },

      /** signColor(v) —— "up" | "down" | ""（A股：正=up红 负=down绿） */
      signColor: function (v) {
        if (v === null || v === undefined || isNaN(v)) return '';
        if (v > 0) return 'up';
        if (v < 0) return 'down';
        return '';
      }
    },

    /**
     * Q.chart(dom, option) —— 初始化/复用 ECharts 实例（qdark 深色主题），
     * 应用默认 grid/tooltip 后 setOption，window resize 自动 resize。
     */
    chart: function (dom, option) {
      if (!window.echarts) {
        Q.toast('ECharts 未加载（/static/vendor/echarts.min.js）', 'error');
        return null;
      }
      pruneCharts();
      let inst = echarts.getInstanceByDom(dom);
      if (!inst) {
        inst = echarts.init(dom, 'qdark');
      }
      _charts.add(inst);
      const opt = Object.assign({}, option || {});
      // 合理的默认边距与 tooltip（调用方传入则不覆盖）
      if (opt.grid === undefined) {
        opt.grid = { left: 56, right: 20, top: 32, bottom: 28 };
      }
      if (opt.tooltip === undefined) {
        opt.tooltip = { trigger: 'axis' };
      }
      inst.setOption(opt, true);
      return inst;
    },

    /** Q.debounce(fn, ms) */
    debounce: function (fn, ms) {
      let timer = null;
      return function () {
        const self = this, args = arguments;
        clearTimeout(timer);
        timer = setTimeout(function () { fn.apply(self, args); }, ms);
      };
    },

    /** 页面注册表：各页面 js 写入 Q.pages.xxx = {title, mount(el, params)} */
    pages: {},

    /** Q.navigate(hash) —— 切换页面，如 '#/stock?code=600519' */
    navigate: function (hash) {
      hash = String(hash || '#/overview');
      if (hash[0] !== '#') hash = '#' + hash;
      if (location.hash === hash) {
        // hash 相同也强制重渲染
        window.dispatchEvent(new HashChangeEvent('hashchange'));
      } else {
        location.hash = hash;
      }
    },

    /** Q.toast(msg, type) —— 右上角提示，type: info|success|warn|error */
    toast: function (msg, type) {
      type = type || 'info';
      let box = document.getElementById('q-toasts');
      if (!box) {
        box = document.createElement('div');
        box.id = 'q-toasts';
        document.body.appendChild(box);
      }
      const t = document.createElement('div');
      t.className = 'toast toast-' + type;
      t.textContent = String(msg);
      box.appendChild(t);
      setTimeout(function () {
        t.classList.add('hide');
        setTimeout(function () { t.remove(); }, 400);
      }, 3600);
      // 最多同时保留6条
      while (box.children.length > 6) box.firstElementChild.remove();
    },

    /** 内部：清理脱离文档的图表实例（路由切换时由 index.html 调用） */
    _pruneCharts: pruneCharts
  };

  // window resize → 统一 resize 所有活跃图表
  window.addEventListener('resize', Q.debounce(function () {
    pruneCharts();
    _charts.forEach(function (c) {
      try { c.resize(); } catch (e) { /* 忽略 */ }
    });
  }, 150));

  window.Q = Q;
})();

/* =========================================================
   datamgmt.js — 数据管理页
   数据源：GET /api/data/status、POST /api/data/update、
           GET /api/data/update/log、POST /api/data/rebuild-panel、
           GET /api/data/rebuild-panel/status
   契约：ARCHITECTURE.md 第9节
   ========================================================= */
(function () {
  'use strict';

  const PY_CMD = '"C:\\Users\\Admin\\scoop\\apps\\python\\current\\python.exe" scripts/pull_industry_data.py';
  // 计划任务安装命令（一行 powershell，用户手动运行）
  const SCHEDULE_CMD = 'powershell -ExecutionPolicy Bypass -File F:\\quant\\scripts\\setup_schedule.ps1';
  // 流水线步骤 key → 中文名
  const PIPE_STEP_LABELS = {
    update_daily: '行情更新', build_panel: '重建Panel', screener: '信号扫描',
    review: '每日复盘', quality: '质量巡检', notify: '推送摘要'
  };
  // 质量报告中视为"异常项"的字段名模式（命中且非空时标红）
  const QUALITY_ANOMALY_RE = /anomal|worst|jump|issue|error|abnormal|zero|missing/i;

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function statCard(label, valueHtml, sub) {
    return '<div class="stat-card">' +
      '<div class="stat-label">' + esc(label) + '</div>' +
      '<div class="stat-value">' + valueHtml + '</div>' +
      (sub ? '<div class="stat-sub">' + sub + '</div>' : '') +
      '</div>';
  }

  /**
   * 通用轮询：每 intervalMs 调一次 tick()；tick 返回 true 表示停止。
   * root 脱离文档（用户切页）时自动停止。
   */
  function poll(root, tick, intervalMs) {
    const timer = setInterval(async function () {
      if (!root.isConnected) { clearInterval(timer); return; }
      let stop = false;
      try {
        stop = await tick();
      } catch (e) {
        stop = true;
        Q.toast('轮询失败: ' + ((e && e.message) || e), 'error');
      }
      if (stop) clearInterval(timer);
    }, intervalMs);
    return timer;
  }

  // 轮询句柄（防止重复渲染时开出多个并行轮询）
  let updateTimer = null;
  let rebuildTimer = null;
  let pipelineTimer = null;

  // ---------- 数据更新：日志轮询（2s，running=false 停止） ----------
  function startUpdatePolling(root) {
    if (updateTimer) { clearInterval(updateTimer); updateTimer = null; }
    const btn = root.querySelector('#dm-btn-update');
    const logPre = root.querySelector('#dm-update-log');
    const hint = root.querySelector('#dm-update-hint');
    if (btn) { btn.disabled = true; btn.textContent = '更新进行中…'; }
    if (logPre) logPre.style.display = 'block';
    if (hint) hint.textContent = '正在更新，每2秒刷新日志…';

    updateTimer = poll(root, async function () {
      const r = await Q.api('/data/update/log?lines=100');
      if (logPre && r && Array.isArray(r.lines)) {
        logPre.textContent = r.lines.join('\n') || '(暂无日志输出)';
        logPre.scrollTop = logPre.scrollHeight;
      }
      if (r && r.running === false) {
        Q.toast('数据更新已结束', 'success');
        if (hint) hint.textContent = '更新已结束。';
        refresh(root);   // 重新拉取状态（会重建按钮状态）
        return true;     // 停止轮询
      }
      return false;
    }, 2000);
  }

  // ---------- 重建Panel：状态轮询（2s，running=false 停止） ----------
  function startRebuildPolling(root) {
    if (rebuildTimer) { clearInterval(rebuildTimer); rebuildTimer = null; }
    const btn = root.querySelector('#dm-btn-rebuild');
    const stat = root.querySelector('#dm-rebuild-status');
    if (btn) { btn.disabled = true; btn.textContent = '重建进行中…'; }
    if (stat) stat.innerHTML = '<span class="warn">Panel 重建中，请稍候…</span>';

    rebuildTimer = poll(root, async function () {
      const r = await Q.api('/data/rebuild-panel/status');
      if (r && r.running === false) {
        if (r.last_error) {
          if (stat) stat.innerHTML = '<span class="up">重建失败: ' + esc(r.last_error) + '</span>';
          Q.toast('Panel 重建失败: ' + r.last_error, 'error');
          if (btn) { btn.disabled = false; btn.textContent = '重建Panel'; }
          return true;
        }
        const m = r.meta;
        if (stat) {
          stat.innerHTML = m
            ? '<span class="down">重建完成</span> <span class="dim">构建于 ' +
              esc(m.built_at || '-') + '，共 ' + (m.n_codes == null ? '-' : m.n_codes) + ' 只标的</span>'
            : '<span class="dim">重建结束（未读到 meta）</span>';
        }
        Q.toast('Panel 重建完成', 'success');
        refresh(root);
        return true;
      }
      return false;
    }, 2000);
  }

  // ---------- 自动化流水线卡片（GET /api/pipeline/status + POST /api/pipeline/run） ----------
  function startPipelinePolling(root) {
    if (pipelineTimer) { clearInterval(pipelineTimer); pipelineTimer = null; }
    pipelineTimer = poll(root, async function () {
      const r = await Q.api('/pipeline/status');
      if (!root.isConnected) return true;
      renderPipeline(root, r || {}, true);
      if (r && r.running === false) {
        const ok = !!(r.status && r.status.ok);
        Q.toast(ok ? '流水线运行结束' : '流水线结束（部分步骤失败）', ok ? 'success' : 'warn');
        loadQuality(root);  // 流水线可能刷新了质量报告
        return true;        // 停止轮询
      }
      return false;
    }, 3000);
  }

  function renderPipeline(root, r, fromPoll) {
    const box = root.querySelector('#dm-pipeline-body');
    if (!box) return;
    const running = !!(r && r.running);
    const st = (r && r.status) || null;

    let html = '<div class="form-row">' +
      '<button class="btn-primary" id="dm-btn-pipeline"' + (running ? ' disabled' : '') + '>' +
      (running ? '流水线运行中…' : '立即运行') + '</button>' +
      '<span class="dim">' +
      (running ? '正在运行，每3秒刷新状态…'
               : '更新→重建Panel→扫描→复盘→质量→推送，串行执行') +
      '</span></div>';

    if (st) {
      html += '<div class="dim" style="margin:6px 0 4px">上次运行：' + esc(st.last_run || '-') + ' · 整体 ' +
        (st.ok ? '<span class="badge badge-ok">成功</span>'
               : '<span class="badge badge-warn">有失败</span>') + '</div>';
      if (Array.isArray(st.steps) && st.steps.length) {
        html += '<table class="tbl"><thead><tr><th>步骤</th><th>结果</th><th>耗时</th><th>说明</th></tr></thead><tbody>';
        st.steps.forEach(function (s) {
          html += '<tr><td>' + esc(PIPE_STEP_LABELS[s.name] || s.name) + '</td>' +
            '<td>' + (s.ok ? '<span class="down">✓</span>' : '<span class="up">✗</span>') + '</td>' +
            '<td>' + (s.seconds == null ? '-' : esc(String(s.seconds)) + 's') + '</td>' +
            '<td class="dim">' + esc(s.msg || '') + '</td></tr>';
        });
        html += '</tbody></table>';
      }
    } else {
      html += '<div class="dim">尚未运行过流水线（可点击「立即运行」或安装计划任务）</div>';
    }

    html += '<div class="dim" style="margin-top:8px">计划任务安装（周一至五 17:00 自动运行，手动执行一次）：<br/>' +
      '<code>' + esc(SCHEDULE_CMD) + '</code></div>';

    box.innerHTML = html;

    const btn = box.querySelector('#dm-btn-pipeline');
    btn.addEventListener('click', async function () {
      btn.disabled = true;
      try {
        const res = await Q.api('/pipeline/run', { method: 'POST', body: {} });
        if (!res || !res.started) {
          Q.toast('流水线未启动: ' + ((res && res.reason) || '未知原因'), 'warn');
          btn.disabled = false;
          return;
        }
        Q.toast('流水线已启动', 'success');
        btn.textContent = '流水线运行中…';
        startPipelinePolling(root);
      } catch (e) {
        Q.toast('启动流水线失败: ' + ((e && e.message) || e), 'error');
        btn.disabled = false;
      }
    });

    // 服务器报告正在运行 → 接管轮询（轮询tick自身触发的重渲染不再重启计时器）
    if (running && !fromPoll) startPipelinePolling(root);
  }

  async function loadPipeline(root) {
    const box = root.querySelector('#dm-pipeline-body');
    if (!box) return;
    try {
      const r = await Q.api('/pipeline/status');
      if (!root.isConnected) return;
      renderPipeline(root, r || {}, false);
    } catch (e) {
      if (box) box.innerHTML = '<div class="up">流水线状态加载失败: ' + esc((e && e.message) || e) + '</div>';
    }
  }

  // ---------- 数据质量卡片（GET /api/quality/report，404=模块未就绪占位） ----------
  function renderQuality(box, rep) {
    if (!rep || typeof rep !== 'object' || Array.isArray(rep) || !Object.keys(rep).length) {
      box.innerHTML = '<div class="dim">质量报告为空</div>';
      return;
    }
    let rows = '';
    Object.keys(rep).forEach(function (k) {
      const v = rep[k];
      let valHtml;
      let bad = false;
      if (Array.isArray(v)) {
        bad = QUALITY_ANOMALY_RE.test(k) && v.length > 0;
        valHtml = esc(String(v.length)) + ' 项';
      } else if (v && typeof v === 'object') {
        valHtml = '<span class="dim">' + esc(JSON.stringify(v).slice(0, 160)) + '</span>';
      } else {
        bad = QUALITY_ANOMALY_RE.test(k) && typeof v === 'number' && v > 0;
        valHtml = esc(v == null ? '-' : String(v));
      }
      rows += '<tr><td class="dim">' + esc(k) + '</td><td>' +
        (bad ? '<span class="up">' + valHtml + '</span>' : valHtml) + '</td></tr>';
    });
    box.innerHTML = '<table class="tbl"><tbody>' + rows + '</tbody></table>' +
      '<details style="margin-top:8px"><summary class="dim">完整报告 JSON</summary>' +
      '<pre class="log">' + esc(JSON.stringify(rep, null, 2)) + '</pre></details>';
  }

  async function loadQuality(root) {
    const box = root.querySelector('#dm-quality-body');
    if (!box) return;
    box.innerHTML = '<div class="dim">加载质量报告…</div>';
    let res;
    try {
      // 直接 fetch：需要区分 404（质量模块未就绪）与其他错误
      res = await fetch('/api/quality/report');
    } catch (e) {
      if (root.isConnected) {
        box.innerHTML = '<div class="up">质量报告加载失败: ' + esc((e && e.message) || e) + '</div>';
      }
      return;
    }
    if (!root.isConnected) return;
    if (res.status === 404) {
      box.innerHTML = '<div class="dim">质量模块未就绪（/api/quality/report 暂不可用，部署 qsys/quality.py 后自动生效）</div>';
      return;
    }
    let data = null;
    try { data = await res.json(); } catch (e) { /* 非JSON */ }
    if (!res.ok || (data && data.error)) {
      const msg = (data && (data.error || data.detail)) || ('HTTP ' + res.status);
      box.innerHTML = '<div class="up">质量报告加载失败: ' + esc(String(msg)) + '</div>';
      return;
    }
    renderQuality(box, data);
  }

  // ---------- AI模型配置卡片（GET/POST /api/ai/config、POST /api/ai/test） ----------
  async function loadAiConfig(root) {
    const box = root.querySelector('#dm-ai-body');
    if (!box) return;
    let cfg;
    try {
      cfg = await Q.api('/ai/config');
    } catch (e) {
      if (root.isConnected) {
        box.innerHTML = '<div class="up">AI配置加载失败: ' + esc((e && e.message) || e) + '</div>';
      }
      return;
    }
    if (!root.isConnected) return;
    cfg = cfg || {};
    const keyPlaceholder = cfg.api_key
      ? ('已保存 ' + cfg.api_key + '（留空提交=不修改）')
      : '未配置，请粘贴 API Key';
    box.innerHTML =
      '<div class="form-row" style="flex-wrap:wrap;gap:8px">' +
      '<label>接口地址 <input type="text" id="dm-ai-url" style="width:270px" value="' +
      esc(cfg.base_url || '') + '" placeholder="https://api.openai.com/v1"></label>' +
      '<label>模型 <input type="text" id="dm-ai-model" style="width:150px" value="' +
      esc(cfg.model || '') + '" placeholder="gpt-4o-mini"></label>' +
      '<label>API Key <input type="password" id="dm-ai-key" style="width:230px" ' +
      'placeholder="' + esc(keyPlaceholder) + '"></label>' +
      '</div>' +
      '<div class="form-row">' +
      '<button class="btn-primary" id="dm-ai-save">保存</button>' +
      '<button class="btn" id="dm-ai-test">测试连接</button>' +
      '<span id="dm-ai-status" class="dim"></span>' +
      '</div>' +
      '<div class="dim" style="font-size:12px;margin-top:6px;line-height:1.6">' +
      '兼容任何 OpenAI 格式 API：OpenAI / DeepSeek / Moonshot / 本地 Ollama 等，' +
      '填对应 base_url（如 https://api.deepseek.com/v1）与模型名即可。' +
      'API Key 仅保存在本地 data/ 目录，不入 git。</div>';

    const status = box.querySelector('#dm-ai-status');
    const btnSave = box.querySelector('#dm-ai-save');
    const btnTest = box.querySelector('#dm-ai-test');

    btnSave.addEventListener('click', async function () {
      btnSave.disabled = true;
      const body = {
        base_url: box.querySelector('#dm-ai-url').value.trim(),
        model: box.querySelector('#dm-ai-model').value.trim()
      };
      const key = box.querySelector('#dm-ai-key').value.trim();
      if (key) body.api_key = key;   // 留空=不修改 key
      try {
        await Q.api('/ai/config', { method: 'POST', body: body });
        Q.toast('AI配置已保存', 'success');
        loadAiConfig(root);          // 重新拉取（刷新掩码显示）
      } catch (e) {
        Q.toast('保存失败: ' + ((e && e.message) || e), 'error');
        btnSave.disabled = false;
      }
    });

    btnTest.addEventListener('click', async function () {
      btnTest.disabled = true;
      if (status) { status.className = 'dim'; status.textContent = '测试中…'; }
      let r = null, err = null;
      try {
        r = await Q.api('/ai/test', { method: 'POST', body: {} });
      } catch (e) {
        err = (e && e.message) ? e.message : String(e);
      }
      btnTest.disabled = false;
      if (!status) return;
      if (err) {
        status.className = 'up';
        status.textContent = '测试失败: ' + err;
      } else if (r && r.ok) {
        status.className = 'down';
        status.textContent = '连接成功（' + (r.model || '') + '）：' +
          String(r.text || 'OK').slice(0, 40);
      } else {
        status.className = 'up';
        status.textContent = '测试失败: ' + ((r && r.reason) || '未知错误');
      }
    });
  }

  // ---------- 主渲染 ----------
  function render(root, st) {
    const panel = st.panel;
    const pullRunning = !!st.pull_running;
    const updateRunning = !!st.update_running;

    let html = '<div class="page-head"><h2>数据管理</h2>' +
      '<button class="btn-sm" id="dm-btn-refresh">刷新状态</button></div>';

    // 全量拉取进行中横幅
    if (pullRunning) {
      html += '<div class="banner banner-warn">全量数据拉取进行中（pull_full_market_data.py），' +
        '数据可能不完整，且「更新数据」在拉取结束前不可用。</div>';
    }

    // 数据概况卡片
    html += '<div class="stat-row">' +
      statCard('K线文件', String(st.kline_files == null ? '-' : st.kline_files)) +
      statCard('资产负债表', String(st.balance_files == null ? '-' : st.balance_files)) +
      statCard('利润表', String(st.income_files == null ? '-' : st.income_files)) +
      statCard('现金流量表', String(st.cashflow_files == null ? '-' : st.cashflow_files)) +
      statCard('Panel 宽表',
        panel ? '<span class="down">已构建</span>' : '<span class="warn">未构建</span>',
        panel
          ? esc((panel.built_at || '-')) + '<br/>' + (panel.n_codes == null ? '-' : panel.n_codes) +
            ' 只 · ' + esc(panel.start || '?') + ' ~ ' + esc(panel.end || '?')
          : '请点击下方「重建Panel」')
      +
      statCard('行业成分数据',
        st.industry_ready ? '<span class="badge badge-ok">已就绪</span>'
                          : '<span class="badge badge-warn">未就绪</span>') +
      '</div>';

    // 行业数据未就绪提示
    if (!st.industry_ready) {
      html += '<div class="banner banner-info">行业成分数据未就绪，「板块强势」页将按代码前缀板块聚合。' +
        '待全量拉取结束后（同账号并发登录会互踢），在项目根目录运行：<br/>' +
        '<code>' + esc(PY_CMD) + '</code></div>';
    }

    // 操作区：更新数据 + 重建Panel
    html += '<div class="grid-2">';

    html += '<div class="card"><div class="card-title">增量更新数据</div>' +
      '<div class="form-row">' +
      '<label><input type="checkbox" id="dm-chk-fin"' + '> 包含财务数据</label>' +
      '<button class="btn-primary" id="dm-btn-update"' +
      ((pullRunning || updateRunning) ? ' disabled' : '') + '>' +
      (updateRunning ? '更新进行中…' : '更新数据') + '</button>' +
      '<span class="dim" id="dm-update-hint">' +
      (pullRunning ? '全量拉取进行中，暂不可更新'
                   : (updateRunning ? '检测到更新进程正在运行' : '调用 scripts/update_daily.py 增量拉取')) +
      '</span></div>' +
      '<pre class="log" id="dm-update-log" style="display:none"></pre>' +
      '</div>';

    html += '<div class="card"><div class="card-title">重建 Panel 宽表</div>' +
      '<div class="form-row">' +
      '<button class="btn-primary" id="dm-btn-rebuild">重建Panel</button>' +
      '<span id="dm-rebuild-status" class="dim">将 kline 逐股文件重建为宽表缓存（后台执行）</span>' +
      '</div></div>';

    html += '</div>';

    // 自动化流水线 + 数据质量卡片（异步填充，失败不影响本页其余部分）
    html += '<div class="grid-2">';
    html += '<div class="card"><div class="card-title">自动化流水线 <span class="sub">daily_pipeline.py</span></div>' +
      '<div id="dm-pipeline-body"><div class="dim">加载流水线状态…</div></div></div>';
    html += '<div class="card"><div class="card-title">数据质量 <span class="sub">/api/quality/report</span></div>' +
      '<div id="dm-quality-body"><div class="dim">加载质量报告…</div></div></div>';
    html += '</div>';

    // AI模型配置卡片（异步填充，独立降级）
    html += '<div class="card"><div class="card-title">AI模型配置 ' +
      '<span class="sub">OpenAI 兼容 API · 供「AI战法点评」调用</span></div>' +
      '<div id="dm-ai-body"><div class="dim">加载AI配置…</div></div></div>';

    // 最近更新状态（state.json）
    html += '<div class="grid-2">';
    html += '<div class="card"><div class="card-title">最近更新状态 <span class="sub">data/state.json</span></div>' +
      (st.last_update
        ? '<pre class="log">' + esc(JSON.stringify(st.last_update, null, 2)) + '</pre>'
        : '<div class="dim">暂无更新记录</div>') +
      '</div>';

    // 全量拉取日志尾部
    html += '<div class="card"><div class="card-title">全量拉取日志 <span class="sub">pull_full.log 尾部</span></div>' +
      ((st.log_tail && st.log_tail.length)
        ? '<pre class="log">' + esc(st.log_tail.join('\n')) + '</pre>'
        : '<div class="dim">暂无日志</div>') +
      '</div>';
    html += '</div>';

    root.innerHTML = html;

    // ---- 事件绑定 ----
    root.querySelector('#dm-btn-refresh').addEventListener('click', function () {
      refresh(root);
    });

    // 更新数据按钮
    const btnUpdate = root.querySelector('#dm-btn-update');
    btnUpdate.addEventListener('click', async function () {
      btnUpdate.disabled = true;
      const withFin = !!root.querySelector('#dm-chk-fin').checked;
      try {
        const r = await Q.api('/data/update', { method: 'POST', body: { with_financials: withFin } });
        if (!r || !r.started) {
          Q.toast('更新未启动: ' + ((r && r.reason) || '未知原因'), 'warn');
          btnUpdate.disabled = false;
          return;
        }
        Q.toast('数据更新已启动', 'success');
        startUpdatePolling(root);
      } catch (e) {
        Q.toast('启动更新失败: ' + ((e && e.message) || e), 'error');
        btnUpdate.disabled = false;
      }
    });

    // 重建Panel按钮（disabled 状态防双击）
    const btnRebuild = root.querySelector('#dm-btn-rebuild');
    btnRebuild.addEventListener('click', async function () {
      btnRebuild.disabled = true;
      try {
        const r = await Q.api('/data/rebuild-panel', { method: 'POST', body: {} });
        if (!r || !r.started) {
          Q.toast('Panel 重建未启动（可能已在进行中）', 'warn');
          startRebuildPolling(root); // 已在进行中则跟踪其状态
          return;
        }
        Q.toast('Panel 重建已启动', 'success');
        startRebuildPolling(root);
      } catch (e) {
        Q.toast('启动重建失败: ' + ((e && e.message) || e), 'error');
        btnRebuild.disabled = false;
      }
    });

    // 服务器报告更新进程已在运行 → 自动接管轮询
    if (updateRunning && !pullRunning) {
      startUpdatePolling(root);
    }

    // 检查 Panel 重建是否已在后台进行（容错：失败忽略）
    Q.api('/data/rebuild-panel/status').then(function (r) {
      if (root.isConnected && r && r.running) startRebuildPolling(root);
    }).catch(function () { /* 忽略 */ });

    // 自动化流水线 + 数据质量 + AI配置卡片（独立加载，互不影响）
    loadPipeline(root);
    loadQuality(root);
    loadAiConfig(root);
  }

  async function refresh(root) {
    let st;
    try {
      st = await Q.api('/data/status');
    } catch (e) {
      const msg = (e && e.message) ? e.message : String(e);
      Q.toast('数据状态加载失败: ' + msg, 'error');
      if (root.isConnected) {
        root.innerHTML = '<div class="page-head"><h2>数据管理</h2></div>' +
          '<div class="error-block">加载失败: ' + esc(msg) + '</div>';
      }
      return;
    }
    if (!root.isConnected) return;
    render(root, st || {});
  }

  function mount(el, params) {
    el.innerHTML = '<div class="loading"><div class="spinner"></div><span>加载数据状态…</span></div>';
    refresh(el);
  }

  Q.pages.data = { title: '数据管理', mount: mount };
})();

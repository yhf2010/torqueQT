/* 统一 K 线浮层组件（以策略回测与分析-策略选股结果页为基准）
   依赖：echarts、/static/kline_chart.js（KlineChart.render）
   用法：
     KlineModal.open({ code, name, nav: { prevDisabled, nextDisabled, onPrev, onNext },
                       dataUrl, lineApi });
     KlineModal.close();
     KlineModal.currentCode();
   nav 由页面按自身列表顺序计算（首尾循环）；点上一只/下一只时回调页面重新 open。
   dataUrl：K 线数据接口（默认 /api/kline?code=xxx），ETF 场景传 /api/etf_kline?code=xxx；
   lineApi：压力/支撑/趋势线存取接口（默认 /api/stock_sr_levels），ETF 场景传 /api/etf_line_levels。 */
(function () {
  'use strict';

  // 【+ 压力】/【+ 支撑】按钮态：图上存在该类型的线时按钮框变黄，线全部删除后恢复原色
  function syncSrButtons(chart) {
    var btns = document.querySelectorAll('.kline-modal-card [data-sr-add]');
    for (var i = 0; i < btns.length; i++) {
      var kind = btns[i].getAttribute('data-sr-add');
      var on = !!(chart && chart.__srCount && chart.__srCount(kind) > 0);
      btns[i].style.borderColor = on ? '#eab308' : '';
      btns[i].style.color = on ? '#eab308' : '';
    }
  }

  var MODAL_HTML =
    '<div class="kline-modal" id="klineModal">' +
    '  <div class="kline-modal-mask" data-close-kline></div>' +
    '  <button class="kline-nav kline-nav-prev" type="button" id="klinePrevBtn" title="上一只" aria-label="上一只"></button>' +
    '  <button class="kline-nav kline-nav-next" type="button" id="klineNextBtn" title="下一只" aria-label="下一只"></button>' +
    '  <div class="kline-modal-card">' +
    '    <div class="kline-modal-head">' +
    '      <span class="kline-modal-title" id="klineModalTitle">K线</span>' +
    '      <div class="kline-modal-actions">' +
    '        <button class="kline-modal-sr kline-idx-btn" type="button" data-index-overlay="szzs" title="叠加上证指数 MA5">上证指数MA5</button>' +
    '        <button class="kline-modal-sr kline-idx-btn" type="button" data-index-overlay="kc50" title="叠加科创50 MA5">科创50MA5</button>' +
    '        <button class="kline-modal-sr kline-idx-btn" type="button" data-index-overlay="zzqz" title="叠加中证全指 MA5">中证全指MA5</button>' +
    '        <button class="kline-modal-sr kline-idx-btn" type="button" data-index-overlay="cyb" title="叠加创业板指数 MA5">创业板MA5</button>' +
    '        <button class="kline-modal-sr kline-idx-btn" type="button" data-ma-compare="1" title="叠加任意股票的 MA5 / MA30（粉色线）">均线对比</button>' +
    '        <button class="kline-modal-sr kline-idx-btn" type="button" data-boll-toggle="1" title="布林线（20,2），开启后隐藏均线与压力/支撑/趋势线">BOLL</button>' +
    '        <button class="kline-modal-sr kline-idx-btn active" type="button" data-strategy-toggle="1" title="显示/隐藏策略命中标识">策略命中</button>' +
    '        <button class="kline-modal-sr" type="button" id="addToPoolBtn" title="加入我的股票池">+我的股票池</button>' +
    '        <button class="kline-modal-sr" type="button" id="monitorAlertBtn" title="设置监控预警">+监控</button>' +
    '        <button class="kline-modal-sr" type="button" data-sr-add="res" title="新增压力线">+ 压力</button>' +
    '        <button class="kline-modal-sr" type="button" data-sr-add="sup" title="新增支撑线">+ 支撑</button>' +
    '        <button class="kline-modal-sr" type="button" data-trend-add="1" title="新增趋势线">+趋势</button>' +
    '        <button class="kline-modal-sr" type="button" data-forecast-add="1" title="预测未来走势画线">画预测线</button>' +
    '        <button class="kline-modal-sr" type="button" data-slope-tool="1" title="均线斜率测量">测斜率</button>' +
    '        <button class="kline-modal-sr kline-idx-btn" type="button" data-zhongshu-toggle="1" title="显示/隐藏 MA5 连续5日振幅≤1.5% 且相邻日波动≤0.5% 的中枢区域">+中枢框</button>' +
    '        <button class="kline-modal-fs" type="button" title="全屏">⛶</button>' +
    '        <button class="kline-modal-close" type="button" data-close-kline title="关闭">×</button>' +
    '      </div>' +
    '    </div>' +
    '    <div class="kline-modal-body" id="klineModalBody"></div>' +
    '  </div>' +
    '</div>';

  var modal = null, body = null, titleEl = null, prevBtn = null, nextBtn = null, fsBtn = null;
  var state = { code: null, name: '', date: '', nav: null, srLoaded: false,
                industries: [], holderTags: [], dataUrl: '', lineApi: '/api/stock_sr_levels',
                wave: null };
  var bound = false;

  function q(sel) { return modal ? modal.querySelector(sel) : null; }

  function ensureDom() {
    if (modal) return;
    modal = document.getElementById('klineModal');
    if (!modal) {
      var wrap = document.createElement('div');
      wrap.innerHTML = MODAL_HTML;
      modal = wrap.firstElementChild;
      document.body.appendChild(modal);
    }
    body = document.getElementById('klineModalBody');
    titleEl = document.getElementById('klineModalTitle');
    prevBtn = document.getElementById('klinePrevBtn');
    nextBtn = document.getElementById('klineNextBtn');
    fsBtn = q('.kline-modal-fs');
    bind();
  }

  // 关闭浮层：把当前压力/支撑线保存到数据库（失败仅 console 警告）
  function saveSrLevels() {
    var chart = body && body._echart;
    var code = state.code;
    // srLoaded=false 说明数据库里的旧线没读到，此时保存会误清空，直接跳过
    if (!chart || !code || !state.srLoaded) return;
    try {
      var opt = chart.getOption();
      var data = (opt.series && opt.series[0] && opt.series[0].markLine &&
                  opt.series[0].markLine.data) || [];
      var resistance = [], support = [];
      data.forEach(function (d) {
        var v = d && d.yAxis;
        if (Array.isArray(v)) v = v[1];
        if (typeof v !== 'number' || !isFinite(v)) return;
        var color = (d.lineStyle && d.lineStyle.color) || '';
        if (color === '#e11d48') resistance.push(+v.toFixed(2));
        else if (color === '#2f81f7') support.push(+v.toFixed(2));
      });
      // 即使两条线都被删光也要保存空数组，否则下次打开被删的线会重新出现
      var trendLines = (typeof chart.__trendLines === 'function') ? chart.__trendLines() : [];
      var forecastLines = (typeof chart.__forecastLines === 'function') ? chart.__forecastLines() : [];
      fetch(state.lineApi, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: code, resistance: resistance, support: support,
                               trend_lines: trendLines, forecast_lines: forecastLines })
      }).then(function (r) { if (!r.ok) console.warn('[sr-levels] 保存失败 HTTP ' + r.status); })
        .catch(function (err) { console.warn('[sr-levels] 保存失败', err); });
    } catch (err) {
      console.warn('[sr-levels] 保存失败', err);
    }
  }

  // 浮层标题：名称 + 代码；有行业时鼠标悬浮展示半透明行业卡片（统一由 KlineChart 组件渲染）
  function renderTitle(name, code) {
    if (!titleEl) return;
    if (window.KlineChart && KlineChart.renderTitle) {
      KlineChart.renderTitle(titleEl, name, code, state.industries, state.holderTags);
    } else {
      titleEl.textContent = (name ? name + ' ' : '') + code;
    }
  }

  function applyNav(nav) {
    state.nav = nav || {};
    if (prevBtn) prevBtn.disabled = !!state.nav.prevDisabled;
    if (nextBtn) nextBtn.disabled = !!state.nav.nextDisabled;
  }

  function close() {
    if (!modal) return;
    // BOLL 模式下压力/支撑线被临时隐藏（markLine.data 为空），关闭前先恢复，
    // 避免把空线条误写回数据库导致已保存的线被清空
    var chart = body && body._echart;
    if (chart && chart.__bollOn && chart.__setBoll) chart.__setBoll(false);
    saveSrLevels();
    var card = q('.kline-modal-card');
    if (card) card.classList.remove('is-full');
    if (fsBtn) { fsBtn.textContent = '⛶'; fsBtn.title = '全屏'; }
    if (prevBtn) prevBtn.style.display = '';
    if (nextBtn) nextBtn.style.display = '';
    exitFull();
    if (body) {
      if (body._echart) { try { body._echart.dispose(); } catch (e) {} body._echart = null; }
      if (body._resizeHandler) {
        window.removeEventListener('resize', body._resizeHandler);
        body._resizeHandler = null;
      }
      body.innerHTML = '';
    }
    modal.style.display = 'none';
    state.code = null;
    state.name = '';
    state.industries = [];
    state.holderTags = [];
    state.date = '';
    state.nav = null;
    state.srLoaded = false;
    state.wave = null;
    state.dataUrl = '';
    state.lineApi = '/api/stock_sr_levels';
    var bollBtn = q('[data-boll-toggle]');
    if (bollBtn) bollBtn.classList.remove('active');
    applyMaCompareBtnState(false);
    hideTradeCard();
  }

  // ---- 叠加指数 MA5 ----
  var INDEX_DEFS = {
    szzs: { label: '上证指数MA5', color: '#f59e0b' },
    kc50: { label: '科创50MA5', color: '#22d3ee' },
    zzqz: { label: '中证全指MA5', color: '#f472b6' },
    cyb: { label: '创业板MA5', color: '#a3e635' }
  };
  var activeIndexes = {};      // 当前开启的指数 key
  var indexCache = {};         // key -> {dates, ma5}
  function markIndexButtons() {
    if (!modal) return;
    modal.querySelectorAll('[data-index-overlay]').forEach(function (b) {
      var on = !!activeIndexes[b.getAttribute('data-index-overlay')];
      b.classList.toggle('active', on);
      // 已展示该指数 MA5 时黄框高亮，再次点击取消后还原
      b.style.borderColor = on ? '#eab308' : '';
      b.style.color = on ? '#eab308' : '';
    });
  }
  async function applyIndex(key) {
    var def = INDEX_DEFS[key];
    var inst = body && body._echart;
    if (!def || !inst || !inst.__setIndexOverlay) return;
    var data = indexCache[key];
    if (!data) {
      try {
        var d = await fetch('/api/index_ma5?key=' + encodeURIComponent(key)).then(function (r) { return r.json(); });
        if (!d || !d.ok) return;
        data = d;
        indexCache[key] = data;
      } catch (e) { return; }
    }
    inst = body && body._echart;
    if (!inst || !activeIndexes[key]) return;
    inst.__setIndexOverlay(key, { label: def.label, color: def.color,
                                  dates: data.dates, ma5: data.ma5 });
  }
  function toggleIndex(key) {
    var inst = body && body._echart;
    if (!inst || !inst.__setIndexOverlay) return;
    if (activeIndexes[key]) {
      delete activeIndexes[key];
      inst.__setIndexOverlay(key, null);
    } else {
      activeIndexes[key] = true;
      applyIndex(key);
    }
    markIndexButtons();
  }
  function reapplyIndexes() {
    Object.keys(activeIndexes).forEach(function (k) { applyIndex(k); });
    markIndexButtons();
  }

  // ---- 策略浪形叠加：仅 2浪日线 / 波浪理论 命中的股票，红色浪形折线 ----
  function waveOptsValid(w) {
    return !!(w && /2浪日线|波浪理论/.test(w.strategy || ''));
  }
  async function applyWave(code) {
    var w = state.wave, inst = body && body._echart;
    if (!inst || !inst.__setWaveOverlay) return;
    if (!waveOptsValid(w)) { inst.__setWaveOverlay(null); return; }
    try {
      var url = '/api/wave_pattern?code=' + encodeURIComponent(code) +
                '&strategy=' + encodeURIComponent(w.strategy || '') +
                '&end=' + encodeURIComponent(w.date || '');
      var d = await fetch(url).then(function (r) { return r.json(); });
      if (state.code !== code) return;
      inst = body && body._echart;
      if (inst && inst.__setWaveOverlay) inst.__setWaveOverlay((d && d.points) || []);
    } catch (e) { /* 浪形取数失败不影响 K 线 */ }
  }

  async function load(code, name) {
    try {
      var url = state.dataUrl || ('/api/kline?code=' + encodeURIComponent(code));
      var d = await fetch(url).then(function (r) { return r.json(); });
      if (state.code !== code) return;
      if (d.error) {
        // 用 textContent 写入后端错误信息，避免拼接进 innerHTML（code 回显可能含特殊字符）
        var tip = document.createElement('div');
        tip.className = 'kline-loading';
        tip.textContent = d.error;
        body.innerHTML = '';
        body.appendChild(tip);
        return;
      }
      var klines = (d.klines || []).slice(-400);
      state.date = klines.length ? klines[klines.length - 1].date : '';
      // 优先读取数据库保存的压力/支撑位（读取成功才允许关闭时回写，避免误清空）
      var sr = null, srLoaded = false;
      try {
        var r = await fetch(state.lineApi + '?code=' + encodeURIComponent(code));
        if (r.ok) { sr = await r.json(); srLoaded = true; }
      } catch (e) { srLoaded = false; }
      if (state.code !== code) return;
      state.srLoaded = srLoaded;
      // 行业板块（从 /api/kline 返回，可能多个）+ 股东标签（如“社保持股”）
      state.industries = Array.isArray(d.industries) ? d.industries
        : (d.industry ? [d.industry] : []);
      state.holderTags = Array.isArray(d.holder_tags) ? d.holder_tags : [];
      renderTitle(d.stock_name || name, code);
      // 已在股票池中时按钮初始化为【已加入】
      if (window.AddToPool && AddToPool.refresh) AddToPool.refresh(null, code);
      var vols = (d.vols || []).slice(-400);
      var amounts = (d.amounts || []).slice(-400);
      if (!window.KlineChart) {
        body.innerHTML = '<div class="kline-loading">K线组件未加载</div>';
        return;
      }
      KlineChart.render(body, klines, vols, amounts, d.marks || [], code,
                        d.stock_name || name, sr, d.basic);
      // 点击某日K线：弹出买卖记录卡片
      var inst = body._echart;
      if (inst) {
        // 压力/支撑线增删后同步按钮高亮
        inst.__srChanged = function () { syncSrButtons(inst); };
        syncSrButtons(inst);
        // 均线斜率线：写入数据库中的斜率线（无数据时不显示任何线）
        if (inst.__setSlopeLines) {
          inst.__setSlopeLines((sr && sr.slope_lines) || [],
                               { code: code, lineApi: state.lineApi });
        }
        // 预测线即时保存上下文（仅在成功读取数据库后注入，避免误清空）
        if (srLoaded && inst.__setForecastCtx) {
          inst.__setForecastCtx({ code: code, lineApi: state.lineApi });
        }
        // 点击某日K线：弹出买卖记录卡片。
        // dataZoom 为 inside 型时，按下后有微小位移即被判为拖拽而吞掉 click，
        // 导致"点K线经常没反应"；故叠加 bindKlineTap 轻触检测兜底（见下方）。
        inst.on('click', function (p) {
          if (!p || p.componentType !== 'series' || p.seriesType !== 'candlestick') return;
          var r = (inst.__rows || [])[p.dataIndex];
          if (!r) return;
          openTradeCardDedup(code, d.stock_name || name, inst.__rows || [], p.dataIndex,
                             p.event && p.event.event);
        });
        bindKlineTap(inst, code, d.stock_name || name);
      }
      refreshTradeMarks(code);   // 在K线上标注已有的买(B)/卖(S)记录
      reapplyIndexes();   // 恢复已开启的指数 MA5 叠加
      applyWave(code);    // 策略浪形叠加（2浪日线 / 波浪理论）
      // 浮层已可见，延迟校正图表尺寸
      setTimeout(function () { if (body._echart) body._echart.resize(); }, 30);
    } catch (e) {
      if (state.code === code) body.innerHTML = '<div class="kline-loading">K线数据加载失败: ' + e + '</div>';
    }
  }

  async function open(opts) {
    ensureDom();
    var code = (opts && opts.code) || '';
    if (!code) return;
    var name = opts.name || '';
    // 同一只股票且浮层已打开时不重复加载
    if (modal.style.display === 'flex' && state.code === code) {
      applyNav(opts.nav);
      return;
    }
    close();
    state.industries = [];
    state.holderTags = [];
    renderTitle(name, code);
    body.innerHTML = '<div class="kline-loading">加载K线数据中…</div>';
    modal.style.display = 'flex';
    state.code = code;
    state.name = name;
    state.date = '';
    state.dataUrl = (opts && opts.dataUrl) || '';
    state.lineApi = (opts && opts.lineApi) || '/api/stock_sr_levels';
    state.wave = (opts && opts.wave) || null;
    state.onTradeSaved = (opts && typeof opts.onTradeSaved === 'function') ? opts.onTradeSaved : null;
    if (window.AddToPool) AddToPool.reset();
    applyNav(opts.nav);
    markIndexButtons();
    refreshMonitorBtn();
    var bollBtnEl = q('[data-boll-toggle]');
    if (bollBtnEl) bollBtnEl.classList.remove('active');   // 新图表默认不显示BOLL
    var stgBtnEl = q('[data-strategy-toggle]');
    // 新图表按全局开关状态初始化【策略命中】按钮（默认为显示）
    if (stgBtnEl) {
      var stgOn = !!(window.KlineChart && KlineChart.isStrategyOn && KlineChart.isStrategyOn());
      stgBtnEl.classList.toggle('active', stgOn);
      applyStrategyBtnState(stgBtnEl, stgOn);
    }
    // 新图表默认不展示中枢（实时计算，不记忆状态）
    var zsBtnEl = q('[data-zhongshu-toggle]');
    if (zsBtnEl) zsBtnEl.classList.remove('active');
    await load(code, name);
  }

  // ---- 点击K线：买入/卖出记录浮层 ----
  var tradeCard = null, tradeCtx = null;

  // 打开交易框的去重：稳定点击时 chart.on('click') 与下方轻触兜底可能接连触发，
  // 用时间戳防止短时间内重复打开/重复拉取。
  var _lastTradeOpen = 0;
  function openTradeCardDedup(code, name, rows, index, ev) {
    var now = Date.now();
    if (now - _lastTradeOpen < 250) return;
    _lastTradeOpen = now;
    openTradeCard(code, name, rows, index, ev);
  }

  // 轻触检测兜底：dataZoom(inside) 会把"按下后有微小位移"判为拖拽而吞掉 click，
  // 这里在 zrender 层用 mousedown/mouseup 判断：位移 ≤6px 且时长 ≤800ms 视为点击，
  // 再用 convertFromPixel 反查 K 线索引。稳定点击仍由 chart.on('click') 优先处理，
  // 此处延迟一帧检测去重，避免重复打开；真正的拖拽缩放/画线（位移大）不会触发。
  function bindKlineTap(inst, code, name) {
    if (!inst || typeof inst.getZr !== 'function' ||
        typeof inst.convertFromPixel !== 'function') return;
    var zr = inst.getZr();
    var sx = 0, sy = 0, st = 0, pressing = false;
    zr.on('mousedown', function (e) {
      if (e.which && e.which !== 1) return;
      sx = e.offsetX; sy = e.offsetY; st = Date.now(); pressing = true;
    });
    zr.on('mouseup', function (e) {
      if (!pressing) return;
      pressing = false;
      if (e.which && e.which !== 1) return;
      var dx = e.offsetX - sx, dy = e.offsetY - sy;
      if (dx * dx + dy * dy > 36) return;       // 位移 >6px：视为拖拽缩放/画线
      if (Date.now() - st > 800) return;         // 长按：不当作点击
      var idx;
      try { idx = inst.convertFromPixel({ xAxisIndex: 0 }, e.offsetX); }
      catch (err) { return; }
      if (idx == null || !isFinite(idx)) return;
      idx = Math.round(idx);
      var rows = inst.__rows || [];
      if (idx < 0 || idx >= rows.length || !rows[idx]) return;
      var nativeEv = e.event;
      setTimeout(function () {
        // 给一帧时间让 chart.on('click') 先处理；若它已打开则跳过
        if (Date.now() - _lastTradeOpen > 60) {
          openTradeCardDedup(code, name, rows, idx, nativeEv);
        }
      }, 0);
    });
  }

  function ensureTradeCard() {
    if (tradeCard) return tradeCard;
    var wrap = document.createElement('div');
    wrap.className = 'kt-card';
    wrap.innerHTML =
      '<div class="kt-head"><span class="kt-title" id="ktTitle"></span>' +
      '<button class="kt-close" type="button" id="ktClose" title="关闭">×</button></div>' +
      '<div class="kt-row"><label class="kt-label-wide">交易日</label>' +
      '<div class="kt-step"><button type="button" id="ktPrevDay" title="前一交易日">-</button>' +
      '<span class="kt-date" id="ktSub"></span>' +
      '<button type="button" id="ktNextDay" title="后一交易日">+</button></div></div>' +
      '<div class="kt-row"><label>操作</label>' +
      '<select id="ktType"><option value="买入">买入</option><option value="卖出">卖出</option></select></div>' +
      '<div class="kt-row" id="ktHoldRow" style="display:none"><label>持有</label>' +
      '<span class="kt-hold" id="ktHold">0 股</span>' +
      '<span class="kt-hold-tip">截至所选交易日</span></div>' +
      '<div class="kt-row"><label>数量</label>' +
      '<div class="kt-step"><button type="button" data-step="-1">-</button>' +
      '<input id="ktQty" type="number" min="100" step="100" value="100">' +
      '<button type="button" data-step="1">+</button><span class="kt-unit">股</span></div></div>' +
      '<div class="kt-row"><label>价格</label>' +
      '<input id="ktPrice" type="number" step="0.001">' +
      '<span class="kt-range" id="ktRange"></span></div>' +
      '<div class="kt-actions"><button class="kt-confirm" type="button" id="ktConfirm">确认</button></div>' +
      '<div class="kt-msg" id="ktMsg"></div>' +
      '<div class="kt-list" id="ktList"></div>';
    document.body.appendChild(wrap);
    tradeCard = wrap;
    wrap.querySelector('#ktClose').addEventListener('click', hideTradeCard);
    wrap.querySelector('#ktConfirm').addEventListener('click', submitTrade);
    wrap.querySelector('#ktPrevDay').addEventListener('click', function () { stepTradeDay(-1); });
    wrap.querySelector('#ktNextDay').addEventListener('click', function () { stepTradeDay(1); });
    wrap.querySelector('#ktType').addEventListener('change', updateHoldRow);
    var stepBtns = wrap.querySelectorAll('[data-step]');
    for (var i = 0; i < stepBtns.length; i++) {
      stepBtns[i].addEventListener('click', function () {
        var inp = tradeCard.querySelector('#ktQty');
        var v = parseInt(inp.value, 10) || 0;
        v += Number(this.getAttribute('data-step')) * 100;
        if (v < 100) v = 100;
        inp.value = v;
      });
    }
    // 点击卡片外区域收起
    document.addEventListener('pointerdown', function (ev) {
      if (!tradeCard || tradeCard.style.display !== 'block') return;
      if (tradeCard.contains(ev.target)) return;
      hideTradeCard();
    }, true);
    return wrap;
  }

  function hideTradeCard() {
    if (tradeCard) tradeCard.style.display = 'none';
    tradeCtx = null;
  }

  // 拉取该股票全部买卖记录，在K线上标注 B（买入）/ S（卖出）
  function refreshTradeMarks(code) {
    fetch('/api/stock_trade?code=' + encodeURIComponent(code))
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (state.code !== code) return;
        var inst = body && body._echart;
        if (inst && inst.__setTradeMarks) inst.__setTradeMarks(d.rows || []);
      })
      .catch(function () {});
  }

  function positionTradeCard(card, ev) {
    var x = (ev && ev.clientX) || (window.innerWidth / 2);
    var y = (ev && ev.clientY) || (window.innerHeight / 2);
    card.style.left = '0px';
    card.style.top = '0px';
    var w = card.offsetWidth || 268, h = card.offsetHeight || 260;
    var left = Math.min(x + 14, window.innerWidth - w - 12);
    var top = Math.min(y + 14, window.innerHeight - h - 12);
    card.style.left = Math.max(12, left) + 'px';
    card.style.top = Math.max(12, top) + 'px';
  }

  function loadTradeRecords() {
    if (!tradeCtx || !tradeCard) return;
    var ctx = tradeCtx;
    var listEl = tradeCard.querySelector('#ktList');
    listEl.innerHTML = '<div class="kt-empty">暂无买卖记录</div>';
    fetch('/api/stock_trade?code=' + encodeURIComponent(ctx.code) +
          '&trade_date=' + encodeURIComponent(ctx.date))
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!tradeCtx || tradeCtx.date !== ctx.date || tradeCtx.code !== ctx.code) return;
        var rows = d.rows || [];
        if (!rows.length) return;
        var html = '<div class="kt-list-title">当日买卖记录</div>';
        rows.forEach(function (r) {
          var cls = r.trade_type === '买入' ? 'kt-buy' : 'kt-sell';
          html += '<div class="kt-item"><span class="' + cls + '">' + r.trade_type + '</span>' +
                  '<span>' + r.volume + '股</span><span>@' + Number(r.price).toFixed(2) + '</span></div>';
        });
        listEl.innerHTML = html;
      })
      .catch(function () {});
  }

  // 截至某交易日的持有股数（买入累计 - 卖出累计，含当日）
  function holdingsAt(ctx, date) {
    var d = String(date || '').replace(/-/g, '');
    var n = 0;
    (ctx.allTrades || []).forEach(function (t) {
      var td = String(t.trade_date || '').replace(/-/g, '');
      if (td && td <= d) n += (t.trade_type === '买入' ? 1 : -1) * Number(t.volume || 0);
    });
    return Math.max(0, n);
  }

  // 卖出时展示持有数量，并限制数量输入上限
  function updateHoldRow() {
    if (!tradeCtx || !tradeCard) return;
    var type = tradeCard.querySelector('#ktType').value;
    var isSell = type === '卖出';
    var row = tradeCard.querySelector('#ktHoldRow');
    if (row) row.style.display = isSell ? 'flex' : 'none';
    var hold = holdingsAt(tradeCtx, tradeCtx.date);
    tradeCtx.holding = hold;
    var holdEl = tradeCard.querySelector('#ktHold');
    if (holdEl) holdEl.textContent = hold + ' 股';
    var qtyEl = tradeCard.querySelector('#ktQty');
    if (qtyEl) {
      if (isSell && hold > 0) qtyEl.max = hold;
      else qtyEl.removeAttribute('max');
    }
  }

  // 在卡片内前后切换交易日：价格默认值与可填区间同步改为新交易日的收盘/最高/最低
  function stepTradeDay(delta) {
    if (!tradeCtx) return;
    applyTradeDay(tradeCtx.index + delta);
  }

  function applyTradeDay(idx) {
    var ctx = tradeCtx;
    if (!ctx || !ctx.rows || !ctx.rows.length) return;
    if (idx < 0) idx = 0;
    if (idx > ctx.rows.length - 1) idx = ctx.rows.length - 1;
    var row = ctx.rows[idx];
    if (!row) return;
    ctx.index = idx;
    ctx.date = row.date;
    // ohlc 顺序为 [开, 收, 最低, 最高]
    ctx.low = Number(row.ohlc[2]);
    ctx.high = Number(row.ohlc[3]);
    var card = tradeCard;
    card.querySelector('#ktSub').textContent = row.date;
    var priceEl = card.querySelector('#ktPrice');
    priceEl.value = Number(row.ohlc[1]).toFixed(2);
    priceEl.min = ctx.low;
    priceEl.max = ctx.high;
    card.querySelector('#ktRange').textContent =
      '区间 ' + ctx.low.toFixed(2) + ' ~ ' + ctx.high.toFixed(2);
    card.querySelector('#ktPrevDay').disabled = idx <= 0;
    card.querySelector('#ktNextDay').disabled = idx >= ctx.rows.length - 1;
    var msg = card.querySelector('#ktMsg');
    msg.textContent = '';
    msg.className = 'kt-msg';
    loadTradeRecords();
    updateHoldRow();
  }

  function openTradeCard(code, name, rows, index, ev) {
    var card = ensureTradeCard();
    tradeCtx = { code: code, name: name || '', rows: rows || [], index: index,
                 allTrades: [], holding: 0 };
    card.querySelector('#ktTitle').textContent = (tradeCtx.name ? tradeCtx.name + ' ' : '') + code;
    card.querySelector('#ktQty').value = 100;
    card.querySelector('#ktType').value = '买入';
    // 拉取该股票全部买卖记录，用于计算截至所选交易日的持有数量
    fetch('/api/stock_trade?code=' + encodeURIComponent(code))
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!tradeCtx || tradeCtx.code !== code) return;
        tradeCtx.allTrades = d.rows || [];
        updateHoldRow();
      })
      .catch(function () {});
    card.style.display = 'block';
    applyTradeDay(index);
    positionTradeCard(card, ev);
  }

  function submitTrade() {
    if (!tradeCtx || !tradeCard) return;
    var ctx = tradeCtx;
    var msg = tradeCard.querySelector('#ktMsg');
    var type = tradeCard.querySelector('#ktType').value;
    var qty = parseInt(tradeCard.querySelector('#ktQty').value, 10);
    var price = parseFloat(tradeCard.querySelector('#ktPrice').value);
    function err(t) { msg.textContent = t; }
    if (!qty || qty < 100 || qty % 100 !== 0) { err('数量必须为100股的正整数倍'); return; }
    // 卖出不能超过截至该交易日的持有数量
    if (type === '卖出') {
      var hold = holdingsAt(ctx, ctx.date);
      if (hold <= 0) { err('该交易日无持仓，无法卖出'); return; }
      if (qty > hold) { err('卖出数量不能大于持有数量（当前持有 ' + hold + ' 股）'); return; }
    }
    if (!isFinite(price) || price <= 0) { err('请输入有效价格'); return; }
    if (price < ctx.low - 1e-6 || price > ctx.high + 1e-6) {
      err('价格需在 ' + ctx.low.toFixed(2) + ' ~ ' + ctx.high.toFixed(2) + ' 之间');
      return;
    }
    var btn = tradeCard.querySelector('#ktConfirm');
    btn.disabled = true;
    fetch('/api/stock_trade', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code: ctx.code, stock_name: ctx.name, trade_date: ctx.date,
                             price: price, volume: qty, trade_type: type })
    }).then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        btn.disabled = false;
        if (!res.ok || !res.d.ok) { err((res.d && res.d.error) || '保存失败'); return; }
        hideTradeCard();          // 保存成功后关闭浮层
        refreshTradeMarks(ctx.code);   // 刷新K线上的B/S标记
        if (typeof state.onTradeSaved === 'function') state.onTradeSaved(res.d);
      })
      .catch(function () { btn.disabled = false; err('保存失败，请重试'); });
  }

  // ---- 全屏：整块图表区（含K线、压力/支撑线、趋势线及手柄）等比例缩放 ----
  var baseW = 0, baseH = 0;
  function applyScale() {
    var card = q('.kline-modal-card');
    if (!body || !card || !card.classList.contains('is-full')) return;
    var head = q('.kline-modal-head');
    var hh = head ? head.getBoundingClientRect().height : 0;
    var s = Math.min(window.innerWidth / baseW, (window.innerHeight - hh) / baseH);
    body.style.transform = 'scale(' + s + ')';
  }
  function enterFull(w, h) {
    baseW = w; baseH = h;
    body.style.width = baseW + 'px';
    body.style.height = baseH + 'px';
    body.style.flex = '0 0 auto';
    body.style.margin = 'auto';
    body.style.transformOrigin = 'center center';
    applyScale();
  }
  function exitFull() {
    if (!body) return;
    body.style.transform = '';
    body.style.width = '';
    body.style.height = '';
    body.style.flex = '';
    body.style.margin = '';
    body.style.transformOrigin = '';
  }
  function toggleFull() {
    var card = q('.kline-modal-card');
    if (!card || !body) return;
    var full = !card.classList.contains('is-full');
    if (full) {
      // 先按非全屏时的尺寸锁定基准，再进入全屏按比例放大
      var w = body.clientWidth || 1000;
      var h = body.clientHeight || 600;
      card.classList.add('is-full');
      fsBtn.textContent = '❐';
      fsBtn.title = '退出全屏';
      if (prevBtn) prevBtn.style.display = 'none';
      if (nextBtn) nextBtn.style.display = 'none';
      enterFull(w, h);
    } else {
      exitFull();
      card.classList.remove('is-full');
      fsBtn.textContent = '⛶';
      fsBtn.title = '全屏';
      if (prevBtn) prevBtn.style.display = '';
      if (nextBtn) nextBtn.style.display = '';
    }
  }

  // 确保 MonitorAlert 可用：页面未引入 monitor_alert.js 时按需加载，
  // 使「+监控」成为 K 线浮层组件的通用能力（所有展示股票 K 线的页面均适用）
  var _monitorLoading = false, _monitorCallbacks = [];
  function withMonitorAlert(cb) {
    if (window.MonitorAlert) { cb(); return; }
    _monitorCallbacks.push(cb);
    if (_monitorLoading) return;
    _monitorLoading = true;
    var s = document.createElement('script');
    s.src = '/static/monitor_alert.js';
    s.onload = s.onerror = function () {
      _monitorLoading = false;
      var list = _monitorCallbacks;
      _monitorCallbacks = [];
      list.forEach(function (f) { try { f(); } catch (e) {} });
    };
    document.head.appendChild(s);
  }
  // 【策略命中】按钮态：正在展示命中策略时黄框高亮，取消展示后还原
  function applyStrategyBtnState(btn, on) {
    if (!btn) return;
    btn.style.borderColor = on ? '#eab308' : '';
    btn.style.color = on ? '#eab308' : '';
  }
  // 【均线对比】按钮态：已叠加对比均线时黄框高亮，取消/关闭后还原
  function applyMaCompareBtnState(on) {
    var btn = modal && modal.querySelector('[data-ma-compare]');
    if (!btn) return;
    btn.style.borderColor = on ? '#eab308' : '';
    btn.style.color = on ? '#eab308' : '';
  }
  // 刷新【+监控】按钮：该股票存在生效中的监控规则时，按钮显示黄色边框
  function refreshMonitorBtn() {
    var btn = document.getElementById('monitorAlertBtn');
    if (!btn || !state.code) return;
    var code = state.code;
    fetch('/api/monitor/rules?ts_code=' + encodeURIComponent(code))
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (state.code !== code) return;   // 期间已切换到其他股票则丢弃
        var rules = (d && d.rules) || [];
        var active = rules.some(function (r) { return Number(r.is_valid) === 1; });
        btn.classList.toggle('mon-active', active);
      })
      .catch(function () {});
  }
  function openMonitorAlert() {
    var code = state.code, name = state.name;
    if (!code) return;
    withMonitorAlert(function () {
      if (window.MonitorAlert) {
        MonitorAlert.open({ ts_code: code, stock_name: name, onSaved: refreshMonitorBtn });
      }
    });
  }

  function bind() {
    if (bound) return;
    bound = true;

    // 关闭：点遮罩 / 关闭按钮
    modal.addEventListener('click', function (e) {
      if (e.target.closest('[data-close-kline]')) { close(); return; }
      // 叠加指数 MA5 开关
      var idxBtn = e.target.closest('[data-index-overlay]');
      if (idxBtn) { toggleIndex(idxBtn.getAttribute('data-index-overlay')); return; }
      // 【均线对比】：无对比线时打开卡片；已有对比线时再次点击取消展示
      if (e.target.closest('[data-ma-compare]')) {
        var mcc = body && body._echart;
        if (mcc && window.KlineChart && KlineChart.toggleMaCompare) {
          KlineChart.toggleMaCompare({ host: body, chart: mcc, onChange: applyMaCompareBtnState });
        }
        return;
      }
      // BOLL 布林线开关：开启时隐藏均线与压力/支撑/趋势线，再次点击恢复
      var bollBtn = e.target.closest('[data-boll-toggle]');
      if (bollBtn) {
        var bc = body && body._echart;
        if (bc && bc.__setBoll) {
          bc.__setBoll(!bc.__bollOn);
          bollBtn.classList.toggle('active', !!bc.__bollOn);
        }
        return;
      }
      // 策略命中标识显隐：第一次点击显示，再次点击隐藏，依次切换
      var stgBtn = e.target.closest('[data-strategy-toggle]');
      if (stgBtn) {
        var stc = body && body._echart;
        if (stc && stc.__setStrategyMarks) {
          stc.__setStrategyMarks(!stc.__strategyOn);
          stgBtn.classList.toggle('active', !!stc.__strategyOn);
          applyStrategyBtnState(stgBtn, !!stc.__strategyOn);
        }
        return;
      }
      // 中枢区域显隐：点击展示识别到的中枢，再次点击删除（实时计算，不入库）
      var zsBtn = e.target.closest('[data-zhongshu-toggle]');
      if (zsBtn) {
        var zc = body && body._echart;
        if (zc && zc.__setZhongshu) {
          zc.__setZhongshu(!zc.__zhongshuOn);
          zsBtn.classList.toggle('active', !!zc.__zhongshuOn);
        }
        return;
      }
      var chart = body && body._echart;
      // 顶部「+趋势」：进入趋势线绘制模式（点两次K线成线）
      if (e.target.closest('[data-trend-add]')) {
        if (chart && chart.__trendBegin) chart.__trendBegin();
        return;
      }
      // 顶部「+预测画线」：在K线未来区域生成一条可拖动的预测趋势线
      if (e.target.closest('[data-forecast-add]')) {
        if (chart && chart.__forecastBegin) chart.__forecastBegin();
        return;
      }
      // 顶部「+测斜率」：打开/收起均线斜率测量卡片与角度图（数据库中的斜率线在打开时显示）
      if (e.target.closest('[data-slope-tool]')) {
        if (chart && window.KlineChart && KlineChart.toggleSlopeEditor) {
          KlineChart.toggleSlopeEditor({ host: body, chart: chart,
                                         code: state.code, lineApi: state.lineApi });
        }
        return;
      }
      // 顶部「+ 压力 / + 支撑」
      var addBtn = e.target.closest('[data-sr-add]');
      if (addBtn) {
        if (chart && chart.__srAdd) chart.__srAdd(addBtn.getAttribute('data-sr-add'));
        syncSrButtons(chart);
      }
    });
    document.addEventListener('keydown', function (e) { if (e.key === 'Escape') close(); });

    if (prevBtn) prevBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      if (state.nav && typeof state.nav.onPrev === 'function') state.nav.onPrev();
    });
    if (nextBtn) nextBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      if (state.nav && typeof state.nav.onNext === 'function') state.nav.onNext();
    });

    // 加入我的股票池
    var poolBtn = document.getElementById('addToPoolBtn');
    if (poolBtn) poolBtn.addEventListener('click', function () {
      if (!state.code || !window.AddToPool) return;
      AddToPool.toggle({ ts_code: state.code, stock_name: state.name,
                      trade_date: state.date, button: this });
    });
    // 监控预警（组件通用：脚本按需加载，页面无需单独引入 monitor_alert.js）
    var alertBtn = document.getElementById('monitorAlertBtn');
    if (alertBtn) alertBtn.addEventListener('click', function () {
      openMonitorAlert();
    });

    if (fsBtn) fsBtn.addEventListener('click', toggleFull);
    window.addEventListener('resize', function () {
      var card = q('.kline-modal-card');
      if (card && card.classList.contains('is-full')) applyScale();
    });
  }

  window.KlineModal = {
    open: open,
    close: close,
    currentCode: function () { return state.code; },
    isOpen: function () { return !!modal && modal.style.display === 'flex'; }
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', ensureDom);
  } else {
    ensureDom();
  }
})();

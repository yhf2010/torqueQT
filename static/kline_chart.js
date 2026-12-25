/* 统一 K 线渲染组件（与策略回测与分析-策略选股结果页保持一致）
   用法：KlineChart.render(container, klines, vols, amounts, marks, code, stockName, srLevels, basic) */
(function () {
// 策略命中全局开关：localStorage 记忆，所有 K 线图共用同一状态（默认显示）
var STRATEGY_KEY = 'kline_strategy_on';
function readStrategyOn() {
  try { return localStorage.getItem(STRATEGY_KEY) !== '0'; } catch (e) { return true; }
}
function setupDraggableMarkLines(chart, seriesIdx, initTrends, initForecasts, bollCtx, extremeCtx) {
  if (!chart) return;
  var RES = '#e11d48', SUP = '#2f81f7', TREND = '#a855f7', FORECAST = '#22d3ee';
  var BAND = 28;              // 抓取带高度（像素）
  var dom = chart.getDom();
  var layer = null, items = [], drag = null;
  // 最高/最低点标签：独立覆盖层（BOLL 模式下仍保持可见），标签本身可拖拽
  var extremeLayer = null, extremeEls = {}, extremeDrag = null;
  // 趋势线（斜线段）：[{s:[日期,价格], e:[日期,价格]}]
  var trends = (initTrends || []).filter(function (t) {
    return t && t.s && t.e && t.s.length === 2 && t.e.length === 2;
  }).map(function (t) {
    return { s: [String(t.s[0]), +t.s[1]], e: [String(t.e[0]), +t.e[1]] };
  });
  // 预测线（未来走势）：与趋势线同构，但终点日期可落在未来交易日
  var forecasts = (initForecasts || []).filter(function (t) {
    return t && t.s && t.e && t.s.length === 2 && t.e.length === 2;
  }).map(function (t) {
    return { s: [String(t.s[0]), +t.s[1]], e: [String(t.e[0]), +t.e[1]] };
  });

  function axis() { return chart.getModel().getComponent('yAxis', 0).axis; }
  // 指标行刷新（refreshTitle 定义在 renderInlineChart 内，通过 chart.__refreshTitle 暴露）
  function refreshT() {
    if (typeof chart.__refreshTitle === 'function') chart.__refreshTitle();
  }
  function gridRect() {
    var g = chart.getModel().getComponent('grid', 0);
    return (g && g.coordinateSystem && g.coordinateSystem.getRect) ? g.coordinateSystem.getRect() : null;
  }
  function markData() {
    var s = chart.getOption().series[seriesIdx || 0];
    return (s && s.markLine && s.markLine.data) ? s.markLine.data : null;
  }
  function kindOf(d) {
    var c = (d.lineStyle && d.lineStyle.color) || '';
    return c === RES ? 'res' : (c === SUP ? 'sup' : null);
  }
  function _num(x) {
    if (Object.prototype.toString.call(x) === '[object Array]') x = x[1];
    return (typeof x === 'number' && isFinite(x)) ? x : null;
  }
  // 值 → 屏幕像素（与 markLine 实际渲染位置一致）
  function yOfValue(v) { return _num(chart.convertToPixel({ yAxisIndex: 0 }, v)); }
  // 屏幕像素 → 值
  function pxToVal(py) { return _num(chart.convertFromPixel({ yAxisIndex: 0 }, py)); }
  function applyValue(dataIdx, kind, v) {
    var data = markData();
    if (!data || !data[dataIdx]) return;
    var d = data[dataIdx];
    d.yAxis = +Number(v).toFixed(2);
    d.label = {
      formatter: (kind === 'res' ? '压力 ' : '支撑 ') + d.yAxis.toFixed(2),
      color: kind === 'res' ? RES : SUP, fontSize: 9,
      position: kind === 'res' ? 'insideEndTop' : 'insideEndBottom'
    };
    chart.setOption({ series: [{ markLine: { symbol: ['none', 'none'], data: data } }] });
    refreshT();
  }
  function setWidth(dataIdx, w) {
    var data = markData();
    if (!data || !data[dataIdx]) return;
    data[dataIdx].lineStyle = data[dataIdx].lineStyle || {};
    data[dataIdx].lineStyle.width = w;
    chart.setOption({ series: [{ markLine: { symbol: ['none', 'none'], data: data } }] });
  }

  function build() {
    if (chart.isDisposed && chart.isDisposed()) return;   // 浮层关闭后图表已销毁
    dom.style.position = 'relative';
    if (!layer) {
      layer = document.createElement('div');
      layer.style.cssText = 'position:absolute;left:0;top:0;width:100%;height:100%;z-index:9;pointer-events:none;';
      dom.appendChild(layer);
    }
    layer.innerHTML = '';
    items = [];
    var g = gridRect(), a = axis(), data = markData();
    if (!g || !a || !data) return;
    for (var i = 0; i < data.length; i++) {
      var d = data[i], kind = kindOf(d);
      if (d.yAxis == null || !kind) continue;
      var py = yOfValue(d.yAxis);
      if (typeof py !== 'number' || !isFinite(py)) continue;
      var el = document.createElement('div');
      el.style.cssText = 'position:absolute;left:' + g.x + 'px;top:' + (py - BAND / 2) + 'px;width:' + g.width +
                         'px;height:' + BAND + 'px;cursor:ns-resize;pointer-events:auto;';
      el._sr = { dataIdx: i, kind: kind };
      // 右键呼出「删除这条线」菜单
      (function (idx) {
        el.addEventListener('contextmenu', function (ev) {
          ev.preventDefault();
          ev.stopPropagation();
          showLineMenu(ev, idx);
        });
      })(i);
      el.addEventListener('pointerdown', onDown);
      el.addEventListener('pointerenter', function () { setWidth(this._sr.dataIdx, 3); });
      el.addEventListener('pointerleave', function () { if (!drag) setWidth(this._sr.dataIdx, 1.6); });
      layer.appendChild(el);
      items.push({ el: el, dataIdx: i, kind: kind });
    }
    // 趋势线两端拖拽手柄
    for (var ti = 0; ti < trends.length; ti++) {
      addTrendHandle(ti, 's');
      addTrendHandle(ti, 'e');
    }
    // 预测线两端拖拽手柄（可拖到未来日期区域）
    for (var fi = 0; fi < forecasts.length; fi++) {
      addForecastHandle(fi, 's');
      addForecastHandle(fi, 'e');
    }
    positionExtremes();   // 最高/最低点标签
    console.log('[sr-drag] 覆盖层=' + items.length);
  }

  // 趋势线端点手柄：拖动可调整角度、起始位置与线段长度
  function trendPointPx(t, end) {
    var x = _num(chart.convertToPixel({ xAxisIndex: 0 }, t[end][0]));
    var y = _num(chart.convertToPixel({ yAxisIndex: 0 }, t[end][1]));
    if (x == null || y == null) return null;
    return [x, y];
  }
  function addTrendHandle(ti, end) {
    var p = trendPointPx(trends[ti], end);
    if (!p) return;
    var h = document.createElement('div');
    h.style.cssText = 'position:absolute;left:' + p[0] + 'px;top:' + p[1] + 'px;width:11px;height:11px;' +
                      'margin:-5.5px 0 0 -5.5px;border-radius:50%;background:' + TREND + ';' +
                      'border:2px solid #fff;box-shadow:0 0 4px rgba(0,0,0,.6);cursor:move;pointer-events:auto;';
    h._trend = { idx: ti, end: end };
    h.title = '拖动调整；右键删除';
    // 端点手柄也支持右键删除
    h.addEventListener('contextmenu', function (ev) {
      ev.preventDefault(); ev.stopPropagation();
      showTrendMenu(ev, 0, 0, this._trend.idx, 'trend');
    });
    h.addEventListener('pointerdown', function (ev) {
      ev.preventDefault(); ev.stopPropagation();
      var info = this._trend;
      trendDrag = { list: trends, idx: info.idx, end: info.end, mode: 'end', seriesPrefix: 'trend-' };
    });
    layer.appendChild(h);
  }
  // 预测线端点手柄：菱形点，颜色与预测线一致
  function addForecastHandle(fi, end) {
    var p = trendPointPx(forecasts[fi], end);
    if (!p) return;
    var h = document.createElement('div');
    h.style.cssText = 'position:absolute;left:' + p[0] + 'px;top:' + p[1] + 'px;width:11px;height:11px;' +
                      'margin:-5.5px 0 0 -5.5px;border-radius:2px;background:' + FORECAST + ';' +
                      'border:2px solid #fff;box-shadow:0 0 4px rgba(0,0,0,.6);cursor:move;' +
                      'pointer-events:auto;transform:rotate(45deg);';
    h._forecast = { idx: fi, end: end };
    h.title = '拖动调整；右键删除';
    // 端点手柄也支持右键删除（此前只能精确右键线段本身，很难点中）
    h.addEventListener('contextmenu', function (ev) {
      ev.preventDefault(); ev.stopPropagation();
      showTrendMenu(ev, 0, 0, this._forecast.idx, 'forecast');
    });
    h.addEventListener('pointerdown', function (ev) {
      ev.preventDefault(); ev.stopPropagation();
      var info = this._forecast;
      trendDrag = { list: forecasts, idx: info.idx, end: info.end, mode: 'end', seriesPrefix: 'forecast-' };
    });
    layer.appendChild(h);
  }

  // ---- 最高/最低点标签：可拖到任意交易日的K线上，吸附该日最高/最低价 ----
  function ensureExtremeLayer() {
    if (extremeLayer) return extremeLayer;
    extremeLayer = document.createElement('div');
    extremeLayer.style.cssText = 'position:absolute;left:0;top:0;width:100%;height:100%;' +
                                 'z-index:10;pointer-events:none;';
    dom.appendChild(extremeLayer);
    return extremeLayer;
  }
  function positionExtremes() {
    if (!extremeCtx || typeof extremeCtx.anchor !== 'function') return;
    var host = ensureExtremeLayer();
    ['hi', 'lo'].forEach(function (key) {
      var a = extremeCtx.anchor(key);
      var el = extremeEls[key];
      var p = a ? chart.convertToPixel({ xAxisIndex: 0, yAxisIndex: 0 }, [a.date, a.price]) : null;
      if (!a || !p || p.length < 2 || !isFinite(p[0]) || !isFinite(p[1])) {
        if (el) el.style.display = 'none';
        return;
      }
      if (!el) {
        el = document.createElement('div');
        el._extreme = key;
        el.title = '拖动到任意交易日的K线上';
        el.style.cssText = 'position:absolute;pointer-events:auto;cursor:move;white-space:nowrap;' +
          'font-size:10px;line-height:16px;padding:0 5px;border-radius:3px;color:#cfd8e3;' +
          'background:rgba(20,26,34,.88);border:1px dashed #5b6675;user-select:none;' +
          'box-shadow:0 1px 4px rgba(0,0,0,.5);';
        el.addEventListener('pointerdown', function (ev) {
          ev.preventDefault(); ev.stopPropagation();
          extremeDrag = { key: this._extreme };
          this.style.borderColor = '#1a73e8';
        });
        host.appendChild(el);
        extremeEls[key] = el;
      }
      el.style.display = '';
      el.textContent = (key === 'hi' ? '最高 ' : '最低 ') + a.date + '  ' + Number(a.price).toFixed(2);
      el.style.left = p[0] + 'px';
      el.style.top = p[1] + 'px';
      // 最高点标签显示在K线上方，最低点标签显示在下方
      el.style.transform = key === 'hi' ? 'translate(-50%, calc(-100% - 8px))' : 'translate(-50%, 8px)';
    });
  }
  function onExtremeMove(ev) {
    if (!extremeCtx || typeof extremeCtx.onMove !== 'function') { extremeDrag = null; return; }
    var dates = (chart.getOption().xAxis && chart.getOption().xAxis[0] &&
                 chart.getOption().xAxis[0].data) || [];
    if (!dates.length) return;
    var pos = canvasPx(ev);
    var xi = _num(chart.convertFromPixel({ xAxisIndex: 0 }, pos[0]));
    if (xi == null) return;
    xi = Math.max(0, Math.min(dates.length - 1, Math.round(xi)));
    extremeCtx.onMove(extremeDrag.key, xi);
    positionExtremes();
    ev.preventDefault();
  }

  // 找到离鼠标最近的那条线（用于窗口捕获兜底）
  function nearest(py) {
    var a = axis(), data = markData();
    if (!a || !data) return null;
    var best = null, bestDist = Infinity;
    for (var i = 0; i < data.length; i++) {
      var d = data[i], kind = kindOf(d);
      if (d.yAxis == null || !kind) continue;
      var y = yOfValue(d.yAxis);
      if (typeof y !== 'number' || !isFinite(y)) continue;
      var dist = Math.abs(py - y);
      if (dist <= BAND / 2 + 8 && dist < bestDist) { bestDist = dist; best = { dataIdx: i, kind: kind }; }
    }
    return best;
  }

  function startDrag(it) {
    drag = { dataIdx: it.dataIdx, kind: it.kind, el: null };
    for (var k = 0; k < items.length; k++) {
      if (items[k].dataIdx === it.dataIdx) drag.el = items[k].el;
    }
    console.log('[sr-drag] 开始拖拽 idx=' + it.dataIdx);
  }

  function onDown(ev) {
    ev.preventDefault();
    ev.stopPropagation();
    var it = ev.currentTarget._sr;
    if (!it) return;
    startDrag(it);
  }

  function onMove(ev) {
    if (extremeDrag) { onExtremeMove(ev); return; }
    if (trendDrag) { onTrendMove(ev); return; }
    if (!drag) return;
    if (chart.isDisposed && chart.isDisposed()) { drag = null; return; }
    var r = dom.getBoundingClientRect();
    var __k = r.width ? (r.width / (dom.clientWidth || r.width)) : 1;   // 全屏缩放补偿
    var py = (ev.clientY - r.top) / __k;
    var v = pxToVal(py);
    if (v == null) return;
    if (drag.el) drag.el.style.top = (py - BAND / 2) + 'px';
    applyValue(drag.dataIdx, drag.kind, v);
    ev.preventDefault();
  }
  function onUp() {
    if (extremeDrag) {
      extremeDrag = null;
      ['hi', 'lo'].forEach(function (k) {
        if (extremeEls[k]) extremeEls[k].style.borderColor = '#5b6675';
      });
      positionExtremes();
      return;
    }
    if (trendDrag) {
      var wasForecast = trendDrag.seriesPrefix === 'forecast-';
      trendDrag = null;
      applyAll();
      if (wasForecast) saveForecastLines();
      return;
    }
    if (!drag) return;
    var idx = drag.dataIdx;
    drag = null;
    setWidth(idx, 1.6);
    build();
  }

  // ---- 趋势线拖动（端点调整角度/长度，线身整体移动） ----
  var trendDrag = null;
  function canvasPx(ev) {
    var r = dom.getBoundingClientRect();
    var k = r.width ? (r.width / (dom.clientWidth || r.width)) : 1;   // 全屏缩放补偿
    return [(ev.clientX - r.left) / k, (ev.clientY - r.top) / k];
  }
  function onTrendMove(ev) {
    if (chart.isDisposed && chart.isDisposed()) { trendDrag = null; return; }
    var list = trendDrag.list || trends;
    var t = list[trendDrag.idx];
    if (!t) { trendDrag = null; return; }
    var g = gridRect();
    if (!g) return;
    var pos = canvasPx(ev);
    var x = Math.max(g.x, Math.min(g.x + g.width, pos[0]));
    var y = Math.max(g.y, Math.min(g.y + g.height, pos[1]));
    var dates = (chart.getOption().xAxis && chart.getOption().xAxis[0] &&
                 chart.getOption().xAxis[0].data) || [];
    if (!dates.length) return;
    var xi = _num(chart.convertFromPixel({ xAxisIndex: 0 }, x));
    var price = _num(chart.convertFromPixel({ yAxisIndex: 0 }, y));
    if (xi == null || price == null) return;
    if (trendDrag.mode === 'end') {
      xi = Math.max(0, Math.min(dates.length - 1, Math.round(xi)));
      t[trendDrag.end] = [dates[xi], +price.toFixed(2)];
    } else {
      var i0 = _num(chart.convertFromPixel({ xAxisIndex: 0 }, trendDrag.startX));
      var p0 = _num(chart.convertFromPixel({ yAxisIndex: 0 }, trendDrag.startY));
      if (i0 == null || p0 == null) return;
      var di = Math.round(xi - i0);
      var dp = price - p0;
      var s0 = dates.indexOf(trendDrag.s0[0]);
      var e0 = dates.indexOf(trendDrag.e0[0]);
      var ns = Math.max(0, Math.min(dates.length - 1, s0 + di));
      var ne = Math.max(0, Math.min(dates.length - 1, e0 + di));
      t.s = [dates[ns], +(trendDrag.s0[1] + dp).toFixed(2)];
      t.e = [dates[ne], +(trendDrag.e0[1] + dp).toFixed(2)];
    }
    var prefix = trendDrag.seriesPrefix || 'trend-';
    chart.setOption({ series: [{ id: prefix + trendDrag.idx,
      data: [[t.s[0], t.s[1]], [t.e[0], t.e[1]]] }] });
    build();
    ev.preventDefault();
  }
  // 拖动线身：整体平移
  chart.getZr().on('mousedown', function (e) {
    if (e.which && e.which !== 1) return;
    var fi = hitForecast(e.offsetX, e.offsetY);
    if (fi >= 0) {
      trendDrag = { list: forecasts, idx: fi, mode: 'move', seriesPrefix: 'forecast-',
                    startX: e.offsetX, startY: e.offsetY,
                    s0: forecasts[fi].s.slice(), e0: forecasts[fi].e.slice() };
      return;
    }
    var idx = hitTrend(e.offsetX, e.offsetY);
    if (idx < 0) return;
    trendDrag = { list: trends, idx: idx, mode: 'move', seriesPrefix: 'trend-',
                  startX: e.offsetX, startY: e.offsetY,
                  s0: trends[idx].s.slice(), e0: trends[idx].e.slice() };
  });

  // 图上某类型（res 压力 / sup 支撑）的线条数量
  function srCount(kind) {
    var n = 0;
    (markData() || []).forEach(function (d) { if (kindOf(d) === kind) n++; });
    return n;
  }

  // 新增一条压力/支撑线（默认放在最近收盘价上下 5%）
  // 已有该类型的线时，再次点击则删除该类型全部线并恢复按钮原色
  function addLine(kind) {
    var data = markData();
    if (!data) return;
    if (srCount(kind) > 0) {
      applyMarkData(data.filter(function (d) { return kindOf(d) !== kind; }));
      build();
      return;
    }
    var opt = chart.getOption();
    var kd = (opt.series && opt.series[seriesIdx || 0] && opt.series[seriesIdx || 0].data) || [];
    var last = kd.length ? kd[kd.length - 1] : null;
    var base = Array.isArray(last) ? Number(last[1]) : NaN;
    if (!isFinite(base)) {
      for (var k = 0; k < data.length; k++) {
        if (typeof data[k].yAxis === 'number' && isFinite(data[k].yAxis)) { base = data[k].yAxis; break; }
      }
    }
    if (!isFinite(base)) return;
    var v = +(kind === 'res' ? base * 1.05 : base * 0.95).toFixed(2);
    // 避免与已有线完全重合：重合时沿外侧按 0.6% 递移（否则视觉上像“无响应”，右键也只能删到最上面一条）
    var used = {};
    data.forEach(function (x) { if (typeof x.yAxis === 'number' && isFinite(x.yAxis)) used[x.yAxis.toFixed(2)] = 1; });
    var stepDir = (kind === 'res' ? 0.006 : -0.006), tries = 0;
    while (used[v.toFixed(2)] && tries < 12) { v = +(v * (1 + stepDir)).toFixed(2); tries++; }
    data.push({
      yAxis: v, symbol: 'none', silent: true,
      lineStyle: { color: kind === 'res' ? RES : SUP, type: 'solid', width: 1.6 },
      label: { formatter: (kind === 'res' ? '压力 ' : '支撑 ') + v.toFixed(2),
               color: kind === 'res' ? RES : SUP, fontSize: 9,
               position: kind === 'res' ? 'insideEndTop' : 'insideEndBottom' }
    });
    applyMarkData(data);
    build();
  }

  // 删除指定索引的线（先清空再写入，避免 ECharts 按索引合并导致线残留）
  function removeLine(idx) {
    var data = markData();
    if (!data || !data[idx]) return;
    data.splice(idx, 1);
    applyMarkData(data);
    build();
  }
  // 用 replaceMerge 整体替换 series，确保被删的线彻底从图中移除
  // （ECharts 默认按索引合并 markLine.data，删掉末尾项会残留图元）
  function applyMarkData(data) {
    var opt = chart.getOption();
    var idx0 = seriesIdx || 0;
    var series = (opt.series || []).map(function (s, i) {
      if (i !== idx0) return s;
      var c = {};
      for (var k in s) { if (Object.prototype.hasOwnProperty.call(s, k)) c[k] = s[k]; }
      c.markLine = { symbol: ['none', 'none'], data: data };
      return c;
    });
    chart.setOption({ series: series }, { replaceMerge: ['series'] });
    refreshT();
    if (chart.__srChanged) { try { chart.__srChanged(); } catch (e) {} }
  }

  chart.__srAdd = addLine;
  chart.__srRemove = removeLine;
  chart.__srCount = srCount;

  // ---- 趋势线（斜线段）：新增 / 删除 / 读取 ----
  // 用独立的 line 系列绘制，避免 markLine 斜线段在 ECharts 5.5 中的兼容问题
  function trendSeries(t, i) {
    return {
      id: 'trend-' + i, name: '__trend__', type: 'line',
      data: [[t.s[0], t.s[1]], [t.e[0], t.e[1]]],
      xAxisIndex: 0, yAxisIndex: 0,
      showSymbol: false, silent: true, z: 5,
      lineStyle: { color: TREND, width: 1.6, type: 'solid' },
      itemStyle: { color: TREND }
    };
  }
  // 预测线：虚线，与历史趋势线区分
  function forecastSeries(t, i) {
    return {
      id: 'forecast-' + i, name: '__forecast__', type: 'line',
      data: [[t.s[0], t.s[1]], [t.e[0], t.e[1]]],
      xAxisIndex: 0, yAxisIndex: 0,
      showSymbol: false, silent: true, z: 6,
      lineStyle: { color: FORECAST, width: 1.8, type: 'dashed' },
      itemStyle: { color: FORECAST }
    };
  }
  // 叠加指数 MA5（key → {label, color, dates, ma5}），按个股首日收盘归一化后画在同一价格轴
  var indexOverlays = {};
  // 各指数固定使用一条独立隐藏纵轴，互不干扰、也不参与个股价格轴
  var OVERLAY_AXIS = { szzs: 2, kc50: 3, zzqz: 4, cyb: 5, cmp: 6 };
  // 起伏放大系数：独立轴会自动缩放，数值放大不会改变形态，
  // 因此把系数作用在叠加层高度上（基础占 1/3，×5 后接近满高），使波动更明显
  var OVERLAY_AMP = 5;
  var OVERLAY_BAND = Math.min(0.92, 0.32 * OVERLAY_AMP);

  // 指数 MA5 叠加图层：直接使用指数原始 MA5 数值，各自独立缩放
  // （每条线一条隐藏轴，数据只占 K 线区顶部约 1/3），便于对比走势
  function overlaySeries(key) {
    var cfg = indexOverlays[key];
    var vals = cfg && (cfg.values || cfg.ma5);     // values：任意标的（均线对比）；ma5：指数叠加
    if (!cfg || !cfg.dates || !vals) return null;
    var opt = chart.getOption();
    var dates = (opt.xAxis && opt.xAxis[0] && opt.xAxis[0].data) || [];
    if (!dates.length) return null;
    var byDate = {};
    for (var i = 0; i < cfg.dates.length; i++) {
      if (vals[i] != null) byDate[cfg.dates[i]] = +vals[i];
    }
    var data = [];
    dates.forEach(function (d) {
      var v = byDate[d];
      if (v != null && isFinite(v)) data.push([d, +v.toFixed(2)]);
    });
    if (!data.length) return null;
    return {
      id: 'idx-' + key, name: cfg.label || key, type: 'line',
      data: data, xAxisIndex: 0,
      yAxisIndex: OVERLAY_AXIS[key] != null ? OVERLAY_AXIS[key] : 2,
      showSymbol: false, smooth: true, silent: true, z: 10,
      lineStyle: { width: 1.3, color: cfg.color, opacity: 0.85 },
      itemStyle: { color: cfg.color, opacity: 0.85 },
      tooltip: { valueFormatter: function (v) { return (+v).toFixed(2); } }
    };
  }
  // 按每条叠加线自身的原始数值设置隐藏轴范围，使其占据 K 线区顶部约 32%
  function applyOverlayAxis(seriesList) {
    var axes = {};
    (seriesList || []).forEach(function (s) {
      if (String(s.id || '').indexOf('idx-') !== 0) return;
      var ai = s.yAxisIndex;
      (s.data || []).forEach(function (p) {
        var v = +p[1];
        if (!isFinite(v)) return;
        var a = axes[ai] || (axes[ai] = { min: Infinity, max: -Infinity });
        if (v < a.min) a.min = v;
        if (v > a.max) a.max = v;
      });
    });
    var ys = chart.getOption().yAxis || [];
    var next = [ys[0] || {}, ys[1] || {}];
    for (var ai = 2; ai <= 6; ai++) {
      var a = axes[ai];
      if (!a || !isFinite(a.min)) {
        next.push({ type: 'value', gridIndex: 0, show: false, min: 0, max: 1 });
        continue;
      }
      var span = a.max - a.min;
      if (!(span > 0)) span = Math.max(Math.abs(a.max) * 0.01, 1);
      var pad = span * 0.06;
      var maxV = a.max + pad;
      var minV = maxV - (span + 2 * pad) / OVERLAY_BAND;
      next.push({ type: 'value', gridIndex: 0, show: false,
                  min: +minV.toFixed(2), max: +maxV.toFixed(2) });
    }
    chart.setOption({ yAxis: next });
  }
  // ---- 浪形叠加（策略识别的浪：红色折线 + 浪标签） ----
  var WAVE_COLOR = '#e11d48';
  var wavePoints = null;
  function waveSeries() {
    if (!wavePoints || wavePoints.length < 2) return null;
    var opt = chart.getOption();
    var dates = (opt.xAxis && opt.xAxis[0] && opt.xAxis[0].data) || [];
    if (!dates.length) return null;
    var byDate = {};
    wavePoints.forEach(function (p) {
      if (p && p.date) byDate[String(p.date).replace(/-/g, '')] = p;
    });
    var data = [];
    dates.forEach(function (d) {
      var p = byDate[String(d).replace(/-/g, '')];
      if (!p || !isFinite(+p.price)) return;
      data.push({ value: [d, +p.price], wl: p.label || '' });
    });
    if (data.length < 2) return null;
    return {
      id: 'wave-overlay', name: '__wave__', type: 'line',
      data: data, xAxisIndex: 0, yAxisIndex: 0,
      showSymbol: true, symbol: 'circle', symbolSize: 7,
      lineStyle: { color: WAVE_COLOR, width: 2.2, type: 'solid' },
      itemStyle: { color: WAVE_COLOR, borderColor: '#fff', borderWidth: 1 },
      label: { show: true, position: 'top', color: WAVE_COLOR, fontSize: 11,
               fontWeight: 'bold',
               formatter: function (p) { return (p.data && p.data.wl) || ''; } },
      silent: true, z: 12
    };
  }
  function applyAll() {
    // BOLL 模式下图例/叠加切换后仍需保持「只显示BOLL」的状态
    if (chart.__bollOn && chart.__setBoll) { chart.__setBoll(true); return; }
    var opt = chart.getOption();
    var series = (opt.series || []).filter(function (s) {
      return s.name !== '__trend__' && s.name !== '__forecast__' &&
             s.name !== '__wave__' &&
             String(s.id || '').indexOf('idx-') !== 0;
    });
    trends.forEach(function (t, i) { series.push(trendSeries(t, i)); });
    forecasts.forEach(function (t, i) { series.push(forecastSeries(t, i)); });
    Object.keys(indexOverlays).forEach(function (k) {
      var s = overlaySeries(k);
      if (s) series.push(s);
    });
    var ws = waveSeries();
    if (ws) series.push(ws);
    chart.setOption({ series: series }, { replaceMerge: ['series'] });
    applyOverlayAxis(series);
    build();
  }
  if (trends.length || forecasts.length) applyAll();   // 初始渲染：把数据库中保存的趋势线/预测线画上
  chart.__setIndexOverlay = function (key, cfg) {
    if (!cfg) delete indexOverlays[key];
    else indexOverlays[key] = cfg;
    applyAll();
  };
  // 指定叠加层是否正在展示（供【均线对比】按钮判断高亮/取消）
  chart.__hasIndexOverlay = function (key) { return !!indexOverlays[key]; };
  // 浪形叠加：points = [{date, price, label}]（策略页传入，2浪日线 / 波浪理论）
  chart.__setWaveOverlay = function (points) {
    wavePoints = (points && points.length >= 2)
      ? points.filter(function (p) { return p && p.date && isFinite(+p.price); })
              .map(function (p) {
                return { date: String(p.date), price: +p.price, label: p.label || '' };
              })
      : null;
    applyAll();
  };
  function removeTrend(idx) {
    if (idx < 0 || idx >= trends.length) return;
    trends.splice(idx, 1);
    applyAll();
  }
  function removeForecast(idx) {
    if (idx < 0 || idx >= forecasts.length) return;
    forecasts.splice(idx, 1);
    applyAll();
    saveForecastLines();
  }
  chart.__trendLines = function () {
    return trends.map(function (t) { return { s: [t.s[0], t.s[1]], e: [t.e[0], t.e[1]] }; });
  };
  chart.__forecastLines = function () {
    return forecasts.map(function (t) { return { s: [t.s[0], t.s[1]], e: [t.e[0], t.e[1]] }; });
  };
  // 预测线即时保存（新增/删除/拖动结束后调用）；ctx 由浮层在成功读取数据库后注入
  chart.__setForecastCtx = function (ctx) { chart.__forecastCtx = ctx || null; };
  function saveForecastLines() {
    var ctx = chart.__forecastCtx;
    if (!ctx || !ctx.code || !ctx.lineApi) return;
    if (chart.isDisposed && chart.isDisposed()) return;
    try {
      fetch(ctx.lineApi, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: ctx.code, forecast_lines: chart.__forecastLines() })
      }).then(function (r) { if (!r.ok) console.warn('[forecast-lines] 保存失败 HTTP ' + r.status); })
        .catch(function (err) { console.warn('[forecast-lines] 保存失败', err); });
    } catch (err) {
      console.warn('[forecast-lines] 保存失败', err);
    }
  }

  // ---- BOLL 布林线模式：显示上/中/下轨，隐藏均线与压力/支撑/趋势线 ----
  function bollLineSeries(id, name, data, color) {
    return {
      id: id, name: name, type: 'line', data: data || [],
      xAxisIndex: 0, yAxisIndex: 0,
      showSymbol: false, smooth: true, silent: true, z: 3,
      lineStyle: { width: 1.1, color: color },
      itemStyle: { color: color }
    };
  }
  chart.__bollOn = false;
  chart.__setBoll = function (on) {
    chart.__bollOn = !!on;
    var opt = chart.getOption();
    var series = (opt.series || []).filter(function (s) {
      var id = String(s.id || '');
      return s.name !== '__trend__' && s.name !== '__forecast__' &&
             id.indexOf('idx-') !== 0 && id.indexOf('boll-') !== 0;
    });
    series = series.map(function (s) {
      if (s.name === 'MA5') s.data = on ? [] : ((bollCtx && bollCtx.ma5) || []);
      else if (s.name === 'MA30') s.data = on ? [] : ((bollCtx && bollCtx.ma30) || []);
      else if (s.name === '日K') s.markLine = { symbol: ['none', 'none'],
                                                data: on ? [] : ((bollCtx && bollCtx.markLineData) || []) };
      return s;
    });
    Object.keys(indexOverlays).forEach(function (k) {
      var s = overlaySeries(k);
      if (s) series.push(s);
    });
    if (on) {
      var b = (bollCtx && bollCtx.boll) || {};
      series.push(bollLineSeries('boll-up', 'BOLL上轨', b.upper, '#e11d48'));
      series.push(bollLineSeries('boll-mid', 'BOLL中轨', b.mid, '#f5a623'));
      series.push(bollLineSeries('boll-low', 'BOLL下轨', b.lower, '#2f81f7'));
    } else {
      trends.forEach(function (t, i) { series.push(trendSeries(t, i)); });
      forecasts.forEach(function (t, i) { series.push(forecastSeries(t, i)); });
    }
    chart.setOption({ series: series }, { replaceMerge: ['series'] });
    applyOverlayAxis(series);
    if (layer) layer.style.display = on ? 'none' : '';
    build();
    if (bollCtx && typeof bollCtx.onToggle === 'function') bollCtx.onToggle(chart.__bollOn);
  };

  // 顶部提示条
  var hintEl = null, hintTimer = null;
  function showHint(text, autoHideMs) {
    if (!hintEl) {
      hintEl = document.createElement('div');
      hintEl.style.cssText = 'position:absolute;left:70px;top:38px;z-index:10;pointer-events:none;' +
                             'background:rgba(20,26,34,.92);border:1px solid #2f3a48;border-radius:4px;' +
                             'padding:3px 8px;font-size:12px;color:#c9d4e3;';
      dom.appendChild(hintEl);
    }
    hintEl.textContent = text;
    hintEl.style.display = '';
    if (hintTimer) { clearTimeout(hintTimer); hintTimer = null; }
    if (autoHideMs) hintTimer = setTimeout(hideHint, autoHideMs);
  }
  function hideHint() {
    if (hintEl) hintEl.style.display = 'none';
    if (hintTimer) { clearTimeout(hintTimer); hintTimer = null; }
  }

  // 读取当前K线的区间最高点/最低点
  function candleStats() {
    var opt = chart.getOption();
    var dates = (opt.xAxis && opt.xAxis[0] && opt.xAxis[0].data) || [];
    var kd = (opt.series && opt.series[0] && opt.series[0].data) || [];
    var hi = -1, lo = -1;
    for (var i = 0; i < kd.length; i++) {
      var item = kd[i];
      if (!item || item.length < 4) continue;
      var h = +item[3], l = +item[2];
      if (!isFinite(h) || !isFinite(l)) continue;
      if (hi < 0 || h > +kd[hi][3]) hi = i;
      if (lo < 0 || l < +kd[lo][2]) lo = i;
    }
    if (hi < 0 || lo < 0 || hi === lo || !dates.length) return null;
    return { dates: dates, high: +kd[hi][3], low: +kd[lo][2], hi: hi, lo: lo };
  }

  // 点击「+趋势」：自动用区间最高点、最低点初始化一条斜线段
  function beginTrend() {
    if (chart.isDisposed && chart.isDisposed()) return;
    var st = candleStats();
    if (!st) { showHint('当前区间无法生成趋势线', 2500); return; }
    var pts = [{ d: st.hi, p: st.high }, { d: st.lo, p: st.low }];
    pts.sort(function (x, y) { return x.d - y.d; });
    var seg = {
      s: [st.dates[pts[0].d], +pts[0].p.toFixed(2)],
      e: [st.dates[pts[1].d], +pts[1].p.toFixed(2)]
    };
    // 已存在相同线段时整体上下偏移，避免多条线完全重叠
    var range = Math.max(st.high - st.low, 0.01);
    var off = 0;
    var same = function (t, o) {
      return t.s[0] === seg.s[0] && t.e[0] === seg.e[0] &&
             Math.abs(t.s[1] - (seg.s[1] + o)) < 0.005 && Math.abs(t.e[1] - (seg.e[1] + o)) < 0.005;
    };
    while (trends.some(function (t) { return same(t, off); })) off += range * 0.005;
    seg.s[1] = +(seg.s[1] + off).toFixed(2);
    seg.e[1] = +(seg.e[1] + off).toFixed(2);
    trends.push(seg);
    applyAll();
    showHint('已连接区间最高/最低点：拖动端点调整角度与长度，拖动线身移动位置', 4500);
  }
  chart.__trendBegin = beginTrend;

  // 点击「+预测画线」：以最后收盘价为起点，按最近走势外推生成一条未来预测线
  function beginForecast() {
    if (chart.isDisposed && chart.isDisposed()) return;
    // 预测线需要未来交易日槽位，首次使用时自动在 category 轴末尾补足
    if (typeof chart.__extendFutureDates === 'function') chart.__extendFutureDates(60);
    var opt = chart.getOption();
    var dts = (opt.xAxis && opt.xAxis[0] && opt.xAxis[0].data) || [];
    var kd = (opt.series && opt.series[0] && opt.series[0].data) || [];
    if (!dts.length || !kd.length) { showHint('当前没有可用的K线数据', 2500); return; }
    var lastIdx = Math.min(kd.length, dts.length) - 1;
    while (lastIdx > 0 && !(kd[lastIdx] && kd[lastIdx].length >= 2 && isFinite(+kd[lastIdx][1]))) lastIdx--;
    var last = kd[lastIdx];
    if (!last || last.length < 2 || !isFinite(+last[1])) { showHint('当前没有可用的收盘价', 2500); return; }
    var lastClose = +last[1];
    if (!(lastClose > 0)) return;
    // 最近 10 个交易日的收盘斜率，外推到未来第 20 个交易日
    var back = Math.min(10, lastIdx);
    var base = (back > 0 && kd[lastIdx - back] && isFinite(+kd[lastIdx - back][1]))
             ? +kd[lastIdx - back][1] : lastClose;
    var step = (lastClose - base) / (back || 1);
    var endIdx = Math.min(dts.length - 1, lastIdx + 20);
    if (endIdx <= lastIdx) { showHint('未来交易日槽位不足', 2500); return; }
    var endPrice = +(lastClose + step * (endIdx - lastIdx)).toFixed(2);
    if (!isFinite(endPrice) || endPrice <= 0) endPrice = +lastClose.toFixed(2);
    var seg = { s: [dts[lastIdx], +lastClose.toFixed(2)], e: [dts[endIdx], endPrice] };
    // 已存在相同预测线时整体小幅偏移，避免多条完全重叠
    var off = 0;
    var near = function (t, o) {
      return t.s[0] === seg.s[0] && t.e[0] === seg.e[0] &&
             Math.abs(t.s[1] - (seg.s[1] + o)) < 0.005 && Math.abs(t.e[1] - (seg.e[1] + o)) < 0.005;
    };
    while (forecasts.some(function (t) { return near(t, off); })) off += Math.max(lastClose * 0.005, 0.01);
    seg.s[1] = +(seg.s[1] + off).toFixed(2);
    seg.e[1] = +(seg.e[1] + off).toFixed(2);
    forecasts.push(seg);
    applyAll();
    saveForecastLines();
    showHint('已生成未来预测线：拖动端点调整走势，右键可删除', 4500);
  }
  chart.__forecastBegin = beginForecast;

  // 点到线段的距离（像素）
  function segDist(px, py, x1, y1, x2, y2) {
    var dx = x2 - x1, dy = y2 - y1;
    var len2 = dx * dx + dy * dy;
    var t = len2 ? ((px - x1) * dx + (py - y1) * dy) / len2 : 0;
    t = Math.max(0, Math.min(1, t));
    var cx = x1 + t * dx, cy = y1 + t * dy;
    return Math.sqrt((px - cx) * (px - cx) + (py - cy) * (py - cy));
  }
  function hitLines(list, px, py) {
    var best = -1, bestD = 14;
    for (var i = 0; i < list.length; i++) {
      var p1 = chart.convertToPixel({ xAxisIndex: 0, yAxisIndex: 0 }, [list[i].s[0], list[i].s[1]]);
      var p2 = chart.convertToPixel({ xAxisIndex: 0, yAxisIndex: 0 }, [list[i].e[0], list[i].e[1]]);
      if (!p1 || !p2 || p1.length < 2 || p2.length < 2) continue;
      var d = segDist(px, py, p1[0], p1[1], p2[0], p2[1]);
      if (d < bestD) { bestD = d; best = i; }
    }
    return best;
  }
  function hitTrend(px, py) { return hitLines(trends, px, py); }
  function hitForecast(px, py) { return hitLines(forecasts, px, py); }

  var trendMenu = null;
  function hideTrendMenu() {
    if (trendMenu && trendMenu.parentNode) trendMenu.parentNode.removeChild(trendMenu);
    trendMenu = null;
  }
  function showTrendMenu(nativeEv, px, py, idx, kind) {
    hideTrendMenu();
    trendMenu = document.createElement('div');
    trendMenu.style.cssText = 'position:fixed;z-index:3000;background:#1b2430;border:1px solid #2f3a48;' +
                              'border-radius:6px;padding:4px 0;box-shadow:0 6px 18px rgba(0,0,0,.55);' +
                              'font-size:12px;color:#e6e9ef;';
    var cx = (nativeEv && nativeEv.clientX) || 0, cy = (nativeEv && nativeEv.clientY) || 0;
    if (!cx && !cy) {
      var r = dom.getBoundingClientRect();
      cx = r.left + px; cy = r.top + py;
    }
    trendMenu.style.left = cx + 'px';
    trendMenu.style.top = cy + 'px';
    var item = document.createElement('div');
    item.textContent = kind === 'forecast' ? '删除这条预测线' : '删除这条线';
    item.style.cssText = 'padding:6px 16px;cursor:pointer;white-space:nowrap;';
    item.addEventListener('mouseenter', function () { item.style.background = '#243141'; });
    item.addEventListener('mouseleave', function () { item.style.background = ''; });
    item.addEventListener('pointerdown', function (e2) {
      e2.stopPropagation(); e2.preventDefault();
      hideTrendMenu();
      if (kind === 'forecast') removeForecast(idx);
      else removeTrend(idx);
    });
    trendMenu.appendChild(item);
    document.body.appendChild(trendMenu);
    setTimeout(function () {
      document.addEventListener('pointerdown', function onDoc(ev) {
        if (trendMenu && trendMenu.contains(ev.target)) return;
        hideTrendMenu();
        document.removeEventListener('pointerdown', onDoc, true);
      }, true);
    }, 0);
  }

  chart.getZr().on('contextmenu', function (e) {
    var native = (e && e.event) || e;
    if (native && native.preventDefault) native.preventDefault();
    var fi = hitForecast(e.offsetX, e.offsetY);
    if (fi >= 0) { showTrendMenu(native, e.offsetX, e.offsetY, fi, 'forecast'); return; }
    var idx = hitTrend(e.offsetX, e.offsetY);
    if (idx >= 0) showTrendMenu(native, e.offsetX, e.offsetY, idx, 'trend');
  });

  // 右键菜单（删除当前线）
  var lineMenu = null;
  function hideLineMenu() {
    if (lineMenu && lineMenu.parentNode) lineMenu.parentNode.removeChild(lineMenu);
    lineMenu = null;
  }
  function showLineMenu(ev, idx) {
    hideLineMenu();
    lineMenu = document.createElement('div');
    lineMenu.style.cssText = 'position:fixed;z-index:3000;background:#1b2430;border:1px solid #2f3a48;' +
                             'border-radius:6px;padding:4px 0;box-shadow:0 6px 18px rgba(0,0,0,.55);' +
                             'font-size:12px;color:#e6e9ef;';
    lineMenu.style.left = ev.clientX + 'px';
    lineMenu.style.top = ev.clientY + 'px';
    var item = document.createElement('div');
    item.textContent = '删除这条线';
    item.style.cssText = 'padding:6px 16px;cursor:pointer;white-space:nowrap;';
    item.addEventListener('mouseenter', function () { item.style.background = '#243141'; });
    item.addEventListener('mouseleave', function () { item.style.background = ''; });
    // 用 pointerdown 触发删除：click 可能因菜单被移除而丢失
    item.addEventListener('pointerdown', function (e2) {
      e2.stopPropagation(); e2.preventDefault();
      hideLineMenu();
      removeLine(idx);
    });
    lineMenu.appendChild(item);
    document.body.appendChild(lineMenu);
    // 点菜单以外的地方才关闭（延迟注册，避免被本次右键立即关掉）
    setTimeout(function () {
      document.addEventListener('pointerdown', function onDoc(ev) {
        if (lineMenu && lineMenu.contains(ev.target)) return;   // 点菜单本身不关
        hideLineMenu();
        document.removeEventListener('pointerdown', onDoc, true);
      }, true);
    }, 0);
  }

  hideLineMenu();
  chart.__srHideMenu = hideLineMenu;
  chart.__srRebuild = build;   // 尺寸变化后重建覆盖层，保证线条/手柄位置正确

  // 兜底：window 捕获阶段监听按下，元素级 stopPropagation 也挡不住
  window.addEventListener('pointerdown', function (ev) {
    if (chart.isDisposed && chart.isDisposed()) return;   // 浮层关闭后图表已销毁
    if (!ev.target || !dom.contains(ev.target)) return;   // 只处理本图表内的事件
    if (ev.target._trend || ev.target._extreme) return;    // 趋势线端点/极值标签优先
    var r = dom.getBoundingClientRect();
    var __k = r.width ? (r.width / (dom.clientWidth || r.width)) : 1;   // 全屏缩放补偿
    var py = (ev.clientY - r.top) / __k;
    var hit = nearest(py);
    console.log('[sr-drag] 指针按下 target=' + ev.target.tagName + ' py=' + py.toFixed(1) +
                ' hit=' + (hit ? hit.dataIdx : 'null') + ' dragNow=' + (!!drag));
    if (drag || ev.button !== 0 || !hit) return;
    startDrag(hit);
    ev.preventDefault();
    ev.stopPropagation();
  }, true);
  window.addEventListener('pointermove', onMove, true);
  window.addEventListener('pointerup', onUp, true);
  window.addEventListener('pointercancel', onUp, true);

  build();
  console.log('[sr-drag] 就绪：覆盖层 + window捕获兜底');
  chart.on('dataZoom', function () { setTimeout(build, 0); });
  window.addEventListener('resize', function () { setTimeout(build, 60); });
}

// BOLL 布林带：中轨=收盘价 N 日均值，上下轨=中轨 ± k 倍标准差
function computeBoll(candle, period, k) {
  const n = candle.length;
  const mid = [], upper = [], lower = [];
  for (let i = 0; i < n; i++) {
    if (i < period - 1) { mid.push(null); upper.push(null); lower.push(null); continue; }
    let sum = 0, cnt = 0;
    for (let j = i - period + 1; j <= i; j++) {
      const c = candle[j] && candle[j][1];
      if (c != null) { sum += c; cnt++; }
    }
    if (!cnt) { mid.push(null); upper.push(null); lower.push(null); continue; }
    const m = sum / cnt;
    let varSum = 0;
    for (let j = i - period + 1; j <= i; j++) {
      const c = candle[j] && candle[j][1];
      if (c != null) varSum += (c - m) * (c - m);
    }
    const sd = Math.sqrt(varSum / cnt);
    mid.push(+m.toFixed(3));
    upper.push(+(m + k * sd).toFixed(3));
    lower.push(+(m - k * sd).toFixed(3));
  }
  return { mid, upper, lower };
}

function renderInlineChart(container, klines, vols, amounts, marks, code, stockName, srLevels, basic) {
  container.innerHTML = '';
  const chart = echarts.init(container, 'dark');
  const rows = klines.map((k, i) => ({
    ...k, vol: vols[i],
    amount: amounts ? amounts[i] : null,   // 千元
  }));
  let dates = rows.map(k => k.date);
  const candle = rows.map(k => k.ohlc);
  // 趋势线（斜线段）：来自数据库保存的 {s:[日期,价格], e:[日期,价格]}
  const initTrends = (function () {
    const raw = (srLevels && Array.isArray(srLevels.trend_lines)) ? srLevels.trend_lines : [];
    return raw.filter(function (t) {
      return t && Array.isArray(t.s) && Array.isArray(t.e) && t.s.length === 2 && t.e.length === 2;
    }).map(function (t) {
      return { s: [String(t.s[0]), +t.s[1]], e: [String(t.e[0]), +t.e[1]] };
    }).filter(function (t) { return isFinite(t.s[1]) && isFinite(t.e[1]); });
  })();
  // 预测线（未来走势）：结构同趋势线，终点可位于未来交易日
  const initForecasts = (function () {
    const raw = (srLevels && Array.isArray(srLevels.forecast_lines)) ? srLevels.forecast_lines : [];
    return raw.filter(function (t) {
      return t && Array.isArray(t.s) && Array.isArray(t.e) && t.s.length === 2 && t.e.length === 2;
    }).map(function (t) {
      return { s: [String(t.s[0]), +t.s[1]], e: [String(t.e[0]), +t.e[1]] };
    }).filter(function (t) { return isFinite(t.s[1]) && isFinite(t.e[1]); });
  })();
  // 未来交易日（工作日）序列：用于在 category 轴末尾留出预测绘制空间
  function futureTradingDates(fromDate, n) {
    const out = [];
    const d = new Date(fromDate + 'T00:00:00');
    if (isNaN(d.getTime())) return out;
    const ymd = function (x) {
      return x.getFullYear() + '-' + String(x.getMonth() + 1).padStart(2, '0') +
             '-' + String(x.getDate()).padStart(2, '0');
    };
    while (out.length < n) {
      d.setDate(d.getDate() + 1);
      const w = d.getDay();
      if (w === 0 || w === 6) continue;
      out.push(ymd(d));
    }
    return out;
  }
  let futureSlots = 0;
  // 已有保存的预测线时，先补足未来槽位，保证重启/切换股票后能正确回显
  (function prepareFutureAxis() {
    if (!initForecasts.length || !dates.length) return;
    const lastDate = dates[dates.length - 1];
    let maxEnd = lastDate;
    initForecasts.forEach(function (t) {
      [t.s[0], t.e[0]].forEach(function (d) { if (d > maxEnd) maxEnd = d; });
    });
    if (maxEnd <= lastDate) return;
    let extra = futureTradingDates(lastDate, 60);
    while (extra.length && extra[extra.length - 1] < maxEnd) {
      extra = extra.concat(futureTradingDates(extra[extra.length - 1], 60));
    }
    dates = dates.concat(extra);
    futureSlots = extra.length;
  })();
  // MA5 / MA30：收盘价简单移动平均（不足周期前置 null）
  function calcMA(period) {
    return candle.map((k, i) => {
      if (i < period - 1) return null;
      let sum = 0;
      for (let j = 0; j < period; j++) {
        const cj = candle[i - j];
        if (!cj || cj[1] == null) return null;
        sum += cj[1];
      }
      return +(sum / period).toFixed(3);
    });
  }
  const ma5 = calcMA(5), ma30 = calcMA(30);
  const boll = computeBoll(candle, 20, 2);   // BOLL(20,2)
  let bollOn = false;                        // 是否处于 BOLL 展示模式

  // ---- 中枢区域：MA5 连续 5 个交易日同时满足两点视为一个中枢（实时计算，不落库）----
  // 条件1：窗口内最大波动幅度 = (窗口内 MA5 最大值 - 最小值) / 最小值 × 100 ≤ 1.5%
  // 条件2：窗口内相邻两日 MA5 波动幅度 = |MA5[t] - MA5[t-1]| / MA5[t-1] × 100 ≤ 0.5%
  function computeZhongshuZones() {
    const zones = [];
    const n = ma5.length;
    if (n < 5) return zones;
    // 每个交易日是否被某个满足条件的 5 日窗口覆盖；覆盖到的连续区间合并为一个中枢
    const cover = new Array(n).fill(false);
    for (let i = 0; i + 4 < n; i++) {
      let mn = Infinity, mx = -Infinity, valid = true;
      for (let j = i; j <= i + 4; j++) {
        const v = ma5[j];
        if (v == null || !isFinite(v)) { valid = false; break; }
        if (v < mn) mn = v;
        if (v > mx) mx = v;
      }
      if (!valid || mn <= 0) continue;
      // 条件1：窗口内 MA5 最大振幅 ≤ 1.5%
      if ((mx - mn) / mn * 100 > 1.5) continue;
      // 条件2：窗口内相邻两日 MA5 变化率均 ≤ 0.5%
      let smooth = true;
      for (let j = i + 1; j <= i + 4; j++) {
        const prev = ma5[j - 1], cur = ma5[j];
        if (prev == null || cur == null || !isFinite(prev) || !isFinite(cur) || prev <= 0) {
          smooth = false;
          break;
        }
        if (Math.abs(cur - prev) / prev * 100 > 0.5) { smooth = false; break; }
      }
      if (!smooth) continue;
      for (let j = i; j <= i + 4; j++) cover[j] = true;
    }
    let s = -1;
    for (let i = 0; i < n; i++) {
      if (cover[i] && s < 0) s = i;
      if (s >= 0 && (!cover[i] || i === n - 1)) {
        const e = cover[i] ? i : i - 1;
        let lo = Infinity, hi = -Infinity;
        for (let k = s; k <= e; k++) {
          const r = rows[k];
          if (!r || !r.ohlc) continue;
          const h = r.ohlc[3], l = r.ohlc[2];   // ohlc = [开, 收, 最低, 最高]
          if (h != null && isFinite(h) && h > hi) hi = h;
          if (l != null && isFinite(l) && l < lo) lo = l;
        }
        if (isFinite(lo) && isFinite(hi) && hi > lo) {
          zones.push({ sIdx: s, eIdx: e, low: lo, high: hi });
        }
        s = -1;
      }
    }
    return zones;
  }
  const zhongshuZones = computeZhongshuZones();
  function buildZhongshuMarkArea() {
    return zhongshuZones.map(function (z) {
      // 左右各外扩到相邻交易日，使中枢框完整覆盖区间内的K线
      const x0 = z.sIdx > 0 ? dates[z.sIdx - 1] : dates[z.sIdx];
      const x1 = z.eIdx < dates.length - 1 ? dates[z.eIdx + 1] : dates[z.eIdx];
      return [
        { coord: [x0, z.high],
          itemStyle: { color: 'rgba(45, 212, 191, 0.12)',
                       borderColor: '#2dd4bf', borderWidth: 1, borderType: 'dashed' },
          label: { show: true, position: 'insideTop', color: '#5eead4',
                   fontSize: 10, formatter: '中枢' } },
        { coord: [x1, z.low] }
      ];
    });
  }
  // 是否显示策略命中标识（顶部【策略命中】全局开关控制）
  let strategyOn = readStrategyOn();
  // 只保留 120 日窗口内的策略选中标记
  const startDate = dates.length ? dates[0] : null;
  const winMarks = startDate ? marks.filter(m => m.date >= startDate) : marks;
  const markMap = {};
  winMarks.forEach(m => { markMap[m.date] = m.strategy; });
  // 策略命中三角标记数据（供【策略命中】按钮显示/隐藏）
  const strategyMarks = winMarks.map(function (m) {
    var i = rows.findIndex(function (r) { return r.date === m.date; });
    return (i >= 0 && candle[i]) ? { coord: [m.date, candle[i][3]], name: m.strategy } : null;
  }).filter(Boolean);
  const amountBars = rows.map(k => {
    const up = k.ohlc[1] >= k.ohlc[0];
    return { value: k.amount, itemStyle: { color: up ? '#d93025' : '#0f9d58' } };
  });

  // 400日最高/最低点标签：记录当前所在交易日下标，标签可拖拽到任意交易日K线上
  // （拖动后吸附到该日最高价/最低价，并联动左上角区间涨跌幅）
  const extreme = { hi: -1, lo: -1 };
  (function locateExtremes() {
    rows.forEach(function (k, i) {
      const h = k.ohlc && k.ohlc[3], l = k.ohlc && k.ohlc[2];
      if (h == null || l == null) return;
      if (extreme.hi < 0 || h > rows[extreme.hi].ohlc[3]) extreme.hi = i;
      if (extreme.lo < 0 || l < rows[extreme.lo].ohlc[2]) extreme.lo = i;
    });
  })();

  // 近 N 个交易日涨跌幅（最新收盘 vs N 个交易日前收盘），追加在总市值指标行
  function recentPctText(n) {
    const closes = [];
    for (let i = rows.length - 1; i >= 0 && closes.length <= n; i--) {
      const c = rows[i].ohlc && rows[i].ohlc[1];
      if (c != null && isFinite(c) && c > 0) closes.push(+c);
    }
    if (closes.length < n + 1) return '　　{yflat|近' + n + '日 —}';
    const base = closes[n], last = closes[0];
    if (!(base > 0)) return '　　{yflat|近' + n + '日 —}';
    const p = (last / base - 1) * 100;
    const up = p >= 0;
    return '　　{' + (up ? 'yup' : 'ydown') + '|近' + n + '日' +
           (up ? '涨幅 ' : '跌幅 ') + Math.abs(p).toFixed(2) + '%}';
  }

  // 左上角基础指标：总市值 / 股东人数 / TTM PE / 近5日与近10日涨跌幅
  const basicTxt = (function () {
    const b = basic || {};
    const mv = (b.total_mv_yi != null) ? Number(b.total_mv_yi).toFixed(2) + '亿元' : '—';
    const pe = (b.pe_ttm != null && isFinite(b.pe_ttm)) ? Number(b.pe_ttm).toFixed(2) : '—';
    const hn = (b.holder_num != null && isFinite(b.holder_num))
      ? (Number(b.holder_num) >= 10000 ? (Number(b.holder_num) / 10000).toFixed(2) + '万'
                                       : String(Number(b.holder_num)))
      : '—';
    return '总市值 ' + mv + '　股东人数 ' + hn + '　TTM PE ' + pe +
           recentPctText(5) + recentPctText(10);
  })();

  // 近一年涨跌幅（后端 basic.year_pct：最近收盘 vs 220 个交易日前收盘）
  const yearText = (function () {
    const p = (basic && basic.year_pct != null && isFinite(basic.year_pct)) ? Number(basic.year_pct) : null;
    if (p == null) return '　　{yflat|近一年涨幅 —}';
    const up = p >= 0;
    return '　　{' + (up ? 'yup' : 'ydown') + '|近一年' +
           (up ? '涨幅 ' : '跌幅 ') + Math.abs(p).toFixed(2) + '%}';
  })();

  // 区间高低点之间的涨跌幅（按两个标签当前所在交易日的先后顺序计算方向）
  function calcRangeStat() {
    const hi = extreme.hi, lo = extreme.lo;
    if (hi < 0 || lo < 0 || !rows[hi] || !rows[lo]) return null;
    const high = rows[hi].ohlc[3], low = rows[lo].ohlc[2];
    if (!(low > 0) || !(high > 0)) return null;
    const diff = Math.abs(high - low);   // 标签被拖到异常位置时仍保证幅度为正
    if (hi >= lo) return { up: true, pct: diff / low * 100 };
    return { up: false, pct: diff / high * 100 };
  }

  // 当前主 K 线系列的 markLine 数据（压力/支撑线）
  // 初始渲染时 title 在 setOption 之前生成，此时 getOption() 尚无数据，退回初始 markLineData
  function markData() {
    const opt = (chart.getOption && chart.getOption()) || null;
    if (!opt || !opt.series) return markLineData;
    const s = opt.series[0];
    return (s && s.markLine && s.markLine.data) ? s.markLine.data : [];
  }
  // 线条类型：按颜色区分压力（红）/支撑（蓝）
  const RES_COLOR = '#e11d48', SUP_COLOR = '#2f81f7';
  function kindOf(d) {
    const c = (d.lineStyle && d.lineStyle.color) || '';
    return c === RES_COLOR ? 'res' : (c === SUP_COLOR ? 'sup' : null);
  }

  // 最近一个交易日收盘价（用于计算距压力位/支撑位的空间）
  const lastClose = (function () {
    for (let i = rows.length - 1; i >= 0; i--) {
      const c = rows[i].ohlc[1];
      if (c != null && isFinite(c) && c > 0) return +c;
    }
    return null;
  })();

  // 距压力位/距支撑位：取当前图中最近的一条压力/支撑线
  // 距压力位 =（压力位 - 收盘）/ 收盘；距支撑位 =（收盘 - 支撑位）/ 收盘
  function srDistText() {
    if (lastClose == null) return '';
    const data = markData();
    if (!data || !data.length) return '';
    const res = [], sup = [];
    data.forEach(d => {
      const y = (typeof d.yAxis === 'number' && isFinite(d.yAxis)) ? d.yAxis : null;
      if (y == null) return;
      const k = kindOf(d);
      if (k === 'res') res.push(y);
      else if (k === 'sup') sup.push(y);
    });
    const nearest = arr => {
      let best = null, bestAbs = Infinity;
      arr.forEach(y => {
        const diff = Math.abs(y - lastClose);
        if (diff < bestAbs) { bestAbs = diff; best = y; }
      });
      return best;
    };
    const fmt = v => (v >= 0 ? '' : '-') + Math.abs(v).toFixed(2) + '%';
    let txt = '';
    const r = nearest(res);
    if (r != null) txt += '　　{resDist|距压力位 ' + fmt((r - lastClose) / lastClose * 100) + '}';
    const s = nearest(sup);
    if (s != null) txt += '　　{supDist|距支撑位 ' + fmt((lastClose - s) / lastClose * 100) + '}';
    return txt;
  }

  // 左上角标题行：总市值 + TTM PE + MA5 + MA30 + 区间涨跌幅（股票名称/代码已在浮层标题展示，不重复）
  let maIdx = ma5.length - 1;
  const maValText = (arr) => {
    const v = (maIdx >= 0 && maIdx < arr.length) ? arr[maIdx] : null;
    if (v == null) return '—';
    const prev = maIdx > 0 ? arr[maIdx - 1] : null;
    const arrow = prev == null ? '' : (v > prev ? ' ↑' : (v < prev ? ' ↓' : ''));
    return v.toFixed(2) + arrow;
  };
  // 最近一个交易日的 BOLL 上/中/下轨数值（仅在 BOLL 模式追加到 MA30 之后）
  const bollLast = (arr) => {
    for (let i = arr.length - 1; i >= 0; i--) { if (arr[i] != null) return arr[i]; }
    return null;
  };
  const bollTitleText = () => {
    if (!bollOn) return '';
    const f = (v) => (v == null ? '—' : Number(v).toFixed(2));
    return '　　{bup|BOLL上轨: ' + f(bollLast(boll.upper)) + '}' +
           '　　{bmid|BOLL中轨: ' + f(bollLast(boll.mid)) + '}' +
           '　　{blow|BOLL下轨: ' + f(bollLast(boll.lower)) + '}';
  };
  // 指标行富文本配色（字号随自适应结果变化，见 titleRich）
  const TITLE_RICH_COLORS = {
    ma5: '#ffffff', ma30: '#f5c542', bup: '#e11d48', bmid: '#f5a623',
    blow: '#2f81f7', up: '#d93025', down: '#0f9d58', yup: '#d93025',
    ydown: '#0f9d58', yflat: '#9aa4b2', resDist: '#e11d48', supDist: '#2f81f7'
  };
  const titleRich = (fs) => {
    const rich = {};
    Object.keys(TITLE_RICH_COLORS).forEach(k => {
      rich[k] = { color: TITLE_RICH_COLORS[k], fontSize: fs };
    });
    return rich;
  };

  const titleRaw = () => {
    const rangeStat = calcRangeStat();
    return basicTxt +
           '　　{ma5|MA5: ' + maValText(ma5) + '}　　{ma30|MA30: ' + maValText(ma30) + '}' +
           bollTitleText() +
           (rangeStat ? '　　{' + (rangeStat.up ? 'up' : 'down') + '|区间' +
             (rangeStat.up ? '涨幅 ' : '跌幅 ') + rangeStat.pct.toFixed(2) + '%}' : '') +
           yearText +
           srDistText();
  };

  // 指标行自适应：先压缩指标间距（双全角→单全角→半角→无），仍超宽再逐级缩小字号，
  // 使所有指标刚好铺满整行且不溢出 K 线图
  function fitTitle() {
    const raw = titleRaw();
    const avail = Math.max(320,
      ((chart.getWidth && chart.getWidth()) || container.clientWidth || 800) - 34);
    const ctx = (fitTitle._ctx ||
      (fitTitle._ctx = document.createElement('canvas').getContext('2d')));
    const plain = (t) => t.replace(/\{[^|{}]+\|([^}]*)\}/g, '$1');   // 去掉富文本标记后测宽
    const seps = ['　　', '　', ' ', ''];
    const sizes = [12, 11.5, 11, 10.5, 10];
    for (let s = 0; s < sizes.length; s++) {
      ctx.font = sizes[s] + 'px sans-serif';
      for (let i = 0; i < seps.length; i++) {
        const t = raw.split('　　').join(seps[i]);
        if (ctx.measureText(plain(t)).width <= avail) return { text: t, fs: sizes[s] };
      }
    }
    return { text: raw.split('　　').join(''), fs: sizes[sizes.length - 1] };
  }

  function titleOpt() {
    const f = fitTitle();
    return { text: f.text, left: 10, top: 4,
             textStyle: { fontSize: f.fs, color: '#9aa4b2', rich: titleRich(f.fs) } };
  }

  const titleText = () => fitTitle().text;

  function applyTitle() {
    if (chart.isDisposed && chart.isDisposed()) return;
    chart.setOption({ title: titleOpt() });
  }

  // 压力/支撑线增删或拖动后刷新标题（距压力位/距支撑位随之变化）
  function refreshTitle() { applyTitle(); }
  chart.__refreshTitle = applyTitle;

  // 压力/支撑线初始数据（BOLL 模式切换时用于恢复）
  const markLineData = (function () {
    const dbRes = (srLevels && Array.isArray(srLevels.resistance)) ? srLevels.resistance : [];
    const dbSup = (srLevels && Array.isArray(srLevels.support)) ? srLevels.support : [];
    // 初始不自动生成压力/支撑线：只展示已保存的或用户手动新增的线
    // 去重：同一价位只保留一条，避免多条线重叠导致右键删除看似“无响应”
    const uniqLevels = arr => arr.filter((v, i) => arr.findIndex(w => Math.abs(w - v) < 0.005) === i);
    const data = [];
    uniqLevels(dbRes).forEach(y => data.push({
      yAxis: y, symbol: 'none', silent: true,
      lineStyle: { color: '#e11d48', type: 'solid', width: 1.6 },
      label: { formatter: '压力 ' + y.toFixed(2), color: '#e11d48', fontSize: 9,
               position: 'insideEndTop' }
    }));
    uniqLevels(dbSup).forEach(y => data.push({
      yAxis: y, symbol: 'none', silent: true,
      lineStyle: { color: '#2f81f7', type: 'solid', width: 1.6 },
      label: { formatter: '支撑 ' + y.toFixed(2), color: '#2f81f7', fontSize: 9,
               position: 'insideEndBottom' }
    }));
    return data;
  })();

  // K线区高度：原 55% 高度 + 50px（分隔线累计下移 50px）；过矮容器保底留 8px 间距
  const candleGridHeight = (h) => Math.max(100, Math.min(
    Math.round(h * 0.55) + 50, Math.round(h * 0.72 - 36 - 8)));

  chart.setOption({
    animation: false,
    backgroundColor: '#000',
    title: titleOpt(),
    grid: [
      // K线区高度在 55% 基础上增加 50px，使K线区与成交量区之间的分隔线累计下移 50px
      // （窗口过矮时保留至少 8px 间距，避免与成交量区重叠）
      { left: 62, right: 24, top: 36,
        height: candleGridHeight((container.clientHeight || 600)) },
      { left: 62, right: 24, top: '72%', height: '16%' }
    ],
    tooltip: {
      trigger: 'axis', axisPointer: { type: 'cross' },
      formatter: params => {
        if (!params || !params.length) return '';
        const date = params[0].axisValue;
        const k = rows.find(x => x.date === date);
        if (!k) return date;
        const [o, c, lo, hi] = k.ohlc;
        const pct = k.pct_chg;
        const pctColor = pct == null ? '#888' : (pct > 0 ? '#d93025' : (pct < 0 ? '#0f9d58' : '#888'));
        const pctTxt = pct == null ? '—' : (pct > 0 ? '+' : '') + pct.toFixed(2) + '%';
        const amtYi = (k.amount == null) ? null : (k.amount / 100000);   // 千元 → 亿元
        const amtTxt = (amtYi == null) ? '—' : amtYi.toFixed(2) + ' 亿';
        // 换手率 = 成交额 / 流通市值（两者统一换算为亿元再计算）
        // 优先用当日流通市值（circ_mv 单位万元），缺失时回退到 basic 中的最新流通市值
        const circYi = (k.circ_mv != null && isFinite(k.circ_mv)) ? (k.circ_mv / 10000)
                     : ((basic && basic.circ_mv_yi != null) ? Number(basic.circ_mv_yi) : null);
        const turnoverTxt = (amtYi != null && circYi != null && circYi > 0)
                          ? (amtYi / circYi * 100).toFixed(2) + '%' : '—';
        let html = `<b>${date}</b><br/>开 ${o}　收 ${c}<br/>低 ${lo}　高 ${hi}`
                 + `<br/>涨跌 <span style="color:${pctColor}">${pctTxt}</span>`
                 + `<br/>成交额 ${amtTxt}`
                 + `<br/>换手率 ${turnoverTxt}`;
        if (strategyOn && markMap[date]) html += `<br/><span style="color:#f5a623">★ 策略选中: ${markMap[date]}</span>`;
        return html;
      }
    },
    xAxis: [
      { type: 'category', data: dates, gridIndex: 0, boundaryGap: true,
        axisLine: { onZero: false }, splitLine: { show: false }, axisLabel: { show: false } },
      { type: 'category', data: dates, gridIndex: 1, boundaryGap: true,
        axisLabel: { fontSize: 10 } }
    ],
    yAxis: [
      { scale: true, gridIndex: 0 },
      { scale: true, gridIndex: 1, splitNumber: 2,
        axisLabel: { formatter: v => (v / 100000).toFixed(1) + '亿' } },
      // 指数 MA5 叠加图层专用隐藏轴（原始指数点位，每指数一条），与个股价格轴互不影响
      { type: 'value', gridIndex: 0, show: false, min: 0, max: 1 },
      { type: 'value', gridIndex: 0, show: false, min: 0, max: 1 },
      { type: 'value', gridIndex: 0, show: false, min: 0, max: 1 },
      { type: 'value', gridIndex: 0, show: false, min: 0, max: 1 }
    ],
    dataZoom: [
      { type: 'inside', xAxisIndex: [0, 1], start: 0, end: 100 },
      { type: 'slider', xAxisIndex: [0, 1], top: '90%', height: 14, start: 0, end: 100 }
    ],
    series: [
      {
        name: '日K', type: 'candlestick', data: candle, xAxisIndex: 0, yAxisIndex: 0,
        itemStyle: { color: '#d93025', color0: '#0f9d58',
                     borderColor: '#d93025', borderColor0: '#0f9d58' },
        markPoint: {
          symbol: 'triangle', symbolSize: [8, 20], symbolRotate: 180, symbolOffset: [0, -54],
          itemStyle: { color: '#f5a623' },
          label: { show: true, position: 'top', color: '#f5a623', fontSize: 9, formatter: '{b}' },
          silent: true,
          data: strategyOn ? strategyMarks : []
        },
        markLine: { symbol: ['none', 'none'], data: markLineData }
      },
      { name: 'MA5', type: 'line', data: ma5, xAxisIndex: 0, yAxisIndex: 0,
        showSymbol: false, smooth: true, z: 3,
        lineStyle: { width: 1, color: '#ffffff' }, itemStyle: { color: '#ffffff' } },
      { name: 'MA30', type: 'line', data: ma30, xAxisIndex: 0, yAxisIndex: 0,
        showSymbol: false, smooth: true, z: 3,
        lineStyle: { width: 1, color: '#f5c542' }, itemStyle: { color: '#f5c542' } },
      { name: '成交额', type: 'bar', data: amountBars, xAxisIndex: 1, yAxisIndex: 1,
        barWidth: '70%' },
      // 均线测斜率角度图：常驻空系列，避免后续 setOption 追加系列不生效
      { id: 'slope-lines', name: '均线斜率', type: 'custom', z: 4,
        xAxisIndex: 0, yAxisIndex: 0, data: [],
        renderItem: slopeRenderItem }
    ]
  }, true);
  // 十字光标移动时同步左上角均线数值
  chart.on('updateAxisPointer', function (ev) {
    const info = (ev.axesInfo || []).find(a => a.axisDim === 'x');
    if (!info) return;
    const i = (typeof info.value === 'number') ? info.value : dates.indexOf(info.value);
    if (i == null || i < 0 || i >= ma5.length || i === maIdx) return;
    maIdx = i;
    chart.setOption({ title: titleOpt() });
  });
  chart.getZr().on('globalout', function () {
    if (maIdx === ma5.length - 1) return;
    maIdx = ma5.length - 1;
    chart.setOption({ title: titleOpt() });
  });
  // 最高/最低点标签上下文：提供当前锚点，拖动落点后更新区间涨跌幅
  const extremeCtx = {
    anchor: function (key) {
      const idx = extreme[key];
      if (idx < 0 || !rows[idx]) return null;
      const price = key === 'hi' ? rows[idx].ohlc[3] : rows[idx].ohlc[2];
      if (price == null) return null;
      return { date: rows[idx].date, price: +price };
    },
    onMove: function (key, idx) {
      if (!rows[idx] || extreme[key] === idx) return;
      extreme[key] = idx;
      chart.setOption({ title: titleOpt() });
    }
  };
  // 运行时追加未来交易日槽位（首次点击【+预测画线】时调用）
  chart.__extendFutureDates = function (count) {
    if (futureSlots > 0 || !dates.length || (chart.isDisposed && chart.isDisposed())) return;
    const extra = futureTradingDates(dates[dates.length - 1], count && count > 0 ? count : 60);
    if (!extra.length) return;
    dates = dates.concat(extra);
    futureSlots = extra.length;
    chart.setOption({ xAxis: [{ data: dates }, { data: dates }] });
  };
  setupDraggableMarkLines(chart, 0, initTrends, initForecasts, {
    ma5: ma5, ma30: ma30, markLineData: markLineData, boll: boll,
    onToggle: function (on) {
      bollOn = on;
      chart.setOption({ title: titleOpt() });
    }
  }, extremeCtx);
  // 窗口缩放时重绘，并重建压力/支撑抓取带与趋势线手柄
  const resizeHandler = () => {
    chart.resize();
    // 容器高度变化后按同样规则重算 K 线区高度（55% + 50px），保持分隔线下移量不变
    const h = container.clientHeight;
    if (h) chart.setOption({ grid: [{ height: candleGridHeight(h) }] });
    if (chart.__srRebuild) chart.__srRebuild();
  };
  window.addEventListener('resize', resizeHandler);
  chart.__rows = rows;   // 供点击K线时读取该日 OHLC（买卖记录浮层使用）

  // 策略命中标识显隐（顶部【策略命中】全局开关；保留买卖 B/S 标记）
  chart.__strategyOn = strategyOn;
  chart.__setStrategyMarks = function (on, silent) {
    strategyOn = chart.__strategyOn = !!on;
    if (!silent) {
      try { localStorage.setItem(STRATEGY_KEY, strategyOn ? '1' : '0'); } catch (e) {}
    }
    var opt = chart.getOption();
    var mp = (opt.series && opt.series[0] && opt.series[0].markPoint) || {};
    // 带 id 的是买卖标记（trade-*），无 id 的是策略命中标记
    var others = (mp.data || []).filter(function (d) { return d && d.id; });
    chart.setOption({ series: [{ markPoint: { data: others.concat(strategyOn ? strategyMarks : []) } }] });
    if (!silent) {
      window.dispatchEvent(new CustomEvent('kline-strategy-toggle', { detail: { on: strategyOn } }));
    }
  };
  // 其他 K 线图切换全局开关时，同步本图；图表销毁后自动解绑
  function onGlobalStrategyToggle(ev) {
    if (chart.isDisposed && chart.isDisposed()) {
      window.removeEventListener('kline-strategy-toggle', onGlobalStrategyToggle);
      return;
    }
    if (ev && ev.detail && typeof ev.detail.on === 'boolean') {
      chart.__setStrategyMarks(ev.detail.on, true);
    }
  }
  window.addEventListener('kline-strategy-toggle', onGlobalStrategyToggle);

  // 中枢区域显隐（顶部【+中枢框】开关；实时计算，不入库）
  chart.__zhongshuOn = false;
  chart.__setZhongshu = function (on) {
    if (chart.isDisposed && chart.isDisposed()) return;
    chart.__zhongshuOn = !!on;
    // 用 replaceMerge 整体替换 series，确保隐藏时旧框被彻底移除（与 markLine 删除同理）
    var opt = chart.getOption();
    var series = (opt.series || []).map(function (s, i) {
      if (i !== 0) return s;
      var ns = Object.assign({}, s);
      ns.markArea = { silent: true, data: chart.__zhongshuOn ? buildZhongshuMarkArea() : [] };
      return ns;
    });
    chart.setOption({ series: series }, { replaceMerge: ['series'] });
  };

  // 买卖标记：买入日 K 线上方显示 B，卖出日显示 S
  chart.__setTradeMarks = function (records) {
    var opt = chart.getOption();
    var mp = (opt.series && opt.series[0] && opt.series[0].markPoint) || {};
    var base = (mp.data || []).filter(function (d) {
      return !(d && d.id && String(d.id).indexOf('trade-') === 0);
    });
    var idxByDate = {};
    rows.forEach(function (r, i) { idxByDate[r.date] = i; });
    var seen = {}, seenLine = {}, add = [], lineData = [];
    (records || []).forEach(function (t) {
      var raw = String(t.trade_date || '');
      var key = raw.length === 8 ? raw.slice(0, 4) + '-' + raw.slice(4, 6) + '-' + raw.slice(6, 8) : raw;
      var idx = idxByDate[key];
      if (idx === undefined) return;
      var isBuy = t.trade_type === '买入';
      var markKey = key + (isBuy ? 'B' : 'S');
      if (!seen[markKey]) {
        seen[markKey] = true;
        add.push({
          id: 'trade-' + markKey,
          coord: [key, rows[idx].ohlc[3]],   // 当日最高价
          symbol: 'circle',
          symbolSize: 17,
          symbolOffset: [0, -16],
          // 不显示圆形底色，只保留 B/S 文字（红色虚线由 trade-lines 系列绘制）
          itemStyle: { color: 'transparent', borderColor: 'transparent', borderWidth: 0 },
          label: { show: true, formatter: isBuy ? 'B' : 'S',
                   color: '#ffffff',
                   fontSize: 11, fontWeight: 'bold' }
        });
      }
      // 每个交易日只画一条红色虚线连接到 B/S 标记
      if (!seenLine[key]) {
        seenLine[key] = true;
        lineData.push([idx, rows[idx].ohlc[3]]);
      }
    });
    chart.setOption({
      series: [
        { markPoint: { data: base.concat(add) } },
        {
          id: 'trade-lines', name: '买卖连线', type: 'custom',
          z: 3, silent: true, xAxisIndex: 0, yAxisIndex: 0,
          data: lineData,
          renderItem: function (params, api) {
            var p = api.coord([api.value(0), api.value(1)]);
            return {
              type: 'line',
              shape: { x1: p[0], y1: p[1] - 1, x2: p[0], y2: p[1] - 9 },
              style: { stroke: '#e05252', lineWidth: 1, lineDash: [3, 3], fill: 'none' }
            };
          }
        }
      ]
    });
  };
  // ---- 均线斜率线（+测斜率） ----
  // 支持 日K 与 ma5/ma10/ma20/ma30/ma60，可保存多段；点击图中斜线可删除
  const SLOPE_TYPES = ['dayk', 'ma5', 'ma10', 'ma20', 'ma30', 'ma60'];
  // 斜率线段用独立 line 系列绘制（与趋势线同款），便于在 K 线图上直接看到线段
  const SLOPE_SEG_NAME = '__slope_seg__';
  const maCache = { 5: ma5, 30: ma30 };
  function maOf(type) {
    const period = parseInt(String(type || '').toLowerCase().replace(/^ma/, ''), 10);
    if (!period || period < 1) return null;
    if (!maCache[period]) maCache[period] = calcMA(period);
    return maCache[period];
  }
  // 起点/终点取值：日K → 起始日开盘价、结束日收盘价；均线 → 起止日的均线值
  function slopeValue(type, idx, which) {
    if (idx == null || idx < 0 || idx >= rows.length) return null;
    if (type === 'dayk') {
      const r = rows[idx];
      if (!r || !r.ohlc) return null;
      const v = which === 'end' ? r.ohlc[1] : r.ohlc[0];   // ohlc = [开, 收, 最低, 最高]
      return (v == null || !isFinite(v)) ? null : +v;
    }
    const arr = maOf(type);
    if (!arr) return null;
    const v = arr[idx];
    return (v == null || !isFinite(v)) ? null : +v;
  }
  function slopeTypeLabel(type) {
    return type === 'dayk' ? '日K' : String(type).toUpperCase();
  }
  let slopeLines = [];
  // 角度图整体显隐（【+测斜率】按钮再次点击时隐藏，数据保留）
  let slopeVisible = true;
  // 当前测量的角度预览（不落库，仅用于在K线位置绘制角度图层）
  let slopePreview = null;
  // 连线与横轴的夹角（度）：纵轴取相对起点均线的百分比变化，横轴 1 格 = 1 个交易日
  // tanθ = 日均涨跌幅% = (MA2/MA1 − 1) × 100 ÷ 交易日数，故与股价绝对值无关、跨股票可比
  function slopeAngleDeg(v1, v2, days) {
    if (!(v1 > 0) || !(days > 0) || v2 == null || !isFinite(v2)) return null;
    return +((Math.atan(((v2 / v1) - 1) * 100 / days) * 180 / Math.PI).toFixed(4));
  }
  function normalizeSlopeLine(x) {
    if (!x || typeof x !== 'object') return null;
    const lt = String(x.line_type || '').toLowerCase();
    if (SLOPE_TYPES.indexOf(lt) < 0) return null;
    const sd = String(x.start_date || ''), ed = String(x.end_date || '');
    if (!/^\d{4}-\d{2}-\d{2}$/.test(sd) || !/^\d{4}-\d{2}-\d{2}$/.test(ed) || ed <= sd) return null;
    const slope = Number(x.slope);
    if (!isFinite(slope)) return null;
    return { line_type: lt, start_date: sd, end_date: ed, slope: +slope.toFixed(4) };
  }
  // 斜率线绘图数据：日K 取开/收盘价，均线取起止日均线值（含当前测量预览，不落库）
  function slopeSeriesData() {
    const data = [];
    const pushLine = function (l, idx, isPreview) {
      const i1 = dates.indexOf(l.start_date), i2 = dates.indexOf(l.end_date);
      if (i1 < 0 || i2 < 0 || i2 <= i1) return;
      const v1 = slopeValue(l.line_type, i1, 'start');
      const v2 = slopeValue(l.line_type, i2, 'end');
      if (v1 == null || v2 == null) return;
      const ang = slopeAngleDeg(v1, v2, i2 - i1);
      data.push({
        value: [l.start_date, v1, l.end_date, v2],
        lineIndex: isPreview ? -1 : idx,
        isPreview: !!isPreview,
        angleTxt: ang == null ? '' : (ang >= 0 ? '+' : '') + ang.toFixed(2) + '°',
        labelTxt: slopeTypeLabel(l.line_type) + ' 与横轴夹角 ' +
                  (ang == null ? '—' : ang.toFixed(2) + '°')
      });
    };
    slopeLines.forEach(function (l, idx) { pushLine(l, idx, false); });
    if (slopePreview) pushLine(slopePreview, -1, true);
    return data;
  }
  // 斜率线段：与趋势线一致用独立 line 系列绘制（实线，可点击删除）
  function slopeSegSeries(l, idx, isPreview) {
    const i1 = dates.indexOf(l.start_date), i2 = dates.indexOf(l.end_date);
    if (i1 < 0 || i2 < 0 || i2 <= i1) return null;
    const v1 = slopeValue(l.line_type, i1, 'start');
    const v2 = slopeValue(l.line_type, i2, 'end');
    if (v1 == null || v2 == null) return null;
    const color = isPreview ? '#c084fc' : '#9333ea';
    return {
      id: 'slope-seg-' + (isPreview ? 'preview' : idx),
      name: SLOPE_SEG_NAME, type: 'line',
      data: [[l.start_date, v1], [l.end_date, v2]],
      xAxisIndex: 0, yAxisIndex: 0, z: 6,
      showSymbol: true, symbol: 'circle', symbolSize: 5,
      lineStyle: { color: color, width: 2, type: isPreview ? 'dashed' : 'solid' },
      itemStyle: { color: color, borderColor: '#111', borderWidth: 1 }
    };
  }
  // 角度弧线/水平参考线/角度文字（custom 系列，按 K 线坐标定位，随缩放平移）
  function slopeRenderItem(params, api) {
    const empty = { type: 'group', children: [] };
    const raw = (params.data && Array.isArray(params.data.value)) ? params.data.value : [];
    const x1 = raw[0], y1 = raw[1], x2 = raw[2], y2 = raw[3];
    if (x1 == null || x2 == null || y1 == null || y2 == null) return empty;
    const p1 = api.coord([x1, y1]);
    const p2 = api.coord([x2, y2]);
    if (!p1 || !p2) return empty;
    if (!isFinite(p1[0]) || !isFinite(p1[1]) || !isFinite(p2[0]) || !isFinite(p2[1])) return empty;
    const dx = p2[0] - p1[0];
    const dy = p2[1] - p1[1];                 // 屏幕坐标：向上为负
    const angRad = Math.atan2(-dy, dx);       // 连线与横轴的实际夹角（弧度）
    const r = Math.max(18, Math.min(48, Math.abs(dx) / 4));
    const arcPts = [];
    const steps = 24;
    for (let k = 0; k <= steps; k++) {
      const t = angRad * k / steps;
      arcPts.push([p1[0] + r * Math.cos(t), p1[1] - r * Math.sin(t)]);
    }
    const mid = [(p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2];
    const lx = p1[0] + (r + 14) * Math.cos(angRad / 2);
    const ly = p1[1] - (r + 14) * Math.sin(angRad / 2);
    const isPreview = !!(params.data && params.data.isPreview);
    const mainColor = isPreview ? '#c084fc' : '#9333ea';
    const accColor = isPreview ? '#e9d5ff' : '#d8b4fe';
    return {
      type: 'group',
      children: [
        // 0° 横轴（从 O 点水平向右）
        { type: 'line',
          shape: { x1: p1[0], y1: p1[1], x2: p2[0], y2: p1[1] },
          style: { stroke: '#8b96a6', lineWidth: 1, fill: 'none', lineDash: [3, 3] } },
        // 夹角弧线
        { type: 'polyline', shape: { points: arcPts },
          style: { stroke: accColor, lineWidth: 1.6, fill: 'none' } },
        { type: 'circle', shape: { cx: p1[0], cy: p1[1], r: 2.5 },
          style: { fill: mainColor } },
        { type: 'circle', shape: { cx: p2[0], cy: p2[1], r: 2.5 },
          style: { fill: mainColor } },
        // 角度数值（标在弧线开口处）
        { type: 'text',
          style: { text: (params.data && params.data.angleTxt) || '',
                   x: lx, y: ly, fill: accColor,
                   fontSize: 12, fontWeight: 'bold', textVerticalAlign: 'middle' } },
        // 测量对象 + 角度说明
        { type: 'text',
          style: { text: (params.data && params.data.labelTxt) || '',
                   x: mid[0], y: mid[1] - 8, fill: mainColor,
                   fontSize: 10, textAlign: 'center', textVerticalAlign: 'bottom' } }
      ]
    };
  }
  // 【测斜率】按钮状态：图中存在斜率线时黄框高亮，全部删除后还原
  function syncSlopeButtonState() {
    const dom = chart.getDom && chart.getDom();
    if (!dom || !dom.closest) return;
    const scope = dom.closest('.kline-modal') || document;
    const active = slopeLines.length > 0;
    scope.querySelectorAll('[data-slope-tool], #slopeToolBtn').forEach(function (b) {
      b.style.borderColor = active ? '#eab308' : '';
      b.style.color = active ? '#eab308' : '';
    });
  }
  // 角度图层显隐：按当前选择的均线与起止日期，在对应K线位置绘制角度示意（不落库）
  chart.__showSlopeAngle = function (type, sd, ed) {
    if (chart.isDisposed && chart.isDisposed()) return false;
    const res = chart.__calcSlope ? chart.__calcSlope(type, sd, ed) : null;
    if (!res) { chart.__hideSlopeAngle(); return false; }
    slopePreview = { line_type: String(type).toLowerCase(), start_date: sd, end_date: ed };
    renderSlopeLines();
    return true;
  };
  chart.__hideSlopeAngle = function () {
    if (!slopePreview) return;
    slopePreview = null;
    renderSlopeLines();
  };
  // 重绘斜率图层：线段（line 系列，同趋势线）+ 角度弧线与文字（custom 系列）
  function renderSlopeLines() {
    if (chart.isDisposed && chart.isDisposed()) return;
    const opt = chart.getOption();
    const series = (opt.series || []).filter(function (s) {
      return s && s.name !== SLOPE_SEG_NAME;
    });
    if (slopeVisible) {
      slopeLines.forEach(function (l, idx) {
        const s = slopeSegSeries(l, idx, false);
        if (s) series.push(s);
      });
      if (slopePreview) {
        const s = slopeSegSeries(slopePreview, -1, true);
        if (s) series.push(s);
      }
    }
    // 常驻 custom 系列：整体重建定义，确保 replaceMerge 之后仍能画角度弧线
    const angleSeries = {
      id: 'slope-lines', name: '均线斜率', type: 'custom', z: 4,
      xAxisIndex: 0, yAxisIndex: 0,
      data: slopeVisible ? slopeSeriesData() : [],
      renderItem: slopeRenderItem
    };
    const ai = series.findIndex(function (s) { return s && s.id === 'slope-lines'; });
    if (ai >= 0) series[ai] = angleSeries; else series.push(angleSeries);
    chart.setOption({ series: series }, { replaceMerge: ['series'] });
    syncSlopeButtonState();
  }
  function saveSlopeLines() {
    const ctx = chart.__slopeCtx;
    if (!ctx || !ctx.code || !ctx.lineApi) return;
    fetch(ctx.lineApi, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code: ctx.code, slope_lines: slopeLines })
    }).then(function (r) { if (!r.ok) console.warn('[slope-lines] 保存失败 HTTP ' + r.status); })
      .catch(function (err) { console.warn('[slope-lines] 保存失败', err); });
  }
  function notifySlopeChange() {
    if (typeof chart.__onSlopeChange === 'function') chart.__onSlopeChange();
  }
  chart.__slopeLines = function () {
    return slopeLines.map(function (l) {
      return { line_type: l.line_type, start_date: l.start_date,
               end_date: l.end_date, slope: l.slope };
    });
  };
  // 设置斜率线（加载数据库数据时调用；ctx 提供保存接口与代码）
  chart.__setSlopeLines = function (list, ctx) {
    if (ctx) chart.__slopeCtx = ctx;
    slopeLines = (Array.isArray(list) ? list : []).map(normalizeSlopeLine).filter(Boolean)
      .map(function (l) {
        // 统一按夹角口径重算，兼容历史按价格差（元/交易日）存储的旧斜率值
        const i1 = dates.indexOf(l.start_date), i2 = dates.indexOf(l.end_date);
        if (i1 < 0 || i2 < 0 || i2 <= i1) return l;
        const ang = slopeAngleDeg(slopeValue(l.line_type, i1, 'start'),
                                  slopeValue(l.line_type, i2, 'end'), i2 - i1);
        return ang == null ? l : { line_type: l.line_type, start_date: l.start_date,
                                   end_date: l.end_date, slope: ang };
      });
    renderSlopeLines();
    notifySlopeChange();
  };
  // 计算某均线（或日K）起止日连线与横轴的夹角（度）：tanθ = 日均涨跌幅%
  chart.__calcSlope = function (type, sd, ed) {
    const i1 = dates.indexOf(sd), i2 = dates.indexOf(ed);
    if (i1 < 0 || i2 < 0 || i2 <= i1) return null;
    const v1 = slopeValue(type, i1, 'start');
    const v2 = slopeValue(type, i2, 'end');
    if (v1 == null || v2 == null) return null;
    const angle = slopeAngleDeg(v1, v2, i2 - i1);
    if (angle == null) return null;
    return { slope: angle, angle: angle, start_value: v1, end_value: v2, days: i2 - i1,
             pct_per_day: +(((v2 / v1) - 1) * 100 / (i2 - i1)).toFixed(4) };
  };
  chart.__addSlopeLine = function (line) {
    const n = normalizeSlopeLine(line);
    if (!n) return false;
    const dupIdx = slopeLines.findIndex(function (l) {
      return l.line_type === n.line_type && l.start_date === n.start_date &&
             l.end_date === n.end_date;
    });
    // 同一均线 + 同一区间：视为重新测量，刷新角度值而非报错
    if (dupIdx >= 0) {
      slopeLines[dupIdx] = n;
      renderSlopeLines();
      saveSlopeLines();
      notifySlopeChange();
      return 'updated';
    }
    slopeLines.push(n);
    renderSlopeLines();
    saveSlopeLines();
    notifySlopeChange();
    return true;
  };
  chart.__deleteSlopeLine = function (idx) {
    if (idx < 0 || idx >= slopeLines.length) return;
    slopeLines.splice(idx, 1);
    renderSlopeLines();
    saveSlopeLines();
    notifySlopeChange();
  };
  // 清空全部斜率线：【测斜率】按钮再次点击时取消展示，并同步删除已保存的线段
  chart.__clearSlopeLines = function () {
    if (!slopeLines.length) return false;
    slopeLines = [];
    slopePreview = null;
    renderSlopeLines();
    saveSlopeLines();
    notifySlopeChange();
    return true;
  };
  // 角度图整体显隐：【+测斜率】按钮再次点击时隐藏（数据保留，不删除）
  chart.__setSlopeVisible = function (on) {
    slopeVisible = !!on;
    renderSlopeLines();
  };
  chart.__isSlopeVisible = function () { return slopeVisible; };
  // 点击图中斜率线段（或角度图层）：确认后删除（预览线不可删）
  chart.on('click', function (p) {
    if (!p) return;
    const sid = String(p.seriesId || '');
    let idx = -1;
    if (sid.indexOf('slope-seg-') === 0) {
      const tail = sid.slice('slope-seg-'.length);
      idx = (tail === 'preview') ? -1 : Number(tail);
    } else if (sid === 'slope-lines' || p.seriesName === '均线斜率') {
      idx = (p.data && typeof p.data.lineIndex === 'number') ? p.data.lineIndex : -1;
    }
    if (!(idx >= 0)) return;
    if (window.confirm('删除这条斜率线？')) chart.__deleteSlopeLine(idx);
  });

  container._echart = chart;
  container._resizeHandler = resizeHandler;
}

// ---- 浮层标题（全站统一）：名称 + 代码；行业板块小浮层独立位于标题栏上方 ----
var TITLE_STYLE_ID = 'kline-title-ind-style';
function ensureTitleStyle() {
  if (document.getElementById(TITLE_STYLE_ID)) return;
  var st = document.createElement('style');
  st.id = TITLE_STYLE_ID;
  st.textContent =
    '.km-ind-panel{display:flex;flex-wrap:wrap;align-items:center;gap:6px;' +
    'width:auto;max-width:calc(100% - 28px);margin:8px 14px 0;' +
    'padding:4px 10px;border-radius:8px;background:rgba(22,26,34,.55);' +
    'border:1px solid rgba(255,255,255,.14);box-shadow:0 4px 14px rgba(0,0,0,.25);' +
    '-webkit-backdrop-filter:blur(6px);backdrop-filter:blur(6px);' +
    'font-size:12px;line-height:1.5;flex-shrink:0;}' +
    '.km-ind-panel .km-ind-panel-title{color:#e6e9ef;font-size:14px;font-weight:600;' +
    'white-space:nowrap;margin-right:4px;}' +
    '.km-ind-panel .km-ind-panel-right{display:flex;flex-wrap:wrap;align-items:center;' +
    'gap:4px;margin-left:auto;justify-content:flex-end;min-width:0;}' +
    '.km-ind-panel .km-ind-panel-lb{color:rgba(255,255,255,.6);font-size:11px;' +
    'margin-right:2px;white-space:nowrap;}' +
    '.km-ind-panel .km-ind-panel-tags{display:flex;flex-wrap:wrap;gap:4px;' +
    'justify-content:flex-end;min-width:0;}' +
    '.km-ind-panel .km-ind-panel-tag{display:inline-block;padding:1px 7px;' +
    'border-radius:9px;font-size:11px;line-height:16px;white-space:nowrap;' +
    'color:#e8edf5;background:rgba(255,255,255,.1);' +
    'border:1px solid rgba(255,255,255,.18);}' +
    '.km-ind-panel .km-ind-panel-tag.is-holder{color:#ff6b81;' +
    'background:rgba(225,29,72,.2);border-color:rgba(244,63,94,.55);font-weight:600;}' +
    // 「机构重仓 / 基金重仓 / 社保持股」用红色突出（其余标签不标红）
    '.km-ind-panel .km-ind-panel-tag.is-hot{color:#ff6b81;' +
    'background:rgba(225,29,72,.2);border-color:rgba(244,63,94,.55);font-weight:600;}';
  document.head.appendChild(st);
}
// 行业/股东标签标红名单：只有「机构重仓」「基金重仓」「社保持股」三个标签用红底红字，
// 其余标签（含聚合后的「资金面标签」）一律用灰色普通样式
var RED_HIGHLIGHT_TAGS = ['机构重仓', '基金重仓', '社保持股', '社保持仓'];
function escapeTitleHtml(s) {
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
// 渲染浮层标题：标题并入行业标签栏最左端（同一行），功能按钮行不再重复显示标题。
// industry 支持字符串或数组，最多展示 10 个标签；holderTags 为股东标签（如“社保持股”）。
function renderTitle(el, name, code, industry, holderTags) {
  if (!el) return;
  ensureTitleStyle();
  var text = (name ? name + ' ' : '') + (code || '');
  el.textContent = text;         // 保留原元素文本，兼容外部读取
  var card = el.closest ? el.closest('.kline-modal-card') : null;
  if (!card) { el.style.display = ''; return; }   // 非浮层场景保持原样
  el.style.display = 'none';     // 标题已并入行业标签栏，原位置隐藏
  var head = el.closest('.kline-modal-head');
  if (head) head.style.justifyContent = 'flex-end';   // 标题隐藏后功能按钮靠右

  var panel = card.querySelector('.km-ind-panel');
  if (!panel) {
    panel = document.createElement('div');
    panel.className = 'km-ind-panel';
    card.insertBefore(panel, card.firstChild);   // 独立成行，位于功能栏上方
  }
  var list = Array.isArray(industry) ? industry : (industry ? [industry] : []);
  list = list.filter(function (s) { return s != null && String(s).trim(); })
             .map(function (s) { return String(s).trim(); })
             .slice(0, 10);
  var holders = Array.isArray(holderTags) ? holderTags : (holderTags ? [holderTags] : []);
  holders = holders.filter(function (s) { return s != null && String(s).trim(); })
                   .map(function (s) { return String(s).trim(); })
                   .slice(0, 5);
  var html = '<span class="km-ind-panel-title">' + escapeTitleHtml(text) + '</span>';
  if (list.length || holders.length) {
    var htags = holders.map(function (nm) {
      var hcls = RED_HIGHLIGHT_TAGS.indexOf(nm) >= 0 ? ' is-holder' : '';
      return '<span class="km-ind-panel-tag' + hcls + '">' + escapeTitleHtml(nm) + '</span>';
    }).join('');
    var tags = list.map(function (nm) {
      var cls = RED_HIGHLIGHT_TAGS.indexOf(nm) >= 0 ? ' is-hot' : '';
      return '<span class="km-ind-panel-tag' + cls + '">' + escapeTitleHtml(nm) + '</span>';
    }).join('');
    html += '<span class="km-ind-panel-right">' +
      '<span class="km-ind-panel-lb">' + (list.length ? '行业板块' : '标签') + '</span>' +
      '<span class="km-ind-panel-tags">' + htags + tags + '</span></span>';
  }
  panel.innerHTML = html;
}

// ---- 均线斜率测量卡片（+测斜率，全站统一） ----
var SLOPE_STYLE_ID = 'kline-slope-style';
function ensureSlopeStyle() {
  if (document.getElementById(SLOPE_STYLE_ID)) return;
  var st = document.createElement('style');
  st.id = SLOPE_STYLE_ID;
  st.textContent =
    '.kslope-card{position:absolute;top:10px;right:14px;z-index:20;width:322px;' +
    'box-sizing:border-box;padding:10px 12px;border-radius:8px;' +
    'background:#151b23;border:1px solid #2f3a48;color:#d6dee8;font-size:12px;' +
    'box-shadow:0 8px 24px rgba(0,0,0,.55);}' +
    '.kslope-card .ksl-head{display:flex;align-items:center;justify-content:space-between;' +
    'margin-bottom:8px;font-size:13px;font-weight:600;color:#fff;}' +
    '.kslope-card .ksl-close{background:none;border:none;color:#9aa4b2;font-size:18px;' +
    'line-height:1;cursor:pointer;padding:0 2px;}' +
    '.kslope-card .ksl-close:hover{color:#fff;}' +
    '.kslope-card .ksl-row{display:flex;align-items:center;gap:6px;margin:6px 0;}' +
    '.kslope-card .ksl-row label{color:#8b96a6;white-space:nowrap;}' +
    '.kslope-card select,.kslope-card input[type=date]{background:#0f141a;' +
    'border:1px solid #33404f;border-radius:4px;color:#d6dee8;font-size:12px;' +
    'padding:3px 6px;min-width:0;}' +
    '.kslope-card .ksl-start,.kslope-card .ksl-end{flex:1;}' +
    '.kslope-card .ksl-actions{display:flex;align-items:center;justify-content:space-between;' +
    'gap:8px;margin-top:8px;}' +
    '.kslope-card .ksl-ok{flex:0 0 auto;white-space:nowrap;background:#1a73e8;border:none;color:#fff;' +
    'border-radius:4px;padding:4px 14px;cursor:pointer;font-size:12px;}' +
    '.kslope-card .ksl-ok:hover{background:#2b82f6;}' +
    '.kslope-card .ksl-tip{flex:1;min-width:0;text-align:right;color:#7c8796;font-size:10px;' +
    'line-height:1.3;}' +
    '.kslope-card .ksl-list{margin-top:8px;border-top:1px solid #26303c;' +
    'padding-top:6px;max-height:150px;overflow:auto;}' +
    '.kslope-card .ksl-item{display:flex;align-items:center;justify-content:space-between;' +
    'gap:6px;padding:3px 0;border-bottom:1px dashed #222b36;font-size:11px;}' +
    '.kslope-card .ksl-del{background:none;border:none;color:#e11d48;cursor:pointer;' +
    'font-size:11px;padding:0 2px;}' +
    '.kslope-card .ksl-del:hover{color:#ff6b81;}' +
    '.kslope-card .ksl-empty{color:#7c8796;font-size:11px;padding:4px 0;}';
  document.head.appendChild(st);
}

// 打开均线斜率测量卡片：host 为图表容器（.kline-modal-body），
// chart 为 KlineChart.render 返回的 ECharts 实例（容器 _echart）。
function openSlopeEditor(opts) {
  opts = opts || {};
  var host = opts.host, chart = opts.chart;
  if (!host || !chart || !chart.__addSlopeLine) return;
  ensureSlopeStyle();
  var old = host.querySelector('.kslope-card');
  if (old && old.parentNode) old.parentNode.removeChild(old);

  var dates = ((chart.__rows || []).map(function (r) { return r.date; }));
  var first = dates.length ? dates[0] : '';
  var last = dates.length ? dates[dates.length - 1] : '';
  var startDef = dates.length ? dates[Math.max(0, dates.length - 31)] : '';

  var card = document.createElement('div');
  card.className = 'kslope-card';
  card.innerHTML =
    '<div class="ksl-head"><span>斜率测量（角度）</span>' +
    '<button type="button" class="ksl-close" title="关闭">×</button></div>' +
    '<div class="ksl-row"><label>均线</label>' +
    '<select class="ksl-type">' +
      '<option value="dayk">日K</option>' +
      '<option value="ma5" selected>MA5</option><option value="ma10">MA10</option>' +
      '<option value="ma20">MA20</option><option value="ma30">MA30</option>' +
      '<option value="ma60">MA60</option></select></div>' +
    '<div class="ksl-row"><label>区间</label>' +
    '<input type="date" class="ksl-start" value="' + startDef + '" min="' + first + '" max="' + last + '">' +
    '<span>~</span>' +
    '<input type="date" class="ksl-end" value="' + last + '" min="' + first + '" max="' + last + '">' +
    '</div>' +
    '<div class="ksl-actions"><button type="button" class="ksl-ok">确定</button>' +
    '<span class="ksl-tip">紫虚线＝当前测量，确定后紫色实线；再点【测斜率】隐藏</span></div>' +
    '<div class="ksl-list"></div>';
  host.appendChild(card);

  var listEl = card.querySelector('.ksl-list');
  function refreshList() {
    var lines = chart.__slopeLines ? chart.__slopeLines() : [];
    if (!lines.length) {
      listEl.innerHTML = '<div class="ksl-empty">暂无斜率线</div>';
      return;
    }
    listEl.innerHTML = lines.map(function (l, i) {
      return '<div class="ksl-item"><span>' +
        (l.line_type === 'dayk' ? '日K' : l.line_type.toUpperCase()) + '　' +
        l.start_date + ' ~ ' + l.end_date + '　角度 ' +
        Number(l.slope).toFixed(2) + '°</span>' +
        '<button type="button" class="ksl-del" data-i="' + i + '">删除</button></div>';
    }).join('');
    listEl.querySelectorAll('.ksl-del').forEach(function (b) {
      b.addEventListener('click', function () {
        chart.__deleteSlopeLine(Number(b.getAttribute('data-i')));
        refreshList();
      });
    });
  }
  function closeEditor() {
    if (chart.__onSlopeChange === refreshList) chart.__onSlopeChange = null;
    if (card.parentNode) card.parentNode.removeChild(card);
    // 关闭卡片时同步移除角度示意图层
    if (chart.__hideSlopeAngle) chart.__hideSlopeAngle();
  }
  // 按当前「均线 / 起止日期」刷新角度示意图层（O 点＝起始日，横轴＝0 水平线，B 点＝结束日）
  function updateSchematic() {
    var t = card.querySelector('.ksl-type').value;
    var sd = card.querySelector('.ksl-start').value;
    var ed = card.querySelector('.ksl-end').value;
    if (!sd || !ed || ed <= sd) { if (chart.__hideSlopeAngle) chart.__hideSlopeAngle(); return; }
    if (!chart.__showSlopeAngle) return;
    chart.__showSlopeAngle(t, sd, ed);
  }
  ['.ksl-type', '.ksl-start', '.ksl-end'].forEach(function (sel) {
    var el = card.querySelector(sel);
    if (!el) return;
    el.addEventListener('change', updateSchematic);
    el.addEventListener('input', updateSchematic);
  });
  card.querySelector('.ksl-close').addEventListener('click', closeEditor);
  card.querySelector('.ksl-ok').addEventListener('click', function () {
    var type = card.querySelector('.ksl-type').value;
    var sd = card.querySelector('.ksl-start').value;
    var ed = card.querySelector('.ksl-end').value;
    if (!sd || !ed) { alert('请选择起点和终点日期'); return; }
    if (ed <= sd) { alert('终点日期须晚于起点日期'); return; }
    var res = chart.__calcSlope ? chart.__calcSlope(type, sd, ed) : null;
    if (!res) { alert('所选区间的均线数据不足，请调整日期'); return; }
    var ok = chart.__addSlopeLine({ line_type: type, start_date: sd, end_date: ed,
                                    slope: res.slope });
    if (ok === false) { alert('斜率线保存失败，请检查所选区间'); return; }
    refreshList();
    // 已保存为正式斜率线（紫色实线），移除紫色虚线预览，避免重复绘制
    if (chart.__hideSlopeAngle) chart.__hideSlopeAngle();
  });
  chart.__onSlopeChange = refreshList;
  refreshList();
  // 打开卡片即按默认区间展示角度示意图层
  updateSchematic();
}

// 【+测斜率】按钮开关：已有斜率线（按钮黄框）→ 再次点击取消展示并删除斜率线，按钮复原；
// 卡片已展开但还没斜率线 → 关闭卡片并取消角度示意；否则打开卡片开始测量
function toggleSlopeEditor(opts) {
  opts = opts || {};
  var host = opts.host, chart = opts.chart;
  if (!host || !chart || !chart.__addSlopeLine) return;
  var card = host.querySelector('.kslope-card');
  var lines = (chart.__slopeLines && chart.__slopeLines()) || [];
  if (lines.length) {
    if (card) {
      var closeBtn = card.querySelector('.ksl-close');
      if (closeBtn) closeBtn.click();
      else if (card.parentNode) card.parentNode.removeChild(card);
    }
    if (chart.__hideSlopeAngle) chart.__hideSlopeAngle();
    if (chart.__clearSlopeLines) chart.__clearSlopeLines();
    return;
  }
  if (card) {
    // 复用卡片关闭逻辑（解绑刷新回调、移除卡片、移除角度示意图层）
    var closeBtn = card.querySelector('.ksl-close');
    if (closeBtn) closeBtn.click();
    else if (card.parentNode) card.parentNode.removeChild(card);
    if (chart.__hideSlopeAngle) chart.__hideSlopeAngle();
    if (chart.__setSlopeVisible) chart.__setSlopeVisible(false);
    return;
  }
  if (chart.__setSlopeVisible) chart.__setSlopeVisible(true);
  openSlopeEditor(opts);
}

// ---- 均线对比卡片（叠加任意股票的 MA5 / MA30，粉色线） ----
var MA_COMPARE_KEY = 'cmp';
var MA_COMPARE_COLOR = '#ff4fa3';
var MA_COMPARE_STYLE_ID = 'kline-ma-compare-style';
function ensureMaCompareStyle() {
  if (document.getElementById(MA_COMPARE_STYLE_ID)) return;
  var st = document.createElement('style');
  st.id = MA_COMPARE_STYLE_ID;
  st.textContent =
    '.kmc-card{position:absolute;top:10px;right:14px;z-index:20;width:300px;' +
    'box-sizing:border-box;padding:10px 12px;border-radius:8px;' +
    'background:#151b23;border:1px solid #2f3a48;color:#d6dee8;font-size:12px;' +
    'box-shadow:0 8px 24px rgba(0,0,0,.55);}' +
    '.kmc-card .kmc-head{display:flex;align-items:center;justify-content:space-between;' +
    'margin-bottom:8px;font-size:13px;font-weight:600;color:#fff;}' +
    '.kmc-card .kmc-close{background:none;border:none;color:#9aa4b2;font-size:18px;' +
    'line-height:1;cursor:pointer;padding:0 2px;}' +
    '.kmc-card .kmc-close:hover{color:#fff;}' +
    '.kmc-card .kmc-row{display:flex;align-items:center;gap:6px;margin:6px 0;}' +
    '.kmc-card .kmc-row label{color:#8b96a6;white-space:nowrap;}' +
    '.kmc-card input[type=text],.kmc-card select{background:#0f141a;border:1px solid #33404f;' +
    'border-radius:4px;color:#d6dee8;font-size:12px;padding:3px 6px;min-width:0;}' +
    '.kmc-card .kmc-code{flex:1;}' +
    '.kmc-card .kmc-ma{flex:0 0 auto;}' +
    '.kmc-card .kmc-ok,.kmc-card .kmc-clear{flex:0 0 auto;white-space:nowrap;border:none;' +
    'border-radius:4px;padding:4px 12px;cursor:pointer;font-size:12px;}' +
    '.kmc-card .kmc-ok{background:#1a73e8;color:#fff;}' +
    '.kmc-card .kmc-ok:hover{background:#2b82f6;}' +
    '.kmc-card .kmc-clear{background:#243141;color:#c9d4e3;}' +
    '.kmc-card .kmc-clear:hover{background:#2f3f52;}' +
    '.kmc-card .kmc-tip{margin-top:2px;color:#7c8796;font-size:10.5px;line-height:1.4;min-height:15px;}' +
    '.kmc-card .kmc-sug{display:none;max-height:158px;overflow-y:auto;margin:-2px 0 6px;' +
    'border:1px solid #33404f;border-radius:4px;background:#0f141a;}' +
    '.kmc-card .kmc-sug-item{display:flex;align-items:center;gap:6px;padding:3px 7px;cursor:pointer;}' +
    '.kmc-card .kmc-sug-item:hover,.kmc-card .kmc-sug-item.active{background:#1f2b39;}' +
    '.kmc-card .kmc-sug-name{flex:1;color:#d6dee8;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}' +
    '.kmc-card .kmc-sug-code{color:#7c8796;font-size:11px;}' +
    '.kmc-card .kmc-sug-tag{color:#ffb02e;font-size:10px;border:1px solid #6b5420;' +
    'border-radius:3px;padding:0 3px;line-height:14px;}';
  document.head.appendChild(st);
}

// 打开【均线对比】卡片：host 为图表容器（.kline-modal-body），chart 为 ECharts 实例
function openMaCompare(opts) {
  opts = opts || {};
  var host = opts.host, chart = opts.chart;
  if (!host || !chart || !chart.__setIndexOverlay) return;
  var onChange = typeof opts.onChange === 'function' ? opts.onChange : function () {};
  ensureMaCompareStyle();
  var old = host.querySelector('.kmc-card');
  if (old && old.parentNode) old.parentNode.removeChild(old);

  var card = document.createElement('div');
  card.className = 'kmc-card';
  card.innerHTML =
    '<div class="kmc-head"><span>均线对比</span>' +
    '<button type="button" class="kmc-close" title="关闭">×</button></div>' +
    '<div class="kmc-row"><label>标的</label>' +
    '<input type="text" class="kmc-code" placeholder="股票/ETF 名称或代码，如 沪深300ETF / 510300"></div>' +
    '<div class="kmc-sug"></div>' +
    '<div class="kmc-row"><label>均线</label>' +
    '<select class="kmc-ma"><option value="5" selected>MA5</option>' +
    '<option value="30">MA30</option></select>' +
    '<button type="button" class="kmc-ok">确定</button>' +
    '<button type="button" class="kmc-clear">清除</button></div>' +
    '<div class="kmc-tip"></div>';
  host.appendChild(card);

  var codeEl = card.querySelector('.kmc-code');
  var maEl = card.querySelector('.kmc-ma');
  var tipEl = card.querySelector('.kmc-tip');
  var sugEl = card.querySelector('.kmc-sug');
  var sugItems = [], activeIdx = -1, sugTimer = null, pickedCode = '';
  function tip(text) { tipEl.textContent = text || ''; }
  codeEl.focus();

  // ---- 名称联想：输入股票/ETF 名称或代码时给出候选，点击或回车选中 ----
  function escHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }
  function hideSug() { sugEl.style.display = 'none'; sugEl.innerHTML = ''; sugItems = []; activeIdx = -1; }
  function renderSug(items) {
    sugItems = items || [];
    activeIdx = -1;
    if (!sugItems.length) { hideSug(); return; }
    sugEl.innerHTML = sugItems.map(function (it, i) {
      return '<div class="kmc-sug-item" data-i="' + i + '">' +
             '<span class="kmc-sug-name">' + escHtml(it.name) + '</span>' +
             '<span class="kmc-sug-code">' + escHtml(it.ts_code) + '</span>' +
             (it.kind === 'etf' ? '<span class="kmc-sug-tag">ETF</span>' : '') + '</div>';
    }).join('');
    sugEl.style.display = 'block';
  }
  function search(kw) {
    fetch('/api/ma_compare_search?kw=' + encodeURIComponent(kw))
      .then(function (r) { return r.json(); })
      .then(function (d) { if (d && d.ok) renderSug(d.items); else hideSug(); })
      .catch(function () { hideSug(); });
  }
  function pick(item) {
    codeEl.value = item.name;
    pickedCode = item.ts_code;
    hideSug();
    apply();
  }

  // 该股票与本图重叠的交易日数（无重叠则无法叠加，直接提示）
  function overlapCount(dates) {
    var rows = chart.__rows || [];
    var has = {};
    rows.forEach(function (r) { has[r.date] = 1; });
    var n = 0;
    (dates || []).forEach(function (d) { if (has[d]) n++; });
    return n;
  }
  function apply() {
    var kw = pickedCode || codeEl.value.trim();
    var ma = maEl.value;
    if (!kw) { tip('请输入股票/ETF 名称或代码'); return; }
    tip('加载中…');
    fetch('/api/stock_ma_overlay?code=' + encodeURIComponent(kw) + '&ma=' + encodeURIComponent(ma))
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d || !d.ok) { tip((d && d.error) || '未找到该股票'); return; }
        if (chart.isDisposed && chart.isDisposed()) return;
        var label = (d.stock_name || d.ts_code) + ' MA' + ma;
        if (overlapCount(d.dates) < 2) { tip(label + ' 与当前K线无重叠交易日'); return; }
        chart.__setIndexOverlay(MA_COMPARE_KEY, { label: label, color: MA_COMPARE_COLOR,
                                                  dates: d.dates, values: d.values });
        onChange(true);
        tip('已叠加 ' + label + '（粉色），再次点【均线对比】可取消');
      })
      .catch(function () { tip('加载失败，请稍后重试'); });
  }
  card.querySelector('.kmc-ok').addEventListener('click', apply);
  codeEl.addEventListener('input', function () {
    pickedCode = '';                       // 手动改动后以输入内容为准
    clearTimeout(sugTimer);
    var kw = codeEl.value.trim();
    if (!kw) { hideSug(); return; }
    sugTimer = setTimeout(function () { search(kw); }, 180);
  });
  // mousedown 先于 blur 触发，避免候选框被提前关掉
  sugEl.addEventListener('mousedown', function (e) {
    var it = e.target.closest ? e.target.closest('.kmc-sug-item') : null;
    if (!it) return;
    e.preventDefault();
    var item = sugItems[+it.getAttribute('data-i')];
    if (item) pick(item);
  });
  codeEl.addEventListener('blur', function () { setTimeout(hideSug, 150); });
  codeEl.addEventListener('keydown', function (e) {
    if (sugEl.style.display === 'block' && sugItems.length) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        activeIdx = e.key === 'ArrowDown'
          ? Math.min(activeIdx + 1, sugItems.length - 1)
          : Math.max(activeIdx - 1, 0);
        Array.prototype.forEach.call(sugEl.children, function (el, i) {
          el.classList.toggle('active', i === activeIdx);
        });
        return;
      }
      if (e.key === 'Escape') { hideSug(); return; }
      if (e.key === 'Enter' && activeIdx >= 0) {
        e.preventDefault();
        pick(sugItems[activeIdx]);
        return;
      }
    }
    if (e.key === 'Enter') apply();       // 未选候选时按输入内容直接查询
  });
  maEl.addEventListener('change', function () { if (codeEl.value.trim()) apply(); });
  card.querySelector('.kmc-clear').addEventListener('click', function () {
    chart.__setIndexOverlay(MA_COMPARE_KEY, null);
    onChange(false);
    tip('已清除对比线');
  });
  card.querySelector('.kmc-close').addEventListener('click', function () {
    if (card.parentNode) card.parentNode.removeChild(card);
  });
}

// 【均线对比】按钮开关：已有对比线 → 取消展示并收起卡片；无对比线 → 打开卡片
function toggleMaCompare(opts) {
  opts = opts || {};
  var host = opts.host, chart = opts.chart;
  if (!host || !chart || !chart.__setIndexOverlay) return;
  var onChange = typeof opts.onChange === 'function' ? opts.onChange : function () {};
  var card = host.querySelector('.kmc-card');
  if (chart.__hasIndexOverlay && chart.__hasIndexOverlay(MA_COMPARE_KEY)) {
    chart.__setIndexOverlay(MA_COMPARE_KEY, null);
    if (card && card.parentNode) card.parentNode.removeChild(card);
    onChange(false);
    return;
  }
  if (card) {                      // 卡片已展开但还没有对比线：收起卡片
    if (card.parentNode) card.parentNode.removeChild(card);
    return;
  }
  openMaCompare({ host: host, chart: chart, onChange: onChange });
}

window.KlineChart = { render: renderInlineChart, isStrategyOn: readStrategyOn,
                      renderTitle: renderTitle, openSlopeEditor: openSlopeEditor,
                      toggleSlopeEditor: toggleSlopeEditor,
                      openMaCompare: openMaCompare, toggleMaCompare: toggleMaCompare };
})();

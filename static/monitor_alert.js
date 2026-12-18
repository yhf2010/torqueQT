/* 股票监控预警规则浮动卡片（K线页面与监控管理页面共用）
 * 用法：MonitorAlert.open({ ts_code, stock_name, rule?, onSaved? })
 *   - rule 为空：新增规则（POST /api/monitor/rules）
 *   - rule 有值：编辑规则（PUT /api/monitor/rules/<id>）
 */
(function () {
  'use strict';
  if (window.MonitorAlert) return;

  var RULE_TYPES = [
    { v: 'break_resistance', t: '放量突破压力位预警' },
    { v: 'break_support', t: '放量跌破支撑位预警' },
    { v: 'volume_surge', t: '放量大阳预警' },
    { v: 'pct_change', t: '涨跌幅异动预警' },
    { v: 'price_break', t: '放量突破固定价格预警' },
    { v: 'shrink_to_support', t: '股价缩量到达支撑位预警' },
    { v: 'near_resistance', t: '股价接近压力位预警' },
    { v: 'ma5_slope_gt', t: 'MA5斜率角度预警（近N个交易日）' }
  ];

  var CSS = [
    '.mon-alert{position:fixed;inset:0;z-index:3000;display:none;align-items:center;justify-content:center}',
    '.mon-alert.show{display:flex}',
    '.mon-alert-mask{position:absolute;inset:0;background:rgba(0,0,0,.55)}',
    '.mon-alert-card{position:relative;width:min(460px,92vw);max-height:86vh;overflow:auto;background:#0b0f14;',
    'border:1px solid #2a323d;border-radius:10px;box-shadow:0 14px 44px rgba(0,0,0,.6);color:#c9d4e3;font-size:13px}',
    '.mon-alert-head{display:flex;align-items:center;justify-content:space-between;padding:10px 14px;border-bottom:1px solid #1e252f}',
    '.mon-alert-head b{color:#e6e9ef;font-size:14px}',
    '.mon-alert-x{background:none;border:none;color:#9aa4b2;font-size:20px;line-height:1;cursor:pointer;padding:0 4px}',
    '.mon-alert-x:hover{color:#fff}',
    '.mon-alert-body{padding:14px}',
    '.mon-scope{color:#8fa0b6;font-size:12px;margin-bottom:10px}',
    '.mon-field{display:block;margin-bottom:10px;color:#aab6c6;font-size:12px}',
    '.mon-field select,.mon-field input{display:block;width:100%;margin-top:4px;padding:6px 8px;background:#121820;',
    'border:1px solid #2f3a48;border-radius:6px;color:#e6e9ef;font-size:13px}',
    '.mon-params{background:#0f141b;border:1px dashed #2a323d;border-radius:6px;padding:10px 12px;margin-bottom:10px;',
    'line-height:2.2;color:#c9d4e3;font-size:13px}',
    '.mon-params input{width:64px;padding:4px 6px;margin:0 4px;background:#121820;border:1px solid #2f3a48;',
    'border-radius:5px;color:#e6e9ef;text-align:center}',
    '.mon-dates{display:flex;gap:10px}',
    '.mon-dates .mon-field{flex:1}',
    '.mon-msg{min-height:18px;font-size:12px;margin:2px 0 8px}',
    '.mon-msg.ok{color:#34a853}',
    '.mon-msg.err{color:#ea4335}',
    '.mon-actions{display:flex;gap:10px;justify-content:flex-end}',
    '.mon-actions button{padding:6px 16px;border-radius:6px;border:1px solid #2f3a48;background:#1b2430;',
    'color:#c9d4e3;font-size:13px;cursor:pointer}',
    '.mon-actions .mon-save{background:#1a73e8;border-color:#1a73e8;color:#fff}',
    '.mon-actions button:hover{filter:brightness(1.15)}',
    '.mon-existing{margin-top:12px;border-top:1px solid #1e252f;padding-top:10px}',
    '.mon-existing h4{margin:0 0 6px;font-size:12px;color:#8fa0b6;font-weight:600}',
    '.mon-existing ul{margin:0;padding:0}',
    '.mon-existing li{list-style:none;margin:0 0 6px;padding:6px 8px;background:#0f141b;border-radius:5px;',
    'display:flex;align-items:flex-start;justify-content:space-between;gap:8px;',
    'font-size:12px;color:#b9c5d4;line-height:1.5}',
    '.mon-existing .meta{color:#7d8b9e;font-size:11px}',
    '.mon-rule-main{flex:1;min-width:0}',
    '.mon-rule-del{flex:0 0 auto;padding:2px 8px;border:1px solid #63363d;border-radius:5px;',
    'background:transparent;color:#ef7777;font-size:11px;cursor:pointer}',
    '.mon-rule-del:hover{background:#3a2025;color:#ff9a9a}',
    '.mon-rule-del:disabled{opacity:.5;cursor:not-allowed}'
  ].join('');

  var state = { code: '', name: '', rule: null, onSaved: null, built: false };
  var root, typeSel, paramsBox, startInput, endInput, msgEl, titleEl, scopeEl, saveBtn, existingBox;

  function build() {
    if (state.built) return;
    var style = document.createElement('style');
    style.textContent = CSS;
    document.head.appendChild(style);

    root = document.createElement('div');
    root.className = 'mon-alert';
    root.innerHTML =
      '<div class="mon-alert-mask" data-mon-close></div>' +
      '<div class="mon-alert-card">' +
        '<div class="mon-alert-head"><b class="mon-title">监控预警</b>' +
          '<button type="button" class="mon-alert-x" data-mon-close title="关闭">×</button></div>' +
        '<div class="mon-alert-body">' +
          '<div class="mon-scope"></div>' +
          '<label class="mon-field">规则内容' +
            '<select class="mon-type">' +
              RULE_TYPES.map(function (r) { return '<option value="' + r.v + '">' + r.t + '</option>'; }).join('') +
            '</select>' +
          '</label>' +
          '<div class="mon-params"></div>' +
          '<div class="mon-dates">' +
            '<label class="mon-field">有效期起<input type="date" class="mon-start"></label>' +
            '<label class="mon-field">有效期止<input type="date" class="mon-end"></label>' +
          '</div>' +
          '<div class="mon-msg"></div>' +
          '<div class="mon-actions">' +
            '<button type="button" class="mon-save">保存规则</button>' +
            '<button type="button" data-mon-close>取消</button>' +
          '</div>' +
          '<div class="mon-existing"><h4>该股票已配置规则</h4><ul></ul></div>' +
        '</div>' +
      '</div>';
    document.body.appendChild(root);

    titleEl = root.querySelector('.mon-title');
    scopeEl = root.querySelector('.mon-scope');
    typeSel = root.querySelector('.mon-type');
    paramsBox = root.querySelector('.mon-params');
    startInput = root.querySelector('.mon-start');
    endInput = root.querySelector('.mon-end');
    msgEl = root.querySelector('.mon-msg');
    saveBtn = root.querySelector('.mon-save');
    existingBox = root.querySelector('.mon-existing');

    root.addEventListener('click', function (e) {
      if (e.target.closest('[data-mon-close]')) close();
    });
    typeSel.addEventListener('change', function () { renderParams(null); msgEl.textContent = ''; });
    saveBtn.addEventListener('click', save);
    existingBox.addEventListener('click', function (e) {
      var btn = e.target.closest('.mon-rule-del');
      if (btn) deleteRule(btn);
    });
    state.built = true;
  }

  function fmtDate(d) {
    var m = d.getMonth() + 1, day = d.getDate();
    return d.getFullYear() + '-' + (m < 10 ? '0' : '') + m + '-' + (day < 10 ? '0' : '') + day;
  }

  function addDays(d, n) {
    var x = new Date(d.getTime());
    x.setDate(x.getDate() + n);
    return x;
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function renderParams(params) {
    var type = typeSel.value;
    var p = params || {};
    if (type === 'break_resistance' || type === 'break_support') {
      var pctLabel = type === 'break_resistance' ? '涨幅' : '跌幅';
      paramsBox.innerHTML = '前 <input id="monN" type="number" min="1" step="1" value="' +
        esc(p.n != null ? p.n : 5) + '"> 天平均成交量的 <input id="monM" type="number" min="0.1" step="0.1" value="' +
        esc(p.m != null ? p.m : 2) + '"> 倍<br>或者 ' + pctLabel +
        '超过 <input id="monPct" type="number" min="0.1" step="0.1" value="' +
        esc(p.pct != null ? p.pct : 5) + '"> %';
    } else if (type === 'volume_surge') {
      paramsBox.innerHTML = '成交额大于前 <input id="monN" type="number" min="1" step="1" value="' +
        esc(p.n != null ? p.n : 5) + '"> 个交易日平均成交额的 <input id="monM" type="number" min="0.1" step="0.1" value="' +
        esc(p.m != null ? p.m : 2) + '"> 倍<br>且 涨幅大于 <input id="monPct" type="number" min="0.1" step="0.1" value="' +
        esc(p.pct != null ? p.pct : 5) + '"> %';
    } else if (type === 'pct_change') {
      paramsBox.innerHTML = '涨幅超过 <input id="monUp" type="number" min="0.1" step="0.1" value="' +
        esc(p.up != null ? p.up : 5) + '"> % ，跌幅超过 <input id="monDown" type="number" min="0.1" step="0.1" value="' +
        esc(p.down != null ? p.down : 5) + '"> %';
    } else if (type === 'price_break') {
      paramsBox.innerHTML = '价格超过 <input id="monPrice" type="number" min="0.01" step="0.01" value="' +
        esc(p.price != null ? p.price : '') + '"> 元 ，涨幅超过 <input id="monPct" type="number" min="0.1" step="0.1" value="' +
        esc(p.pct != null ? p.pct : 3) + '"> %';
    } else if (type === 'ma5_slope_gt') {
      paramsBox.innerHTML = '近 <input id="monDays" type="number" min="1" step="1" value="' +
        esc(p.days != null ? p.days : 10) + '"> 个交易日的 MA5 斜率大于 <input id="monDeg" type="number" min="0.1" step="0.1" value="' +
        esc(p.deg != null ? p.deg : 60) + '"> 度';
    } else if (type === 'near_resistance') {
      paramsBox.innerHTML = '收盘价距压力位不超过 <input id="monPct" type="number" min="0.1" step="0.1" value="' +
        esc(p.pct != null ? p.pct : 2) + '"> %（收盘价≤压力位）';
    } else {
      paramsBox.innerHTML = '收盘价小于 支撑位×(1+ <input id="monPct" type="number" min="0.1" step="0.1" value="' +
        esc(p.pct != null ? p.pct : 3) + '"> %)（仅设上限，不限制下限）<br>且 成交量小于前 <input id="monN" type="number" min="1" step="1" value="' +
        esc(p.n != null ? p.n : 5) + '"> 天平均成交量的 <input id="monM" type="number" min="0.1" step="0.1" value="' +
        esc(p.m != null ? p.m : 0.8) + '"> 倍';
    }
  }

  function readParams() {
    function val(id) {
      var el = root.querySelector('#' + id);
      return el ? el.value.trim() : '';
    }
    var type = typeSel.value;
    if (type === 'break_resistance' || type === 'break_support') {
      return { n: val('monN'), m: val('monM'), pct: val('monPct') };
    }
    if (type === 'pct_change') {
      return { up: val('monUp'), down: val('monDown') };
    }
    if (type === 'volume_surge') {
      return { n: val('monN'), m: val('monM'), pct: val('monPct') };
    }
    if (type === 'shrink_to_support') {
      return { pct: val('monPct'), n: val('monN'), m: val('monM') };
    }
    if (type === 'ma5_slope_gt') {
      return { days: val('monDays'), deg: val('monDeg') };
    }
    if (type === 'near_resistance') {
      return { pct: val('monPct') };
    }
    return { price: val('monPrice'), pct: val('monPct') };
  }

  function setMsg(text, cls) {
    msgEl.textContent = text || '';
    msgEl.className = 'mon-msg' + (cls ? ' ' + cls : '');
  }

  function loadExisting() {
    if (!existingBox) return;
    var ul = existingBox.querySelector('ul');
    ul.innerHTML = '<li class="meta">加载中…</li>';
    fetch('/api/monitor/rules?ts_code=' + encodeURIComponent(state.code))
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var rules = (d && d.rules) || [];
        if (!rules.length) {
          ul.innerHTML = '<li class="meta">暂无规则</li>';
          return;
        }
        ul.innerHTML = rules.map(function (r) {
          var status = r.is_valid ? '<span style="color:#34a853">生效中</span>'
                                  : '<span style="color:#8fa0b6">未生效/已过期</span>';
          var id = parseInt(r.id, 10) || 0;
          return '<li><div class="mon-rule-main"><div>' + esc(r.rule_content) + '</div>' +
                 '<div class="meta">' + esc(r.start_date) + ' ~ ' + esc(r.end_date) + ' · ' + status + '</div></div>' +
                 '<button type="button" class="mon-rule-del" data-rule-id="' + id + '">删除</button></li>';
        }).join('');
      })
      .catch(function () { ul.innerHTML = '<li class="meta">规则加载失败</li>'; });
  }

  function deleteRule(btn) {
    var id = parseInt(btn.getAttribute('data-rule-id'), 10) || 0;
    if (!id) return;
    btn.disabled = true;
    btn.textContent = '删除中…';
    fetch('/api/monitor/rules/' + id, { method: 'DELETE' })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (!res.ok || !res.d.ok) throw new Error((res.d && res.d.error) || '删除失败');
        // 若正在编辑被删除的规则，自动切回新增模式，避免再次保存时提示规则不存在
        if (state.rule && parseInt(state.rule.id, 10) === id) {
          state.rule = null;
          titleEl.textContent = '监控预警';
          saveBtn.textContent = '保存规则';
        }
        setMsg('规则已删除', 'ok');
        loadExisting();
      })
      .catch(function (e) {
        btn.disabled = false;
        btn.textContent = '删除';
        alert(e.message || '删除失败');
      });
  }

  function save() {
    var type = typeSel.value;
    var params = readParams();
    for (var k in params) {
      if (params[k] === '') {
        setMsg('请完整填写规则参数', 'err');
        return;
      }
    }
    if (!startInput.value || !endInput.value) {
      setMsg('请填写规则有效期', 'err');
      return;
    }
    if (endInput.value < startInput.value) {
      setMsg('有效期结束日期不能早于开始日期', 'err');
      return;
    }
    var body = {
      ts_code: state.code,
      stock_name: state.name,
      rule_type: type,
      rule_params: params,
      start_date: startInput.value,
      end_date: endInput.value
    };
    var isEdit = !!(state.rule && state.rule.id);
    var url = '/api/monitor/rules' + (isEdit ? '/' + state.rule.id : '');
    saveBtn.disabled = true;
    fetch(url, {
      method: isEdit ? 'PUT' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (!res.ok || !res.d.ok) throw new Error((res.d && res.d.error) || '保存失败');
        setMsg('保存成功：' + (res.d.rule_content || ''), 'ok');
        if (isEdit) {
          state.rule.rule_type = type;
          state.rule.rule_params = params;
          state.rule.start_date = startInput.value;
          state.rule.end_date = endInput.value;
        }
        loadExisting();
        if (typeof state.onSaved === 'function') state.onSaved(res.d);
      })
      .catch(function (e) { setMsg(e.message || '保存失败', 'err'); })
      .finally(function () { saveBtn.disabled = false; });
  }

  function open(opts) {
    opts = opts || {};
    build();
    state.code = opts.ts_code || opts.code || '';
    state.name = opts.stock_name || '';
    state.rule = opts.rule || null;
    state.onSaved = opts.onSaved || null;

    titleEl.textContent = state.rule ? '编辑监控预警规则' : '监控预警';
    saveBtn.textContent = state.rule ? '保存修改' : '保存规则';
    scopeEl.textContent = '监控对象：' + (state.name ? state.name + ' ' : '') + state.code;

    typeSel.value = state.rule ? state.rule.rule_type : 'break_resistance';
    renderParams(state.rule ? state.rule.rule_params : null);
    startInput.value = state.rule ? state.rule.start_date : fmtDate(new Date());
    endInput.value = state.rule ? state.rule.end_date : fmtDate(addDays(new Date(), 30));
    setMsg('', '');
    root.classList.add('show');
    loadExisting();
  }

  function close() {
    if (root) root.classList.remove('show');
  }

  window.MonitorAlert = { open: open, close: close };
})();

// K线浮层「加入我的股票池」公共逻辑
// 未加入时点击弹出分组选择（短线波段 / 中线观察 / 长线慢买），选好分组即加入并打上标签；
// 已加入时点击则从股票池移除。
(function () {
  'use strict';
  if (window.AddToPool) return;

  var POOL_TAGS = ['短线波段', '中线观察', '长线慢买'];

  function setState(btn, inPool) {
    if (!btn) return;
    btn.classList.toggle('added', inPool);
    btn.textContent = inPool ? '已加入' : '+我的股票池';
    btn.title = inPool ? '点击从我的股票池移除' : '加入我的股票池（选择分组）';
  }

  // ---------- 分组选择弹窗 ----------
  var picker = null;

  function closePicker(tag) {
    if (!picker) return;
    var cb = picker._cb;
    picker.parentNode && picker.parentNode.removeChild(picker);
    picker = null;
    document.removeEventListener('keydown', onEsc, true);
    if (cb) cb(tag || '');
  }

  function onEsc(e) {
    if (e.key === 'Escape') { e.stopPropagation(); closePicker(''); }
  }

  // 打开分组选择弹窗，选择后回调 tag（取消返回空字符串）
  function pickTag(cb) {
    closePicker('');
    picker = document.createElement('div');
    picker.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.45);' +
      'z-index:99999;display:flex;align-items:center;justify-content:center';
    picker.innerHTML =
      '<div style="background:#1b2230;border:1px solid #2f3a48;border-radius:10px;' +
      'padding:16px 18px;width:264px;color:#e6ecf5;box-shadow:0 10px 34px rgba(0,0,0,.55)">' +
      '<div style="font-size:13px;font-weight:600;margin-bottom:12px">加入我的股票池，选择分组</div>' +
      '<div data-tag-list style="display:flex;flex-direction:column;gap:8px"></div>' +
      '<div style="text-align:right;margin-top:14px">' +
      '<a href="#" data-tag-cancel style="color:#9aa4b2;font-size:12px;text-decoration:none">取消</a>' +
      '</div></div>';
    picker._cb = cb;

    var list = picker.querySelector('[data-tag-list]');
    POOL_TAGS.forEach(function (tag) {
      var b = document.createElement('button');
      b.type = 'button';
      b.textContent = tag;
      b.style.cssText = 'padding:8px 10px;border-radius:6px;border:1px solid #2f3a48;' +
        'background:#253141;color:#e6ecf5;font-size:12.5px;cursor:pointer;text-align:center';
      b.onmouseenter = function () { b.style.background = '#31405a'; };
      b.onmouseleave = function () { b.style.background = '#253141'; };
      b.onclick = function () { closePicker(tag); };
      list.appendChild(b);
    });

    picker.querySelector('[data-tag-cancel]').onclick = function (e) {
      e.preventDefault();
      closePicker('');
    };
    // 点击遮罩空白处取消
    picker.addEventListener('mousedown', function (e) {
      if (e.target === picker) closePicker('');
    });
    document.addEventListener('keydown', onEsc, true);
    document.body.appendChild(picker);
  }

  // ---------- 加入 / 移除 ----------
  function addToPool(btn, code, name, date, tag) {
    if (!tag) return;
    if (btn) {
      btn._poolCode = code;
      btn.disabled = true;
      btn.textContent = '加入中…';
    }
    fetch('/api/my_stocks/add', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        stocks: [{
          ts_code: code,
          stock_name: name,
          selected_date: date,
          strategy_name: '手动加入',
          tag: tag
        }]
      })
    })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (!res.ok || !res.d || !res.d.ok) {
          throw new Error((res.d && res.d.error) || '加入失败');
        }
        setState(btn, true);
      })
      .catch(function (e) {
        setState(btn, false);
        alert(e.message || '加入失败');
      })
      .finally(function () {
        if (btn) btn.disabled = false;
      });
  }

  function removeFromPool(btn, code) {
    if (btn) {
      btn._poolCode = code;
      btn.disabled = true;
      btn.textContent = '移除中…';
    }
    fetch('/api/my_stocks/remove', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ts_codes: [code] })
    })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
      .then(function (res) {
        if (!res.ok || !res.d || !res.d.ok) {
          throw new Error((res.d && res.d.error) || '移除失败');
        }
        setState(btn, false);
      })
      .catch(function (e) {
        setState(btn, true);
        alert(e.message || '移除失败');
      })
      .finally(function () {
        if (btn) btn.disabled = false;
      });
  }

  window.AddToPool = {
    tags: POOL_TAGS,
    // 重置按钮状态（切换股票时调用）
    reset: function (btn) {
      var b = btn || document.getElementById('addToPoolBtn');
      if (!b) return;
      b._poolCode = '';
      setState(b, false);
      b.disabled = false;
    },
    // 初始化按钮状态：已在股票池中则显示【已加入】
    refresh: function (btn, code) {
      var b = btn || document.getElementById('addToPoolBtn');
      if (!b || !code) return;
      b._poolCode = code;
      fetch('/api/my_stocks/check?ts_code=' + encodeURIComponent(code))
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
          // 切换股票后忽略上一次请求，避免旧状态覆盖当前股票
          if (!d || b._poolCode !== code) return;
          setState(b, !!d.in_pool);
        })
        .catch(function () {});
    },
    // 点击：未加入 → 选择分组后加入并打标签；已加入 → 移除
    // opts: { ts_code, stock_name, trade_date(YYYY-MM-DD 或 YYYYMMDD), button }
    toggle: function (opts) {
      opts = opts || {};
      var btn = opts.button || null;
      var code = opts.ts_code || '';
      var name = opts.stock_name || '';
      var date = String(opts.trade_date || '').replace(/-/g, '');
      if (!code) return;
      if (btn && btn.classList.contains('added')) {
        removeFromPool(btn, code);
        return;
      }
      if (!date) { alert('暂无最新交易日数据，无法加入股票池'); return; }
      pickTag(function (tag) {
        if (tag) addToPool(btn, code, name, date, tag);
      });
    }
  };
})();
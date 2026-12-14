// K线浮层「加入我的股票池」公共逻辑
(function () {
  'use strict';
  if (window.AddToPool) return;

  function setState(btn, inPool) {
    if (!btn) return;
    btn.classList.toggle('added', inPool);
    btn.textContent = inPool ? '已加入' : '+我的股票池';
    btn.title = inPool ? '点击从我的股票池移除' : '加入我的股票池';
  }

  window.AddToPool = {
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
    // 点击切换：未加入则加入，已加入则移除
    // opts: { ts_code, stock_name, trade_date(YYYY-MM-DD 或 YYYYMMDD), button }
    toggle: function (opts) {
      opts = opts || {};
      var btn = opts.button || null;
      var code = opts.ts_code || '';
      var name = opts.stock_name || '';
      var date = String(opts.trade_date || '').replace(/-/g, '');
      if (!code) return;
      var inPool = !!(btn && btn.classList.contains('added'));
      if (!inPool && !date) { alert('暂无最新交易日数据，无法加入股票池'); return; }
      if (btn) {
        btn._poolCode = code;
        btn.disabled = true;
        btn.textContent = inPool ? '移除中…' : '加入中…';
      }
      var request = inPool
        ? fetch('/api/my_stocks/remove', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ ts_codes: [code] })
          })
        : fetch('/api/my_stocks/add', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              stocks: [{
                ts_code: code,
                stock_name: name,
                selected_date: date,
                strategy_name: '手动加入'
              }]
            })
          });
      request
        .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
        .then(function (res) {
          if (!res.ok || !res.d || !res.d.ok) {
            throw new Error((res.d && res.d.error) || (inPool ? '移除失败' : '加入失败'));
          }
          setState(btn, !inPool);
        })
        .catch(function (e) {
          setState(btn, inPool);
          alert(e.message || (inPool ? '移除失败' : '加入失败'));
        })
        .finally(function () {
          if (btn) btn.disabled = false;
        });
    }
  };
})();

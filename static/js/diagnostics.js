// Shows any hidden page error as a visible message at the top of the screen,
// so a button that "does nothing" tells us why instead of failing silently.
(function () {
  function show(text) {
    var box = document.getElementById('page-error-banner');
    if (!box) {
      box = document.createElement('div');
      box.id = 'page-error-banner';
      box.setAttribute('role', 'alert');
      box.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:2000;background:#000;color:#fff;'
        + 'border:3px solid #cc0000;padding:12px;font-size:16px;';
      var close = document.createElement('button');
      close.type = 'button';
      close.textContent = 'Close this message';
      close.className = 'btn';
      close.style.cssText = 'margin-top:8px;background:#cc0000;border-color:#cc0000;color:#fff;';
      close.addEventListener('click', function () { box.hidden = true; });
      var p = document.createElement('p');
      p.id = 'page-error-text';
      p.style.margin = '0';
      box.appendChild(p);
      box.appendChild(close);
      (document.body || document.documentElement).appendChild(box);
    }
    document.getElementById('page-error-text').textContent = 'Something went wrong on this page: ' + text;
    box.hidden = false;
  }
  window.addEventListener('error', function (e) {
    var where = e.filename ? ' (' + e.filename.split('/').pop() + ' line ' + e.lineno + ')' : '';
    show((e.message || 'unknown error') + where);
  });
  window.addEventListener('unhandledrejection', function (e) {
    var r = e.reason;
    show((r && r.message) ? r.message : String(r));
  });
})();

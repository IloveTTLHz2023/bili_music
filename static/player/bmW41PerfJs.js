
(function(){
  if (window.__bmW41Perf) return;
  window.__bmW41Perf = 1;

  /* 1) getComputedStyle 引用缓存：返回 live 声明（样式变化仍可读到最新值），只省掉每帧重复查找/创建开销 */
  var csStore = null;
  try{ csStore = new WeakMap(); }catch(e){}
  window.__bmW41Cs = function(cov){
    try{
      if (!cov) return getComputedStyle(cov);
      var now = performance.now();
      if (csStore){
        var rec = csStore.get(cov);
        if (rec && now - rec.at < 500) return rec.cs;
        var cs = getComputedStyle(cov);
        csStore.set(cov, { at: now, cs: cs });
        return cs;
      }
      var c0 = cov.__bmW41CsRec;
      if (c0 && now - c0.at < 500) return c0.cs;
      var cs1 = getComputedStyle(cov);
      cov.__bmW41CsRec = { at: now, cs: cs1 };
      return cs1;
    }catch(e){ return getComputedStyle(cov); }
  };

  /* 2) fxDetectCoverShape 带缓存等价实现：class/圆角/尺寸解析 300ms 刷新一次，每帧只按当前 r 算中心与 half */
  window.fxDetectCoverShape = function(cov, csOpt, rOpt){
    if (!cov) return { shape:'square', cornerR:18, cx:0, cy:0, half:0, cornerRScaled:0 };
    try{
      var r = rOpt || cov.getBoundingClientRect();
      var now = performance.now();
      var cls = cov.className || '';
      var cache = cov.__bmW41Shape;
      if (!cache || now - cache.at > 300 || cache.cls !== cls){
        var cs = csOpt || getComputedStyle(cov);
        var cw = cov.clientWidth || 0, ch = cov.clientHeight || 0;
        var base = Math.max(1, Math.min(cw || ch || 1, ch || cw || 1));
        var isCirc = cov.classList.contains('m-vinyl') || cov.classList.contains('m-cd') || cov.classList.contains('m-pulse');
        var shape = 'square', cornerR = 18;
        if (isCirc){
          shape = 'circle'; cornerR = base / 2;
        } else {
          var rv = [cs.borderTopLeftRadius, cs.borderTopRightRadius, cs.borderBottomRightRadius, cs.borderBottomLeftRadius];
          var pxMax = -1, pctMax = -1;
          for (var i = 0; i < 4; i++){
            var s = String(rv[i] || '');
            if (!s) continue;
            var v = parseFloat(s);
            if (!isFinite(v)) continue;
            if (s.indexOf('%') >= 0){ if (v > pctMax) pctMax = v; }
            else if (v > pxMax) pxMax = v;
          }
          if (pctMax < 0 && pxMax < 0){
            var fb = String(cs.borderRadius || cs.borderTopLeftRadius || '18px');
            var p2 = parseFloat(fb);
            if (fb.indexOf('%') >= 0) pctMax = isFinite(p2) ? p2 : 0; else pxMax = isFinite(p2) ? p2 : 18;
          }
          var cssR = Math.max(0, pxMax);
          if (pctMax > 0) cssR = Math.max(cssR, base * pctMax / 100);
          if (pctMax >= 48 || cssR >= base * 0.48){ shape = 'circle'; cornerR = base / 2; }
          else { shape = 'square'; cornerR = cssR; }
        }
        cache = { at: now, cls: cls, shape: shape, cornerR: cornerR, ow: cov.offsetWidth || 0 };
        try{ cov.__bmW41Shape = cache; }catch(e){}
      }
      var vb = { cx: r.left + r.width * 0.5, cy: r.top + r.height * 0.5, half: Math.min(r.width, r.height) * 0.5 };
      if (cache.shape === 'circle'){
        /* W82：圆形封面（黑胶/CD/律动）旋转时，方形布局盒的 axis-aligned getBoundingClientRect 会周期性胀缩
           （|cos|+|sin| 最大差 41%），导致环绕半径/封面包围盒“呼吸”。按 rotate/transform 角度补偿回真实视觉半径。 */
        try{
          /* 布局尺寸不受 rotate 影响：圆形黑胶/CD 用布局边长作为稳定视觉半径（消除旋转导致的包围盒呼吸） */
          var _cw0 = cov.clientWidth || cov.offsetWidth || 0, _ch0 = cov.clientHeight || cov.offsetHeight || 0;
          var _base0 = Math.min(_cw0, _ch0) * 0.5;
          if (_base0 > 4){ vb.half = _base0; throw 'w82_use_layout'; }
          var _ang = 0, _rotRaw = String(cs.rotate || '');
          if (_rotRaw && _rotRaw !== 'none'){
            var _rm = _rotRaw.match(/([-0-9.]+)deg/);
            if (_rm) _ang += parseFloat(_rm[1]) * Math.PI / 180;
          }
          var _tfRaw = String(cs.transform || '');
          var _mm = _tfRaw.match(/^matrix\(([^)]+)\)/);
          if (_mm){
            var _vv = _mm[1].split(',').map(Number);
            if (_vv.length >= 2 && (Math.abs(_vv[1]) > 1e-4 || Math.abs(_vv[0] - 1) > 1e-4)) _ang += Math.atan2(_vv[1], _vv[0]);
          }
          var _rf = Math.abs(Math.cos(_ang)) + Math.abs(Math.sin(_ang));
          if (isFinite(_rf) && _rf > 0.2) vb.half = vb.half / _rf;
        }catch(e0){}
        return { shape:'circle', cornerR: cache.cornerR, cornerRScaled: vb.half, cx: vb.cx, cy: vb.cy, half: vb.half };
      }
      var sx = cache.ow > 1 ? r.width / cache.ow : 1;
      return { shape:'square', cornerR: cache.cornerR, cornerRScaled: Math.max(0, cache.cornerR * sx), cx: vb.cx, cy: vb.cy, half: vb.half };
    }catch(e){ return { shape:'square', cornerR:18, cornerRScaled:0, cx:0, cy:0, half:0 }; }
  };
})();

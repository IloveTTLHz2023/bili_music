
(function(){
  if (window.__bmW40Pred) return;
  /* 只在封面几何动画（#coverStage / #coverWrap 自身或其祖先上的 CSS transition / WAAPI）运行时外推 1 帧；
     后代自转（vinylspin 等）不算；每 120ms 才检查一次 getAnimations，平时零开销。 */
  var animAt = 0, animOn = false;
  function running(){
    try{
      var st = document.getElementById('coverStage');
      var w = document.getElementById('coverWrap');
      if (!st && !w) return false;
      var list = document.getAnimations ? document.getAnimations() : [];
      for (var i = 0; i < list.length; i++){
        var a = list[i];
        if (!a || a.playState !== 'running') continue;
        var t = a.effect && a.effect.target;
        if (!t) continue;
        if (t === st || t === w) return true;
        try{
          if (t !== document.body && t !== document.documentElement && t.contains && ((st && t.contains(st)) || (w && t.contains(w)))) return true;
        }catch(e){}
      }
    }catch(e){}
    return false;
  }
  function animCheck(now){
    if (!animAt || now - animAt > 400){ animAt = now; animOn = running(); }
    return animOn;
  }
  function delta(cur, prev, now){
    /* 返回外推增量；要求两帧间隔 4~70ms，变化 <0.12px 视为噪声不动（防静止抖动） */
    var o = { dx: 0, dy: 0, dw: 0, dh: 0 };
    if (!prev) return o;
    var dt = now - prev.ts;
    if (dt < 4 || dt > 70) return o;
    o.dx = cur.left - prev.left; o.dy = cur.top - prev.top;
    o.dw = cur.width - prev.width; o.dh = cur.height - prev.height;
    if (Math.abs(o.dx) < 0.12) o.dx = 0;
    if (Math.abs(o.dy) < 0.12) o.dy = 0;
    if (Math.abs(o.dw) < 0.12) o.dw = 0;
    if (Math.abs(o.dh) < 0.12) o.dh = 0;
    return o;
  }
  function mk(l, t, w, h){ return { left: l, top: t, width: w, height: h, right: l + w, bottom: t + h }; }

  /* draw：外推 .cover-wrap 相对 #coverFx 的相对几何（coverWrap 独立位移动画时对齐；coverStage 整体缩放时相对量近似不变 → 不外推） */
  var dLast = null, dOut = null, dOutAt = 0;
  function draw(vr, cr){
    try{
      var now = performance.now();
      if (dOutAt && now - dOutAt < 4 && dOut) return dOut;
      if (!cr || !vr || cr.width < 1) return cr;
      var cur = { left: cr.left - vr.left, top: cr.top - vr.top, width: cr.width, height: cr.height, ts: now };
      var prev = dLast; dLast = cur;
      dOutAt = now;
      if (!animCheck(now)){ dOut = null; return cr; }
      var p = delta(cur, prev, now);
      if (!p.dx && !p.dy && !p.dw && !p.dh){ dOut = null; return cr; }
      var nl = cr.left + p.dx, nt = cr.top + p.dy, nw = cr.width + p.dw, nh = cr.height + p.dh;
      if (nw < 2 || nh < 2){ dOut = null; return cr; }
      dOut = mk(nl, nt, nw, nh);
      return dOut;
    }catch(e){ return cr; }
  }

  /* over：外推 #coverFx 绝对 rect（#coverStage width/transform 过渡时，fixed 的 #bmW18FxOverlay 由 JS 写 left/top 落后 1 帧） */
  var oLast = null, oOut = null, oOutAt = 0;
  function over(fr){
    try{
      var now = performance.now();
      if (oOutAt && now - oOutAt < 4) return oOut || fr;
      if (!fr || fr.width < 4) return fr;
      var cur = { left: fr.left, top: fr.top, width: fr.width, height: fr.height, ts: now };
      var prev = oLast; oLast = cur;
      oOutAt = now;
      if (!animCheck(now)){ oOut = null; return fr; }
      var p = delta(cur, prev, now);
      if (!p.dx && !p.dy && !p.dw && !p.dh){ oOut = null; return fr; }
      var nl = fr.left + p.dx, nt = fr.top + p.dy, nw = fr.width + p.dw, nh = fr.height + p.dh;
      if (nw < 4 || nh < 4){ oOut = null; return fr; }
      oOut = mk(nl, nt, nw, nh);
      return oOut;
    }catch(e){ return fr; }
  }

  window.__bmW40Pred = { draw: draw, over: over, _running: running };
})();

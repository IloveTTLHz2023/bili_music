
/* Lyric mask-through translation: stage line changes slide in through the edge mask instead of using a separate fade/opacity animation.
 * Safe no-op when reduced-motion/perf flags disable animation; composes via CSS `translate`. */
(function () {
  if (window.__bmLyricMaskSlide && window.__bmLyricMaskSlide.__inited) return;
  var doc = document;
  var base = doc.getElementById('fxStageBase');
  var cur = doc.getElementById('fxStageCur');
  if (!base || !cur) {
    window.__bmLyricMaskSlide = { __inited: true, version: 'noop' };
    return;
  }
  var reduce = null;
  try { reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)'); } catch (e) {}
  var lastText = '';
  var timer = 0;
  function enabled() {
    if (reduce && reduce.matches) return false;
    var b = doc.body;
    if (b && (b.classList.contains('bm-mo-off') || b.classList.contains('bm-mo-reduced'))) return false;
    return true;
  }
  function play() {
    if (!enabled()) return;
    try {
      // avoid fighting an explicit WAAPI effect currently running on the same line
      if (cur.getAnimations && cur.getAnimations().length) return;
      cur.classList.remove('bm-lyr-mask-slide');
      void cur.offsetWidth;
      cur.classList.add('bm-lyr-mask-slide');
      if (timer) clearTimeout(timer);
      timer = setTimeout(function () { try { cur.classList.remove('bm-lyr-mask-slide'); } catch (e) {} }, 520);
    } catch (e) {}
  }
  function check() {
    var t = (base.textContent || '').replace(/\s+/g, ' ').trim();
    if (t === lastText) return;
    lastText = t;
    if (t) play();
  }
  try {
    var mo = new MutationObserver(check);
    mo.observe(base, { childList: true, characterData: true, subtree: true });
  } catch (e) {}
  lastText = (base.textContent || '').replace(/\s+/g, ' ').trim();
  window.__bmLyricMaskSlide = {
    __inited: true,
    version: 'lyric-mask-slide.v1',
    play: play,
    refresh: check,
    state: function () { return { lastText: lastText, slide: cur.classList.contains('bm-lyr-mask-slide') }; }
  };
})();

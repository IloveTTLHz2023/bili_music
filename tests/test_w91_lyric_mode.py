# -*- coding: utf-8 -*-
"""W91：长串烧歌词取舍模式 lyric_mode 的离线单测（默认 excerpt=人声证据裁剪；full=旧版整首原词按段铺，可配置回退）。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class LongMixLyricModeTest(unittest.TestCase):
    def _sched(self, config=None, item=None):
        import long_mix_lyric as lm
        it = item or {'key': 'BV1TESTW91MK', 'title': '测试串烧', 'duration': 1200.0}
        return lm.LongMixScheduler(it, deps={}, config=config or {}, force=True)

    def test_default_is_excerpt(self):
        self.assertEqual(self._sched()._lyric_mode(), 'excerpt')

    def test_config_full_switches_to_legacy_placement(self):
        for v in ('full', 'legacy', 'pre_w85', 'survival_hint', 'FULL'):
            self.assertEqual(self._sched({'lyric_mode': v})._lyric_mode(), 'full', v)
        for v in ('excerpt', '', 'auto', None):
            self.assertEqual(self._sched({'lyric_mode': v})._lyric_mode(), 'excerpt', v)

    def test_env_override_and_config_priority(self):
        import long_mix_lyric as lm
        old = os.environ.get('BM_LONGMIX_LYRIC_MODE')
        try:
            os.environ['BM_LONGMIX_LYRIC_MODE'] = 'full'
            self.assertEqual(self._sched()._lyric_mode(), 'full')
            self.assertEqual(self._sched({'lyric_mode': 'excerpt'})._lyric_mode(), 'excerpt')  # 显式配置优先于环境变量
        finally:
            if old is None:
                os.environ.pop('BM_LONGMIX_LYRIC_MODE', None)
            else:
                os.environ['BM_LONGMIX_LYRIC_MODE'] = old

    def test_default_config_keeps_excerpt_and_old_thresholds_relaxed(self):
        import long_mix_lyric as lm
        self.assertEqual(lm.DEFAULT_CONFIG.get('lyric_mode'), '')
        # W87 放宽后的阈值/插值仍在（防止回退到 W85 过严版本）
        src = open(os.path.join(ROOT, 'long_mix_lyric.py'), encoding='utf-8').read()
        self.assertIn('max_ov >= 3 and max_ov >= L * 0.25', src)
        self.assertIn('sum_ov >= max(4, L * 0.42)', src)


if __name__ == '__main__':
    unittest.main()

# -*- coding: utf-8 -*-
"""W109 V2 long-mix non-blocking start, reuse-first and whole-candidate guards (pure mock, no network)."""
import time
import types
import sys
import unittest

import long_mix_lyric as lm


class LongMixW109BgTest(unittest.TestCase):
    def setUp(self):
        self.item = {'key': 'SYNTH_W109', 'bvid': 'SYNTH_W109', 'title': '合成串烧标题', 'duration': 200.0}
        self.deps = {
            'capability': lambda: {'device': 'cpu', 'asr_available': False, 'tier_hint': 'survival'},
            'discover': lambda it: (time.sleep(0.2), {'mode': 'none', 'names': [], 'timed': []})[1],
            'whole_candidate': lambda it: (time.sleep(0.2), {
                'name': '合成串烧', 'pid': 'netease',
                'lines': [[float(i) * 4.8, '第%d句完整不重复的歌词' % i] for i in range(1, 42)],
            })[1],
            'archive_get': lambda it: None,
            'asr_read_cached': lambda it: None,
            'store_save': lambda k, s: None,
        }
        plr = types.ModuleType('playlist_llm_router')
        plr.refine = lambda it: None
        self._old_plr = sys.modules.get('playlist_llm_router')
        sys.modules['playlist_llm_router'] = plr

    def tearDown(self):
        lm.stop_long_mix('SYNTH_W109', 0.3)
        if self._old_plr is not None:
            sys.modules['playlist_llm_router'] = self._old_plr
        elif 'playlist_llm_router' in sys.modules:
            del sys.modules['playlist_llm_router']

    def test_runner_start_nonblocking_and_whole_in_bg(self):
        lm._RUNNERS.pop('SYNTH_W109', None)
        t0 = time.time()
        snap = lm.start_long_mix(dict(self.item), deps=self.deps, force=False, background=True)
        self.assertLess(time.time() - t0, 0.2)
        self.assertTrue(snap.get('running') or snap.get('done'))
        t1 = time.time()
        lm.get_long_mix_status('SYNTH_W109')
        self.assertLess(time.time() - t1, 0.2)
        for _ in range(60):
            st = lm.get_long_mix_status('SYNTH_W109')
            if st.get('done'):
                break
            time.sleep(0.05)
        self.assertTrue(st.get('done'))
        self.assertEqual((st.get('result') or {}).get('playlist_mode'), 'whole_lib')
        self.assertEqual(len((st.get('result') or {}).get('lines') or []), 41)

    def test_direct_scheduler_sync_compatible(self):
        sch = lm.LongMixScheduler(dict(self.item, key='SYNTH_SYNC'), deps=self.deps)
        self.assertTrue(sch.done)
        self.assertEqual(sch.playlist_mode, 'whole_lib')

    def test_reuse_beats_whole(self):
        calls = []
        d = dict(self.deps)
        d['archive_get'] = lambda it: {
            'ok': True, 'lines': [[i * 3.0, '缓存句%d' % i] for i in range(30)], 'has_time': True,
            'long_mix': True, 'long_mix_done': True, 'long_mix_tier': 'full', 'long_mix_state': 'done',
        }
        d['whole_candidate'] = lambda it: calls.append(1) or None
        sch = lm.LongMixScheduler(dict(self.item, key='SYNTH_REUSE'), deps=d, defer_init=True)
        sch._ensure_inited()
        self.assertTrue(sch.done and sch.cached and not calls)

    def test_whole_guards(self):
        base = dict(self.deps, discover=lambda it: {'mode': 'none'})
        # low diversity
        d1 = dict(base, whole_candidate=lambda it: {
            'name': 't', 'lines': [[float(i) * 3.2, '重复歌词%d' % (i % 5)] for i in range(60)]})
        s1 = lm.LongMixScheduler(dict(self.item, key='SYNTH_DIV'), deps=d1)
        self.assertEqual(s1.stats.get('whole_reject_reason'), 'low_diversity')
        # ratio out of scale range
        d2 = dict(base, whole_candidate=lambda it: {
            'name': 't', 'lines': [[float(i) * 3.5, '句%d' % i] for i in range(1, 41)]})
        s2 = lm.LongMixScheduler(dict(self.item, key='SYNTH_RATIO'), deps=d2)
        self.assertIn('ratio_out_of_scale_range', str(s2.stats.get('whole_reject_reason')))
        # asr conflict
        d3 = dict(base)
        d3['whole_candidate'] = lambda it: {
            'name': 't', 'lines': [[float(i) * 4.8, '第%d句完整不重复的歌词' % i] for i in range(1, 41)]}
        d3['asr_read_cached'] = lambda it: {
            'lines': [[i * 5.0, '完全无关的识别文本甲乙丙丁%d号' % i] for i in range(20)]}
        s3 = lm.LongMixScheduler(dict(self.item, key='SYNTH_ASR'), deps=d3)
        self.assertEqual(s3.stats.get('whole_reject_reason'), 'conflict_cached_asr')


if __name__ == '__main__':
    unittest.main()

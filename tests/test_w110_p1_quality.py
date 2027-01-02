# -*- coding: utf-8 -*-
"""W110 P1 tests: race-safe lyric_task_manager shim, clip low-orig gate, platform-sub quality gate,
and bounded LLM-refine budget. Pure mock / local subprocess only (no network, no real BV keys).
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[1])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import long_mix_lyric as lm  # noqa: E402


SHIM_CHILD = r'''
import sys, threading, time, json
pkg_root = sys.argv[1]
sys.path.insert(0, pkg_root)
out = {'calls': {}, 'err': None}

def holder():
    try:
        import lyric_task_manager as tm
        out['calls']['A_begin'] = list(tm.begin('A')[:2])
    except Exception as e:
        out['err_A'] = '%s: %s' % (type(e).__name__, e)

t = threading.Thread(target=holder)
t.start()
deadline = time.time() + 3.0
while time.time() < deadline:
    m = sys.modules.get('lyric_task_manager')
    if m is not None and not m.__dict__.get('begin'):
        break
    time.sleep(0.001)

import lyric_task_manager as tm_b
try:
    out['calls']['B_begin'] = list(tm_b.begin('B')[:2])
    t.join()
    out['calls']['B_after'] = list(tm_b.begin('B2')[:2])
except Exception as e:
    out['err'] = '%s: %s' % (type(e).__name__, e)
    t.join()
import lyric_task_manager as tm3
out['is_real_after'] = (tm3 is sys.modules.get('bili_music.lyrics.lyric_task_manager'))
print('RESULT_JSON:' + json.dumps(out))
'''


class TestShimRaceSafe(unittest.TestCase):
    def test_concurrent_import_window_no_attribute_error(self):
        tmp = tempfile.mkdtemp(prefix='w110_shim_test_')
        try:
            pkg = os.path.join(tmp, 'bili_music')
            os.makedirs(os.path.join(pkg, 'lyrics'))
            open(os.path.join(pkg, '__init__.py'), 'w').close()
            open(os.path.join(pkg, 'lyrics', '__init__.py'), 'w').close()
            with open(os.path.join(pkg, 'lyrics', 'lyric_task_manager.py'), 'w', encoding='utf-8') as f:
                f.write("import time as _t\n_t.sleep(0.5)\n"
                        "def begin(*a, **k): return ('ctx', a)\n")
            shutil.copy2(os.path.join(ROOT, 'lyric_task_manager.py'), os.path.join(tmp, 'lyric_task_manager.py'))
            p = subprocess.run([sys.executable, '-X', 'utf8', '-c', SHIM_CHILD, tmp],
                               capture_output=True, text=True, timeout=20)
            lines = [ln for ln in p.stdout.splitlines() if ln.startswith('RESULT_JSON:')]
            self.assertTrue(lines, 'subprocess failed: %s' % p.stderr[-400:])
            res = json.loads(lines[-1][len('RESULT_JSON:'):])
            self.assertIsNone(res.get('err'), res)
            self.assertIsNone(res.get('err_A'), res)
            self.assertTrue(res['is_real_after'])
            self.assertEqual(len(res['calls']), 3)
        finally:
            for r, ds, fs in os.walk(tmp, topdown=False):
                for fn in fs:
                    os.unlink(os.path.join(r, fn))
                for d in ds:
                    os.rmdir(os.path.join(r, d))
            os.rmdir(tmp)

    def test_module_getattr_and_real_api(self):
        path = os.path.join(ROOT, 'lyric_task_manager.py')
        spec = importlib.util.spec_from_file_location('lyric_task_manager_shim_under_test_w110', path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        try:
            spec.loader.exec_module(mod)
            import lyric_task_manager as real_tm
            self.assertIs(sys.modules.get(spec.name), real_tm)
            # module-level __getattr__ resolves attributes even if absent from local __dict__
            self.assertIs(mod.__getattr__('begin'), real_tm.begin)
            ctx = real_tm.begin('SYNTH_W110_TM_UNIT', kind='test')
            self.assertIsNotNone(ctx)
            real_tm.finish_task(ctx)
        finally:
            sys.modules.pop('lyric_task_manager_shim_under_test_w110', None)


def _lrc(n=30, step=4.0):
    return [[round((i + 1) * step, 2), '歌词行%d' % i] for i in range(n)]


class TestClipAndPlatformGate(unittest.TestCase):
    def setUp(self):
        self.old_mc = sys.modules.get('medley_clip')
        self.fake_mc = types.ModuleType('medley_clip')
        self.fake_mc.compute_clip = lambda item, deps=None, emit=None: self._ret
        sys.modules['medley_clip'] = self.fake_mc

    def tearDown(self):
        if self.old_mc is not None:
            sys.modules['medley_clip'] = self.old_mc
        else:
            sys.modules.pop('medley_clip', None)

    def _clip(self, orig, fb):
        tot = (orig + fb) if (orig is not None and fb is not None) else 30
        lines = [[round(i * 3.0, 2), '句%d' % i] for i in range(tot)]
        segs = [{'start': 0.0, 'end': 80.0, 'name': '歌一', 'lines_count': tot // 2},
                {'start': 80.0, 'end': 160.0, 'name': '歌二', 'lines_count': tot - tot // 2}]
        r = {'ok': True, 'lines': lines, 'segments': segs, 'align_note': 'mock'}
        if orig is not None:
            r['mashup_stats'] = {'orig_lines': orig, 'asr_fallback_lines': fb, 'avg_sim': 0.8}
        return r

    def _deps(self, **over):
        now = [1000.0]

        def clock():
            now[0] += 0.02
            return now[0]

        voice = [[round(1.0 + i * 4.0, 2), '本地识别词%d' % i] for i in range(50)]
        d = {
            'clock': clock,
            'capability': lambda: {'device': 'cpu', 'asr_available': True, 'tier_hint': 'survival'},
            'discover': lambda it: {'mode': 'timed', 'timed': [[0, '歌一'], [80, '歌二'], [160, '歌三'], [240, '歌四']]},
            'asr_read_cached': lambda it: {'lines': voice, 'covered_to': 300.0},
            'archive_get': lambda it: None,
            'store_save': lambda k, s: None,
            'platform_subtitle': lambda it: None,
        }
        d.update(over)
        return d

    def test_low_orig_clip_rejected_then_library_excerpt(self):
        self._ret = self._clip(8, 55)
        called_pool = []

        def pool(it, name, seg_ev, dur_hint):
            called_pool.append(name)
            return [{'title': '歌', 'pid': 'netease', 'lines': [[round(x[0] + 0.2, 2), x[1]] for x in seg_ev]}]

        d = self._deps(excerpt_pool=pool)
        item = {'key': 'SYNTH_W110_LOWCLIP', 'title': '测试串烧', 'duration': 300.0, 'medley_type': 'clip_medley'}
        sch = lm.LongMixScheduler(item, deps=d, config={'medley_workflow': 'clip'}, defer_init=True)
        lm.drive(sch, max_ticks=5000)
        self.assertTrue(sch.done)
        self.assertEqual(sch.medley_workflow, 'full')
        self.assertEqual(sch.stats['clip_low_match']['orig_lines'], 8)
        self.assertIsNone(sch._clip_result)
        self.assertTrue(called_pool)
        self.assertEqual(sch._raw_asr_line_ratio(), 0.0)

    def test_high_orig_and_missing_stats_kept(self):
        for c in (self._clip(35, 5), self._clip(None, None)):
            self._ret = c
            d = self._deps()
            item = {'key': 'SYNTH_W110_HICLIP', 'title': '测试', 'duration': 300.0, 'medley_type': 'clip_medley'}
            sch = lm.LongMixScheduler(item, deps=d, config={'medley_workflow': 'clip'}, defer_init=True)
            lm.drive(sch, max_ticks=2000)
            self.assertTrue(sch.done)
            self.assertIsNotNone(sch._clip_result)

    def _gate_sch(self, sub_lines, sub_extra=None, voice_step=5.0):
        now = [5000.0]
        voice = [[round(1.0 + i * voice_step, 2), '中文谐音识别词%d' % i] for i in range(40)]
        gib = [[round(1.0 + i * voice_step, 2), '谐音错句%d' % i] for i in range(40)]
        segs = [{'sid': i + 1, 'start': i * 50.0, 'end': (i + 1) * 50.0, 'sealed': True, 'kind': 'song',
                 'status': 'done', 'name_hint': '歌%d' % i, 'source': 'asr_fallback', 'asr_only': True,
                 'lines_count': 10, 'finalized': True} for i in range(4)]
        archived = []
        deps = {
            'clock': lambda: now.__setitem__(0, now[0] + 0.01) or now[0],
            'discover': lambda it: {'mode': 'timed', 'timed': [[0, 'a'], [50, 'b']]},
            'platform_subtitle': lambda it: {'ok': True, 'source': 'bilibili', 'lines': sub_lines, **(sub_extra or {})},
            'archive_put': lambda it, res: archived.append(res),
            'store_save': lambda k, s: None,
            'asr_read_cached': lambda it: {'lines': voice},
        }
        item = {'key': 'SYNTH_W110_GATE', 'title': 't', 'duration': 220.0}
        s = lm.LongMixScheduler(item, deps=deps, config={'tier': 'survival'}, defer_init=True)
        s.asr_lines = voice
        s.lines = [list(x) for x in gib]
        s.segments = segs
        return s, archived

    def test_platform_sub_replaces_low_quality_and_archives(self):
        sub = [[round(1.5 + i * 5.0, 2), '准确字幕第%d句内容' % i] for i in range(35)]
        s, archived = self._gate_sch(sub)
        s._finish()
        self.assertEqual(s.lines, sub)
        self.assertEqual(len(archived), 1)
        self.assertTrue(archived[0].get('platform_sub_fallback'))
        res = s.get_result()
        self.assertEqual(res['lines'], sub)

    def test_platform_sub_rejects_mismatch_translation_language(self):
        good_t_bad_text = [[round(1.5 + i * 5.0, 2), '字%d' % i] for i in range(35)]
        # translation track
        s, _ = self._gate_sch(good_t_bad_text, sub_extra={'is_translate': True})
        s._finish()
        self.assertFalse(s.stats.get('platform_sub_fallback'))
        # language mismatch (Chinese ASR vs English sub)
        sub_en = [[round(1.5 + i * 5.0, 2), 'english subtitle line %d for test' % i] for i in range(35)]
        s2, _ = self._gate_sch(sub_en)
        s2._finish()
        self.assertFalse(s2.stats.get('platform_sub_fallback'))
        # disjoint time axis
        sub_off = [[round(120.0 + i * 4.0, 2), '时间轴完全不同的字幕%d' % i] for i in range(20)]
        s3, _ = self._gate_sch(sub_off, voice_step=0.8)
        s3._finish()
        self.assertFalse(s3.stats.get('platform_sub_fallback'))

    def test_platform_sub_ratio_046_triggers(self):
        sub = [[round(1.5 + i * 4.5, 2), '字幕%d' % i] for i in range(40)]
        s, _ = self._gate_sch(sub)
        s.lines = [[round(1.0 + i * 4.5, 2), '行%d' % i] for i in range(48)]
        s.segments = [
            {'sid': 1, 'start': 0.0, 'end': 118.0, 'source': 'sung_excerpt:netease', 'asr_only': False, 'name_hint': 'A'},
            {'sid': 2, 'start': 118.0, 'end': 216.0, 'source': 'asr_fallback', 'asr_only': True, 'name_hint': 'B'},
        ]
        self.assertGreaterEqual(s._raw_asr_line_ratio(), 0.4)
        self.assertLess(s._raw_asr_line_ratio(), 0.5)
        self.assertTrue(s._try_platform_sub_fallback())
        self.assertEqual(s.lines, sub)


    def test_accepted_clip_result_not_overwritten_by_platform_sub(self):
        sub = [[round(1.5 + i * 5.0, 2), '平台上传者字幕%d' % i] for i in range(35)]
        calls = []
        s, _ = self._gate_sch(sub)
        s.deps['platform_subtitle'] = lambda it: calls.append(1) or {'ok': True, 'lines': sub}
        s._clip_result = {'ok': True, 'lines': s.lines, 'mashup_stats': {'orig_lines': 18, 'asr_fallback_lines': 22}}
        before = [list(x) for x in s.lines]
        self.assertFalse(s._try_platform_sub_fallback())
        self.assertEqual(calls, [])
        self.assertEqual(s.lines, before)

    def test_fallback_segment_name_hint_nonempty(self):
        sub = [[round(1.5 + i * 5.0, 2), '原声字幕第%d句完整文本' % i] for i in range(35)]
        s, _ = self._gate_sch(sub)
        self.assertTrue(s._try_platform_sub_fallback())
        self.assertTrue(str(s.segments[0].get('name_hint') or '').strip())


class TestRefineBudget(unittest.TestCase):
    def test_timeout_cfg_and_legacy_signature(self):
        old_plr = sys.modules.get('playlist_llm_router')
        plr = types.ModuleType('playlist_llm_router')
        seen = []

        def fake_refine(it, cfg=None):
            seen.append(cfg)
            return {'ok': False}

        plr.refine = fake_refine
        sys.modules['playlist_llm_router'] = plr
        try:
            d = {
                'clock': lambda: time.time(),
                'capability': lambda: {'tier_hint': 'survival'},
                'discover': lambda it: {'mode': 'ordered', 'names': ['歌A', '歌B', '歌C']},
                'whole_candidate': lambda it: None,
                'asr_read_cached': lambda it: None,
                'archive_get': lambda it: None,
                'store_save': lambda k, s: None,
            }
            it = {'key': 'SYNTH_W110_REFINE', 'title': '歌A 歌B 歌C', 'duration': 300.0}
            lm.LongMixScheduler(it, deps=d)
            self.assertEqual(len(seen), 1)
            self.assertGreater(seen[0]['llm_timeout_sec'], 0)
            self.assertLessEqual(seen[0]['llm_timeout_sec'], 15.0)

            legacy_seen = []
            plr.refine = lambda it: legacy_seen.append(1) or {'ok': False}
            lm.LongMixScheduler(dict(it, key='SYNTH_W110_REFINE2'), deps=d)
            self.assertEqual(legacy_seen, [1])
        finally:
            if old_plr is not None:
                sys.modules['playlist_llm_router'] = old_plr
            else:
                sys.modules.pop('playlist_llm_router', None)


if __name__ == '__main__':
    unittest.main()

# -*- coding: utf-8 -*-
"""W111-V6 regression tests: L3 network LRC, long-mix ASR gating/fail tolerance, bg-verify gate, mashup x boundary, lang hint.

Pure mock only: all sockets blocked, no local ASR/ffmpeg/GPU execution, synthetic keys only.
"""
import os
import socket
import sys
import types
import unittest
from contextlib import contextmanager
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import lyrics as L
import lyric_orchestrator as O
import mashup_lyric as M
import long_mix_lyric as LM
import smart_lyric as S
import w56_degrade_policy as DP
import lyric_task_manager as TM


@contextmanager
def no_network():
    def _b(*a, **k):
        raise RuntimeError('NETWORK_FORBIDDEN_IN_TEST')
    with mock.patch.object(socket.socket, 'connect', side_effect=_b), \
         mock.patch.object(socket.socket, 'connect_ex', side_effect=_b), \
         mock.patch('socket.create_connection', side_effect=_b):
        yield


class _FakeCtx:
    meta = {}
    task_id = 'SYNTH_V6_CTX'

    def is_cancelled(self):
        return False


class TestW111V6Fixes(unittest.TestCase):
    def test_l3_keeps_network_lrc_but_disables_local_asr(self):
        self.assertTrue(DP.LEVEL_CFG['L3']['stages']['run_lrc'])
        self.assertFalse(DP.LEVEL_CFG['L3']['stages']['run_asr'])
        self.assertGreaterEqual(DP.LEVEL_CFG['L3']['timeouts']['lrc_s'], 6.0)
        fake_probe = {
            'memory': {'ram_total_mb': 61000, 'ram_avail_mb': 700, 'cpu_logical': 16, 'has_nvidia': True},
            'runtime': {}, 'models': {}, 'online': {'online': True},
        }
        pol = DP.policy_for_item({'key': 'SYNTH_L3', 'title': 't'}, probe=fake_probe,
                                 allow_local_asr=False, compute_ai_decisions=False)
        self.assertEqual(pol['level'], 'L3')
        self.assertTrue(pol['stages']['run_lrc'])
        self.assertFalse(pol['stages']['run_asr'])

    def test_should_abort_ignore_bg_pregen_only_bypasses_bg_switch(self):
        fake_pm = types.SimpleNamespace(bg_subtitle_auto_enabled=lambda: False)
        with no_network(), mock.patch.dict(sys.modules, {'play_modes': fake_pm}), \
                mock.patch.object(S, '_CANCEL_TS', {}), \
                mock.patch.object(S, '_MANUAL_RUNNING', {}), \
                mock.patch.object(S, '_FOREGROUND_RUNNING', {}), \
                mock.patch('lyric_task_manager.is_current_thread_cancelled', return_value=False):
            ts = 1000.0
            self.assertTrue(S._should_abort('SYNTH_A', ts, manual_task=False))
            self.assertFalse(S._should_abort('SYNTH_A', ts, manual_task=False, ignore_bg_pregen=True))
            with mock.patch.object(S, '_CANCEL_TS', {'SYNTH_A': ts + 10.0}):
                self.assertTrue(S._should_abort('SYNTH_A', ts, manual_task=False, ignore_bg_pregen=True))

    def test_run_asr_full_breaks_and_propagates_cancelled(self):
        item = {'key': 'SYNTH_FULL', 'bvid': 'SYNTH_FULL', 'title': 't', 'duration': 2000}
        calls = []

        def fake_seg(it, ss, sec, lang=None, ignore_bg_pregen=False):
            calls.append((ss, sec, ignore_bg_pregen))
            return {'ok': False, 'cancelled': True, 'error': 'SYNTH_CANCEL'}

        with no_network(), mock.patch.object(S, 'read_cached_asr', return_value=None), \
                mock.patch.object(L, '_local_asr_block_reason', return_value=''), \
                mock.patch.object(S, '_read_json_file', return_value={}), \
                mock.patch.object(S, '_save_smart_segments', side_effect=lambda *a: None), \
                mock.patch.object(S, '_try_sync_chars', side_effect=lambda *a: None), \
                mock.patch.object(S, '_segment_asr_once', side_effect=fake_seg), \
                mock.patch.object(S, '_ml_log_safe', side_effect=lambda *a, **k: None):
            r = S.run_asr_full(item, max_sec=800, ignore_bg_pregen=True)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][2])
        self.assertTrue(r.get('cancelled'))
        self.assertFalse(r.get('ok'))

    def test_long_mix_run_asr_chunk_needs_consecutive_failures(self):
        sched = LM.LongMixScheduler.__new__(LM.LongMixScheduler)
        sched.tier = 'full'
        sched.asr_consecutive_fail = 0
        sched.asr_fail_total = 0
        sched.stats = {'asr_fail': 0}
        sched.emergency = False
        sched.degraded_reasons = []
        dead, tiers = [], []
        sched._transcribe = lambda s, e, t: ({'ok': False, 'error': 'SYNTH_TRANSIENT'}, 1.0)
        sched._is_aborted = lambda: False
        sched._add_dead_range = lambda s, e: dead.append((s, e))
        sched._emit = lambda ev: None
        sched._set_tier = lambda t, r: (tiers.append((t, r)), setattr(sched, 'tier', t))
        sched._run_asr_chunk(0, 50)
        sched._run_asr_chunk(0, 50)
        self.assertEqual(sched.tier, 'full')
        self.assertEqual(tiers, [])
        self.assertEqual(dead, [])
        sched._run_asr_chunk(0, 50)
        self.assertEqual(sched.tier, 'survival')
        self.assertEqual(len(tiers), 1)
        self.assertEqual(len(dead), 1)
        sched.asr_consecutive_fail = 0
        sched.tier = 'full'
        sched._transcribe = lambda s, e, t: ({'ok': False, 'cancelled': True, 'lines': []}, 0.2)
        sched._run_asr_chunk(0, 50)
        self.assertEqual(sched.asr_consecutive_fail, 0)
        self.assertEqual(sched.tier, 'full')

    def test_long_mix_asr_dep_uses_local_window_and_ignores_bg_gate(self):
        with no_network():
            deps = LM.build_prod_deps(
                {'key': 'SYNTH_LM_DEP', 'bvid': 'SYNTH_LM_DEP', 'title': 'mix', 'duration': 1800},
                key='SYNTH_LM_DEP', use_discover=False)
        fn = deps['asr_transcribe']
        seg_calls = []

        def fake_cancel(it, s, sec, lang=None, ignore_bg_pregen=False):
            seg_calls.append((s, sec, ignore_bg_pregen))
            return {'ok': False, 'cancelled': True, 'error': 'SYNTH_USER_SWITCH'}

        with no_network(), mock.patch.object(S, 'read_cached_asr', return_value=None), \
                mock.patch.object(S, '_segment_asr_once', side_effect=fake_cancel), \
                mock.patch('time.sleep', side_effect=lambda *a: None):
            r1 = fn({'key': 'SYNTH_LM_DEP', 'duration': 1800}, 25.5, 80.5, 'full')
        self.assertTrue(r1.get('cancelled'))
        self.assertFalse(r1.get('ok'))
        self.assertEqual(len(seg_calls), 1)
        self.assertEqual(seg_calls[0][0], 25.5)
        self.assertAlmostEqual(seg_calls[0][1], 55.0)
        self.assertTrue(seg_calls[0][2])

        def fake_ok(it, s, sec, lang=None, ignore_bg_pregen=False):
            return {'ok': True, 'lines': [[26.0, 'hello world'], [30.0, 'second line']], 'chars': [], 'lang': 'en'}

        with no_network(), mock.patch.object(S, 'read_cached_asr', return_value=None), \
                mock.patch.object(S, '_segment_asr_once', side_effect=fake_ok), \
                mock.patch.object(S, 'run_asr_full', side_effect=AssertionError('must not run 240s grid')):
            r2 = fn({'key': 'SYNTH_LM_DEP', 'duration': 1800}, 25.5, 80.5, 'full')
        self.assertTrue(r2.get('ok'))
        self.assertEqual(len(r2['lines']), 2)

    def test_background_verify_respects_allow_asr_and_bg_switch(self):
        for allow_asr, bg_on, expect_call in (
                (False, True, False), (False, False, False), (True, False, False), (True, True, True)):
            calls = []
            fake_lls = types.SimpleNamespace(schedule_background_verify=lambda it, res: calls.append(1))
            with no_network(), mock.patch.object(O, '_is_mashup_branch', return_value=False), \
                    mock.patch.object(O, '_is_long_mix_branch', return_value=False), \
                    mock.patch.object(L, '_instrumental_evidence', return_value=(False, '', '')), \
                    mock.patch.object(L, '_read_cache', return_value=None), \
                    mock.patch.object(L, '_write_cache', return_value=None), \
                    mock.patch.object(L, '_attach_cached_trans', side_effect=lambda *a, **k: None), \
                    mock.patch.object(O, '_w56_policy', return_value=None), \
                    mock.patch.object(TM, 'begin', return_value=_FakeCtx()), \
                    mock.patch.object(TM, 'finish_task', side_effect=lambda *a, **k: None), \
                    mock.patch.object(O, 'run_auto_pipeline', return_value={
                        'ok': True, 'lines': [[1.0, 'a'], [2.0, 'b'], [3.0, 'c'], [4.0, 'd'], [5.0, 'e']],
                        'source': 'netease', 'path_id': 'P2_official_lrc', 'match': 'SYNTH'}), \
                    mock.patch.dict(sys.modules, {'lyric_llm_subset': fake_lls, 'llm_guess_fill': types.SimpleNamespace()}), \
                    mock.patch('play_modes.bg_subtitle_auto_enabled', return_value=bg_on):
                res = O.get_unified_lyrics({'key': 'SYNTH_BGV', 'title': 'ordinary song', 'duration': 200},
                                           force_refresh=True, write_cache=True, allow_local_asr=allow_asr)
            self.assertTrue(res.get('ok'))
            self.assertEqual(len(calls) == 1, expect_call, (allow_asr, bg_on))

    def test_mashup_bracket_artists_and_single_char_song_names(self):
        t = '【Reol × Ado】踊×唱×第六感 Remix'
        r = M._parse_one_title(t)
        self.assertTrue(r['is_mashup'])
        self.assertEqual(r['songs'], ['踊', '唱', '第六感'])
        self.assertEqual(r['artists'], ['Reol', 'Ado'])
        it = {'key': 'SYNTH_MM_REOL', 'title': t, 'duration': 210, 'cat': 'music'}
        self.assertTrue(M.is_mashup_candidate(it).get('use'))
        self.assertTrue(M.should_take_precedence(it))
        r2 = M.parse_mashup_title('【周杰伦 x Reol】梦幻联动第三弹-本草纲目x烦恼游戏 Remix（建议佩戴耳机食用）')
        self.assertEqual(r2['songs'], ['本草纲目', '烦恼游戏'])
        self.assertEqual(r2['artists'], ['周杰伦', 'Reol'])
        self.assertEqual(M._parse_one_title('【夜曲×WAP】')['songs'], ['夜曲', 'WAP'])
        r4 = M._parse_one_title('周杰伦 - 本草纲目 (Remix)')
        self.assertFalse(r4['is_mashup'])
        self.assertEqual(r4['songs'], [])

    def test_lang_hint_latin_artist_cjk_title_and_promo_bracket(self):
        item_y = {'title': 'SYNTH_ARTIST 怪物 (Monster) Official Music Video'}
        # Latin prefix with 2 CJK chars and Official Music Video
        self.assertEqual(L._title_lang_hint(item_y), 'ja')
        jp = [[1.0, 'あの日全てを僕らは話した'], [2.0, 'きっと僕のままで届くよ'], [3.0, '世界の端っこまで消えることなく']]
        zh = [[1.0, '夜色里的港湾灯火通明'], [2.0, '我们一起大声唱歌到天明'], [3.0, '把烦恼都抛开今夜不回家']]
        self.assertGreater(L._lang_bonus(item_y, jp), L._lang_bonus(item_y, zh))
        item_l = {'title': 'LAST STARDUST-SYNTHSINGER【B站最高音质】'}
        self.assertEqual(L._title_lang_hint(item_l), 'latin')
        self.assertEqual(L._item_langs(item_l), [''])
        self.assertEqual(L._title_lang_hint({'title': '燕无歇'}), 'zh')
        self.assertEqual(L._title_lang_hint({'title': '精卫'}), 'zh')
        self.assertEqual(L._title_lang_hint({'title': '怪物 中文版'}), 'zh')


if __name__ == '__main__':
    unittest.main()

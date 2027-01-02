# -*- coding: utf-8 -*-
"""W111 multi-workflow lyric pipeline tests.

Pure mock / offline only: blocks outbound socket connections, uses SYNTH_* fake keys,
never runs real ASR/GPU or writes real lyric caches.
"""
import os
import socket
import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = str(Path(__file__).resolve().parents[1])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import lyrics as L  # noqa: E402
import lyric_orchestrator as O  # noqa: E402
import smart_lyric as S  # noqa: E402
import lyric_asr_autoswitch as ASW  # noqa: E402
import w56_router_adapter as RA  # noqa: E402
import w56_degrade_policy as DP  # noqa: E402
import long_mix_lyric as LM  # noqa: E402
import lyric_task_manager as TM  # noqa: E402


class _FakeCtx:
    def __init__(self):
        self.meta = {}
        self.task_id = 'SYNTH_W111_TASK'
        self.cancel_reason = None
    def is_cancelled(self):
        return False
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False


class W111MultiWorkflowTest(unittest.TestCase):
    def setUp(self):
        self._p1 = mock.patch.object(socket.socket, 'connect', side_effect=RuntimeError('NET_FORBIDDEN'))
        self._p2 = mock.patch.object(socket.socket, 'connect_ex', side_effect=RuntimeError('NET_FORBIDDEN'))
        self._p1.start()
        self._p2.start()

    def tearDown(self):
        self._p1.stop()
        self._p2.stop()

    def test_asr_cross_tier_cache_signature(self):
        turbo_gpu = 'mt1|m=faster-whisper-large-v3-turbo|dir=/models/turbo|dev=cuda'
        small_cpu = 'mt1|m=faster-whisper-small|dir=/models/small|dev=cpu'
        small_gpu = 'mt1|m=faster-whisper-small|dir=/models/small|dev=cuda'
        custom_gpu = 'mt1|m=custom-x|dir=/models/x|dev=cuda'
        custom_cpu = 'mt1|m=custom-x|dir=/models/x|dev=cpu'
        # Higher/equal quality cache can be reused for a lower tier plan or different device.
        self.assertTrue(L._asr_sig_compatible(turbo_gpu, ref_sig=small_cpu))
        self.assertTrue(L._asr_sig_compatible(small_gpu, ref_sig=small_cpu))
        # Lower-tier cache must NOT satisfy a higher-tier plan; unknown tiers stay strict.
        self.assertFalse(L._asr_sig_compatible(small_gpu, ref_sig=turbo_gpu))
        self.assertFalse(L._asr_sig_compatible(custom_gpu, ref_sig=custom_cpu))
        self.assertTrue(L._asr_sig_compatible(small_gpu, ref_sig=small_gpu))

    def test_romaji_not_mistaken_for_english_lyrics(self):
        rom_texts = [
            'Furishikiru tsuyoi ame kaze ni fukarete',
            'Nani mo nai sora ni te wo nobashite iru',
            'Doko made mo tsuzuku michi wo aruite yuku',
            'Kimi no koe ga mada mimi ni nokotteru kara',
            'Boku wa zutto sagashite ita takaramono',
            'Tsuyoku tsuyoku naru tte chikatta hi no koto',
            'Konna yoru ni wa hitori de nakidashisou de',
            'Sonna toki mo kimi ga ite kureta ne',
            'Itsu no hi ka mata warai aeru you ni',
            'Mou nido to mayowanai to chikau yo',
            'Ashita no kaze ga fuku hou e to mukau',
            'Furishikiru ame no naka hashiridashita',
        ]
        rom = [[i * 3.0, t] for i, t in enumerate(rom_texts * 3)]
        ja = [[i * 3.0, '降りしきる強い雨の中で 僕はずっと探していた'] for i in range(36)]
        en = [[i * 3.0, 'When the rain is falling down on my window pane'] for i in range(36)]
        self.assertTrue(L._looks_romaji_lines(rom))
        self.assertFalse(L._looks_romaji_lines(en))
        self.assertFalse(L._looks_romaji_lines(ja))
        item = {'title': 'SYNTH STARDUST - Artist【SYNTH高音質】'}
        for named in (True, False):
            self.assertGreater(L._lang_bonus(item, ja, named_title=named),
                               L._lang_bonus(item, rom, named_title=named))

    def test_adhoc_placeholder_category_does_not_kill_foreign_song(self):
        # item_from_bvid hardcodes cat='other' and B-site tname is frequently empty.
        for title in ('SYNTH 怪物 (Monster) Official Music Video',
                      '【SYNTH EVA】One Last Kiss',
                      'SYNTH ⚡把 A I Z O 放 大 点 声⚡【字幕版】'):
            cat, _ = S._w46_fine_category(
                {'title': title, 'duration': 230, 'tname': '', 'cat': 'other', 'adhoc': True})
            self.assertNotEqual(cat, 'non_music', title)
        # Explicit non-music keywords still skip even on adhoc items.
        cat_nm, _ = S._w46_fine_category(
            {'title': '航空母舰动力系统原理讲解', 'duration': 600, 'tname': '', 'cat': 'other', 'adhoc': True})
        self.assertEqual(cat_nm, 'non_music')

    def test_autoswitch_respects_allow_local_asr_and_cloud_wait_cap(self):
        import cloud_asr as C
        local_calls = []
        waits = []
        with mock.patch.object(ASW, 'enabled', return_value=True), \
             mock.patch.object(ASW, 'cloud_enabled', return_value=True), \
             mock.patch.object(C, 'auto_eligible', return_value=(True, '')), \
             mock.patch.object(ASW, '_cloud_cached_result', return_value=None), \
             mock.patch.object(ASW, '_kick_cloud', return_value=(True, True)), \
             mock.patch.object(C, 'status', return_value={'state': 'recognizing'}), \
             mock.patch.object(C, 'ACTIVE_STATES', ('queued', 'recognizing'), create=True), \
             mock.patch.object(ASW, '_wait_cloud', side_effect=lambda it, k, sec, ctx: (waits.append(sec) or (None, 'timeout', True))), \
             mock.patch.object(ASW, '_run_local_asr', side_effect=lambda *a, **k: local_calls.append(1)):
            out = ASW.run_auto_switch({'key': 'SYNTH_ASW1', 'title': 't'}, 'SYNTH_ASW1', 240.0,
                                      time.time() + 20.0, allow_local_asr=False, cloud_wait_cap=4.0)
        self.assertEqual(local_calls, [])
        self.assertTrue(waits and all(w <= 4.0 + 1e-6 for w in waits))

    def test_w56_inprocess_route_bucket_key_and_parallel_hot_probe(self):
        fake_mod = types.ModuleType('capability_router_api')
        fake_mod.route = lambda req: {'ok': True, 'provider_id': 'SYNTH_MODEL', 'source': 'SYNTH_INPROC'}
        http_calls = []
        with mock.patch.dict(sys.modules, {'capability_router_api': fake_mod}), \
             mock.patch.object(RA, '_http_post_route', side_effect=lambda *a, **k: http_calls.append(1) or {'ok': False}):
            names = [n for n, _ in RA._discover_inprocess()]
            self.assertIn('capability_router_api.route', names)
            RA.call_router({'task': 'lyric_fix', 'need_json': True}, allow_http=False)
            self.assertEqual(http_calls, [])

        p1 = {'hardware': {'ram_avail_mb': 8000, 'vram_free_mb': 6000}, 'online': {}}
        p2 = {'hardware': {'ram_avail_mb': 8040, 'vram_free_mb': 6040}, 'online': {}}
        self.assertEqual(DP._route_key({'task': 'x'}, p1, 'L1'), DP._route_key({'task': 'x'}, p2, 'L1'))

        with mock.patch.object(DP, 'MODEL_PORTS', {'m1': 1111, 'm2': 1112, 'm3': 1113, 'm4': 1114}), \
             mock.patch.object(DP, '_tcp_open', side_effect=lambda h, p: (time.sleep(0.2), p == 1113)[1]):
            t0 = time.time()
            hot = DP._probe_hot_models(use_cache=False)
            dt = time.time() - t0
        self.assertLess(dt, 0.6)
        self.assertEqual(hot, ['m3'])

    def test_mashup_fallback_blocks_wrong_single_lrc_cache_pollution(self):
        for path_id, src, expected_ok in (('P2_official_lrc', 'netease', False), ('P2_bili_cc', 'bilibili', True)):
            fake_pipe = {'ok': True, 'path_id': path_id, 'source': src,
                         'lines': [[i * 2.0, 'synth line %d' % i] for i in range(20)]}
            writes = []
            fake_lap = types.SimpleNamespace(_quality_gate_for_auto=lambda *a, **k: {'skip': False})
            with mock.patch.dict(sys.modules, {
                    'lyric_auto_prod': fake_lap,
                    'mashup_lyric': types.SimpleNamespace(generate_for_item=lambda *a, **k: {'ok': False, 'error': 'SYNTH_MIX_FAIL'}),
                 }), \
                 mock.patch.object(O, '_w56_policy', return_value=None), \
                 mock.patch.object(O, '_is_mashup_branch', return_value=True), \
                 mock.patch.object(O, '_is_long_mix_branch', return_value=False), \
                 mock.patch.object(L, '_instrumental_evidence', return_value=(False, '', '')), \
                 mock.patch.object(L, '_read_cache', return_value=None), \
                 mock.patch.object(L, '_write_cache', side_effect=lambda k, r: writes.append((k, r))), \
                 mock.patch.object(TM, 'begin', return_value=_FakeCtx()), \
                 mock.patch.object(TM, 'finish_task', side_effect=lambda *a, **k: None), \
                 mock.patch.object(O, 'run_auto_pipeline', return_value=dict(fake_pipe)):
                res = O.get_unified_lyrics({'key': 'SYNTH_MM_FB', 'title': 'SYNTH A×B Remix', 'duration': 240},
                                           force_refresh=True, write_cache=True, allow_local_asr=False)
            if expected_ok:
                self.assertTrue(res.get('ok'))
                self.assertFalse(res.get('mashup_lrc_fallback_blocked'))
                self.assertEqual(len(writes), 1)
            else:
                self.assertFalse(res.get('ok'))
                self.assertTrue(res.get('mashup_lrc_fallback_blocked'))
                self.assertEqual(writes, [])

    def test_long_mix_capability_uses_hw_detect_get_info(self):
        fake_hd = types.ModuleType('hw_detect')
        fake_hd.get_info = lambda: {'has_nvidia': True, 'has_igpu': True, 'gpus': [{'kind': 'dgpu_nvidia', 'name': 'SYNTH_GPU'}]}
        with mock.patch.dict(sys.modules, {'hw_detect': fake_hd, 'hw_policy': types.ModuleType('hw_policy')}):
            deps = LM.build_prod_deps({'key': 'SYNTH_LM_CAP', 'title': 'synth'}, 'SYNTH_LM_CAP')
            cap = deps['capability']()
        self.assertEqual(cap.get('device'), 'cuda')

    def test_policy_budget_mode_skips_ai_route_probes(self):
        fake_probe = {
            'hardware': {'ram_total_mb': 32768, 'ram_avail_mb': 18000, 'has_nvidia': True},
            'online': {'online': True, 'has_free_key': False, 'has_paid_key': False},
            'runtime': {'perf_hot': False, 'playing': False}, 'memory': {'ram_avail_mb': 18000},
        }
        calls = []
        fake_route = lambda *a, **k: calls.append(1) or {'ok': True, 'provider_id': 'SYNTH_M', 'tier': 't0'}
        with mock.patch.object(DP, 'route_for_request', side_effect=fake_route), \
             mock.patch.object(DP, 'provider_resource_fit', side_effect=lambda *a, **k: {'ok': False, 'reason': 'SYNTH_NOFIT'}):
            r_full = DP.policy_for_item({'key': 'SYNTH_P1', 'title': 't'}, probe=fake_probe, allow_local_asr=False, compute_ai_decisions=True, level_override='L1')
            n_full = len(calls)
            calls.clear()
            r_bud = DP.policy_for_item({'key': 'SYNTH_P1', 'title': 't'}, probe=fake_probe, allow_local_asr=False, compute_ai_decisions=False, level_override='L1')
            n_bud = len(calls)
        self.assertGreaterEqual(n_full, 1)
        self.assertEqual(n_bud, 0)
        for k in ('level', 'stages', 'timeouts', 'budget_sec', 'notice'):
            self.assertEqual(r_full.get(k), r_bud.get(k))


if __name__ == '__main__':
    unittest.main()

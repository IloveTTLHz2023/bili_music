# -*- coding: utf-8 -*-
"""W93-B 单测：①手动生成优先级（绕过 P0/不覆盖固化缓存/固化新结果）②大模型猜词补句（配置门控/解析校验/纯音乐零行）。

全部离线（mock，不联网、不调 LLM、不写真实歌词缓存）。
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import lyrics as lyr
import lyric_orchestrator as lo


def _item(key='TEST_W93B_1', dur=200.0):
    return {'key': key, 'bvid': key, 'title': '测试歌曲（W93B 假曲目）', 'duration': dur,
            'page_duration': dur, 'upper': '测试UP', 'desc': '', 'tags': '音乐'}


_LOCKED_CACHE = {
    'ok': True, 'key': 'TEST_W93B_1', 'lines': [[10.0, '固化的第一句'], [20.0, '固化的第二句']],
    'source': 'netease', 'match': '固化的歌', 'confirmed_by_user': True, 'manual_aligned': True,
}

_GUESS_RESULT = {
    'ok': True, 'source': 'llm_guess_fill', 'guess_fill': True, 'scenario': 'manual_request',
    'lines': [[12.0, '猜词第一句'], [24.0, '猜词第二句'], [36.0, '猜词第三句']],
    'ephemeral': True, 'needs_review': True, 'written': False,
}


class TestGuessFillCfg(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix='w93b_cfg_')
        self._old_env = os.environ.get('BM_GUESS_FILL_CFG')
        os.environ['BM_GUESS_FILL_CFG'] = os.path.join(self._tmp, 'cfg.json')
        import llm_guess_fill as gf
        gf._CFG_CACHE.update({'path': '', 'mtime': -1.0, 'cfg': None})
        self.gf = gf

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop('BM_GUESS_FILL_CFG', None)
        else:
            os.environ['BM_GUESS_FILL_CFG'] = self._old_env

    def test_defaults(self):
        cfg = self.gf.load_cfg()
        self.assertEqual(cfg['mode'], 'auto_no_orig')
        self.assertTrue(self.gf.allowed('no_orig', cfg))
        self.assertTrue(self.gf.allowed('asr_only', cfg))
        self.assertTrue(self.gf.allowed('manual_request', cfg))
        # 防污染：有可靠原词/改编/混剪等场景默认不允许
        self.assertFalse(self.gf.allowed('cover_adapted', cfg))
        self.assertFalse(self.gf.allowed('mashup', cfg))
        self.assertFalse(self.gf.allowed('medley_segment', cfg))
        self.assertFalse(self.gf.allowed('long_mix_segment', cfg))

    def test_off_kills_all(self):
        cfg = dict(self.gf.load_cfg(), mode='off')
        for sc in ('no_orig', 'asr_only', 'manual_request', 'cover_adapted'):
            self.assertFalse(self.gf.allowed(sc, cfg))

    def test_save_load_roundtrip(self):
        cfg = self.gf.load_cfg()
        cfg['mode'] = 'on'
        cfg['scenarios']['mashup'] = True
        self.assertTrue(self.gf.save_cfg(cfg))
        cfg2 = self.gf.load_cfg()
        self.assertEqual(cfg2['mode'], 'on')
        self.assertTrue(cfg2['scenarios']['mashup'])
        self.assertFalse(self.gf.allowed('medley_segment', cfg2))

    def test_instrumental_zero_lines(self):
        r = self.gf.guess_fill(_item(), scenario='instrumental',
                               asr_lines=[[10.0, '啦啦啦'], [20.0, '啦啦啦啦']])
        self.assertTrue(r.get('ok'))
        self.assertTrue(r.get('instrumental'))
        self.assertEqual(r.get('lines'), [])
        self.assertFalse(r.get('written', True))

    def test_parse_and_validate(self):
        raw = json.dumps({'lines': [
            {'t': 20.0, 'text': '作词：某人', 'conf': 0.9},          # 署名行应剔除
            {'t': 10.0, 'text': '识别错的一句', 'conf': 0.8},
            {'t': 25.0, 'text': '毫无关联的凭空占位句子zqx', 'conf': 0.6},
            {'t': 5.0, 'text': '', 'conf': 0.9},                    # 空行剔除
        ]}, ensure_ascii=False)
        with mock.patch.object(self.gf, '_call_llm', return_value=raw):
            r = self.gf.guess_fill(_item(dur=120.0), scenario='manual_request',
                                   asr_lines=[[9.9, '识别错的一句'], [20.1, '另一句真实唱词'],
                                              [30.2, '再一句真实唱词'], [40.3, '最后一句唱词']])
        self.assertTrue(r.get('ok'), r.get('message'))
        self.assertEqual(len(r['lines']), 2)
        # 时间单调不减
        ts = [t for t, _x in r['lines']]
        self.assertEqual(ts, sorted(ts))
        self.assertEqual(r['lines'][0][1], '识别错的一句')
        meta = r['line_meta']
        self.assertFalse(meta[0]['guessed'])           # 与 ASR 行相似 → 锚定
        self.assertEqual([m['text'] for m in meta], ['识别错的一句', '毫无关联的凭空占位句子zqx'])
        self.assertTrue(meta[1]['guessed'])            # 无 ASR 支撑 → 标猜词
        self.assertFalse(r.get('written', True))

    def test_result_is_poor(self):
        self.assertTrue(self.gf.result_is_poor({'ok': False, 'lines': [], 'path_id': 'P0_none'}))
        self.assertTrue(self.gf.result_is_poor(None))
        self.assertFalse(self.gf.result_is_poor({'ok': True, 'lines': [[1.0, 'a'], [2.0, 'b'], [3.0, 'c']]}))
        self.assertFalse(self.gf.result_is_poor({'ok': True, 'instrumental': True, 'lines': []}))


class TestManualGeneratePriority(unittest.TestCase):
    """①手动生成不被 P0 拦 ②生成结果不覆盖固化缓存 ③固化后下次播放用新缓存。"""

    def setUp(self):
        self.gf = sys.modules.get('llm_guess_fill')
        if self.gf is None:
            import llm_guess_fill as _gf
            self.gf = _gf

    def test_ephemeral_store_peek_clear(self):
        lo.clear_manual_ephemeral('TEST_W93B_E')
        self.assertIsNone(lo.peek_manual_ephemeral('TEST_W93B_E'))
        self.assertTrue(lo.store_manual_ephemeral('TEST_W93B_E', dict(_GUESS_RESULT)))
        r = lo.peek_manual_ephemeral('TEST_W93B_E')
        self.assertTrue(r.get('manual_generate') and r.get('ephemeral'))
        self.assertTrue(lo.clear_manual_ephemeral('TEST_W93B_E'))
        self.assertIsNone(lo.peek_manual_ephemeral('TEST_W93B_E'))

    def test_confirm_uses_confirm_lyrics_and_clears(self):
        lo.store_manual_ephemeral('TEST_W93B_C', dict(_GUESS_RESULT))
        rec = {}

        def fake_confirm(key, lines, source='', match='', item=None, source_name='', client_ts=None, write=True):
            rec.update({'key': key, 'lines': lines, 'source': source})
            return {'ok': True, 'key': key, 'confirmed_by_user': True}

        with mock.patch.object(lyr, 'confirm_lyrics', side_effect=fake_confirm):
            res = lo.confirm_manual_ephemeral('TEST_W93B_C', item=_item('TEST_W93B_C'))
        self.assertTrue(res.get('ok'))
        self.assertEqual(rec['key'], 'TEST_W93B_C')
        self.assertEqual(rec['lines'], _GUESS_RESULT['lines'])
        self.assertEqual(rec['source'], 'llm_guess_fill')
        self.assertIsNone(lo.peek_manual_ephemeral('TEST_W93B_C'))  # 固化后清除暂存

    def test_manual_override_bypasses_p0_and_guess_fills(self):
        """①手动生成绕过 P0 固化锁与 W74 闸门 ②不写缓存 ③猜词补句生效并暂存。"""
        lo.clear_manual_ephemeral('TEST_W93B_1')
        rec_pipe = {}
        rec_write = []

        def fake_pipe(item, **kw):
            rec_pipe.update(kw)
            return {'ok': False, 'key': 'TEST_W93B_1', 'lines': [], 'path_id': 'P0_none',
                    'error': '自动多路径均未找到可靠歌词', 'tried': []}

        def fake_gate(item, cur, force_refresh=False, entry=''):
            return {'skip': True, 'reason': 'subtitle_off', 'message': '字幕服务关闭'}

        with mock.patch.object(lyr, '_read_cache', return_value=dict(_LOCKED_CACHE)), \
             mock.patch.object(lyr, '_write_cache',
                               side_effect=lambda k, d, **kw: rec_write.append(k) or True), \
             mock.patch.object(lyr, '_instrumental_evidence', return_value=(False, '', '')), \
             mock.patch('lyric_auto_prod._quality_gate_for_auto', side_effect=fake_gate), \
             mock.patch.object(lo, 'run_auto_pipeline', side_effect=fake_pipe), \
             mock.patch.object(self.gf, 'guess_fill_for_result', return_value=dict(_GUESS_RESULT)):
            res = lo.get_unified_lyrics(_item(), manual_override=True)
        # ① 没有被 P0_manual_cache 短路，也没有被 W74 skip；真正跑了管线（并带手动标记）
        self.assertEqual(rec_pipe.get('manual_override'), True)
        self.assertEqual(rec_pipe.get('write_cache'), False)  # 手动路径整条只读
        self.assertIsNotNone(self.gf)
        # ② 未写任何缓存
        self.assertEqual(rec_write, [])
        # ③ 管线结果差 → 猜词补句接管，返回未固化新结果
        self.assertTrue(res.get('ok'))
        self.assertEqual(res.get('source'), 'llm_guess_fill')
        self.assertTrue(res.get('manual_override'))
        self.assertTrue(res.get('solidified_preserved'))     # 固化缓存被保留（未被覆盖）
        self.assertTrue(res.get('ephemeral'))
        # 结果已暂存：use_ephemeral 播放可取回；普通播放（mock 保留固化缓存）仍返回固化歌词
        self.assertIsNotNone(lo.peek_manual_ephemeral('TEST_W93B_1'))
        with mock.patch.object(lyr, '_read_cache', return_value=dict(_LOCKED_CACHE)), \
             mock.patch.object(lo, 'run_auto_pipeline',
                               side_effect=lambda *a, **k: (_ for _ in ()).throw(AssertionError('不应重跑管线'))):
            res2 = lo.get_unified_lyrics(_item(), use_ephemeral=True)
        self.assertTrue(res2.get('from_ephemeral'))
        self.assertEqual(res2.get('lines'), _GUESS_RESULT['lines'])

    def test_default_p0_unchanged(self):
        """不传 manual_override：固化缓存照旧原样返回（既有行为不回归）。"""
        with mock.patch.object(lyr, '_read_cache', return_value=dict(_LOCKED_CACHE)), \
             mock.patch.object(lo, 'run_auto_pipeline',
                               side_effect=lambda *a, **k: (_ for _ in ()).throw(AssertionError('P0 应短路'))):
            res = lo.get_unified_lyrics(_item())
        self.assertEqual(res.get('path_id'), 'P0_manual_cache')
        self.assertTrue(res.get('manual_preserved'))

    def test_manual_override_bypasses_unreliable(self):
        """宁缺勿错(lyrics_unreliable)缓存同样不阻塞手动生成，且不写缓存。"""
        bad_cache = {'ok': True, 'key': 'TEST_W93B_U', 'lines': [], 'source': 'lyrics_unreliable'}
        rec_pipe = {}

        def fake_pipe(item, **kw):
            rec_pipe.update(kw)
            return {'ok': True, 'key': 'TEST_W93B_U',
                    'lines': [[1.0, 'a'], [2.0, 'b'], [3.0, 'c']], 'path_id': 'P1_test'}

        with mock.patch.object(lyr, '_read_cache', return_value=bad_cache), \
             mock.patch.object(lyr, '_write_cache',
                               side_effect=lambda k, d, **kw: (_ for _ in ()).throw(AssertionError('手动路径不应写缓存'))), \
             mock.patch.object(lyr, '_instrumental_evidence', return_value=(False, '', '')), \
             mock.patch.object(lo, 'run_auto_pipeline', side_effect=fake_pipe):
            res = lo.get_unified_lyrics(_item('TEST_W93B_U'), manual_override=True)
        self.assertEqual(rec_pipe.get('manual_override'), True)
        self.assertTrue(res.get('ok'))
        self.assertTrue(res.get('manual_override'))
        self.assertTrue(res.get('solidified_preserved') or res.get('manual_generate'))
        lo.clear_manual_ephemeral('TEST_W93B_U')


if __name__ == '__main__':
    unittest.main(verbosity=2)

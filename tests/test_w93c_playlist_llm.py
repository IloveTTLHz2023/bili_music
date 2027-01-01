# -*- coding: utf-8 -*-
"""W93-C：串烧「简介+评论区歌单」LLM 定序工作流离线单测（无网络、无 LLM、零缓存写入）。"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class ExtractTest(unittest.TestCase):
    def test_book_title_playlist(self):
        import playlist_llm_router as plr
        r = plr.extract_songlist('《鸳鸯戏》《探故知》《琵琶行》《牵丝戏》', '', [], 0)
        self.assertEqual(r['names'], ['鸳鸯戏', '探故知', '琵琶行', '牵丝戏'])
        self.assertEqual(len(r['timed']), 0)

    def test_numbered_lines_and_chatter_filtered(self):
        import playlist_llm_router as plr
        desc = '歌单：\n1. 天后\n2. 如果有来生\n3. 纯路人刷到了\n4. 袖手旁观\n5. 大眠\n'
        r = plr.extract_songlist('', desc, [], 0)
        self.assertIn('天后', r['names'])
        self.assertIn('袖手旁观', r['names'])
        self.assertNotIn('纯路人刷到了', r['names'])

    def test_timed_comment(self):
        import playlist_llm_router as plr
        msg = '0：01 天后\n4：27 如果有来生\n8：28 配不上你\n13：43 童话镇'
        r = plr.extract_songlist('', '', [{'msg': msg, 'like': 999, 'is_top': False}], 0)
        self.assertEqual(len(r['timed']), 4)
        self.assertEqual(r['timed'][0][1], '天后')
        self.assertEqual(r['timed'][1][0], 267.0)

    def test_noise_and_url_filtered(self):
        import playlist_llm_router as plr
        desc = '歌单：\n1. 天后\n2. https://b23.tv/xxx\n3. 如果有来生\n4. 童话镇\n'
        r = plr.extract_songlist('', desc, [], 0)
        for n in r['names']:
            self.assertFalse('http' in n.lower())

    def test_name_ok_variants(self):
        import playlist_llm_router as plr
        self.assertTrue(plr._name_ok('One Last Kiss'))
        self.assertTrue(plr._name_ok('红叶寺'))
        self.assertFalse(plr._name_ok('听过'))
        self.assertFalse(plr._name_ok('第2首'))
        self.assertFalse(plr._name_ok('TOP 100-91'))
        self.assertFalse(plr._name_ok(''))


class ChunkTest(unittest.TestCase):
    def test_gap_split(self):
        import playlist_llm_router as plr
        lines = [(t, '词%d' % t) for t in range(0, 100, 2)] + \
                [(t, '词%d' % t) for t in range(200, 300, 2)]
        chunks = plr.chunk_asr(lines, 300.0)
        self.assertGreaterEqual(len(chunks), 2)
        self.assertLess(chunks[0]['end'], chunks[-1]['start'])
        for a, b in zip(chunks, chunks[1:]):
            self.assertLessEqual(a['start'], b['start'])

    def test_long_block_split(self):
        import playlist_llm_router as plr
        lines = [(float(t), 'x') for t in range(0, 400, 1)]
        chunks = plr.chunk_asr(lines, 400.0, {'chunk_max_sec': 95.0, 'chunk_gap_sec': 7.0})
        self.assertGreater(len(chunks), 1)
        for ch in chunks:
            self.assertGreaterEqual(ch['n_lines'], 2)
            self.assertLessEqual(ch['end'] - ch['start'], 190.0)

    def test_load_cached_asr_missing(self):
        import playlist_llm_router as plr
        self.assertEqual(plr.load_cached_asr({'key': 'BVNOTEXIST000'}, cache_dir=os.path.join(ROOT, 'nonexist')), [])


class MapFuseTest(unittest.TestCase):
    NAMES = ['天后', '如果有来生', '童话镇', '大眠']
    CHUNKS = [
        {'start': 0.0, 'end': 250.0, 'n_lines': 20, 'text': '多少人曾爱慕你年轻时的容颜'},
        {'start': 258.0, 'end': 500.0, 'n_lines': 20, 'text': '如果有一天 我化为白鸟 乘着风飞向远方'},
        {'start': 510.0, 'end': 760.0, 'n_lines': 20, 'text': '童话镇里的 sophia 说爱她'},
        {'start': 770.0, 'end': 1000.0, 'n_lines': 20, 'text': '夜色大眠 梦里都是你'},
    ]

    def test_heuristic_monotonic(self):
        import playlist_llm_router as plr
        a = plr.heuristic_map(self.NAMES, self.CHUNKS, 1000.0)
        vals = [a[ci][0] for ci in sorted(a)]
        self.assertEqual(vals, sorted(vals))

    def test_llm_starts_parse_and_fill(self):
        import playlist_llm_router as plr
        txt = ('{"starts":[{"song":1,"chunk":0,"conf":0.8},{"song":2,"chunk":2,"conf":0.7},'
               '{"song":3,"chunk":9,"conf":0.9}]}')
        m = plr._parse_llm_starts(txt, 4, 4)
        self.assertEqual(m[0], (0, 0.8, 'llm'))
        self.assertEqual(m[1], (0, 0.8, 'llm'))   # 块1 在歌0起始块与歌1起始块之间 → 归歌0
        self.assertEqual(m[2], (1, 0.7, 'llm'))
        self.assertEqual(m[3], (1, 0.7, 'llm'))
        # 越界 song 丢弃
        self.assertNotIn('x', m)

    def test_fuse_asr_evidence_priority(self):
        import playlist_llm_router as plr
        # LLM 说块0是歌2（童话镇），但 ASR 文本强命中歌0（天后）→ ASR 优先
        llm = {0: (2, 0.9, 'llm')}
        heur = {0: (2, 0.6, 'prior')}
        chunks = [{'start': 0.0, 'end': 250.0, 'n_lines': 20, 'text': '多少人曾爱慕你年轻时的容颜 天后'}]
        fused = plr.fuse(self.NAMES, chunks, llm, heur, 250.0)
        self.assertEqual(fused[0][0], 0)
        self.assertIn('asr', fused[0][2])

    def test_fuse_monotonic_after_conflict(self):
        import playlist_llm_router as plr
        chunks = [
            {'start': 0.0, 'end': 100.0, 'n_lines': 10, 'text': '童话镇里的 sophia'},
            {'start': 110.0, 'end': 200.0, 'n_lines': 10, 'text': '夜色大眠'},
        ]
        llm = {0: (0, 0.7, 'llm'), 1: (0, 0.7, 'llm')}  # LLM 让两块都是歌0（回跳错误）
        heur = {0: (0, 0.5, 'prior'), 1: (1, 0.5, 'prior')}
        fused = plr.fuse(self.NAMES, chunks, llm, heur, 200.0)
        vals = [fused[ci][0] for ci in sorted(fused)]
        self.assertEqual(vals, sorted(vals))

    def test_estimate_timeline_uses_chunk_boundary(self):
        import playlist_llm_router as plr
        assign = {0: (0, 0.9, 'llm'), 1: (1, 0.8, 'llm'), 2: (2, 0.9, 'llm'), 3: (3, 0.7, 'llm')}
        tl = plr.estimate_timeline(self.NAMES, self.CHUNKS, assign, 1000.0)
        self.assertEqual(len(tl), 4)
        self.assertEqual(tl[0][1], '天后')
        self.assertEqual(tl[0][0], 0.0)
        self.assertEqual(tl[2][0], 510.0)

    def test_unmatched_songs_spread_in_gaps(self):
        import playlist_llm_router as plr
        assign = {0: (0, 0.9, 'llm'), 1: (1, 0.8, 'llm')}
        tl = plr.estimate_timeline(self.NAMES, self.CHUNKS, assign, 1000.0)
        self.assertEqual(len(tl), 4)  # 未匹配的 2 首也出现在时间轴里


class RefineTest(unittest.TestCase):
    def test_no_asr_fallback(self):
        import playlist_llm_router as plr
        with mock.patch.object(plr, 'fetch_desc',
                               return_value='歌单：\n1. 天后\n2. 如果有来生\n3. 童话镇\n'), \
             mock.patch.object(plr, 'load_cached_asr', return_value=[]):
            r = plr.refine({'key': 'BVTEST000000', 'title': '随便'}, allow_llm=False)
        self.assertFalse(r['ok'])
        self.assertIn('no_asr', r['report'].get('reason', ''))

    def test_no_playlist_fallback(self):
        import playlist_llm_router as plr
        with mock.patch.object(plr, 'fetch_desc', return_value=''), \
             mock.patch.object(plr, 'load_cached_comments', return_value=[]), \
             mock.patch.object(plr, 'load_cached_asr', return_value=[]):
            r = plr.refine({'key': 'BVTEST000000', 'title': '随便一个标题'}, allow_llm=False)
        self.assertFalse(r['ok'])
        self.assertIn('no_playlist', r['report'].get('reason', ''))

    def test_offline_heuristic_ok_without_llm(self):
        import playlist_llm_router as plr
        asr = []
        for a, b, txt in ((0, 240, '天后 多少人曾爱慕你年轻时的容颜'), (250, 480, '如果有来生 我化为白鸟乘着风'),
                          (490, 720, '童话镇里住着 sophia 和她的爱人'), (730, 950, '大眠 夜色梦里都是你 大眠')):
            t = a
            while t < b:
                asr.append((float(t), txt))
                t += 3
        with mock.patch.object(plr, 'fetch_desc', return_value='歌单：天后、如果有来生、童话镇、大眠'), \
             mock.patch.object(plr, 'load_cached_comments', return_value=[]):
            r = plr.refine({'key': 'BVTEST000000', 'bvid': 'BVTEST000000',
                            'title': '随便一个串烧', 'duration': 1000.0},
                           asr_lines=asr, allow_llm=False)
        self.assertTrue(r['ok'])
        self.assertEqual(len(r['timed']), 4)
        self.assertFalse(r['report'].get('llm_used'))
        # 每首起始贴近 ASR 块边界（±8s）
        starts = [x[0] for x in r['timed']]
        for st, exp in zip(starts, (0.0, 250.0, 490.0, 730.0)):
            self.assertLessEqual(abs(st - exp), 8.0, (starts, exp))

    def test_llm_failure_falls_back(self):
        import playlist_llm_router as plr
        asr = [(float(t), '天后') for t in range(0, 300, 3)] + [(float(t), '童话镇') for t in range(310, 600, 3)]
        with mock.patch.object(plr, 'fetch_desc', return_value='歌单：天后、童话镇、大眠'), \
             mock.patch.object(plr, 'load_cached_comments', return_value=[]), \
             mock.patch.object(plr, 'llm_map', side_effect=RuntimeError('net down')):
            r = plr.refine({'key': 'BVTEST000001', 'bvid': 'BVTEST000001',
                            'title': '随便一个串烧', 'duration': 600.0},
                           asr_lines=asr, allow_llm=True)
        self.assertIn('llm_used', r['report'])


class WiringTest(unittest.TestCase):
    """long_mix_lyric._init_playlist ordered 分支接线：refine 成功→timed；失败→旧 ordered。"""

    def _sched(self, item, config=None):
        import long_mix_lyric as lm
        return lm.LongMixScheduler(item, deps={}, config=config or {}, force=True)

    def test_refine_upgrades_to_timed(self):
        fake = {'ok': True,
                'timed': [[0.0, '天后'], [250.0, '童话镇'], [500.0, '大眠']],
                'names': ['天后', '童话镇', '大眠'], 'assignment': {}, 'report': {'conf': 0.8, 'llm_used': False}}
        import playlist_llm_router as plr
        with mock.patch.object(plr, 'refine', return_value=fake):
            s = self._sched({'key': 'BVTESTW93C01', 'bvid': 'BVTESTW93C01', 'title': '串烧',
                             'duration': 900.0, 'long_mix_names': ['天后', '童话镇', '大眠']})
        self.assertEqual(s.playlist_mode, 'timed')
        self.assertTrue(s.timed_fixed)
        song_segs = [x for x in s.segments if x.get('kind') == 'song']
        self.assertEqual([x['name_hint'] for x in song_segs], ['天后', '童话镇', '大眠'])
        self.assertLessEqual(abs(song_segs[1]['start'] - 250.0), 3.0)

    def test_refine_failure_keeps_ordered(self):
        import playlist_llm_router as plr
        with mock.patch.object(plr, 'refine', return_value={'ok': False, 'timed': [], 'names': [],
                                                            'assignment': {}, 'report': {'reason': 'no_asr'}}):
            s = self._sched({'key': 'BVTESTW93C02', 'bvid': 'BVTESTW93C02', 'title': '串烧',
                             'duration': 900.0, 'long_mix_names': ['天后', '童话镇', '大眠']})
        self.assertEqual(s.playlist_mode, 'ordered')
        self.assertEqual(s.names, ['天后', '童话镇', '大眠'])

    def test_refine_exception_keeps_ordered(self):
        import playlist_llm_router as plr
        with mock.patch.object(plr, 'refine', side_effect=RuntimeError('boom')):
            s = self._sched({'key': 'BVTESTW93C03', 'bvid': 'BVTESTW93C03', 'title': '串烧',
                             'duration': 900.0, 'long_mix_names': ['天后', '童话镇', '大眠']})
        self.assertEqual(s.playlist_mode, 'ordered')

    def test_flag_off_keeps_ordered(self):
        import playlist_llm_router as plr
        with mock.patch.object(plr, 'refine', side_effect=AssertionError('should not be called')) as m:
            s = self._sched({'key': 'BVTESTW93C04', 'bvid': 'BVTESTW93C04', 'title': '串烧',
                             'duration': 900.0, 'long_mix_names': ['天后', '童话镇', '大眠']},
                            config={'ordered_llm_refine': False})
            m.assert_not_called()
        self.assertEqual(s.playlist_mode, 'ordered')


if __name__ == '__main__':
    unittest.main()

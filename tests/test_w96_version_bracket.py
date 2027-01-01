# -*- coding: utf-8 -*-
"""W96：「A VS B（X版）」单曲版本标注 / 查询词去「版」/ 识曲超尾守卫 / 同曲 DJ 版本放行 回归单测。"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _item(title='【周叔回战】克莱恩VS阿蒙（雨爱版）', duration=95.0, key='BV1TESTW96VER'):
    return {'key': key, 'bvid': key, 'title': title, 'duration': duration}


class VersionBracketTitleTest(unittest.TestCase):
    def test_vs_battle_with_version_bracket_is_single_song(self):
        import mashup_lyric as m
        it = _item()
        r = m.parse_mashup_title(it['title'], it)
        self.assertFalse(r['is_mashup'])
        self.assertEqual(r['songs'], ['雨爱'])
        self.assertFalse(m.is_mashup_candidate(it)['use'])

    def test_real_mashup_titles_unchanged(self):
        import mashup_lyric as m
        r1 = m.parse_mashup_title('【A x B】歌甲 x 歌乙（DJ版）', {'duration': 95})
        self.assertTrue(r1['is_mashup'])
        self.assertEqual(r1['songs'], ['歌甲', '歌乙'])
        r2 = m.parse_mashup_title('《晴天》x《雨爱》（雨爱版）', {'duration': 95})
        self.assertTrue(r2['is_mashup'])
        self.assertEqual(r2['songs'], ['晴天', '雨爱'])

    def test_generic_version_bracket_does_not_override(self):
        import mashup_lyric as m
        r = m.parse_mashup_title('【周叔回战】克莱恩VS阿蒙（完整版）', {'duration': 95})
        self.assertTrue(r['is_mashup'])
        self.assertEqual(r['songs'], ['克莱恩', '阿蒙'])


class QueryAndCreditTest(unittest.TestCase):
    def test_version_suffix_stripped_and_prioritized(self):
        import lyrics as lyr
        with mock.patch.object(lyr, '_video_tags', return_value=[]):
            qs = lyr._queries_for(_item())
        self.assertEqual(qs[0], '雨爱')
        self.assertIn('雨爱版', qs)

    def test_generic_version_word_not_stripped(self):
        import lyrics as lyr
        with mock.patch.object(lyr, '_video_tags', return_value=[]):
            qs = lyr._queries_for(_item('晴天（完整版）'))
        self.assertEqual(qs, ['晴天'])

    def test_copyright_grant_line_filtered(self):
        import lyrics as lyr
        raw = [[0.6, '【本音乐作品已获得正版授权】'], [3.12, '窗外的天气'],
               [7.62, '就像是你多变的表情'], [13.14, '下雨了雨陪我唱歌']]
        out = lyr._ne_real_lines(raw)
        self.assertEqual(len(out), 3)
        self.assertEqual(out[0], [3.12, '窗外的天气'])


class SongidOverrunGuardTest(unittest.TestCase):
    def test_overrun_songid_candidate_not_auto_used(self):
        import lyrics as lyr
        import lyric_orchestrator as orch
        tmp = tempfile.mkdtemp(prefix='w96_songid_')
        key = 'BV1TESTW96VID'
        lines = [[12.39, '窗外的天气 就像是 你多变的表情'], [22.71, '下雨了 雨陪我哭泣'],
                 [28.85, '看不清 我也不想看清'], [34.65, '离开你我安静的抽离'],
                 [41.42, '我的泪流在心里 学会放弃'], [116.52, '我相信我将会看到 彩虹的美丽']]
        with open(os.path.join(tmp, key + '.songid.json'), 'w', encoding='utf-8') as f:
            json.dump({'key': key, 'matched': True, 'trusted': True, 'title': '雨爱', 'artist': '杨丞琳'}, f)
        with open(os.path.join(tmp, key + '.songid_lyric.json'), 'w', encoding='utf-8') as f:
            json.dump({'lyric': {'ok': True, 'source': 'netease', 'match': '雨爱(Live) - 杨丞琳',
                                 'lines': lines}}, f)
        with mock.patch.object(lyr, 'LYRIC_DIR', tmp):
            res, meta = orch._songid_auto_candidate(_item(duration=95.0, key=key), key)
        self.assertIsNone(res)
        self.assertIsNone(meta)
        # 时长内正常候选仍放行
        with open(os.path.join(tmp, key + '.songid_lyric.json'), 'w', encoding='utf-8') as f:
            json.dump({'lyric': {'ok': True, 'source': 'netease', 'match': '雨爱 - DJ冷冰冰',
                                 'lines': [[3.12, '窗外的天气'], [20.0, '下雨了'], [40.0, '看不清'],
                                           [60.0, '学会放弃'], [82.41, '彩虹的美丽']]}}, f)
        with mock.patch.object(lyr, 'LYRIC_DIR', tmp):
            res2, meta2 = orch._songid_auto_candidate(_item(duration=95.0, key=key), key)
        self.assertIsNotNone(res2)
        self.assertEqual(len(res2['lines']), 5)


class VersionMismatchAllowTest(unittest.TestCase):
    def test_dj_candidate_allowed_when_title_says_same_song_version(self):
        import lyric_orchestrator as orch
        res = {'match': '雨爱 - DJ冷冰冰', 'song_name': '雨爱',
               'lines': [[3.12, '窗外的天气'], [7.62, '就像是你多变的表情'], [13.14, '下雨了雨陪我哭泣']]}
        self.assertEqual(orch._is_version_mismatch(res, _item()), '')

    def test_dj_candidate_still_rejected_without_version_marker(self):
        import lyric_orchestrator as orch
        res = {'match': '雨爱 - DJ冷冰冰', 'song_name': '雨爱',
               'lines': [[3.12, '窗外的天气'], [7.62, '就像是你多变的表情'], [13.14, '下雨了雨陪我哭泣']]}
        why = orch._is_version_mismatch(res, _item('【周叔回战】克莱恩VS阿蒙'))
        self.assertIn('变速/DJ/Remix', why)

    def test_live_version_still_rejected_for_version_bracket(self):
        import lyric_orchestrator as orch
        res = {'match': '雨爱(Live) - 杨丞琳', 'song_name': '雨爱(Live)',
               'lines': [[12.39, '窗外的天气'], [22.71, '下雨了雨陪我哭泣'], [28.85, '看不清']]}
        why = orch._is_version_mismatch(res, _item())
        self.assertIn('Live', why)


if __name__ == '__main__':
    unittest.main()

# -*- coding: utf-8 -*-
"""W95：视频标签点名拉丁歌名（如标题党标题 + tag「oblivious」）→ 查询词/歌名相关度/语种守卫/缓存对齐守卫 回归单测。"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _item():
    return {
        'key': 'BV1TESTW95TAG', 'bvid': 'BV1TESTW95TAG',
        'title': '二次元同好里惊现KTV战神?！', 'duration': 292.0, 'upper': '星落残响_-',
        'desc': '参考的是Kalafina演唱会的版本',
    }


class TagSongNameTest(unittest.TestCase):
    TAGS = ['开口跪', '空之境界', '型月', '梶浦由记', 'KTV', 'kalafina', 'oblivious',
            '夏日音浪大作战', '开启暑假的100种方式']

    def test_queries_include_latin_song_tag_before_noise_tags(self):
        import lyrics as lyr
        with mock.patch.object(lyr, '_video_tags', return_value=list(self.TAGS)):
            qs = lyr._queries_for(_item())
        self.assertIn('oblivious', qs[:3])
        self.assertIn('kalafina', qs[:3])
        # 噪声拉丁 tag（KTV）不得被抬进查询前部
        self.assertNotIn('KTV', qs[:3])

    def test_tag_exact_latin_name_counts_as_named(self):
        import lyrics as lyr
        with mock.patch.object(lyr, '_video_tags', return_value=list(self.TAGS)):
            self.assertEqual(lyr._title_latin_name_hit(_item(), 'oblivious'), 'oblivious')
            self.assertEqual(lyr._title_latin_name_hit(_item(), 'Oblivious'), 'oblivious')
            # 非标签词的拉丁词不命中
            self.assertEqual(lyr._title_latin_name_hit(_item(), 'kalafina2'), '')
            # 拉丁停用词不命中
            self.assertEqual(lyr._title_latin_name_hit(_item(), 'cover'), '')

    def test_own_name_score_accepts_tag_named_song(self):
        import lyrics as lyr
        import lyric_orchestrator as orch
        with mock.patch.object(lyr, '_video_tags', return_value=list(self.TAGS)):
            qs = lyr._queries_for(_item())
            good = orch._own_name_score({'song_name': 'oblivious', 'match': 'oblivious - Kalafina'}, _item(), qs)
            bad = orch._own_name_score({'song_name': 'II snow is falling', 'match': 'II snow is falling - 梶浦由記'}, _item(), qs)
        self.assertGreaterEqual(good, 50.0)
        self.assertLess(bad, 9.0)

    def test_script_block_uses_tag_named_latin_song(self):
        import lyrics as lyr
        lines = [[1.0, '本当は空を飛べると知っていたから'], [2.0, '羽ばたくときが怖くて風を忘れた'],
                 [3.0, '何処へ行くの'], [4.0, '遠くに見えるあの蜃気楼'], [5.0, 'いつか怯えながら']]
        with mock.patch.object(lyr, '_video_tags', return_value=list(self.TAGS)):
            why = lyr._candidate_script_version_block(_item(), lines, 'Oblivious - Kalafina')
            why_unrelated = lyr._candidate_script_version_block(_item(), lines, 'Other Song - Someone')
        self.assertEqual(why, '')
        self.assertIn('日文假名主导', why_unrelated)

    def test_traditional_credit_line_filtered(self):
        import lyrics as lyr
        self.assertTrue(lyr._is_credit_line('詞曲編曲：梶浦由記'))
        self.assertTrue(lyr._is_credit_line('製作人：某人'))
        self.assertFalse(lyr._is_credit_line('本当は空を飛べると知っていたから'))


class CachedAlignGuardTest(unittest.TestCase):
    def _run(self, first_t, anchors, n_lines=12):
        import lyrics as lyr
        import lyric_orchestrator as orch
        lines = [[10.0 + i * 5, 'line%d' % i] for i in range(n_lines)]
        nl = [[first_t + i * 5, 'line%d' % i] for i in range(n_lines)]
        info = {'applied': True, 'anchors': anchors, 'subset_extracted': False}
        item = {'key': 'BV1TESTW95AL', 'bvid': 'BV1TESTW95AL', 'title': 'x', 'duration': 292.0}
        with mock.patch.object(lyr, '_lw_read_cached_chars', return_value=['a'] * 40), \
                mock.patch.object(lyr, '_align_lines_linewise', return_value=(nl, 'note', info)):
            rr = {'lines': lines}
            out = orch._try_cached_vocal_align(rr, item, 292.0, zero_cache=False)
        return bool(out.get('linewise_aligned'))

    def test_strong_anchors_late_first_line_accepted(self):
        # 现场/长前奏：真实首句在 78.6s(≈27%)，强锚点(10)且对齐后不超尾 → 接受
        self.assertTrue(self._run(78.59, 10))

    def test_weak_anchors_late_first_line_rejected(self):
        # 旧守卫语义保留：ASR 误听写只在后半段凑出少量锚点(4) → 拒绝
        self.assertFalse(self._run(78.59, 4))


if __name__ == '__main__':
    unittest.main()

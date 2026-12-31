# -*- coding: utf-8 -*-
"""人声证据裁剪原词（sung_excerpt）离线单元测试：只留实唱句、支持副歌回跳重复唱、零首尾外推、过滤名单。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class SungExcerptTest(unittest.TestCase):
    def test_unsung_lines_and_credits_excluded_and_no_extrapolation(self):
        import long_mix_lyric as lm
        lrc = [
            [0.0, '作词：某某 作曲：某某 编曲：某某'],
            [5.0, '你问西湖水偷走她的几分美'],
            [90.0, '这是一段根本没唱的遥远段落歌词'],
            [100.0, '时光一去不再信誓旦旦留给谁'],
        ]
        ev = [
            [20.2, '你问西湖水偷走她的几分美', 25.0],
            [28.0, '时光一去不再信誓旦旦留给谁', 33.0],
        ]
        fit = lm.align_sung_excerpt(lrc, ev, 0.0, 60.0)
        texts = [x[1] for x in fit['lines']]
        self.assertEqual(texts, ['你问西湖水偷走她的几分美', '时光一去不再信誓旦旦留给谁'])
        ts = [x[0] for x in fit['lines']]
        self.assertAlmostEqual(ts[0], 20.2, delta=1.5)
        self.assertAlmostEqual(ts[1], 28.0, delta=1.5)
        self.assertTrue(all(t < 33.0 for t in ts))

    def test_repeated_chorus_in_mix_appears_at_both_real_times(self):
        import long_mix_lyric as lm
        lrc = [
            [5.0, '你问西湖水偷走她的几分美'],
            [12.0, '时光一去不再信誓旦旦留给谁'],
            [20.0, '你问长江水淘尽心酸的滋味'],
        ]
        ev = [
            [20.2, '你问西湖水偷走她的几分美', 26.0],
            [27.2, '时光一去不再信誓旦旦留给谁', 33.0],
            [35.2, '你问长江水淘尽心酸的滋味', 40.0],
            [90.5, '你问西湖水偷走她的几分美', 96.0],
            [97.5, '时光一去不再信誓旦旦留给谁', 103.0],
            [105.5, '你问长江水淘尽心酸的滋味', 110.0],
        ]
        fit = lm.align_sung_excerpt(lrc, ev, 0.0, 120.0)
        self.assertEqual(len(fit['lines']), 6)
        self.assertEqual(fit['lines'], sorted(fit['lines'], key=lambda r: r[0]))
        self.assertAlmostEqual(fit['lines'][3][0], 90.5, delta=1.5)
        self.assertEqual(fit['cov_t'], 1.0)

    def test_pick_best_candidate_by_evidence(self):
        import long_mix_lyric as lm
        ev = [[10.5, '你问西湖水偷走她的几分美', 14.0], [18.0, '时光一去不再信誓旦旦留给谁', 21.5]]
        cands = [
            {'title': '错误的歌', 'pid': 'c1', 'lines': [[0.0, '月亮代表我的心'], [8.0, '你问我爱你有多深']]},
            {'title': '正确的歌', 'pid': 'c2', 'lines': [[0.0, '你问西湖水偷走她的几分美'], [7.5, '时光一去不再信誓旦旦留给谁']]},
        ]
        best, fit = lm.pick_sung_excerpt_from_candidates(cands, ev, 0.0, 40.0, '正确的歌')
        self.assertIsNotNone(best)
        self.assertEqual(best['title'], '正确的歌')
        self.assertGreaterEqual(fit.get('matched', 0), 2)


if __name__ == '__main__':
    unittest.main()

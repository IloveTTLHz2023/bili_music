# -*- coding: utf-8 -*-
"""W92：长串烧/多曲剪辑通用修复的离线单测。
覆盖：①书名号串烧计数（medley_router.parse_claimed_count）
      ②弹幕吐槽型伪歌名过滤（compilation._playlist_name_ok / long_mix_lyric._is_junk_track_name）
      ③头部空洞守卫（long_mix_lyric.LongMixScheduler._guard_head_gap）
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class BookTitleCountTest(unittest.TestCase):
    def test_book_titles_counted(self):
        import medley_router as mr
        self.assertEqual(mr.parse_claimed_count('《鸳鸯戏》《探故知》《琵琶行》《牵丝戏》《春庭雪》《半壶纱》《游山恋》《红昭愿》《关山酒》《广寒谣》'), 10)
        self.assertEqual(mr.parse_claimed_count('《谪仙》《吹梦到西洲》《青衣》'), 3)

    def test_numeric_still_works_and_max_wins(self):
        import medley_router as mr
        self.assertEqual(mr.parse_claimed_count('38首超长待机！'), 38)
        self.assertEqual(mr.parse_claimed_count('《A》《B》30首'), 30)

    def test_single_book_or_no_book(self):
        import medley_router as mr
        self.assertIsNone(mr.parse_claimed_count('《牵丝戏》完整版'))
        self.assertIsNone(mr.parse_claimed_count('I Got 烟 Distance (mashup)'))
        # 重复书名号不算多首
        self.assertIsNone(mr.parse_claimed_count('《牵丝戏》《牵丝戏》'))


class DanmakuNameFilterTest(unittest.TestCase):
    DAN = ['但这个歌好多——横线', '横线前面的英文没看懂是团名还是啥', '我好像还听过一首拖拉机',
           '纯路人刷到了', '第一首听过', 'Red velvet听过', 'sawadika听过']

    def test_compilation_playlist_name_ok_rejects_danmaku(self):
        import compilation as C
        for n in self.DAN:
            self.assertFalse(C._playlist_name_ok(n), n)

    def test_compilation_playlist_name_ok_keeps_songs(self):
        import compilation as C
        for n in ('红叶寺', 'One Last Kiss', '下等马', '嘉宾', 'ひまわりの約束'):
            self.assertTrue(C._playlist_name_ok(n), n)

    def test_longmix_junk_track_name_rejects_danmaku(self):
        import long_mix_lyric as L
        for n in self.DAN:
            self.assertTrue(L._is_junk_track_name(n), n)
        for n in ('红叶寺 - 苏玮', '嘉宾', 'Never Gonna Give You Up'):
            self.assertFalse(L._is_junk_track_name(n), n)

    def test_extract_playlist_drops_danmaku_lines(self):
        import compilation as C
        names = ['但这个歌好多——横线', '横线前面的英文没看懂是团名还是啥', '我好像还听过一首拖拉机']
        self.assertEqual(C._extract_playlist('\n'.join(names)), [])


class HeadGapGuardTest(unittest.TestCase):
    def _sched(self):
        import long_mix_lyric as lm
        it = {'key': 'BV1TESTW92HG', 'title': '30首kpop串烧测试', 'duration': 1037.0}
        s = lm.LongMixScheduler(it, deps={}, config={}, force=True)
        return s

    def test_guard_adds_head_asr_lines(self):
        s = self._sched()
        s.asr_lines = [[float(t), 'line %d' % i] for i, t in enumerate(range(2, 238, 7))]
        seg = s._new_segment(240.0, 1037.0, True)
        seg['status'] = 'done'
        seg['finalized'] = True
        s.segments = [seg]
        added = s._guard_head_gap()
        self.assertGreater(added, 0)
        self.assertEqual(len(s.lines), added)
        head_seg = [x for x in s.segments if x.get('asr_only')]
        self.assertEqual(len(head_seg), 1)
        self.assertLessEqual(head_seg[0]['end'], 240.0)
        self.assertEqual(int(s.stats.get('head_gap_repaired') or 0), added)

    def test_guard_noop_when_head_covered(self):
        s = self._sched()
        s.asr_lines = [[float(t), 'line %d' % i] for i, t in enumerate(range(2, 238, 7))]
        seg = s._new_segment(240.0, 1037.0, True)
        seg['status'] = 'done'
        seg['finalized'] = True
        s.segments = [seg]
        s.lines = [[float(t), 'cached %d' % i] for i, t in enumerate(range(2, 238, 7))]
        self.assertEqual(s._guard_head_gap(), 0)

    def test_guard_noop_when_no_head_gap(self):
        s = self._sched()
        s.asr_lines = [[float(t), 'line %d' % i] for i, t in enumerate(range(2, 238, 7))]
        seg = s._new_segment(0.0, 1037.0, True)
        seg['status'] = 'done'
        seg['finalized'] = True
        s.segments = [seg]
        self.assertEqual(s._guard_head_gap(), 0)

    def test_guard_noop_when_asr_head_too_short(self):
        s = self._sched()
        s.asr_lines = [[2.0, 'a'], [5.0, 'b'], [8.0, 'c']]  # 清洗后 <4 行
        seg = s._new_segment(240.0, 1037.0, True)
        seg['status'] = 'done'
        seg['finalized'] = True
        s.segments = [seg]
        self.assertEqual(s._guard_head_gap(), 0)


class MedleyRouteBookTitleTest(unittest.TestCase):
    def test_book_title_item_routes_full_medley(self):
        import medley_router as mr
        it = {'key': 'BV1TESTBOOK', 'title': '《鸳鸯戏》《探故知》《琵琶行》《牵丝戏》', 'duration': 2278.0}
        r = mr.classify_item(it, discovery={'segs': [], 'mode': 'none', 'src': ''})
        self.assertEqual(r.get('type'), 'full_medley')


if __name__ == '__main__':
    unittest.main()

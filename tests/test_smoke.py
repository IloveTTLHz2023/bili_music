# -*- coding: utf-8 -*-
"""最小离线自检：验证自包含歌词模块可导入且公开入口存在。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class SmokeTest(unittest.TestCase):
    def test_import_self_contained_modules(self):
        import lyric_align_refine  # noqa: F401
        import lyric_asr_align  # noqa: F401
        import lyric_segment_match  # noqa: F401
        import lyric_text_fix  # noqa: F401
        import lyric_amll  # noqa: F401

    def test_key_entrypoints_callable(self):
        import lyric_align_refine
        import lyric_segment_match
        import lyric_amll
        self.assertTrue(callable(getattr(lyric_align_refine, 'retime_lines', None)))
        self.assertTrue(callable(getattr(lyric_segment_match, 'match_asr_windows', None)))
        self.assertTrue(hasattr(lyric_amll, 'amll_fill'))


if __name__ == '__main__':
    unittest.main()

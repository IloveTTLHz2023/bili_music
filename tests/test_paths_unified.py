# -*- coding: utf-8 -*-
"""第三阶段路径统一离线自检：paths.project_root / resource_root 与各模块目录常量一致。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class PathsUnifiedTest(unittest.TestCase):
    def test_project_and_resource_root(self):
        import paths
        self.assertTrue(callable(getattr(paths, 'project_root', None)))
        self.assertTrue(callable(getattr(paths, 'resource_root', None)))
        self.assertEqual(os.path.normcase(os.path.abspath(paths.project_root())),
                         os.path.normcase(os.path.abspath(paths.SOURCE_DIR)))
        self.assertEqual(os.path.normcase(os.path.abspath(paths.resource_root())),
                         os.path.normcase(os.path.abspath(paths.RESOURCE_DIR)))
        if not paths.IS_FROZEN and paths._is_legacy_layout():
            self.assertEqual(os.path.normcase(os.path.abspath(paths.root_dir())),
                             os.path.normcase(os.path.abspath(paths.project_root())))

    def test_module_dir_constants_match_paths(self):
        import paths
        import lyrics
        import danmaku
        import comments
        import lyric_archive
        import media_tier_policy
        import long_mix_lyric

        self.assertEqual(os.path.normcase(os.path.abspath(lyrics.BASE)),
                         os.path.normcase(os.path.abspath(paths.resource_root())))
        self.assertEqual(os.path.normcase(os.path.abspath(lyrics.LYRIC_DIR)),
                         os.path.normcase(os.path.abspath(paths.dir('lyrics'))))
        self.assertEqual(os.path.normcase(os.path.abspath(danmaku.CACHE_DIR)),
                         os.path.normcase(os.path.abspath(paths.dir('danmaku_cache'))))
        self.assertEqual(os.path.normcase(os.path.abspath(comments.CACHE_DIR)),
                         os.path.normcase(os.path.abspath(paths.dir('comments_cache'))))
        self.assertEqual(os.path.normcase(os.path.abspath(lyric_archive._here())),
                         os.path.normcase(os.path.abspath(paths.project_root())))
        self.assertEqual(os.path.normcase(os.path.abspath(media_tier_policy._base_dir())),
                         os.path.normcase(os.path.abspath(paths.project_root())))
        self.assertEqual(os.path.normcase(os.path.abspath(long_mix_lyric._prod_store_paths('smoke'))),
                         os.path.normcase(os.path.abspath(os.path.join(paths.root_dir(), '.long_mix_state'))))


if __name__ == '__main__':
    unittest.main()

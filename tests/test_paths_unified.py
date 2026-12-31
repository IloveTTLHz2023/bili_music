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

    def test_w88_migrated_module_dirs(self):
        """W88 第 2 小步：5 个模块的目录常量改走 paths.project_root()/resource_root()，源码布局下与旧值一致。"""
        import paths
        import asr_watch
        import karaoke_pro_bridge
        import lyric_llm_subset
        import qianwen_web_bridge
        self.assertEqual(os.path.normcase(os.path.abspath(asr_watch.HERE)),
                         os.path.normcase(os.path.abspath(paths.project_root())))
        self.assertEqual(os.path.normcase(os.path.abspath(karaoke_pro_bridge.HERE)),
                         os.path.normcase(os.path.abspath(paths.resource_root())))
        self.assertEqual(os.path.normcase(os.path.abspath(lyric_llm_subset.HERE)),
                         os.path.normcase(os.path.abspath(paths.project_root())))
        self.assertEqual(os.path.normcase(os.path.abspath(qianwen_web_bridge._HERE)),
                         os.path.normcase(os.path.abspath(paths.project_root())))
        # asr_worker 导入时会 setup_runtime_paths()（只改 sys.path）；仍验证其常量已统一
        import asr_worker
        self.assertEqual(os.path.normcase(os.path.abspath(asr_worker.HERE)),
                         os.path.normcase(os.path.abspath(paths.resource_root())))

    def test_w88_migrated_module_dirs_round3(self):
        """W88 第 3 小步：ai_ability_api/capability_router_api/skill_router/daily_job/model_auto_tier 目录常量统一。"""
        import paths
        import ai_ability_api
        import capability_router_api
        import skill_router
        import daily_job
        import model_auto_tier
        self.assertEqual(os.path.normcase(os.path.abspath(ai_ability_api._MOD_DIR)),
                         os.path.normcase(os.path.abspath(paths.project_root())))
        self.assertEqual(os.path.normcase(os.path.abspath(capability_router_api._MOD_DIR)),
                         os.path.normcase(os.path.abspath(paths.project_root())))
        self.assertEqual(os.path.normcase(os.path.abspath(skill_router._MOD_DIR)),
                         os.path.normcase(os.path.abspath(paths.resource_root())))
        self.assertEqual(os.path.normcase(os.path.abspath(daily_job.BASE)),
                         os.path.normcase(os.path.abspath(paths.project_root())))
        self.assertEqual(os.path.normcase(os.path.abspath(model_auto_tier.BASE)),
                         os.path.normcase(os.path.abspath(paths.project_root())))

    def test_w88_migrated_module_dirs_round4(self):
        """W88 第 4 小步：歌词/LLM 链路 6 个模块目录常量统一到 paths.project_root()。"""
        import paths
        import lyric_auto_policy
        import lyric_auto_prod
        import lyric_engine_v2
        import lyric_llm_router
        import lyric_rule_opt
        import llm_lyric_bridge
        for mod, attr in ((lyric_auto_policy, '_HERE'), (lyric_auto_prod, '_HERE'), (lyric_engine_v2, '_PROD_DIR'),
                          (lyric_llm_router, '_HERE'), (lyric_rule_opt, '_HERE'), (llm_lyric_bridge, '_MOD_DIR')):
            self.assertEqual(os.path.normcase(os.path.abspath(getattr(mod, attr))),
                             os.path.normcase(os.path.abspath(paths.project_root())), mod.__name__)


    def test_w89_migrated_module_dirs_round5(self):
        """W89 第 5 小步：asr_anchor/hardsub_region/voice_asr_short/demand_inbox/perf_tasks/bgm_rhythm_lyric 目录常量统一。"""
        import paths
        import asr_anchor
        import hardsub_region
        import voice_asr_short
        try:
            import demand_inbox
        except Exception:
            demand_inbox = None   # 公开包未收录（.gitignore: demand_inbox*），本地有则断言
        import perf_tasks
        import bgm_rhythm_lyric
        self.assertEqual(os.path.normcase(os.path.abspath(asr_anchor.HERE)),
                         os.path.normcase(os.path.abspath(paths.project_root())))
        self.assertEqual(os.path.normcase(os.path.abspath(hardsub_region.HERE)),
                         os.path.normcase(os.path.abspath(paths.project_root())))
        self.assertEqual(os.path.normcase(os.path.abspath(voice_asr_short.HERE)),
                         os.path.normcase(os.path.abspath(paths.resource_root())))
        if demand_inbox is not None:
            self.assertEqual(os.path.normcase(os.path.abspath(demand_inbox._BASE_DIR)),
                             os.path.normcase(os.path.abspath(paths.project_root())))
        # perf_tasks / bgm_rhythm_lyric 为函数内局部解析：模块可导入且不再直接引用 __file__ 目录
        self.assertTrue(callable(getattr(perf_tasks, '_get_psutil', None)))
        self.assertTrue(callable(getattr(bgm_rhythm_lyric, '_get_lib_items_readonly', None)))
        import inspect
        src_ps = inspect.getsource(perf_tasks._get_psutil)
        self.assertNotIn("cands = [os.path.join(os.path.dirname(os.path.abspath(__file__)), 'runtime_pkgs')]", src_ps)
        self.assertIn('_paths.resource_root()', src_ps)
        src_bg = inspect.getsource(bgm_rhythm_lyric._get_lib_items_readonly)
        self.assertIn('_paths.project_root()', src_bg)
        self.assertIn('proj = _paths.project_root()', src_bg)


if __name__ == '__main__':
    unittest.main()

# -*- coding: utf-8 -*-
"""W99 P0 歌词守卫回归：翻译 CC 降级 + 识曲缓存版本守卫 + 语种版本后缀。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import lyric_orchestrator as O


class W99VersionGuardTest(unittest.TestCase):
    def test_eng_ver_rejected_when_video_not_marked(self):
        r = {'match': 'Tell Me (Eng Ver.) - 宋枝恩', 'lines': [[0, 'a']] * 5}
        self.assertTrue(O._is_version_mismatch(r, {'title': '‘Tell Me’【知更鸟•晴歌】'}))

    def test_german_version_rejected(self):
        r = {'match': 'Scarborough Fair (German Version) - Selphius', 'lines': [[0, 'a']] * 5}
        self.assertTrue(O._is_version_mismatch(r, {'title': '【AI高松灯】《斯卡布罗集市》（Scarborough Fair）'}))

    def test_songid_version_guard_rejects_instrumental(self):
        r = {'match': 'True (Instrumental) - Synthion', 'lines': [[0, 'a']] * 5}
        self.assertTrue(O._is_version_mismatch(r, {'title': '【喵☆酱】TruE【致爱莉希雅】'}))

    def test_songid_version_guard_rejects_dj_cover(self):
        r = {'match': '特别的爱给特别的你 - DJ冷冰冰', 'lines': [[0, 'a']] * 5}
        self.assertTrue(O._is_version_mismatch(r, {'title': '特别的爱给特别的你'}))

    def test_w96_same_version_dj_still_allowed(self):
        r = {'match': '雨爱 - DJ冷冰冰', 'lines': [[0, 'a']] * 5}
        self.assertFalse(O._is_version_mismatch(r, {'title': '雨爱（雨爱版）'}))

    def test_normal_original_allowed(self):
        r = {'match': 'Kalafina - oblivious', 'lines': [[0, 'a']] * 5}
        self.assertFalse(O._is_version_mismatch(r, {'title': '【Kalafina】Oblivious'}))


class W99TranslationCcTest(unittest.TestCase):
    def test_chinese_cc_on_japanese_asr_is_translation(self):
        import lyrics as L
        it = {'title': '【官方MV】YELLOW - 神山羊', 'bvid': 'BV1YP4y1877f'}
        rr = {'sub_lan': 'zh-Hant', 'match': 'CC字幕 · 中文（繁體）'}
        # 不依赖本机真实缓存：仅验证无 ASR 语种 + 标题含拉丁/假名时判翻译轨
        self.assertTrue(O._cc_sub_is_translation(rr, it))

    def test_english_cc_on_english_title_is_original(self):
        it = {'title': 'Mississippi Fred McDowell - You gotta move'}
        rr = {'sub_lan': 'en-US', 'match': 'CC字幕 · English(US)'}
        self.assertFalse(O._cc_sub_is_translation(rr, it))

    def test_hungarian_cc_with_hungarian_asr_is_original(self):
        it = {'title': '派对咖孔明 OP Ciki Ciki Bam Bam！', 'bvid': 'BV1Mi4y1D7vS'}
        rr = {'sub_lan': 'hu', 'match': 'CC字幕 · Magyar'}
        self.assertFalse(O._cc_sub_is_translation(rr, it))


if __name__ == '__main__':
    unittest.main()

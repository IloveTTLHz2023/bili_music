# -*- coding: utf-8 -*-
"""W93-A 推进窗（ASR 长视频分窗识别）单测。

覆盖两条路径（全部离线假模型，0 GPU / 0 网络请求）：
1) asr_worker._run_windowed：队列 worker 长音频「每 20 句截断 → 后半段继续」推进窗；
2) asr_anchor._transcribe_all(full_mode) 推进窗：逐字时间轴（linewise_asr）路径。

假模型约定：音频 PCM 每个采样值编码为该采样的时间秒（audio[i] = i / SR），
假模型从 chunk[0] 反解出窗起点，从而按全局脚本时间线产出片段（与真 whisper 行为同构：
片段时间相对窗起点、超出窗尾的句子被截断）。
"""
import os
import sys
import unittest
import types
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import asr_worker


class _FakeSeg(object):
    def __init__(self, start, end, text, words=None):
        self.start = start
        self.end = end
        self.text = text
        self.words = words or []
        self.avg_logprob = -0.3
        self.no_speech_prob = 0.01


class _FakeInfo(object):
    def __init__(self, lang='zh'):
        self.language = lang
        self.language_probability = 0.9


class _FakeWord(object):
    def __init__(self, word, start, end):
        self.word = word
        self.start = start
        self.end = end


from array import array as _array


def build_audio(total_s, sr):
    """采样值=时间秒 的假音频（array('f')，避免测试环境 numpy 依赖）。"""
    n = int(total_s * sr)
    return _array('f', [i / float(sr) for i in range(n)])


class _ScriptModel(object):
    """按全局脚本时间线产出片段的假 whisper 模型。

    script: [(g_start, g_end, text), ...] 全局时间；
    decay_over: 单次喂入音频超过该秒数时，把 t>decay_after 的句子替换成幻听模板（模拟长上下文劣化）。
    """

    def __init__(self, script, decay_over=None, decay_after=None,
                 junk='梦里花落知多少啊', junk2='谁在枫桥边把灯火点燃'):
        self.script = sorted(script, key=lambda r: r[0])
        self.decay_over = decay_over
        self.decay_after = decay_after
        self.junk = junk
        self.junk2 = junk2   # 两种幻听交替，避开「连续 3 次复读」过滤（模拟真实卡死复读前兆）
        self.calls = []

    def transcribe(self, audio, **kw):
        ws = float(audio[0])
        we = ws + len(audio) / float(asr_worker.SR)
        self.calls.append((round(ws, 3), round(we, 3)))
        segs = []
        decayed = bool(self.decay_over and (we - ws) > self.decay_over)
        junk_i = 0
        for g0, g1, txt in self.script:
            if g1 <= ws or g0 >= we:
                continue
            r0 = max(0.0, g0 - ws)
            r1 = min(we, g1 - ws)
            if r1 - r0 < 0.3:
                continue
            out_txt = txt
            if decayed and self.decay_after is not None and g0 > self.decay_after:
                out_txt = self.junk if junk_i % 2 == 0 else self.junk2
                junk_i += 1
            segs.append(_FakeSeg(round(r0, 3), round(r1, 3), out_txt))
        return segs, _FakeInfo()


def _make_script(n, t0=5.0, every=3.0, dur=2.0):
    return [(round(t0 + i * every, 2), round(t0 + i * every + dur, 2), '第%d句歌词内容' % (i + 1))
            for i in range(n)]


class TestRunWindowed(unittest.TestCase):
    def setUp(self):
        self.old_sr = asr_worker.SR
        asr_worker.SR = 1000          # 缩小假音频体积（采样值=时间秒 编码仍成立）
        self.old_env = os.environ.get('BM_ASR_REQ_AT')
        os.environ.pop('BM_ASR_REQ_AT', None)

    def tearDown(self):
        asr_worker.SR = self.old_sr
        if self.old_env is None:
            os.environ.pop('BM_ASR_REQ_AT', None)
        else:
            os.environ['BM_ASR_REQ_AT'] = self.old_env

    def test_windowed_captures_all_sentences_no_dup(self):
        script = _make_script(60)                       # 5~185s，60 句
        m = _ScriptModel(script)
        audio = build_audio(400.0, asr_worker.SR)
        res = asr_worker._run_windowed(m, audio, 'TESTKEY')
        kept = res['kept']
        self.assertEqual(len(kept), 60, '60 句应全部保留：%d' % len(kept))
        self.assertGreaterEqual(res['windows'], 3, '应发生多次分窗：%s' % res['windows'])
        # 无重复：时间严格递增且不重叠
        prev_b = -1.0
        for s in kept:
            self.assertGreaterEqual(s['a'], prev_b - 0.01)
            self.assertGreater(s['b'], s['a'])
            prev_b = s['b']
        # 文本无重复句连刷
        txts = [s['txt'] for s in kept]
        self.assertEqual(len(set(txts)), 60)
        # 时间对位：与脚本全局时间一致（±0.3s）
        for s, (g0, g1, _t) in zip(sorted(kept, key=lambda x: x['a']), script):
            self.assertAlmostEqual(s['a'], g0, delta=0.3)

    def test_straddler_sentence_captured_once(self):
        # 一句 239~242s 横跨 240s 窗边界（WINDOW_MAX_SEC=240），不得丢也不得重复
        script = _make_script(30, every=5.0)            # 5~150s，30 句
        script.append((239.0, 242.0, '跨窗边界句'))
        m = _ScriptModel(script)
        audio = build_audio(300.0, asr_worker.SR)
        res = asr_worker._run_windowed(m, audio, 'TESTKEY2')
        hits = [s for s in res['kept'] if s['txt'] == '跨窗边界句']
        self.assertEqual(len(hits), 1, '跨窗句应恰好保留一次：%s' % hits)
        self.assertAlmostEqual(hits[0]['a'], 239.0, delta=0.3)

    def test_short_window_cut_at_20_sentences(self):
        script = _make_script(60)
        m = _ScriptModel(script)
        audio = build_audio(400.0, asr_worker.SR)
        old = asr_worker.WINDOW_SEGS
        asr_worker.WINDOW_SEGS = 5
        try:
            res = asr_worker._run_windowed(m, audio, 'TESTKEY3')
        finally:
            asr_worker.WINDOW_SEGS = old
        self.assertEqual(len(res['kept']), 60)
        self.assertGreaterEqual(res['windows'], 10, '每 5 句一窗应更多窗：%s' % res['windows'])

    def test_terminates_on_long_silent_tail(self):
        script = _make_script(10)                       # 5~35s 后全静音到 600s
        m = _ScriptModel(script)
        audio = build_audio(600.0, asr_worker.SR)
        res = asr_worker._run_windowed(m, audio, 'TESTKEY4')
        self.assertEqual(len(res['kept']), 10)
        self.assertLessEqual(res['windows'], 12, '静音尾不得死循环：%s' % res['windows'])

    def test_decay_in_whole_pass_not_in_windowed(self):
        """长上下文单次识别（>300s）尾段幻听；分窗识别同一脚本无幻听——分窗价值对照。"""
        script = _make_script(60, every=6.0)            # 5~363s
        audio = build_audio(500.0, asr_worker.SR)
        # 整段一次识别（模拟旧行为）：chunk 500s > decay_over=300 → 240s 后全变幻听
        m1 = _ScriptModel(script, decay_over=300.0, decay_after=240.0)
        raw, _info = asr_worker._run_pass(m1, audio)
        kept_whole = asr_worker._filter_segs(raw)
        bad_whole = sum(1 for s in kept_whole if ('梦里花落' in s['txt'] or '枫桥边' in s['txt']))
        # 分窗识别：每窗 <=240s 不触发劣化
        m2 = _ScriptModel(script, decay_over=300.0, decay_after=240.0)
        res = asr_worker._run_windowed(m2, audio, 'TESTKEY5')
        bad_win = sum(1 for s in res['kept'] if ('梦里花落' in s['txt'] or '枫桥边' in s['txt']))
        good_win = sum(1 for s in res['kept'] if s['txt'].startswith('第'))
        self.assertGreater(bad_whole, 0, '整段识别应出现尾段幻听（对照组）')
        self.assertEqual(bad_win, 0, '分窗识别不应有幻听')
        self.assertGreaterEqual(good_win, 55, '分窗应保留绝大多数真句：%d' % good_win)


class TestAnchorFullWindow(unittest.TestCase):
    """asr_anchor full 模式推进窗（linewise_asr 长视频路径）。"""

    def _run(self, script, total_s, win_env=None, decay=None):
        import asr_anchor
        old_env = {}
        env = {'BM_ANCHOR_WIN_SEGS': None, 'BM_ANCHOR_WIN_MAX_SEC': None}
        if win_env:
            env.update(win_env)
        for k, v in env.items():
            old_env[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        try:
            asr_worker.SR = 1000          # 与 asr_anchor 传入的 sr 参数一致，假模型才能反解窗起点
            m = _ScriptModel(script, **(decay or {}))
            # asr_anchor 用传入的 sr 参数切窗，音频同样按时间编码
            audio = build_audio(total_s, 1000)
            prog = os.path.join(tempfile.gettempdir(), 'w93a_test_prog_%d.json' % os.getpid())
            res = asr_anchor._transcribe_all(
                m, 'cpu', 'int8', 1, '测试识别', prog, 0.0,
                audio, 1000, float(total_s), True, None)
            return res, m
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_windowed_full_captures_all_no_dup(self):
        script = _make_script(45, every=6.0)            # 5~275s，45 句
        res, m = self._run(script, 400.0)
        self.assertEqual(len(res['lines']), 45, '45 句全保留：%d' % len(res['lines']))
        self.assertGreater(res['window']['windows'], 1)
        self.assertGreaterEqual(res['window']['cut_by_segs'], 1, '应发生满 20 句截断')
        self.assertEqual(len(m.calls) - 1, res['window']['windows'] - 1 or len(m.calls) - 1)
        # 无重复行：起点严格递增
        starts = [x[0] for x in res['lines']]
        self.assertEqual(starts, sorted(starts))
        self.assertEqual(len(set(x[1] for x in res['lines'])), 45)
        # 逐字时间轴也不重复：chars 时间单调
        cs = [c[1] for c in res['chars']]
        self.assertEqual(cs, sorted(cs))
        # 对位精度
        for ln, (g0, g1, _t) in zip(res['lines'], script):
            self.assertAlmostEqual(ln[0], g0, delta=0.3)

    def test_anchor_disable_env_falls_back_fixed_slices(self):
        script = _make_script(45, every=6.0)
        res, m = self._run(script, 400.0, win_env={'BM_ANCHOR_WIN_SEGS': '0'})
        # 旧固定 120s 切分会把跨 120s/240s 边界的句子在两片各产出一次（截断重复）：
        # 45 句中 119~121 与 239~241 两句跨界 → 47 行；这正是推进窗要修的边界问题
        self.assertEqual(len(res['lines']), 47,
                         '旧固定切分跨界句重复（119/239 两句各 2 行）：%d' % len(res['lines']))
        dupes = len(res['lines']) - len(set(x[1] for x in res['lines']))
        self.assertEqual(dupes, 2, '旧路径应有 2 句跨界重复：%d' % dupes)
        self.assertNotIn('window', res)
        # 旧路径按 120s 固定切分：400s → 4 片
        self.assertEqual(len(m.calls), 4)

    def test_anchor_straddler_once(self):
        script = _make_script(30, every=5.0)
        script.append((239.0, 242.0, '跨窗边界句'))
        res, _m = self._run(script, 300.0)
        hits = [x for x in res['lines'] if x[1] == '跨窗边界句']
        self.assertEqual(len(hits), 1)
        self.assertAlmostEqual(hits[0][0], 239.0, delta=0.3)


if __name__ == '__main__':
    unittest.main()

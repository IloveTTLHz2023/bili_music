# -*- coding: utf-8 -*-
"""W93D 懒加载单测：配置解析 + 闲置卸载决策与执行逻辑（全注入式，不碰真实进程/端口）。"""
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import model_auto_tier as mat  # noqa: E402


def _mk_tier(key, port, resident=False, placeholder=False, name='t'):
    return {'key': key, 'pid': 'local_%s' % key, 'port': port, 'name': name,
            'gguf': 'x.gguf', 'resident': resident, 'placeholder': placeholder}


class LazyCfgTests(unittest.TestCase):
    def test_defaults_when_missing(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'no_such.json')
            cfg = mat.load_lazy_cfg(p)
        self.assertTrue(cfg['enabled'])
        self.assertEqual(cfg['idle_ttl_min'], 20.0)
        self.assertEqual(cfg['check_interval_sec'], 60)

    def test_bad_values_coerced(self):
        with tempfile.TemporaryDirectory() as d:
            import json
            p = os.path.join(d, 'cfg.json')
            with open(p, 'w', encoding='utf-8') as f:
                json.dump({'enabled': 'no', 'idle_ttl_min': 'abc', 'check_interval_sec': 3}, f)
            cfg = mat.load_lazy_cfg(p)
        self.assertFalse(cfg['enabled'])           # 字符串 'no' → False
        self.assertEqual(cfg['idle_ttl_min'], 20.0)  # 非法值回退默认
        self.assertEqual(cfg['check_interval_sec'], 15)  # 过小钳到下限

    def test_ttl_floor_and_save_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'cfg.json')
            out = mat.save_lazy_cfg({'enabled': False, 'idle_ttl_min': 0.2, 'check_interval_sec': 1}, p)
            self.assertFalse(out['enabled'])
            self.assertEqual(out['idle_ttl_min'], 1.0)   # TTL 下限 1 分钟
            self.assertEqual(out['check_interval_sec'], 15)
            self.assertEqual(mat.load_lazy_cfg(p), out)


class UnloadDecisionTests(unittest.TestCase):
    def test_resident_placeholder_protected_never_selected(self):
        tiers = [
            _mk_tier('b1', 18206, resident=True),
            _mk_tier('b17', 18205, resident=True),
            _mk_tier('ph', 0, placeholder=True),
            _mk_tier('b2', 18343),
        ]
        lu = {'b1': 0, 'b17': 0, 'ph': 0, 'b2': 0}
        cands = mat.lazy_unload_candidates(now=10_000.0,
                                           cfg={'enabled': True, 'idle_ttl_min': 20},
                                           tiers=tiers, last_used_map=lu)
        self.assertEqual([c['key'] for c in cands], ['b2'])

    def test_unknown_last_used_never_selected(self):
        tiers = [_mk_tier('b2', 18343)]
        cands = mat.lazy_unload_candidates(now=10_000.0,
                                           cfg={'enabled': True, 'idle_ttl_min': 20},
                                           tiers=tiers, last_used_map={})
        self.assertEqual(cands, [])

    def test_fresh_recently_used_not_selected(self):
        tiers = [_mk_tier('b2', 18343)]
        now = time.time()
        cands = mat.lazy_unload_candidates(now=now,
                                           cfg={'enabled': True, 'idle_ttl_min': 20},
                                           tiers=tiers, last_used_map={'b2': now - 60})
        self.assertEqual(cands, [])

    def test_idle_beyond_ttl_selected(self):
        tiers = [_mk_tier('b2', 18343), _mk_tier('b9', 18346)]
        now = time.time()
        cands = mat.lazy_unload_candidates(now=now,
                                           cfg={'enabled': True, 'idle_ttl_min': 20},
                                           tiers=tiers,
                                           last_used_map={'b2': now - 20 * 60 - 1, 'b9': now})
        self.assertEqual([c['key'] for c in cands], ['b2'])


class ReapTests(unittest.TestCase):
    def setUp(self):
        self._old_state = mat.STATE_PATH
        fd, self.state_p = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        mat.STATE_PATH = self.state_p
        with mat._LAZY_LOCK:
            self._old_lu = dict(mat._LAST_USED)
            mat._LAST_USED.clear()

    def tearDown(self):
        mat.STATE_PATH = self._old_state
        with mat._LAZY_LOCK:
            mat._LAST_USED.clear()
            mat._LAST_USED.update(self._old_lu)
        try:
            os.remove(self.state_p)
        except OSError:
            pass

    def test_disabled_reap_noop(self):
        r = mat.reap_once(cfg={'enabled': False, 'idle_ttl_min': 20})
        self.assertEqual(r['stopped'], [])

    def test_reap_kills_verified_idle(self):
        now = time.time()
        mat.record_tier_usage('b2', now=now - 20 * 60 - 1)  # 闲置超 TTL
        mat.save_state({'managed_pids': {'b2': 4321}})
        tiers = [_mk_tier('b2', 18343)]
        killed = []
        r = mat.reap_once(now=now,
                          cfg={'enabled': True, 'idle_ttl_min': 20},
                          tiers=tiers,
                          port_probe=lambda port, t=0.25: True,
                          verify=lambda pid, port: pid == 4321 and port == 18343,
                          kill=lambda pid: killed.append(pid) or True,
                          )
        # 不传 tiers 时 reap_once 内部用 _LLM_TIERS；这里显式注入 tiers 覆盖
        self.assertEqual(killed, [4321])
        self.assertEqual(len(r['stopped']), 1)
        s = mat.load_state()
        self.assertNotIn('b2', s.get('managed_pids') or {})

    def test_reap_spares_foreign_or_unverified_pid(self):
        now = time.time()
        mat.save_state({'managed_pids': {'b2': 9999}})
        tiers = [_mk_tier('b2', 18343)]
        r = mat.reap_once(now=now,
                          cfg={'enabled': True, 'idle_ttl_min': 20},
                          tiers=tiers,
                          port_probe=lambda port, t=0.25: True,
                          verify=lambda pid, port: False,
                          kill=lambda pid: (_ for _ in ()).throw(AssertionError('must not kill')))
        self.assertEqual(r['stopped'], [])
        self.assertEqual(mat.load_state().get('managed_pids', {}).get('b2'), 9999)

    def test_reap_cleans_stale_pid_when_port_closed(self):
        mat.save_state({'managed_pids': {'b2': 4321}})
        tiers = [_mk_tier('b2', 18343)]
        r = mat.reap_once(cfg={'enabled': True, 'idle_ttl_min': 20},
                          tiers=tiers,
                          port_probe=lambda port, t=0.25: False,
                          verify=lambda pid, port: True,
                          kill=lambda pid: (_ for _ in ()).throw(AssertionError('must not kill')))
        self.assertEqual(r['stopped'], [])
        self.assertNotIn('b2', mat.load_state().get('managed_pids') or {})


class UsageRecordTests(unittest.TestCase):
    def setUp(self):
        self._old_state = mat.STATE_PATH
        fd, self.state_p = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        mat.STATE_PATH = self.state_p
        with mat._LAZY_LOCK:
            mat._LAST_USED.clear()

    def tearDown(self):
        mat.STATE_PATH = self._old_state
        with mat._LAZY_LOCK:
            mat._LAST_USED.clear()
        try:
            os.remove(self.state_p)
        except OSError:
            pass

    def test_record_usage_persists_and_readable(self):
        now = time.time()
        mat.record_tier_usage('b2', now=now)
        self.assertEqual(mat._get_last_used('b2'), now)
        s = mat.load_state()
        self.assertAlmostEqual((s.get('last_used') or {}).get('b2'), now, places=3)
        # 内存缓存清掉后应能从 state 文件恢复
        with mat._LAZY_LOCK:
            mat._LAST_USED.clear()
        self.assertEqual(mat._get_last_used('b2'), now)


if __name__ == '__main__':
    unittest.main()

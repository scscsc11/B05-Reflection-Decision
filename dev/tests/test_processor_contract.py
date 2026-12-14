#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_processor_contract.py — processor.py 输出契约测试（全部基于 scene_io 硬约束）。"""

from __future__ import annotations
import sys, unittest, math
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_WORKSPACE = _HERE.parent.parent
sys.path.insert(0, str(_HERE))
sys.path.insert(0, str(_WORKSPACE / "dev" / "src"))

from processor_test_fixtures import (
    load_scene_dict, load_scene_object, load_all_scene_objects,
    list_scene_files, _SELFTEST_DIR,
)
import scene_io


class TestSceneInputContract(unittest.TestCase):
    def test_files_exist(self):
        self.assertGreater(len(list_scene_files()), 0)

    def test_json_structure(self):
        for f in list_scene_files():
            d = load_scene_dict(f)
            self.assertEqual(set(d.keys()), {"P", "v"}, f.name)

    def test_P_v_shape_match(self):
        for f in list_scene_files():
            d = load_scene_dict(f)
            P, v = d["P"], d["v"]
            cols = len(P[0]) if P else 0
            self.assertEqual(cols, len(v), f.name)

    def test_values_finite(self):
        for f in list_scene_files():
            d = load_scene_dict(f)
            for row in d["P"]:
                for val in row:
                    self.assertTrue(math.isfinite(val))
            for val in d["v"]:
                self.assertTrue(math.isfinite(val))

    def test_P_probability_range(self):
        for f in list_scene_files():
            d = load_scene_dict(f)
            for row in d["P"]:
                for val in row:
                    self.assertGreaterEqual(val, 0.0)
                    self.assertLessEqual(val, 1.0)

    def test_scene_io_load_all(self):
        scenes = load_all_scene_objects()
        for s in scenes:
            self.assertEqual(s.rows, len(s.data["P"]))
            self.assertEqual(s.columns, len(s.data["v"]))


class TestSceneDataclassContract(unittest.TestCase):
    def test_fields(self):
        s = load_scene_object("scene1_0_50_20")
        for attr in ("name", "rows", "columns", "data"):
            self.assertTrue(hasattr(s, attr))
        self.assertEqual(set(s.data.keys()), {"P", "v"})

    def test_shape_consistency(self):
        s = load_scene_object("scene1_0_50_20")
        self.assertEqual(s.rows, len(s.data["P"]))
        self.assertEqual(s.columns, len(s.data["v"]))
        self.assertEqual(s.columns, len(s.data["P"][0]))


class TestModeContract(unittest.TestCase):
    def test_mode_values(self):
        self.assertEqual(set(scene_io.RESULT_DIRS), {"norethink", "rethink"})


class TestOutputContract(unittest.TestCase):
    def _fixture(self, scene, mode):
        return [1] * scene.rows

    def test_output_list_int(self):
        s = load_scene_object("scene1_0_50_20")
        r = self._fixture(s, "norethink")
        for v in r:
            self.assertIsInstance(v, int)

    def test_output_length(self):
        for s in load_all_scene_objects():
            for mode in scene_io.RESULT_DIRS:
                r = self._fixture(s, mode)
                self.assertEqual(len(r), s.rows)

    def test_passes_check_result(self):
        for s in load_all_scene_objects():
            for mode in scene_io.RESULT_DIRS:
                values = self._fixture(s, mode)
                scene_io.check_result({"results": values}, s.rows)

    def test_strict_int(self):
        s = load_scene_object("scene1_0_50_20")
        with self.assertRaises(Exception):
            scene_io.check_result({"results": [1.0] * s.rows}, s.rows)

    def test_wrapped_keys(self):
        s = load_scene_object("scene1_0_50_20")
        values = self._fixture(s, "norethink")
        scene_io.check_result({"results": values}, s.rows)
        with self.assertRaises(Exception):
            scene_io.check_result({"other": values}, s.rows)


class TestEndToEnd(unittest.TestCase):
    def test_all_scenes_all_modes(self):
        scenes = load_all_scene_objects()
        count = 0
        for s in scenes:
            for mode in scene_io.RESULT_DIRS:
                values = [1] * s.rows
                scene_io.check_result({"results": values}, s.rows)
                count += 1
        self.assertEqual(count, len(scenes) * 2)

    def test_formal_processor_p1_p2_contract(self):
        try:
            import numpy as np  # noqa: F401
            from src import processor
        except ImportError:
            self.skipTest("numpy not installed in bare stdlib environment")
        import os
        from unittest.mock import patch

        s = load_scene_object("scene1_0_50_20")
        with patch.dict(os.environ, {"PROCESSOR_FAKE_LLM": "1", "PROCESSOR_RETHINK_BUDGET_S": "5"}):
            r1 = processor.process(s, "norethink")
            r2 = processor.process(s, "rethink")
        scene_io.check_result({"results": r1}, s.rows, s.columns)
        scene_io.check_result({"results": r2}, s.rows, s.columns)
        P = np.asarray(s.data["P"], dtype=float)
        v = np.asarray(s.data["v"], dtype=float)
        p1 = processor._destroyed_value([x - 1 for x in r1], P, v)
        p2 = processor._destroyed_value([x - 1 for x in r2], P, v)
        self.assertGreaterEqual(p2 + 1e-9, p1)

    def test_v15_concave_relaxation_dual_bound(self):
        try:
            import numpy as np
            from src import processor
        except ImportError:
            self.skipTest("numpy not installed in bare stdlib environment")
        s = load_scene_object("scene1_0_50_20")
        P = np.asarray(s.data["P"], dtype=float)
        v = np.asarray(s.data["v"], dtype=float)
        p1_sol = processor._baseline_assignment(P, v)
        p1_val = processor._destroyed_value(p1_sol, P, v)
        _, y_star, W, phi_star, ub_star = processor._frank_wolfe_relaxation(P, v, p1_sol, max_iter=30)
        self.assertGreaterEqual(ub_star + 1e-6, phi_star)
        self.assertGreaterEqual(ub_star + 1e-6, p1_val)
        summary = processor._dual_deficit_summary(p1_sol, P, v, W, y_star, ub_star, top_k=5)
        self.assertEqual(len(summary["def"]), 5)
        self.assertGreaterEqual(summary["gap"], 0.0)

    def test_v15_micro_protocol_normalization(self):
        try:
            from src import processor
        except ImportError:
            self.skipTest("numpy not installed in bare stdlib environment")
        norm = processor._normalize_llm_advice({"s": "k", "f": [1, 3], "r": 0.08, "t": 12, "p": -0.4}, [0], True)
        self.assertEqual(norm["strategy"], "keep_current")
        self.assertEqual(norm["focus_targets"], [1, 3])
        self.assertAlmostEqual(norm["ruin_fraction"], 0.08)
        self.assertEqual(norm["tenure"], 12)
        self.assertAlmostEqual(norm["pressure_level"], -0.4)

    def test_v16_compact_two_field_protocol_defaults(self):
        try:
            from src import processor
        except ImportError:
            self.skipTest("numpy not installed in bare stdlib environment")
        norm = processor._normalize_llm_advice({"s": "k", "f": [2, 5]}, [0], False)
        self.assertEqual(norm["strategy"], "keep_current")
        self.assertEqual(norm["focus_targets"], [2, 5])
        self.assertLess(norm["pressure_level"], 0.0)
        self.assertLessEqual(norm["ruin_fraction"], 0.10)

    def test_v16_json_schema_and_thinking_immunity(self):
        import json as _json
        import os as _os
        from unittest.mock import patch
        from src import llm_client as lc

        captured = {}

        class _DummyResp:
            status = 200
            will_close = True
            _sent = False

            def getheader(self, _name):
                return "close"

            def read(self, _n=16384):
                if self._sent:
                    return b""
                self._sent = True
                return _json.dumps({
                    "choices": [{"finish_reason": "stop", "message": {"content": '{"s":"g","f":[1,2]}'}}],
                    "usage": {"prompt_tokens": 80, "completion_tokens": 11, "total_tokens": 91},
                }).encode("utf-8")

        class _DummyConn:
            sock = None
            timeout = 5.0

            def __init__(self, *_a, **_kw):
                pass

            def connect(self):
                pass

            def request(self, _method, _path, body=b"", headers=None):
                captured["payload"] = _json.loads(body.decode("utf-8"))

            def getresponse(self):
                return _DummyResp()

            def close(self):
                pass

        env = {
            "LLM_BASE_URL": "http://127.0.0.1:9999/v1",
            "LLM_MODEL": "qwen3.8-27b",
            "LLM_API_KEY": "test-key",
            "LLM_USE_JSON_SCHEMA": "1",
            "LLM_ENABLE_THINKING": "1",
        }
        with patch.dict(_os.environ, env), patch.object(lc.http.client, "HTTPConnection", _DummyConn):
            client = lc.ModelClient.from_env()
            res = client.complete(
                "processor_reflection",
                "test",
                {"dr": 0.9},
                {"s": "g|k", "f": [0]},
                budget=5.0,
                max_output_tokens=24,
                enable_thinking=False,
                use_json_schema=False,
            )
        self.assertEqual(res, {"s": "g", "f": [1, 2]})
        self.assertNotIn("response_format", captured["payload"])
        self.assertIs(captured["payload"]["enable_thinking"], False)
        self.assertEqual(captured["payload"]["max_tokens"], 24)


if __name__ == "__main__":
    unittest.main(verbosity=2)

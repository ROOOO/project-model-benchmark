"""Tests for user-supplied models and per-model highest effort resolution (max > xhigh > high)."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import core
from benchmark import parser
from core import (
    BenchmarkError,
    HIGHEST_EFFORT_PRIORITY,
    build_schedule,
    check_inputs,
    discover_model_efforts,
    parse_model_specs,
    prepare,
    resolve_agy_model_effort,
    resolve_highest_effort,
    write,
)
from runtime import Server
import study
from test_benchmark import fixture


class EffortPolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.case, self.prices = fixture(self.base)

    def tearDown(self):
        self.temp.cleanup()

    def test_prepare_cli_requires_models_and_defaults_efforts_to_none(self):
        with self.assertRaises(SystemExit):
            parser().parse_args(["prepare", "--case-dir", "c", "--execution-mode", "fixed-evidence"])
        args = parser().parse_args(["prepare", "--case-dir", "c", "--execution-mode", "fixed-evidence", "--models", "gpt-6.3-astra"])
        self.assertEqual(args.models, ["gpt-6.3-astra"])
        self.assertIsNone(args.efforts)
        with self.assertRaisesRegex(BenchmarkError, "--models"):
            prepare(self.case, self.base / "no-models", None, ["max"], 1, self.prices)

    def test_highest_effort_priority_is_max_then_xhigh_then_high_excluding_ultra(self):
        self.assertEqual(HIGHEST_EFFORT_PRIORITY, ("max", "xhigh", "high"))
        self.assertEqual(resolve_highest_effort(["low", "medium", "high", "xhigh", "max", "ultra"]), "max")
        self.assertEqual(resolve_highest_effort(["low", "medium", "high", "xhigh", "ultra"]), "xhigh")
        self.assertEqual(resolve_highest_effort(["low", "medium", "high"]), "high")
        with self.assertRaisesRegex(BenchmarkError, "max/xhigh/high"):
            resolve_highest_effort(["low", "medium", "ultra"])

    def test_parse_model_specs_and_agy_resolution(self):
        models, explicit = parse_model_specs(["gpt-6.3-astra:max", "gemini-4-neon"])
        self.assertEqual(models, ["gpt-6.3-astra", "gemini-4-neon"])
        self.assertEqual(explicit, {"gpt-6.3-astra": "max"})
        with self.assertRaises(BenchmarkError):
            parse_model_specs(["gpt-6.3-astra", "gpt-6.3-astra:max"])

        catalog = {
            "gemini-4-neon-xhigh": "Neon XHigh",
            "gemini-4-neon-high": "Neon High",
            "claude-opus-5-5-high": "Opus High",
            "claude-opus-5-5-medium": "Opus Medium",
            "tiny-low": "Tiny Low",
        }
        self.assertEqual(resolve_agy_model_effort("gemini-4-neon", catalog), ("gemini-4-neon-xhigh", "xhigh"))
        self.assertEqual(resolve_agy_model_effort("claude-opus-5-5", catalog), ("claude-opus-5-5-high", "high"))
        self.assertEqual(resolve_agy_model_effort("gemini-4-neon-high", catalog), ("gemini-4-neon-high", "high"))
        with self.assertRaises(BenchmarkError):
            resolve_agy_model_effort("tiny", catalog)

    def test_discover_model_efforts_combines_models_cache_and_agy_catalog(self):
        cache = self.base / "models_cache.json"
        write(cache, {
            "models": [
                {"slug": "model-max", "supported_reasoning_levels": [{"effort": "high"}, {"effort": "max"}, {"effort": "ultra"}]},
                {"slug": "model-xhigh", "supported_reasoning_levels": [{"effort": "high"}, {"effort": "xhigh"}]},
                {"slug": "model-high", "supported_reasoning_levels": [{"effort": "medium"}, {"effort": "high"}]},
            ]
        })
        agy_catalog = {"gemini-4-neon-xhigh": "Neon XHigh", "claude-opus-5-5-high": "Opus High"}
        models, effort_map = discover_model_efforts(
            ["model-max", "model-xhigh", "model-high", "gemini-4-neon", "claude-opus-5-5"],
            models_cache_path=cache,
            agy_catalog=agy_catalog,
        )
        self.assertEqual(models, ["model-max", "model-xhigh", "model-high", "gemini-4-neon-xhigh", "claude-opus-5-5-high"])
        self.assertEqual(effort_map, {
            "model-max": "max",
            "model-xhigh": "xhigh",
            "model-high": "high",
            "gemini-4-neon-xhigh": "xhigh",
            "claude-opus-5-5-high": "high",
        })

    def test_heterogeneous_model_efforts_schedule_check_inputs_and_preflight(self):
        root = prepare(
            self.case,
            self.base / "hetero",
            ["model-a", "model-b", "model-c"],
            None,
            2,
            self.prices,
            model_efforts={"model-a": "max", "model-b": "xhigh", "model-c": "high"},
        )
        proto = check_inputs(root)
        self.assertEqual(proto["model_efforts"], {"model-a": "max", "model-b": "xhigh", "model-c": "high"})
        self.assertEqual(proto["efforts"], ["max", "xhigh", "high"])
        pairs = {(s["model"], s["effort"]) for s in proto["schedule"]}
        self.assertEqual(pairs, {("model-a", "max"), ("model-b", "xhigh"), ("model-c", "high")})
        self.assertEqual(len(proto["schedule"]), 6)

        # Preflight validates only actual scheduled (model, effort) pairs, not the full Cartesian product
        server = Server.__new__(Server)
        server.root = root
        server.fingerprint = {"test": True}
        server.counts = {}
        server.rpc = lambda method, params: {
            "data": [
                {"id": "model-a", "model": "model-a", "supportedReasoningEfforts": [{"reasoningEffort": "max"}]},
                {"id": "model-b", "model": "model-b", "supportedReasoningEfforts": [{"reasoningEffort": "xhigh"}]},
                {"id": "model-c", "model": "model-c", "supportedReasoningEfforts": [{"reasoningEffort": "high"}]},
            ],
            "nextCursor": None,
        }
        res = server.preflight(proto)
        self.assertEqual(res["unsupported"], [])

        # Tampering model_efforts fails check_inputs
        proto["model_efforts"]["model-c"] = "max"
        write(root / "protocol.json", proto)
        with self.assertRaises(BenchmarkError):
            check_inputs(root)

    def test_legacy_cartesian_schedule_remains_unchanged(self):
        s = build_schedule(["m1", "m2"], ["xhigh", "max"], 2, 42)
        self.assertEqual(len(s), 8)
        self.assertEqual({(x["model"], x["effort"]) for x in s}, {("m1", "xhigh"), ("m1", "max"), ("m2", "xhigh"), ("m2", "max")})

    def test_study_prepare_cli_effort_optional(self):
        args = parser().parse_args(["study-prepare", "--source-runs", "a", "--study-dir", "out", "--model", "gemini-4-neon"])
        self.assertIsNone(args.effort)


if __name__ == "__main__":
    unittest.main()

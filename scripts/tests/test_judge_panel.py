"""Tests for multi-judge anonymous evaluation panels and compare --panel-scores integration."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import antigravity as agy
from benchmark import parser
from comparison import compare
import core
from evaluation import formal_v3_gold, v4_gold_from_v3
import judge_panel as jp
from reporting import blind, build_report, seal
from test_antigravity import FakeProcess, native_events
from test_benchmark import fixture, write_attempt
from test_scoring_v3 import add_issue, sample_score, v3_gold


def make_formal_v3_run(base: Path, name: str, model="gpt-6.3-astra", effort="max"):
    case, prices = fixture(base / f"case-{name}")
    gold = formal_v3_gold(v4_gold_from_v3(v3_gold(core.read(case / "gold.json"))))
    core.write(case / "gold.json", gold)
    root = core.prepare(case, base / name, [model], [effort], 1, prices)
    proto = core.check_inputs(root)
    slot = proto["schedule"][0]
    res = write_attempt(root, slot, attempt=1, valid=True, usage=True)
    ans_path = root / "runs" / slot["id"] / "attempt-001/answer.txt"
    ans_text = "None 使用默认值；空字符串保持原值。建议分别断言这两种输入。"
    ans_path.write_text(ans_text, encoding="utf-8")
    res["answer_sha256"] = core.sha(ans_path)
    core.write(root / "runs" / slot["id"] / "attempt-001/result.json", res)
    blind(root)
    mapping = core.read(root / "grading/private-mapping.json")
    scores = {}
    for anon in mapping:
        s = {
            "points": {r["id"]: r["max"] for r in gold["rubric"]},
            "notes": {r["id"]: "核验通过。" for r in gold["rubric"]},
            "evidence": {r["id"]: ["None 使用默认值"] for r in gold["rubric"]},
            "issues": [],
            "checks": {c["id"]: {"status": "correct", "note": "已覆盖。", "evidence": ["None 使用默认值"]} for c in gold["checkpoints"]},
            "presentation_notes": [],
            "review_notes": [],
        }
        scores[anon] = s
    sp = base / f"{name}-scores.json"
    core.write(sp, scores)
    seal(root, sp)
    build_report(root)
    return root, gold


def seal_packet_with_score(packet_dir: Path, gold: dict, *, insight_points=None, add_local_error=False):
    tpl = core.read(packet_dir / "scores-template.json")
    for label in tpl:
        points = {r["id"]: r["max"] for r in gold["rubric"]}
        if insight_points is not None:
            for r in gold["rubric"]:
                if r["dimension"] == "insight":
                    points[r["id"]] = insight_points
        issues = []
        checks = {c["id"]: {"status": "correct", "note": "已覆盖。", "evidence": ["None 使用默认值"]} for c in gold["checkpoints"]}
        if add_local_error:
            acc = next(r for r in gold["rubric"] if r["dimension"] == "accuracy")
            points[acc["id"]] = max(0, acc["max"] - 5)
            chk = gold["checkpoints"][0]
            checks[chk["id"]] = {"status": "error", "note": "模拟局部误差。", "evidence": ["None 使用默认值"]}
            issues.append({
                "kind": "error", "severity": "minor", "criterion": chk["error_criterion"],
                "quote": "None 使用默认值", "note": "模拟局部问题", "impact_level": "local",
                "group_id": "g1", "check_id": chk["id"], "reference": "src/config.py", "impact": "局部说明不完整",
            })
        score = {
            "points": points,
            "notes": {r["id"]: "独立盲评依据。" for r in gold["rubric"]},
            "evidence": {r["id"]: ["None 使用默认值"] for r in gold["rubric"]},
            "issues": issues,
            "checks": checks,
            "presentation_notes": [],
            "review_notes": [],
        }
        core.write(packet_dir / "reviews" / f"{label}.json", score)
        proc = subprocess.run([sys.executable, "-X", "utf8", str(packet_dir / "review_io.py"), "check", label], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
    proc = subprocess.run([sys.executable, "-X", "utf8", str(packet_dir / "review_io.py"), "seal"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


class JudgePanelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_parse_judges_requires_explicit_input_and_resolves_families(self):
        with self.assertRaises(core.BenchmarkError):
            jp.parse_judges()
        judges = jp.parse_judges(judge_specs=["gpt-6.3-astra:max@codex=6.3 Astra Max", "gemini-4-neon-xhigh:xhigh@antigravity=Neon XHigh"])
        self.assertEqual(len(judges), 2)
        self.assertEqual(judges[0]["family"], "gpt-astra")
        self.assertEqual(judges[1]["family"], "gemini-neon")
        self.assertEqual(judges[0]["label"], "6.3 Astra Max")
        self.assertEqual(judges[1]["label"], "Neon XHigh")

    def test_end_to_end_panel_prepare_validate_and_compare_default_matrix_report(self):
        run_a, gold = make_formal_v3_run(self.base, "topic-one", model="gpt-6.3-astra", effort="max")
        judges = jp.parse_judges(judge_specs=["gpt-6.3-astra:max@codex=6.3 Astra Max", "gemini-4-neon-xhigh:xhigh@antigravity=Neon XHigh"])
        panel_dir = self.base / "panel"
        pkt_root = self.base / "opaque-packets"
        prep = jp.panel_prepare([run_a], panel_dir, judges, packet_root=pkt_root)
        self.assertFalse(prep["inference_started"])
        self.assertEqual(prep["total_packets"], 2)

        packets = core.read(panel_dir / "packets.json")["packets"]
        p_astra = Path(next(p["packet"] for p in packets if p["judge_id"] == judges[0]["id"]))
        p_neon = Path(next(p["packet"] for p in packets if p["judge_id"] == judges[1]["id"]))
        self.assertNotEqual(p_astra, p_neon)

        # Judge 1 (Astra) gives 100 (0 issues); Judge 2 (Neon) flags 1 local error (cap 89, penalty 3 -> 89)
        seal_packet_with_score(p_astra, gold, insight_points=10, add_local_error=False)
        seal_packet_with_score(p_neon, gold, insight_points=10, add_local_error=True)

        val = jp.panel_validate(panel_dir)
        self.assertTrue(val["ok"])
        self.assertTrue((panel_dir / "panel-seal.json").is_file())
        ps = core.read(panel_dir / "panel-scores.json")
        self.assertEqual(ps["counts"]["judges"], 2)
        self.assertEqual(ps["counts"]["high_disagreement_count"], 1)
        attempt = next(iter(ps["by_attempt"].values()))
        self.assertEqual(attempt["consensus"]["quality_mean"], 94.5)
        self.assertEqual(attempt["consensus"]["quality_spread"], 11.0)
        self.assertTrue(attempt["consensus"]["error_disagreement"])
        self.assertTrue(attempt["consensus"]["high_disagreement"])
        self.assertEqual(attempt["consensus"]["self_judge_ids"], [judges[0]["id"]])

        # Compare using --panel-scores -> default report.html is Scheme C Matrix, detail.html is charts
        cmp_out = self.base / "cmp-dual"
        compare([run_a], cmp_out, panel_scores=panel_dir / "panel-scores.json")
        self.assertEqual((cmp_out / "report.html").read_text(encoding="utf-8"), (cmp_out / "matrix.html").read_text(encoding="utf-8"))
        self.assertTrue((cmp_out / "detail.html").is_file())
        validation = core.read(cmp_out / "validation.json")
        self.assertEqual(validation["default_report_view"], "matrix")
        self.assertEqual(validation["judge_count"], 2)
        report_html = (cmp_out / "report.html").read_text(encoding="utf-8")
        self.assertIn("多评委综合 (2)", report_html)
        self.assertIn("6.3 Astra Max", report_html)
        self.assertIn("Neon XHigh", report_html)
        self.assertIn("分歧 Δ11.0", report_html)
        self.assertIn("含同源评委", report_html)
        self.assertIn('class="judge-strip"', report_html)
        self.assertIn('class="dimension-scores"', report_html)
        self.assertIn("最终分 · 时长（min）", report_html)
        self.assertNotIn("显示历史对照", report_html)
        self.assertNotIn("subViewSwitch", report_html)

        import shutil
        if shutil.which("node"):
            checker = Path(__file__).resolve().parents[1] / "check_comparison.cjs"
            checked = subprocess.run([shutil.which("node"), str(checker), str(cmp_out)], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(checked.returncode, 0, checked.stderr)
            out_json = json.loads(checked.stdout)
            self.assertEqual(out_json["default_report_view"], "matrix")
            self.assertEqual(out_json["matrix_judges"], 2)
            self.assertGreaterEqual(out_json["matrix_combinations"], 4)

    def test_panel_run_cli_audits_events_and_cleans_ephemeral_project(self):
        run_a, gold = make_formal_v3_run(self.base, "topic-cli", model="gpt-6.3-astra", effort="max")
        judges = jp.parse_judges(judge_specs=["gemini-4-neon-xhigh:xhigh@antigravity=Neon XHigh"])
        panel_dir = self.base / "panel-cli"
        pkt_root = self.base / "opaque-cli"
        jp.panel_prepare([run_a], panel_dir, judges, packet_root=pkt_root)
        pkt_info = core.read(panel_dir / "packets.json")["packets"][0]
        pkt_dir = Path(pkt_info["packet"])
        projects_dir = self.base / "projects"
        projects_dir.mkdir()

        real_popen = subprocess.Popen

        def fake_popen(args, **kwargs):
            if args and str(args[0]) == str(sys.executable) and any("review_io.py" in str(a) for a in args):
                return real_popen(args, **kwargs)
            cwd = Path(kwargs["cwd"]).resolve()
            seal_packet_with_score(cwd, gold, insight_points=5)
            core.write(projects_dir / "ephem.json", {
                "id": "ephem", "name": cwd.name,
                "projectResources": {"resources": [{"folderUri": "file://" + cwd.as_posix()}]},
            })
            return FakeProcess(native_events(model="gemini-4-neon-xhigh", response="已封存", permission_mode="always-proceed"))

        with patch.object(agy, "discover_binary", return_value=Path(sys.executable)), \
             patch.object(agy, "catalog", return_value={"version": "1.5.23", "binary_sha256": "abc", "models": {"gemini-4-neon-xhigh": "Neon"}}), \
             patch.object(agy, "projects_config_dir", return_value=projects_dir), \
             patch.object(jp.subprocess, "Popen", side_effect=fake_popen):
            res = jp.panel_run_cli(panel_dir, parallel=False)
        self.assertTrue(res["all_sealed"])
        self.assertFalse((projects_dir / "ephem.json").exists())
        audit = core.read(panel_dir / "judges" / judges[0]["id"] / "sessions" / pkt_info["topic"] / "access-audit.json")
        self.assertTrue(audit["clean"])
        self.assertEqual(audit["findings"], [])

    def test_panel_import_seals_and_cli_parsing(self):
        args = parser().parse_args([
            "compare", "--run-dirs", "a", "--output", "b",
            "--panel-scores", "p.json", "--source-judge-id", "gpt-6.1-sol-max-codex",
        ])
        self.assertEqual(args.panel_scores, "p.json")
        self.assertEqual(args.source_judge_id, "gpt-6.1-sol-max-codex")
        args_p = parser().parse_args(["panel-prepare", "--run-dirs", "a", "--panel-dir", "p", "--judge", "gpt-6.3-astra:max"])
        self.assertEqual(args_p.command, "panel-prepare")

    def test_partial_panel_coverage_with_source_judge_id(self):
        run_a, gold = make_formal_v3_run(self.base, "topic-part-a", model="gpt-6.3-astra", effort="max")
        # Create a second model on the exact same case/gold so both appear side-by-side in compare
        case_b = self.base / "case-topic-part-a" / "case"
        prices_b = self.base / "case-topic-part-a" / "prices.json"
        root_b = core.prepare(case_b, self.base / "topic-part-b", ["gpt-6.1-sol"], ["max"], 1, prices_b)
        slot_b = core.check_inputs(root_b)["schedule"][0]
        write_attempt(root_b, slot_b, attempt=1, valid=True, usage=True)
        blind(root_b)
        m_b = core.read(root_b / "grading/private-mapping.json")
        sp_b = self.base / "topic-part-b-scores.json"
        core.write(sp_b, {
            anon: {
                "points": {r["id"]: r["max"] for r in gold["rubric"]},
                "notes": {r["id"]: "历史封存通过。" for r in gold["rubric"]},
                "evidence": {r["id"]: ["None 使用默认值"] for r in gold["rubric"]},
                "issues": [],
                "checks": {c["id"]: {"status": "correct", "note": "已覆盖。", "evidence": ["None 使用默认值"]} for c in gold["checkpoints"]},
                "presentation_notes": [],
                "review_notes": [],
            }
            for anon in m_b
        })
        seal(root_b, sp_b)
        build_report(root_b)

        # Dual-judge panel covers ONLY run_a (gpt-6.3-astra); root_b uses source_judge_id
        judges = jp.parse_judges(judge_specs=[
            "gpt-6.1-sol:max@codex=6.1 Sol Max",
            "gemini-4-neon-xhigh:xhigh@antigravity=Neon XHigh",
        ])
        panel_dir = self.base / "panel-part"
        jp.panel_prepare([run_a], panel_dir, judges, packet_root=self.base / "opaque-part")
        for pkt in core.read(panel_dir / "packets.json")["packets"]:
            seal_packet_with_score(Path(pkt["packet"]), gold, insight_points=10 if pkt["judge_id"] == judges[0]["id"] else 6)
        self.assertTrue(jp.panel_validate(panel_dir)["ok"])

        cmp_out = self.base / "cmp-partial"
        compare([run_a, root_b], cmp_out, panel_scores=panel_dir / "panel-scores.json", source_judge_id=judges[0]["id"])
        cdata = core.read(cmp_out / "comparison-data.json")
        # Only 2 judges total (no duplicate source-sealed tab)
        self.assertEqual([j["id"] for j in cdata["judge_panel"]["judges"]], [j["id"] for j in judges])
        self.assertEqual(cdata["judge_panel"]["judges"][0]["judged_samples"], 2)
        self.assertEqual(cdata["judge_panel"]["judges"][1]["judged_samples"], 1)
        html = (cmp_out / "report.html").read_text(encoding="utf-8")
        self.assertIn("仅 1/2 评委", html)
        self.assertIn("Neon XHigh", html)
        # Only participating same-family judges should be tagged as self_judge_ids
        import re as _re
        m_json = _re.search(r'<script id="matrix-data" type="application/json">(.*?)</script>', html, _re.S)
        self.assertIsNotNone(m_json)
        mpayload = json.loads(m_json.group(1))
        by_model = {c["model"]: c for c in mpayload["columns"]}
        self.assertEqual(by_model["gpt-6.1-sol"]["self_judge_ids"], [judges[0]["id"]])
        self.assertEqual(by_model["gpt-6.3-astra"]["self_judge_ids"], [])
        import shutil
        if shutil.which("node"):
            checker = Path(__file__).resolve().parents[1] / "check_comparison.cjs"
            checked = subprocess.run([shutil.which("node"), str(checker), str(cmp_out)], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(checked.returncode, 0, checked.stderr)


if __name__ == "__main__":
    unittest.main()

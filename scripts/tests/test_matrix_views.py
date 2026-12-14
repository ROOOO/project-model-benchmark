"""Matrix views share frozen values, retain dimension scales, and support multi-judge Scheme C."""
import copy
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from compact import render_principle_matrix


class MatrixMarkup(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.buttons, self.dimensions, self.exec_scripts, self.data_scripts = [], [], 0, 0
        self.dimension, self.field = None, None
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "button":
            self.buttons.append(attrs)
        if tag == "script":
            if attrs.get("type") == "application/json":
                self.data_scripts += 1
            else:
                self.exec_scripts += 1
        if tag == "div" and "data-dimension" in attrs:
            self.dimension = {"id": attrs["data-dimension"]}
        if self.dimension is not None and tag in ("span", "small"):
            self.field = attrs.get("class")

    def handle_data(self, data):
        if self.dimension is not None and self.field:
            self.dimension[self.field] = self.dimension.get(self.field, "") + data

    def handle_endtag(self, tag):
        if tag in ("span", "small"):
            self.field = None
        if tag == "div" and self.dimension is not None:
            self.dimensions.append(self.dimension)
            self.dimension = None


def extract_matrix_data(html_text):
    m = re.search(r'<script[^>]*id="matrix-data"[^>]*>([\s\S]*?)</script>', html_text)
    assert m is not None, "matrix-data script missing"
    return json.loads(m.group(1))


def matrix_fixture(history=True, four_dimensions=False, multi_judge=False, partial_second_col=False):
    scales = {"accuracy": 50, "coverage": 20, "insight": 10, "readability": 20} if four_dimensions else {"accuracy": 70, "coverage": 20, "insight": 10}
    topics, rows, cases, details = [], [], [], {}
    models = ["gpt-6.3-astra", "gpt-6.2-sol"] if partial_second_col else ["gpt-6.2-sol"]
    for index in range(2):
        topic = {"id": f"topic-{index}", "title": "共享预载" if index == 0 else "模块生命周期",
                 "scoring_version": 3, "dimension_maxima": dict(scales)}
        topics.append(topic)
        case_conditions = []
        for m_idx, model in enumerate(models):
            cid = f"condition-{index}-{m_idx}"
            row = {"question_id": topic["id"], "condition_id": cid, "model": model,
                   "effort": "max", "service_tier": "default", "valid_n": 5, "quality_mean": 79, "delivery_s_median": 120,
                   "error_answers": 1, "omission_answers": 0,
                   "accuracy_mean": 48.04 + index * .01 if four_dimensions else 68.04 + index * .01,
                   "coverage_mean": 20 - index * 2, "insight_mean": 7 - index, "readability_mean": 19}
            if history:
                row.update(previous_scoring_version=2, previous_quality_mean=92,
                           quality_delta_mean=-13, review_revision="fixture", pre_review_quality_mean=90, review_quality_delta_mean=-11)
            aid = f"answer-{index}-{m_idx}"
            sample = {"anonymous_id": "A001", "slot_id": "0001", "previous_quality": 92 if history else None,
                      "quality_delta": -13 if history else None, "raw_quality": 95.04, "principle_penalty": 10, "quality_cap": 79,
                      "quality": 79, "weighted_error_rate": .1, "weighted_omission_rate": 0, "principle_groups": [],
                      "attempt_identity": aid, "answer_link": "answers/example.txt"}
            score = {"points": {"A": 68.04}, "notes": {"A": "Source-supported review."}, "checks": {}, "issues": [],
                     "presentation_notes": [], "review_notes": []}
            if history:
                score["review_audit"] = {
                    "old_judgment": {"points": {"A": 70}},
                    "new_issue_basis": [{"index": 0, "full_answer_context": "HUGE_DUP_TEXT_SHOULD_BE_SLIMMED"}],
                }
            detail_entry = {"scores": score}
            if multi_judge:
                if partial_second_col and m_idx == 1:
                    sample["judge_scores"] = {
                        "j-astra": {"judge_id": "j-astra", "anonymous_label": "A001", "quality": 92.0, "raw_quality": 92.0,
                                    "principle_penalty": 0, "quality_cap": 100, "errors": 0, "omissions": 0,
                                    "weighted_error_rate": 0.0, "weighted_omission_rate": 0.0,
                                    "dims": {"accuracy": 70.0, "coverage": 20.0, "insight": 2.0}, "issue_count": 0},
                    }
                    sample["judge_consensus"] = {
                        "judge_count": 1, "quality_mean": 92.0, "quality_min": 92.0, "quality_max": 92.0,
                        "quality_spread": 0.0, "dims_mean": {"accuracy": 70.0, "coverage": 20.0, "insight": 2.0},
                        "any_error": False, "all_error": False, "any_omission": False, "all_omission": False,
                        "error_disagreement": False, "omission_disagreement": False, "high_disagreement": False,
                        "self_judge_ids": [],
                    }
                    detail_entry["judge_scores"] = {
                        "j-astra": {"judge_id": "j-astra", "anonymous_label": "A001",
                                    "stats": {"quality": 92.0, "raw_quality": 92.0, "principle_penalty": 0, "quality_cap": 100,
                                              "errors": 0, "omissions": 0, "weighted_error_rate": 0.0, "weighted_omission_rate": 0.0},
                                    "dims": {"accuracy": 70.0, "coverage": 20.0, "insight": 2.0},
                                    "points": {"A": 70.0}, "notes": {"A": "ok"}, "issues": [], "presentation_notes": [], "review_notes": []},
                    }
                else:
                    sample["judge_scores"] = {
                        "j-astra": {"judge_id": "j-astra", "anonymous_label": "A001", "quality": 97.0, "raw_quality": 97.0,
                                    "principle_penalty": 0, "quality_cap": 100, "errors": 0, "omissions": 0,
                                    "weighted_error_rate": 0.0, "weighted_omission_rate": 0.0,
                                    "dims": {"accuracy": 70.0, "coverage": 20.0, "insight": 7.0}, "issue_count": 0},
                        "j-neon": {"judge_id": "j-neon", "anonymous_label": "A002", "quality": 79.0, "raw_quality": 94.0,
                                   "principle_penalty": 10, "quality_cap": 79, "errors": 1, "omissions": 0,
                                   "weighted_error_rate": 0.2, "weighted_omission_rate": 0.0,
                                   "dims": {"accuracy": 67.0, "coverage": 20.0, "insight": 7.0}, "issue_count": 1},
                    }
                    sample["judge_consensus"] = {
                        "judge_count": 2, "quality_mean": 88.0, "quality_min": 79.0, "quality_max": 97.0,
                        "quality_spread": 18.0, "dims_mean": {"accuracy": 68.5, "coverage": 20.0, "insight": 7.0},
                        "any_error": True, "all_error": False, "any_omission": False, "all_omission": False,
                        "error_disagreement": True, "omission_disagreement": False, "high_disagreement": True,
                        "self_judge_ids": ["j-astra"] if model == "gpt-6.3-astra" else [],
                    }
                    detail_entry["judge_scores"] = {
                        "j-astra": {"judge_id": "j-astra", "anonymous_label": "A001",
                                    "stats": {"quality": 97.0, "raw_quality": 97.0, "principle_penalty": 0, "quality_cap": 100,
                                              "errors": 0, "omissions": 0, "weighted_error_rate": 0.0, "weighted_omission_rate": 0.0},
                                    "dims": {"accuracy": 70.0, "coverage": 20.0, "insight": 7.0},
                                    "points": {"A": 70.0}, "notes": {"A": "clean"}, "issues": [], "presentation_notes": [], "review_notes": []},
                        "j-neon": {"judge_id": "j-neon", "anonymous_label": "A002",
                                   "stats": {"quality": 79.0, "raw_quality": 94.0, "principle_penalty": 10, "quality_cap": 79,
                                             "errors": 1, "omissions": 0, "weighted_error_rate": 0.2, "weighted_omission_rate": 0.0},
                                   "dims": {"accuracy": 67.0, "coverage": 20.0, "insight": 7.0},
                                   "points": {"A": 67.0}, "notes": {"A": "missed branch"}, "issues": [], "presentation_notes": [], "review_notes": []},
                    }
            rows.append(row)
            case_conditions.append({"id": cid, "model": model, "effort": "max", "rows": [sample]})
            details[aid] = detail_entry
        cases.append({"conditions": case_conditions})
    data = {"cases": cases, "grading_details": details}
    if multi_judge:
        data["judge_panel"] = {
            "schema_version": 1,
            "disagreement_spread_threshold": 3.0,
            "judges": [
                {"id": "j-astra", "label": "6.3 Astra Max", "model": "gpt-6.3-astra", "effort": "max", "backend": "codex",
                 "family": "gpt-astra", "judged_samples": 4 if partial_second_col else 2, "overall_mean": 94.5 if partial_second_col else 97.0},
                {"id": "j-neon", "label": "Neon XHigh", "model": "gemini-4-neon-xhigh", "effort": "xhigh", "backend": "antigravity",
                 "family": "gemini-neon", "judged_samples": 2, "overall_mean": 79.0},
            ],
            "pairwise_offsets": [{"judge_a": "j-astra", "judge_b": "j-neon", "overlap_n": 2, "mean_b_minus_a": -18.0, "max_abs_diff": 18.0, "exact_match_count": 0}],
            "high_disagreement_samples": ["answer-0-0", "answer-1-0"],
        }
    return {"topics": topics, "rows": rows}, data


class MatrixViewTests(unittest.TestCase):
    def test_default_view_has_dimensions_static_first_paint_and_safe_offline_script(self):
        overview, data = matrix_fixture()
        before = copy.deepcopy((overview, data))
        html_text = render_principle_matrix(overview, data)
        parsed = MatrixMarkup(html_text)
        self.assertEqual(parsed.data_scripts, 1)
        self.assertEqual(parsed.exec_scripts, 1)
        self.assertNotIn("<script src=", html_text)
        self.assertEqual(len(parsed.dimensions), 9)
        self.assertEqual(parsed.dimensions[0], {"id": "accuracy", "dimension-label": "准确", "dimension-value": "68.0", "dimension-maximum": "/70"})
        self.assertIn('class="score">79.00', html_text)
        self.assertIn("最终分 · 时长（min）", html_text)
        self.assertIn("2.0min", html_text)
        self.assertIn('id="themeToggleBtn"', html_text)
        self.assertIn('data-cols="1"', html_text)
        self.assertNotIn("显示历史对照", html_text)
        self.assertNotIn("subViewSwitch", html_text)
        self.assertNotIn("历史评分审计", html_text)
        self.assertNotIn("HUGE_DUP_TEXT_SHOULD_BE_SLIMMED", html_text)
        self.assertIn("最终分另受原则扣分和封顶影响", html_text)
        self.assertIn('href="detail.html"', html_text)
        self.assertIn('href="compact.html"', html_text)
        self.assertIn('href="question-overview.html"', html_text)
        self.assertEqual((overview, data), before)

    def test_dimension_means_are_equal_topic_means_with_rounding_only_at_display(self):
        overview, data = matrix_fixture()
        means = MatrixMarkup(render_principle_matrix(overview, data)).dimensions[-3:]
        # 68.04 and 68.05 average to 68.045 -> 68.0, not 68.1 from averaging rounded values.
        self.assertEqual([d["dimension-value"] for d in means], ["68.0", "19.0", "6.5"])

    def test_matrix_omits_history_comparison_and_review_audit_from_embedded_payload(self):
        overview, data = matrix_fixture(history=True)
        html_text = render_principle_matrix(overview, data)
        mdata = extract_matrix_data(html_text)
        self.assertNotIn("has_history", mdata)
        self.assertNotIn("default_subview", mdata)
        for col_map in mdata["cells"].values():
            for cell in col_map.values():
                self.assertNotIn("history", cell)
                self.assertNotIn("old_label", cell)
        for col_map in mdata["samples"].values():
            for slist in col_map.values():
                for sample in slist:
                    self.assertNotIn("review_audit", sample)
                    self.assertNotIn("previous_quality_text", sample)
                    self.assertNotIn("quality_delta_text", sample)

    def test_historical_dimensions_keep_their_scales_and_mixed_scales_are_not_averaged(self):
        overview, data = matrix_fixture(four_dimensions=True)
        dimensions = MatrixMarkup(render_principle_matrix(overview, data)).dimensions
        self.assertEqual(len(dimensions), 12)
        self.assertEqual([d["dimension-maximum"] for d in dimensions[:4]], ["/50", "/20", "/10", "/20"])
        self.assertEqual(dimensions[3]["dimension-label"], "表达")
        overview["topics"][1]["dimension_maxima"]["accuracy"] = 70
        html_text = render_principle_matrix(overview, data)
        self.assertIn("维度量表不同，见各题", html_text)

    def test_multi_judge_matrix_shows_tabs_disagreement_self_tag_and_partial_coverage(self):
        overview, data = matrix_fixture(history=False, multi_judge=True, partial_second_col=True)
        html_text = render_principle_matrix(overview, data)
        mdata = extract_matrix_data(html_text)
        self.assertTrue(mdata["multi_judge"])
        self.assertEqual(mdata["default_judge"], "consensus")
        self.assertNotIn("subViewSwitch", html_text)
        self.assertNotIn("显示历史对照", html_text)
        # Simultaneous display of both per-judge breakdown and 3D base dimensions in static first paint
        self.assertIn('class="judge-strip"', html_text)
        self.assertIn('class="dimension-scores"', html_text)
        self.assertIn("2.0min", html_text)
        self.assertIn("多评委综合 (2)", html_text)
        self.assertIn("6.3 Astra Max", html_text)
        self.assertIn("Neon XHigh", html_text)
        self.assertIn("含同源评委", html_text)
        self.assertIn("分歧 Δ18.0", html_text)
        self.assertIn("仅 1/2 评委", html_text)
        # Uniform partial coverage is promoted to column header rather than repeated on every cell
        col_by_model = {c["model"]: c for c in mdata["columns"]}
        self.assertEqual(col_by_model["gpt-6.2-sol"]["coverage_note"], "仅 1/2 评委")
        self.assertIsNone(col_by_model["gpt-6.3-astra"]["coverage_note"])
        self.assertIsNone(mdata["cells"]["topic-0"]["gpt-6.2-sol||max||default"]["consensus"]["partial_note"])
        # Row-best highlighting works across multiple competing columns
        self.assertTrue(mdata["cells"]["topic-0"]["gpt-6.2-sol||max||default"]["consensus"]["is_best"])
        self.assertFalse(mdata["cells"]["topic-0"]["gpt-6.3-astra||max||default"]["consensus"]["is_best"])
        # Second column was not judged by j-neon -> stays None, never borrows j-astra's score
        self.assertIsNone(mdata["cells"]["topic-0"]["gpt-6.2-sol||max||default"]["by_judge"]["j-neon"])
        self.assertFalse(mdata["summary"]["gpt-6.2-sol||max||default"]["by_judge"]["j-neon"]["complete"])
        self.assertEqual(mdata["summary"]["gpt-6.3-astra||max||default"]["consensus"]["quality_text"], "88.00")


if __name__ == "__main__":
    unittest.main()

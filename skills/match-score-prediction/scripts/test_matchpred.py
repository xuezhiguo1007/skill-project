"""matchpred.py 的测试。运行：python -m unittest skills/match-score-prediction/scripts/test_matchpred.py"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import matchpred


def prediction(home: str, away: str, probs: tuple[float, float, float], **overrides) -> dict:
    record = {
        "competition": "测试联赛",
        "stage": "第1轮",
        "kickoff": "2026-12-21T20:00:00+08:00",
        "home": home,
        "away": away,
        "neutral": False,
        "probabilities": dict(zip(matchpred.OUTCOME_NAMES, probs)),
        "scores": [{"score": "1-0", "prob": 12}, {"score": "1-1", "prob": 11}, {"score": "2-1", "prob": 9}],
        "expected_goals": {"home": 1.5, "away": 0.9},
        "total_goals_band": "2-3",
        "confidence": "中",
        "key_risk": "主队可能轮换",
        "missing_data": [],
        "lessons_applied": [],
    }
    record.update(overrides)
    return record


class RecordTests(unittest.TestCase):
    def test_extracts_records_from_report_text(self) -> None:
        text = (
            "# 报告\n\n正文\n\n```prediction-record\n"
            + json.dumps([prediction("甲队", "乙队", (45, 27, 28)), prediction("丙队", "丁队", (30, 30, 40))], ensure_ascii=False)
            + "\n```\n\n以上。"
        )
        records = matchpred.extract_records(text)
        self.assertEqual([(item["home"], item["away"]) for item in records], [("甲队", "乙队"), ("丙队", "丁队")])

    def test_accepts_lenient_formats(self) -> None:
        record, errors = matchpred.validate(
            prediction(
                "甲队", "乙队", (46.2, 27.3, 27.3),
                scores=[{"score": "2:1", "prob": 12}, {"score": "1 – 1", "prob": 12}],
                total_goals_band="4个及以上", kickoff="2026-12-21",
            )
        )
        self.assertEqual(errors, [])
        self.assertEqual(record["probabilities"], {"home": 46, "draw": 27, "away": 27})
        self.assertEqual([item["score"] for item in record["scores"]], ["2-1", "1-1"])
        self.assertEqual(record["total_goals_band"], "4+")

    def test_rejects_invalid_input(self) -> None:
        _, errors = matchpred.validate(prediction("甲队", "甲队", (45, 30, 30), scores=[{"score": "胜", "prob": 12}], kickoff="下周六"))
        joined = "\n".join(errors)
        for expected in ("home 与 away", "kickoff", "scores[0]", "合计为 105"):
            self.assertIn(expected, joined)

    def test_rejects_scores_out_of_order(self) -> None:
        _, errors = matchpred.validate(prediction("甲队", "乙队", (45, 27, 28), scores=[{"score": "1-0", "prob": 9}, {"score": "1-1", "prob": 11}]))
        self.assertIn("scores 必须按概率从高到低排列", errors)


class ScoringTests(unittest.TestCase):
    def test_scoring_fields(self) -> None:
        record = json.loads(json.dumps(prediction("甲队", "乙队", (50, 25, 25))))
        scoring = matchpred.score_prediction(record, 1, 1)
        self.assertTrue(scoring["outcome_hit"] is False)
        self.assertEqual(scoring["outcome"], "draw")
        self.assertTrue(scoring["exact_hit"] is False)
        self.assertTrue(scoring["score_list_hit"] is True)
        self.assertAlmostEqual(scoring["log_loss"], 1.3863, places=4)
        self.assertAlmostEqual(scoring["brier"], 0.875, places=4)
        self.assertEqual(scoring["goals_error"], -0.4)
        self.assertTrue(scoring["total_goals_band_hit"] is True)

    def test_baseline_loses_when_away_team_wins(self) -> None:
        record = json.loads(json.dumps(prediction("甲队", "乙队", (20, 25, 55))))
        scoring = matchpred.score_prediction(record, 0, 2)
        self.assertTrue(scoring["outcome_hit"] is True)
        self.assertLess(scoring["log_loss"], scoring["base_log_loss"])


class SignalTests(unittest.TestCase):
    def cases(self, results: list[str], draw_prob: int = 25, goals: tuple[float, float] = (1.5, 0.9)) -> list[dict]:
        cases = []
        for index, score in enumerate(results):
            record = prediction(
                f"主{index}", f"客{index}",
                (round((100 - draw_prob) * 0.6), draw_prob, round((100 - draw_prob) * 0.4)),
                expected_goals=dict(zip(("home", "away"), goals)),
            )
            home, away = (int(part) for part in score.split("-"))
            record["result"] = {"scoring": matchpred.score_prediction(record, home, away), "home": home, "away": away}
            cases.append(record)
        return cases

    def codes(self, cases: list[dict], min_n: int = 10) -> set[str]:
        return {signal["code"] for signal in matchpred.detect_signals(cases, min_n)}

    def test_draw_underprediction_is_detected(self) -> None:
        cases = self.cases(["1-1"] * 6 + ["1-0"] * 6, draw_prob=20)
        self.assertIn("S2", self.codes(cases))
        self.assertEqual(self.codes(cases, min_n=13), set())

    def test_well_calibrated_cases_raise_no_signal(self) -> None:
        cases = self.cases(["1-0"] * 5 + ["0-1"] * 3 + ["1-1"] * 2, goals=(0.7, 0.5))
        self.assertEqual(self.codes(cases), set())

    def test_goals_and_confidence_signals(self) -> None:
        cases = self.cases(["1-0", "0-1"] * 10, draw_prob=25, goals=(2.2, 1.6))
        for case in cases:
            # 高、低置信度各 10 场，命中率都是 50%：置信度没有区分度。
            case["confidence"] = "高" if int(case["home"][1:]) < 10 else "低"
        self.assertIn("S4", self.codes(cases))
        self.assertIn("S5", self.codes(cases))


class CommandLineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.records_dir = Path(self._tmp.name) / "records"
        self.report = Path(self._tmp.name) / "report.md"
        self.report.write_text(
            "<!-- model: 测试模型 -->\n\n```prediction-record\n"
            + json.dumps([prediction("甲队", "乙队", (45, 27, 28))], ensure_ascii=False) + "\n```",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_cli(self, *args: str) -> tuple[int, str]:
        output = io.StringIO()
        with redirect_stdout(output):
            code = matchpred.main(["--records-dir", str(self.records_dir), *args])
        return code, output.getvalue()

    def test_save_resolve_report_round_trip(self) -> None:
        code, out = self.run_cli("save", "--file", str(self.report))
        self.assertEqual(code, 0, out)
        match_id = "20261221-甲队-vs-乙队"
        saved = json.loads((self.records_dir / f"{match_id}.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["skill_version"], matchpred.skill_version())
        self.assertEqual(saved["model"], "测试模型")  # 取自报告开头的 model 注释
        self.assertIsNone(saved["result"])

        code, out = self.run_cli("save", "--file", str(self.report))
        self.assertEqual(code, 0, out)
        self.assertIn("跳过", out)

        code, out = self.run_cli("list", "--pending")
        self.assertEqual(code, 0, out)
        self.assertIn(match_id, out)

        code, out = self.run_cli("resolve", "20261221-甲队", "1-0", "--note", "主队门将多次扑救")
        self.assertEqual(code, 0, out)
        self.assertIn("方向正确", out)
        self.assertTrue(json.loads((self.records_dir / f"{match_id}.json").read_text(encoding="utf-8"))["result"]["scoring"]["exact_hit"])

        code, out = self.run_cli("resolve", "20261221-甲队", "0-3")
        self.assertEqual(code, 1, out)
        self.assertIn("未覆盖", out)

        code, out = self.run_cli("save", "--file", str(self.report))
        self.assertEqual(code, 0, out)
        self.assertIn("保持原记录不动", out)

        code, out = self.run_cli("report")
        self.assertEqual(code, 0, out)
        self.assertIn("已开奖：1 场", out)
        self.assertIn("首选比分命中率 | 100%", out)
        self.assertIn("未检测到明显偏差", out)
        self.assertIn("### 按模型", out)
        self.assertIn("| 测试模型（样本少） |", out)

        code, out = self.run_cli("pack")
        self.assertEqual(code, 0, out)
        self.assertIn("全部已开奖案例", out)
        self.assertIn("主队门将多次扑救", out)

    def test_model_argument_wins_over_report_header(self) -> None:
        outcomes = matchpred.prepare_records(self.report.read_text(encoding="utf-8"))
        matchpred.store_records(outcomes, self.records_dir, model="接口实际使用的模型")
        saved = json.loads((self.records_dir / "20261221-甲队-vs-乙队.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["model"], "接口实际使用的模型")

    def test_record_without_model_is_grouped_as_unrecorded(self) -> None:
        self.report.write_text("```prediction-record\n" + json.dumps(
            [prediction("甲队", "乙队", (45, 27, 28))], ensure_ascii=False) + "\n```", encoding="utf-8")
        code, out = self.run_cli("save", "--file", str(self.report))
        self.assertEqual(code, 0, out)
        self.assertNotIn("model", json.loads((self.records_dir / "20261221-甲队-vs-乙队.json").read_text(encoding="utf-8")))
        self.run_cli("resolve", "20261221-甲队", "1-0")
        _, out = self.run_cli("report")
        self.assertIn("| 未记录（样本少） |", out)

    def test_invalid_record_is_not_saved(self) -> None:
        bad = prediction("甲队", "乙队", (45, 30, 30))
        self.report.write_text("```json\n" + json.dumps(bad, ensure_ascii=False) + "\n```", encoding="utf-8")
        code, out = self.run_cli("save", "--file", str(self.report))
        self.assertEqual(code, 1, out)
        self.assertIn("合计为 105", out)
        self.assertEqual(list(self.records_dir.glob("*.json")), [])


if __name__ == "__main__":
    unittest.main()

"""matchpred.py 的测试。运行：python -m unittest skills/match-score-prediction/scripts/test_matchpred.py"""

from __future__ import annotations

import io
import json
import math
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
        # 胜平负概率、比分和总进球区间在保存时由预期进球计算；这里手写的值模拟报告里填写的同名字段。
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
            prediction("甲队", "乙队", (46, 27, 27), expected_goals={"home": "1.6", "away": "1.2%"}, kickoff="2026-12-21")
        )
        self.assertEqual(errors, [])
        self.assertEqual(record["expected_goals"], {"home": 1.6, "away": 1.2})

    def test_rejects_invalid_input(self) -> None:
        record = prediction("甲队", "甲队", (45, 30, 30), expected_goals={"home": 1.5, "away": -1}, kickoff="下周六")
        _, errors = matchpred.validate(record)
        joined = "\n".join(errors)
        for expected in ("home 与 away", "kickoff", "expected_goals"):
            self.assertIn(expected, joined)

    def test_rejects_missing_or_zero_expected_goals(self) -> None:
        for goals in (None, {"home": 1.5}, {"home": 0, "away": 0.0}, {"home": "高", "away": 1.0}, "1.5 比 1.0"):
            _, errors = matchpred.validate(prediction("甲队", "乙队", (45, 27, 28), expected_goals=goals))
            self.assertTrue(any(error.startswith("expected_goals") for error in errors), goals)

    def test_probabilities_and_scores_come_from_expected_goals(self) -> None:
        # 报告里手写的概率合计不是 100、比分乱序，都不采用：三项结果一律由预期进球计算。
        record, errors = matchpred.validate(
            prediction(
                "甲队", "乙队", (70, 30, 30),
                scores=[{"score": "0-5", "prob": 90}, {"score": "5-0", "prob": 95}],
                total_goals_band="0-1", expected_goals={"home": 1.6, "away": 1.2},
            )
        )
        self.assertEqual(errors, [])
        derived = matchpred.derive(1.6, 1.2)
        self.assertEqual(record["probabilities"], derived["probabilities"])
        self.assertEqual(record["scores"], derived["scores"])
        self.assertEqual(record["total_goals_band"], derived["total_goals_band"])
        self.assertEqual(record["score_model"], "poisson-v1")
        self.assertEqual(sum(record["probabilities"].values()), 100)


class DeriveTests(unittest.TestCase):
    def test_independent_poisson(self) -> None:
        result = matchpred.derive(1.6, 0.9)
        # 1-0 的概率是主队进 1 球的概率乘以客队不进球的概率。
        self.assertEqual(result["scores"][0]["score"], "1-0")
        self.assertAlmostEqual(result["scores"][0]["prob"], 100 * math.exp(-1.6) * 1.6 * math.exp(-0.9), places=1)
        self.assertEqual([item["score"] for item in result["scores"]], ["1-0", "1-1", "2-0", "2-1", "0-0"])
        probs = [item["prob"] for item in result["scores"]]
        self.assertEqual(probs, sorted(probs, reverse=True))
        self.assertAlmostEqual(sum(result["total_goals"].values()), 100, delta=0.2)  # 各项保留一位小数
        # 3 球及以上的概率 = 全部概率减去 2 球及以下的六个比分（0-0、1-0、0-1、1-1、2-0、0-2）。
        under = 1 + 1.6 + 0.9 + 1.6 * 0.9 + 1.6**2 / 2 + 0.9**2 / 2
        self.assertAlmostEqual(result["over_2_5"], 100 * (1 - math.exp(-2.5) * under), places=1)

    def test_known_values(self) -> None:
        # 客队预期进球为 0 时，客队不可能进球：主胜概率等于主队至少进一球的概率。
        result = matchpred.derive(1.5, 0)
        self.assertEqual(result["probabilities"], {"home": 78, "draw": 22, "away": 0})
        self.assertTrue(all(int(item["score"][2]) == 0 for item in result["scores"]))
        # 两队预期进球相同时没有主场倾向，三项概率以平局为中轴。
        self.assertEqual(matchpred.derive(1.15, 1.15)["probabilities"], {"home": 36, "draw": 28, "away": 36})
        # 预期总进球越高，平局概率越低。
        self.assertGreater(matchpred.derive(1.0, 1.0)["probabilities"]["draw"], matchpred.derive(2.2, 2.2)["probabilities"]["draw"])
        self.assertEqual(matchpred.derive(3.0, 0.5)["total_goals_band"], "4+")

    def test_cli_prints_distribution(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            code = matchpred.main(["derive", "1.6", "1.2"])
        self.assertEqual(code, 0)
        self.assertIn("主胜 / 平局 / 客胜：46% / 25% / 29%", output.getvalue())
        self.assertIn("1-1   11.7%", output.getvalue())


class ScoringTests(unittest.TestCase):
    def test_scoring_fields(self) -> None:
        record = json.loads(json.dumps(prediction("甲队", "乙队", (50, 25, 25))))
        scoring = matchpred.score_prediction(record, 1, 1)
        self.assertTrue(scoring["outcome_hit"] is False)
        self.assertEqual(scoring["outcome"], "draw")
        self.assertTrue(scoring["exact_hit"] is False)
        self.assertTrue(scoring["score_list_hit"] is True)
        self.assertEqual(scoring["score_rank"], 2)
        self.assertAlmostEqual(scoring["log_loss"], 1.3863, places=4)
        self.assertAlmostEqual(scoring["brier"], 0.875, places=4)
        self.assertEqual(scoring["goals_error"], -0.4)
        self.assertTrue(scoring["total_goals_band_hit"] is True)

    def test_score_hit_rates_compare_with_stated_probabilities(self) -> None:
        # 三场的实际比分分别是 1-0（第 1 位）、1-1（第 2 位）、0-1（不在列表里）。
        record = prediction("甲队", "乙队", (50, 25, 25), scores=[{"score": "1-0", "prob": 20}, {"score": "1-1", "prob": 30}])
        cases = []
        for home, away in ((1, 0), (1, 1), (0, 1)):
            case = json.loads(json.dumps(record))
            case["result"] = {"scoring": matchpred.score_prediction(case, home, away), "home": home, "away": away}
            cases.append(case)
        stats = matchpred.summarize(cases)
        self.assertAlmostEqual(stats["exact_rate"], 100 / 3)
        self.assertAlmostEqual(stats["top2_rate"], 200 / 3)
        self.assertAlmostEqual(stats["list_rate"], 200 / 3)
        # 模型给出的平均概率：首选 20%，前两位合计 50%。命中率长期低于这些值，说明比分概率给高了。
        self.assertEqual((stats["exact_prob"], stats["top2_prob"]), (20, 50))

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
        bad = prediction("甲队", "乙队", (45, 30, 30), expected_goals=None)
        self.report.write_text("```json\n" + json.dumps(bad, ensure_ascii=False) + "\n```", encoding="utf-8")
        code, out = self.run_cli("save", "--file", str(self.report))
        self.assertEqual(code, 1, out)
        self.assertIn("expected_goals", out)
        self.assertEqual(list(self.records_dir.glob("*.json")), [])


if __name__ == "__main__":
    unittest.main()

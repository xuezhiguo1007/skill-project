"""比分预测两个接口的测试。模型调用用假实现替代，不访问网络。

运行：python -m unittest skill_project/api/test_match_prediction_api.py
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from skill_project.api.match_prediction_api import MatchPredictionAPI
from skill_project.services import match_prediction_service as service

MATCHES = [
    {"home": "阿森纳", "away": "切尔西"},
    {"home": "利物浦队", "away": "曼城"},
    {"home": "拜仁", "away": "多特"},
    {"home": "皇马", "away": "巴萨"},
]


def record(home: str, away: str, probs: tuple[int, int, int], **overrides) -> dict:
    item = {
        "competition": "英超",
        "stage": "第17轮",
        "home": home,
        "away": away,
        # 胜平负概率、比分和总进球区间由服务端按预期进球计算；这里手写的值模拟模型在报告里填写的内容。
        "probabilities": dict(zip(("home", "draw", "away"), probs)),
        "scores": [{"score": "2-1", "prob": 13}, {"score": "1-1", "prob": 11}],
        "expected_goals": {"home": 2.2, "away": 1.3},  # 这组预期进球下，概率最高的比分是 2-1
        "total_goals_band": "2-3",
        "confidence": "中",
        "key_risk": "轮换",
    }
    item.update(overrides)
    return item


class FakeRunner:
    """按固定内容回复，模拟 DeepAgents 代理。"""

    def __init__(self, records: list[dict] | None = None) -> None:
        self.records = records if records is not None else [
            record("阿森纳", "切尔西", (48, 27, 25)),  # 队名与输入一致
            record("利物浦", "曼城", (40, 26, 34), kickoff="2026-12-27"),  # 输入写的是“利物浦队”
            record("拜仁", "多特", (55, 22, 23), kickoff="下周六"),  # 开球时间无效，应改用今天
            {"home": "皇马", "away": "巴萨", "probabilities": {"home": 60, "draw": 30, "away": 20}},  # 缺少预期进球，不合规
        ]
        self.calls: list[dict] = []

    def __call__(self, prompt: str, model_name: str | None = None, scenario: str | None = None, config=None) -> dict:
        self.calls.append({"prompt": prompt, "model_name": model_name})
        return {"model": model_name or "fake", "prompt": prompt, "response": "## 报告\n\n```prediction-record\n"
                + json.dumps(self.records, ensure_ascii=False) + "\n```"}


class FakeResearcher:
    """按固定的结果回复，模拟联网 agent 的赛前数据检索。"""

    def __init__(self, status: str = "ok") -> None:
        self.status = status
        self.calls: list[dict] = []

    def __call__(self, match: dict) -> dict:
        self.calls.append(match)
        if self.status != "ok":
            return {"status": self.status, "items": {}, "note": "原因"}
        found = {
            "排名与积分": {"value": f"{match['home']} 积 23 分排第 9", "as_of": "2026-12-20", "sources": ["https://a.example/1"]},
        }
        return {"status": "ok", "items": found, "note": ""}


class MatchPredictionAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.records_dir = self.root / "records"
        self.runner = FakeRunner()
        self.researcher = FakeResearcher()
        self._old_reports = service.REPORTS_DIR
        service.REPORTS_DIR = self.root / "reports"
        app = FastAPI()
        app.include_router(MatchPredictionAPI(self.records_dir, self.runner, self.researcher).router)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        service.REPORTS_DIR = self._old_reports
        self._tmp.cleanup()

    def predict(self, matches: list[dict] | None = None, **options) -> dict:
        body = {"matches": matches or MATCHES, **options}
        response = self.client.post("/api/v1/match-prediction/predict", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["data"]

    def test_four_matches_return_scores(self) -> None:
        data = self.predict()

        self.assertIn("阿森纳 | 切尔西", self.runner.calls[0]["prompt"])
        self.assertIn("皇马 | 巴萨", self.runner.calls[0]["prompt"])
        self.assertEqual(len(data["predictions"]), 4)
        self.assertIn("prediction-record", data["report"])

        first, second, third, fourth = data["predictions"]
        self.assertEqual(first["prediction"]["outcome"], "主胜")
        # 采用的是按预期进球 2.2 对 1.3 计算的结果，不是模型手写的 48 / 27 / 25。
        self.assertEqual(first["prediction"]["probabilities"], {"home": 58, "draw": 20, "away": 22})
        self.assertEqual(first["prediction"]["top_scores"][0], {"score": "2-1", "prob": 9.5})
        self.assertEqual(first["status"], "saved")
        report = (self.root / first["report"]).read_text(encoding="utf-8")
        self.assertIn("## 服务端按预期进球计算的结果", report)
        self.assertIn("| 阿森纳 vs 切尔西 | 2.2-1.3 | 58% / 20% / 22% | 2-1（9.5%）、1-1（8.6%）", report)
        self.assertNotIn("| 皇马 vs 巴萨 |", report)  # 不合规的记录没有计算结果

        self.assertEqual(second["status"], "saved")  # “利物浦队”对应上了“利物浦”
        self.assertEqual(second["home"], "利物浦队")
        self.assertEqual(third["status"], "saved")
        self.assertTrue(third["match_id"].startswith("20"))  # 无效的开球时间被替换成了日期
        self.assertEqual(fourth["status"], "invalid")
        self.assertIn("expected_goals", fourth["message"])

    def test_repeated_prediction_keeps_the_first_one(self) -> None:
        first = self.predict()["predictions"][0]
        client = self.client

        same = self.predict()["predictions"][0]
        self.assertEqual(same["status"], "unchanged")

        # 只改手写的概率、预期进球不变时，计算结果相同，仍视为同一条预测。
        self.runner.records = [record("阿森纳", "切尔西", (30, 30, 40))]
        self.assertEqual(self.predict()["predictions"][0]["status"], "unchanged")

        self.runner.records = [record("阿森纳", "切尔西", (30, 30, 40), expected_goals={"home": 1.0, "away": 1.6})]
        different = self.predict()["predictions"][0]
        self.assertEqual(different["status"], "conflict")
        self.assertEqual(different["prediction"]["probabilities"], {"home": 58, "draw": 20, "away": 22})

        replaced = self.predict(force=True)["predictions"][0]
        self.assertEqual(replaced["status"], "replaced")
        self.assertEqual(replaced["prediction"]["probabilities"], {"home": 24, "draw": 25, "away": 51})

        client.post("/api/v1/match-prediction/results", json={
            "results": [{"match_id": first["match_id"], "score": "1-0"}]})
        again = self.predict()["predictions"][0]
        self.assertEqual(again["match_id"], first["match_id"])
        self.assertEqual(again["status"], "locked")
        self.assertEqual(again["prediction"]["probabilities"], {"home": 24, "draw": 25, "away": 51})

    def test_without_save_nothing_is_stored(self) -> None:
        data = self.predict(save=False)
        self.assertEqual(data["predictions"][0]["status"], "ready")
        self.assertFalse(self.records_dir.exists())

    def test_input_validation(self) -> None:
        for matches in ([], [{"home": "", "away": "乙"}], [{"home": "甲"}] * 11):
            response = self.client.post("/api/v1/match-prediction/predict", json={"matches": matches})
            self.assertEqual(response.status_code, 422, matches)

    def test_model_failure_is_reported(self) -> None:
        def boom(**kwargs):
            raise RuntimeError("model unavailable")

        app = FastAPI()
        app.include_router(MatchPredictionAPI(self.records_dir, boom, self.researcher).router)
        response = TestClient(app).post("/api/v1/match-prediction/predict", json={"matches": MATCHES[:1]})
        self.assertEqual(response.json()["code"], 1)
        self.assertIn("model unavailable", response.json()["message"])

    def test_web_research_feeds_the_prompt(self) -> None:
        data = self.predict()

        prompt = self.runner.calls[0]["prompt"]
        self.assertEqual(len(self.researcher.calls), 4)  # 每场比赛检索一次
        self.assertIn("阿森纳 积 23 分排第 9（数据日期 2026-12-20；来源：https://a.example/1）", prompt)
        self.assertIn("伤停与轮换：未查到", prompt)  # 没查到的项目逐项列出

        research = data["predictions"][0]["web_research"]
        self.assertEqual(research["status"], "ok")
        self.assertEqual(research["found"], 1)
        self.assertIn("伤停与轮换", research["missing"])
        self.assertTrue((self.root / data["predictions"][0]["report"]).exists())

    def test_records_store_the_model_actually_used(self) -> None:
        data = self.predict(model="模型甲")
        item = data["predictions"][0]
        saved = json.loads((self.records_dir / f"{item['match_id']}.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["model"], "模型甲")
        self.assertIn("<!-- model: 模型甲 -->", (self.root / item["report"]).read_text(encoding="utf-8")[:40])

    def test_research_asks_for_league_baseline(self) -> None:
        class FakeWebAgent:
            def __init__(self) -> None:
                self.prompts: list[str] = []

            def ask(self, content: str) -> str:
                self.prompts.append(content)
                return json.dumps({"match_started": False, "items": {
                    "联赛基准数据": {"value": "主胜 45%、平局 25%、客胜 30%，场均 2.6 球",
                                   "as_of": "2026-12-20", "sources": ["https://a.example/league"]},
                }}, ensure_ascii=False)

        client = FakeWebAgent()
        facts = service.research_match({"home": "甲", "away": "乙", "competition": "英超"}, client)

        self.assertIn("联赛基准数据", client.prompts[0])  # 第一轮问全部项目
        self.assertNotIn("联赛基准数据", client.prompts[1])  # 第二轮只补查没查到的项目
        self.assertEqual(facts["status"], "ok")
        self.assertEqual(list(facts["items"]), ["联赛基准数据"])

    def test_web_research_can_be_disabled(self) -> None:
        data = self.predict(web_research=False)

        self.assertEqual(self.researcher.calls, [])
        self.assertNotIn("下面是联网 agent", self.runner.calls[0]["prompt"])
        self.assertIsNone(data["predictions"][0]["web_research"])
        self.assertEqual(data["predictions"][0]["status"], "saved")

    def test_failed_research_does_not_block_prediction(self) -> None:
        self.researcher.status = "failed"
        data = self.predict()

        prompt = self.runner.calls[0]["prompt"]
        self.assertIn("### 阿森纳 vs 切尔西\n联网检索失败：原因。请基于你已掌握的信息分析这场比赛。\n", prompt)
        self.assertEqual(data["predictions"][0]["status"], "saved")
        self.assertEqual(data["predictions"][0]["web_research"], {"status": "failed", "reason": "原因"})

    def test_started_match_gets_no_research_data(self) -> None:
        self.researcher.status = "started"
        data = self.predict()

        prompt = self.runner.calls[0]["prompt"]
        self.assertIn("### 阿森纳 vs 切尔西\n这场比赛已经开球，未检索赛前数据：原因。", prompt)
        self.assertNotIn("未查到", prompt.split("### 阿森纳 vs 切尔西\n")[1].split("\n### ")[0])
        self.assertEqual(data["predictions"][0]["web_research"]["status"], "started")

    def test_results_endpoint_scores_and_reports(self) -> None:
        predictions = self.predict()["predictions"]
        response = self.client.post("/api/v1/match-prediction/results", json={"results": [
            {"match_id": predictions[0]["match_id"], "score": "2-1", "note": "主队控制了比赛"},
            {"match_id": predictions[1]["match_id"], "score": "1-1"},
            {"match_id": predictions[2]["match_id"].rsplit("-vs-", 1)[0], "score": "0-2"},
            {"match_id": "20990101-不存在-vs-无人", "score": "1-0"},
            {"match_id": predictions[0]["match_id"], "score": "胜"},
        ]})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        hit, draw, wrong, missing, bad = data["results"]

        self.assertEqual(hit["status"], "resolved")
        self.assertTrue(hit["scoring"]["outcome_hit"])
        self.assertTrue(hit["scoring"]["exact_hit"])
        self.assertEqual(hit["predicted_score"], "2-1")
        self.assertEqual(hit["actual_score"], "2-1")

        self.assertFalse(draw["scoring"]["outcome_hit"])
        self.assertEqual(wrong["status"], "resolved")
        self.assertEqual(missing["status"], "not_found")
        self.assertEqual(bad["status"], "invalid_score")

        self.assertEqual(data["summary"]["resolved_matches"], 3)
        self.assertAlmostEqual(data["summary"]["outcome_hit_rate"], 33.3, places=1)
        self.assertEqual(data["summary"]["signals"], [])
        self.assertIn("已开奖：3 场", data["report"])

        repeat = self.client.post("/api/v1/match-prediction/results", json={
            "results": [{"match_id": predictions[0]["match_id"], "score": "0-0"}]}).json()["data"]["results"][0]
        self.assertEqual(repeat["status"], "unchanged")
        self.assertEqual(repeat["actual_score"], "2-1")


if __name__ == "__main__":
    unittest.main()

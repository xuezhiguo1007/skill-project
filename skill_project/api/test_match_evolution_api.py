"""比分预测自进化接口的测试。模型调用用假实现替代，不访问网络。

skill 文件先复制到临时目录再修改，测试不会改动仓库里的 skills/match-score-prediction。
运行：python -m unittest skill_project/api/test_match_evolution_api.py
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

import skill_project.api.test_match_prediction_api as base
from skill_project.api.match_prediction_api import MatchPredictionAPI
from skill_project.services import match_evolution_service as evolution
from skill_project.services import match_prediction_service as service

MATCHES = base.MATCHES
EVOLVE = "/api/v1/match-prediction/evolve"

LESSON_ADD = {
    "kind": "lesson_add",
    "title": "强队主场的方向概率偏低",
    "status": "生效",
    "evidence": "S1：预测方向平均概率 49%，实际命中率 100%（n=4）",
    "rule": "主队排名和近期状态都占优时，把主胜概率上调 5 个百分点",
    "scope": "全部赛事",
    "expected_effect": "方向命中率与平均预测概率的差距",
}
LESSON_REVISE = {
    "kind": "lesson_revise",
    "lesson_id": "L-001",
    "title": "预期总进球以近期进球数据为起点",
    "status": "复核中",
    "evidence": "S4：应用后已满 4 场，预期总进球仍比实际低 1.2",
    "rule": "沿用原规则，并在报告中写出两队的近期场均进球",
    "scope": "全部赛事",
}
COMPETITION_ADD = {
    "kind": "competition_add",
    "name": "测试联赛",
    "competition_type": "国内联赛",
    "format_notes": "20 支球队主客场双循环",
    "factors": ["冬歇期前后的轮换幅度"],
    "summary": "`references/competitions.md` 新增测试联赛的特有因素",
    "evidence": "S1：测试联赛主胜命中率与概率相差 20 个百分点（n=4）",
}


def text_edit(old_text: str, new_text: str, target: str = "SKILL.md") -> dict:
    return {
        "kind": "text_edit", "target": target, "old_text": old_text, "new_text": new_text,
        "summary": f"`{target}` 修改：{old_text} → {new_text}", "evidence": "S4：预期总进球偏低（n=4）",
    }


class FakeEvolver:
    """按固定内容回复，模拟负责诊断的代理。"""

    def __init__(self, changes: list[dict] | None = None) -> None:
        self.changes = [dict(LESSON_ADD)] if changes is None else changes
        self.prompts: list[str] = []

    def __call__(self, prompt: str, model_name: str | None = None, scenario: str | None = None, config=None) -> dict:
        self.prompts.append(prompt)
        proposal = {
            "conclusion": "方向概率偏保守，总进球预期偏低",
            "diagnosis": [{"signal": "S4", "systematic": True, "reasoning": "各场的近期进球在赛前已知"}],
            "changes": self.changes,
        }
        return {"response": "## 诊断\n\n正文\n\n```proposal-record\n"
                + json.dumps(proposal, ensure_ascii=False) + "\n```\n"}


class MatchEvolveAPITests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.records_dir = self.root / "records"
        self.skill = self.root / "skill"
        shutil.copytree(evolution.SKILL_DIR, self.skill)
        # 仓库里的变更记录带有上次复盘的场次；测试从“还没有自进化复盘过”的状态开始。
        changelog = self.skill / "CHANGELOG.md"
        changelog.write_text(evolution.REVIEW_MARK.sub("", changelog.read_text(encoding="utf-8")), encoding="utf-8")
        self.runner = base.FakeRunner()
        self.runner.records = [  # 四场都给出合规的预测
            base.record(match["home"], match["away"], probs)
            for match, probs in zip(MATCHES, [(48, 27, 25), (46, 27, 27), (44, 28, 28), (50, 26, 24)])
        ]
        self.evolver = FakeEvolver()
        # 预测报告写到临时目录，不写进仓库的 data/match-prediction/reports。
        self._old_reports = service.REPORTS_DIR
        service.REPORTS_DIR = self.root / "reports"
        app = FastAPI()
        app.include_router(MatchPredictionAPI(self.records_dir, self.runner, base.FakeResearcher(), self.skill, self.evolver).router)
        self.client = TestClient(app)
        self.previous = evolution.read_version(self.skill)

    def tearDown(self) -> None:
        service.REPORTS_DIR = self._old_reports
        self._tmp.cleanup()

    # 辅助方法

    def snapshot(self) -> dict[str, str]:
        return {str(path.relative_to(self.skill)): path.read_text(encoding="utf-8")
                for path in self.skill.rglob("*") if path.is_file() and "__pycache__" not in path.parts}

    def predict_and_resolve(self, score: str = "4-0") -> None:
        predictions = self.client.post("/api/v1/match-prediction/predict", json={"matches": MATCHES}).json()["data"]["predictions"]
        response = self.client.post("/api/v1/match-prediction/results", json={
            "results": [{"match_id": item["match_id"], "score": score} for item in predictions if item["match_id"]]})
        self.assertEqual(response.status_code, 200, response.text)

    def evolve(self, body: dict) -> dict:
        response = self.client.post(EVOLVE, json=body)
        return {"http": response.status_code, **response.json()}

    def read(self, name: str) -> str:
        return (self.skill / name).read_text(encoding="utf-8")

    # 测试

    def test_below_threshold_nothing_is_diagnosed_or_written(self) -> None:
        self.client.post("/api/v1/match-prediction/predict", json={"matches": MATCHES})
        before = self.snapshot()

        data = self.evolve({"apply": True})

        self.assertEqual(data["code"], 0, data)
        self.assertEqual(data["data"]["resolved_matches"], 0)
        self.assertIn("不满 4 场", data["data"]["message"])
        self.assertFalse(data["data"]["applied"])
        self.assertEqual(self.evolver.prompts, [])  # 场次不够时不调用模型
        self.assertEqual(self.snapshot(), before)

    def test_diagnosis_returns_proposal_without_writing(self) -> None:
        self.evolver.changes = [LESSON_ADD, {"kind": "text_edit", "target": "SKILL.md"}, dict(LESSON_ADD)]
        self.predict_and_resolve()
        before = self.snapshot()

        data = self.evolve({})["data"]

        self.assertIn("## 信号 S4", self.evolver.prompts[0])  # 证据包交给了模型
        self.assertEqual([signal["code"] for signal in data["signals"]], ["S1", "S2", "S4"])
        self.assertEqual(data["diagnosis"][0]["signal"], "S4")
        self.assertEqual(data["conclusion"], "方向概率偏保守，总进球预期偏低")
        valid, malformed, extra = data["changes"]
        self.assertEqual((valid["status"], valid["lesson_id"], valid["change"]["kind"]), ("valid", "L-002", "lesson_add"))
        self.assertEqual((malformed["status"], malformed["change"]), ("invalid", None))
        self.assertIn("格式不合规", malformed["message"])
        self.assertEqual(extra["status"], "invalid")  # 一次最多两处修改
        self.assertIn("最多修改 2 处", extra["message"])
        self.assertFalse(data["applied"])
        self.assertIn("尚未写入", data["message"])
        self.assertEqual(data["version"], self.previous)
        self.assertEqual(self.snapshot(), before)

    def test_diagnosis_applies_directly_when_requested(self) -> None:
        self.predict_and_resolve()

        data = self.evolve({"apply": True, "model": "模型甲"})["data"]

        self.assertTrue(data["applied"])
        self.assertEqual(data["model"], "模型甲")
        self.assertEqual(data["version"], f"{self.previous.rsplit('.', 1)[0]}.{int(self.previous.rsplit('.', 1)[1]) + 1}")
        self.assertIn("### L-002 强队主场的方向概率偏低", self.read("references/lessons.md"))
        self.assertIn("已按模型的诊断写入 1 处修改", data["message"])
        self.assertIn("- 写入方式：自进化接口，模型 模型甲", self.read("CHANGELOG.md"))

    def test_confirmed_changes_are_written_with_version_and_changelog(self) -> None:
        self.predict_and_resolve()
        new_version = f"{self.previous.rsplit('.', 1)[0]}.{int(self.previous.rsplit('.', 1)[1]) + 1}"

        data = self.evolve({"apply": True, "changes": [LESSON_ADD]})["data"]

        self.assertTrue(data["applied"])
        self.assertEqual(self.evolver.prompts, [])  # 写入确认过的修改时不再调用模型
        self.assertEqual((data["previous_version"], data["version"]), (self.previous, new_version))
        self.assertIn(f'version: "{new_version}"\n---\n', self.read("SKILL.md"))  # 版本号已更新，frontmatter 保持完整
        lessons = self.read("references/lessons.md")
        self.assertIn("### L-002 强队主场的方向概率偏低\n\n- 状态：生效\n"
                      f"- 来源：skill 版本 {self.previous}", lessons)
        self.assertIn("复盘时已开奖 4 场\n- 证据：S1：", lessons)
        changelog = self.read("CHANGELOG.md")
        self.assertLess(changelog.index(f"## {new_version}（"), changelog.index(f"## {self.previous}（"))  # 新条目排在最前
        self.assertIn("- 依据：" + LESSON_ADD["evidence"], changelog)
        self.assertIn("- 预期改善：方向命中率与平均预测概率的差距", changelog)
        self.assertIn("- 复盘范围：已开奖 4 场（复盘门槛 4 场）", changelog)
        self.assertTrue(changelog.startswith("# 变更记录\n\n格式：版本、日期、修改内容、依据。\n\n" + data["changelog"] + "\n## "))

    def test_repeated_review_on_same_evidence_is_refused(self) -> None:
        self.predict_and_resolve()
        self.assertEqual(self.evolve({"apply": True, "changes": [LESSON_ADD]})["code"], 0)
        version = evolution.read_version(self.skill)

        again = self.evolve({"apply": True, "changes": [dict(LESSON_ADD, title="另一条经验")]})

        self.assertEqual(again["code"], 1)
        self.assertIn("目前 4 场，新增 0 场", again["message"])
        self.assertEqual(evolution.read_version(self.skill), version)
        self.assertEqual(self.evolve({})["code"], 0)  # 只查看诊断建议不受限制
        self.assertEqual(self.evolve({"apply": True})["code"], 1)  # 诊断后直接写入同样受限

    def test_invalid_change_writes_nothing(self) -> None:
        self.predict_and_resolve()
        before = self.snapshot()

        data = self.evolve({"apply": True, "changes": [LESSON_ADD, text_edit("不存在的原文", "新内容")]})

        self.assertEqual(data["code"], 1)
        self.assertIn("没有通过校验", data["message"])
        self.assertIn("在 SKILL.md 中找不到要替换的原文", data["message"])
        self.assertEqual(self.snapshot(), before)

    def test_version_line_cannot_be_edited(self) -> None:
        self.predict_and_resolve()
        before = self.snapshot()

        data = self.evolve({"apply": True, "changes": [text_edit(f'version: "{self.previous}"', 'version: "9.9.9"')]})

        self.assertEqual(data["code"], 1)
        self.assertIn("版本号由接口维护", data["message"])
        self.assertEqual(self.snapshot(), before)

    def test_revision_and_competition_entry(self) -> None:
        self.predict_and_resolve()
        changes = [LESSON_REVISE, COMPETITION_ADD]
        lessons = self.read("references/lessons.md")
        self.origin = re.search(r"^- 来源：(.+)$", lessons[evolution.entries_offset(lessons):], re.M).group(1)  # 真实条目的来源，不是格式说明里的示例

        data = self.evolve({"apply": True, "changes": changes})["data"]

        self.assertTrue(data["applied"])
        lessons = self.read("references/lessons.md")
        self.assertEqual(lessons.count("### L-001"), 2)  # 格式说明里的示例和修订后的条目，没有新增重复条目
        self.assertIn("### L-001 标题\n", lessons)  # 格式说明里的示例没有被改动
        self.assertIn("### L-001 预期总进球以近期进球数据为起点\n\n- 状态：复核中", lessons)
        self.assertIn(f"- 来源：{self.origin}；", lessons)  # 最初的来源保留
        self.assertIn(f"- 证据：{LESSON_REVISE['evidence']}\n- 规则：{LESSON_REVISE['rule']}\n", lessons)
        self.assertNotIn("- 状态：生效\n- 来源：", lessons)
        self.assertIn("修订（当时已开奖 4 场）", lessons)
        self.assertIn("\n## 测试联赛\n\n- 类型：国内联赛\n- 赛制要点：20 支球队主客场双循环\n"
                      "- 分析时必须检查的因素：\n  1. 冬歇期前后的轮换幅度\n", self.read("references/competitions.md"))
        # 同一个赛事不能重复添加。先清掉上次写入留下的复盘记录，免得被“每满 4 场复盘一次”拦下。
        changelog = self.skill / "CHANGELOG.md"
        changelog.write_text(evolution.REVIEW_MARK.sub("", changelog.read_text(encoding="utf-8")), encoding="utf-8")
        duplicate = self.evolve({"apply": True, "changes": [COMPETITION_ADD]})
        self.assertEqual(duplicate["code"], 1)
        self.assertIn("已有赛事“测试联赛”", duplicate["message"])

    def test_text_edit_of_weights_bumps_the_middle_digit(self) -> None:
        self.predict_and_resolve()
        major, middle, _ = self.previous.split(".")

        data = self.evolve({"apply": True, "changes": [text_edit("| 实力对比 | 25% |", "| 实力对比 | 24% |")]})["data"]

        self.assertTrue(data["applied"])
        self.assertEqual(data["version"], f"{major}.{int(middle) + 1}.0")
        self.assertIn("| 实力对比 | 24% |", self.read("SKILL.md"))
        self.assertEqual(evolution.read_version(self.skill), data["version"])

    def test_request_validation(self) -> None:
        self.predict_and_resolve()
        too_many = self.evolve({"apply": True, "changes": [LESSON_ADD, LESSON_REVISE, COMPETITION_ADD]})
        self.assertEqual(too_many["http"], 422)
        unknown_kind = self.evolve({"apply": True, "changes": [{"kind": "rewrite_everything"}]})
        self.assertEqual(unknown_kind["http"], 422)

        unconfirmed = self.evolve({"changes": [LESSON_ADD]})  # 传了 changes 却没有把 apply 设为 true
        self.assertEqual(unconfirmed["code"], 1)
        self.assertIn("把 apply 设为 true", unconfirmed["message"])


if __name__ == "__main__":
    unittest.main()

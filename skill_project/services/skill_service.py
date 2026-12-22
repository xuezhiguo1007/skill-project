from __future__ import annotations
from pathlib import Path
from typing import Any

from skill_project import PROJECT_ROOT, SKILLS_DIR
from skill_project.core.config import SETTINGS
from skill_project.llm import create_chat_model

SCENARIOS = {
    "itinerary": {
        "title": "模拟调用旅游行程规划 skill",
        "prompt": (
            "请读取 data/travel/destination-guide.md，"
            "为一对第一次去北海和涠洲岛的情侣规划四天三晚行程。"
            "要求节奏轻松，包含看海、拍照、海鲜和日落安排。"
            "输出必须使用中文 Markdown，并严格遵循对应 skill 中要求的结构。"
        ),
    },
    "shopping": {
        "title": "模拟调用旅游商品推荐 skill",
        "prompt": (
            "请读取 data/travel/shopping-guide.md，"
            "为准备去北海和涠洲岛玩四天三晚的女生朋友二人组推荐旅游商品。"
            "预算中等，重点考虑防晒、防水、拍照和少量伴手礼。"
            "输出必须使用中文 Markdown，并严格遵循对应 skill 中要求的结构。"
        ),
    },
    "dual-skills": {
        "title": "模拟调用两个 skills：行程规划 + 商品推荐",
        "prompt": (
            "请完成两个独立任务，并使用中文 Markdown 输出。"
            "最终结果必须包含两个一级标题：`# 旅游行程规划` 和 `# 旅游商品推荐`。\n\n"
            "任务一：读取 data/travel/destination-guide.md，"
            "为带一位长辈同行的家庭设计北海加涠洲岛四日行程，要求节奏不要太赶。\n\n"
            "任务二：读取 data/travel/shopping-guide.md，"
            "为这次出行推荐需要提前准备和适合在当地购买的商品。"
            "这部分如果更适合专业旅行购物顾问处理，请直接委托。"
        ),
    },
    "skill-creator": {
        "title": "模拟调用 skill-creator skill",
        "prompt": (
            "请帮我设计一个新的本地 skill，用于把零散的产品需求整理成可执行的开发任务说明。"
            "请使用中文 Markdown 输出，并至少包含以下内容："
            "1）skill 目标与触发场景；"
            "2）SKILL.md 应该包含的关键结构；"
            "3）2 到 3 条真实测试 prompt；"
            "4）如何评估这个 skill 是否有效；"
            "5）下一轮迭代应该优先优化什么。"
        ),
    },
    "match-prediction": {
        "title": "模拟调用足球比分预测 skill",
        "prompt": (
            "请使用本地的足球比分预测 skill 预测下面三场假设的世界杯淘汰赛（单场定胜负）的比分：\n"
            "巴西 vs 阿根廷\n"
            "法国 vs 德国\n"
            "英格兰 vs 西班牙\n"
            "按该 skill 的流程逐场分析，每场给出胜平负概率、比分概率、预期进球和明确比分。"
            "这三场是假设的对阵，只用于验证 skill 能否被正确调用："
            "不要保存预测记录，也不要写入或修改任何文件。"
            "输出必须使用中文 Markdown，并严格遵循该 skill 要求的报告结构，"
            "报告末尾附上 prediction-record 代码块。"
        ),
    },
}


def extract_frontmatter(skill_file: Path) -> dict[str, str]:
    text = skill_file.read_text(encoding="utf-8")
    lines = text.splitlines()
    if len(lines) < 3 or lines[0].strip() != "---":
        return {"name": skill_file.parent.name, "description": ""}

    metadata: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        metadata[key.strip()] = value.strip().strip('"')
    metadata.setdefault("name", skill_file.parent.name)
    metadata.setdefault("description", "")
    return metadata


def list_skills() -> list[dict[str, str]]:
    payload = []
    for skill_file in sorted(SKILLS_DIR.glob("*/SKILL.md")):
        metadata = extract_frontmatter(skill_file)
        payload.append(
            {
                "name": metadata["name"],
                "description": metadata["description"],
                "path": str(skill_file.parent.relative_to(PROJECT_ROOT)),
            }
        )
    return payload


def extract_text(message: object) -> str:
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
                continue
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
                continue
            text = getattr(item, "text", None)
            if text:
                parts.append(str(text))
        return "\n".join(part for part in parts if part)
    return str(content)


def build_agent(model_name: str | None = None) -> Any:
    from deepagents import create_deep_agent
    from deepagents.backends.filesystem import FilesystemBackend

    model = create_chat_model(model_name)
    backend = FilesystemBackend(root_dir=PROJECT_ROOT, virtual_mode=True)

    return create_deep_agent(
        model=model,
        system_prompt=(
            "你是一个用于演示 deepagents 本地技能选择能力的中文智能代理。"
            "当任务涉及旅行天数安排、每日路线、景点串联、餐饮节奏或出行提醒时，"
            "优先使用本地的旅游行程规划 skill。"
            "当任务涉及旅行装备、伴手礼、预算内采购或商品准备清单时，"
            "优先委托旅游商品推荐子代理处理。"
            "当任务涉及创建新 skill、修改已有 skill、优化触发描述、设计测试用例、"
            "评估 skill 效果或规划 skill 迭代时，优先使用本地的 skill-creator skill。"
            "当任务涉及足球比赛比分预测、对阵胜负分析、足球赛事概率预测时，"
            "优先使用本地的 match-score-prediction skill，"
            "按该 skill 的流程分析，并输出明确的概率和比分。"
            "如果用户一次要求多个交付物，请分节完成，并为每一部分使用最合适的 skill。"
        ),
        backend=backend,
        skills=["/skills"],
        subagents=[
            {
                "name": "travel_shopping_specialist",
                "description": (
                    "处理旅行商品推荐、出行装备建议、伴手礼清单和预算内采购建议。"
                ),
                "system_prompt": (
                    "你是一名中文旅行购物顾问。"
                    "请严格依据提供的旅行商品资料推荐，不要编造未提供的品牌和价格。"
                    "输出必须清晰说明推荐理由、预算取舍和购买提醒。"
                ),
                "skills": ["/skills"],
            }
        ],
    )


def run_validation(
    prompt: str,
    model_name: str | None = None,
    scenario: str | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    agent = build_agent(model_name)
    result = agent.invoke({"messages": [{"role": "user", "content": prompt}]}, config=config)
    messages = result.get("messages", [])
    final_text = extract_text(messages[-1]) if messages else ""
    return {
        "scenario": scenario,
        "model": model_name or SETTINGS.default_model,
        "prompt": prompt,
        "response": final_text,
    }


def run_scenario(scenario: str, model_name: str | None = None) -> dict[str, Any]:
    scenario_config = SCENARIOS[scenario]
    validation_result = run_validation(
        prompt=scenario_config["prompt"],
        model_name=model_name,
        scenario=scenario,
    )
    validation_result["title"] = scenario_config["title"]
    return validation_result


def run_scenario_with_prompt(
    scenario: str,
    prompt: str,
    model_name: str | None = None,
) -> dict[str, Any]:
    scenario_config = SCENARIOS[scenario]
    validation_result = run_validation(
        prompt=prompt,
        model_name=model_name,
        scenario=scenario,
    )
    validation_result["title"] = scenario_config["title"]
    return validation_result

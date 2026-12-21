from __future__ import annotations

import importlib.util
import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from langchain_core.callbacks import BaseCallbackHandler

from skill_project import PROJECT_ROOT, SKILLS_DIR
from skill_project.core.config import SETTINGS
from skill_project.services.skill_service import run_validation

logger = logging.getLogger("skill_project.match_prediction")
if not logger.handlers:
    # uvicorn 默认不显示应用代码的 INFO 日志，这里单独输出到控制台，方便观察预测进度。
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

SKILL_NAME = "match-score-prediction"
DATA_DIR = PROJECT_ROOT / "data" / "match-prediction"
RECORDS_DIR = DATA_DIR / "records"
REPORTS_DIR = DATA_DIR / "reports"
MAX_MATCHES = 10
MAX_AGENT_STEPS = 80
MIN_SAMPLE = 10

Runner = Callable[..., dict[str, Any]]


def _load_matchpred():
    """skills 目录名带连字符，不能直接 import，按文件路径加载脚本。"""
    path = SKILLS_DIR / SKILL_NAME / "scripts" / "matchpred.py"
    spec = importlib.util.spec_from_file_location("matchpred", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


matchpred = _load_matchpred()


def build_prompt(matches: list[dict]) -> str:
    rows = "\n".join(
        f"| {match['home']} | {match['away']} | {match.get('competition') or '请确认'} | "
        f"{match.get('stage') or '请确认'} | {match.get('kickoff') or '请确认'} |"
        for match in matches
    )
    return (
        f"今天是 {datetime.now():%Y-%m-%d}。请使用 {SKILL_NAME} skill 预测下面 {len(matches)} 场比赛的比分。\n\n"
        "| 主队 | 客队 | 赛事 | 阶段 | 开球时间 |\n|---|---|---|---|---|\n" + rows + "\n\n"
        "运行约束：\n"
        "- 报告和预测记录由服务端保存。不要写入或修改任何文件，不要查找或运行保存命令。\n"
        "- 今天的日期已在上面给出，不要再到文件里查找日期。\n"
        "- 只需要读取该 skill 的 SKILL.md、references/competitions.md、references/lessons.md 和 template.md，"
        "不要读取脚本源码、CHANGELOG、README 或与比赛无关的目录。\n"
        "- 如果没有可用的搜索工具，基于你已掌握的信息完成分析，"
        "并把无法核实的数据逐项写进记录的 missing_data，不要因此中断。\n"
        "- 读取完上述文件后，直接输出最终报告作为回复。\n"
        "\n"
        "输出要求：\n"
        "1. 严格按该 skill 的流程逐场分析，输出完整报告，不要只给出结论。\n"
        "2. 报告末尾必须附 prediction-record 代码块，每场比赛一个 JSON 对象，字段与 skill 的 template.md 一致。\n"
        "3. 代码块中的 home、away 必须与上表中的球队名称逐字一致；表中写了“请确认”的项目，"
        "无法核实就按你的判断填写，并在 missing_data 中注明。\n"
    )


def _team_key(name: str) -> str:
    return re.sub(r"(国家队|队)$", "", re.sub(r"[\s·.]+", "", str(name or "")))


def _prediction_view(record: dict) -> dict:
    probs = record["probabilities"]
    return {
        "outcome": matchpred.OUTCOME_NAMES[max(probs, key=probs.get)],
        "probabilities": probs,
        "top_scores": record["scores"],
        "expected_goals": record.get("expected_goals") or {},
        "total_goals_band": record.get("total_goals_band"),
        "confidence": record.get("confidence"),
        "key_risk": record.get("key_risk"),
    }


def predict_matches(
    matches: list[dict],
    model_name: str | None = None,
    save: bool = True,
    force: bool = False,
    records_dir: Path = RECORDS_DIR,
    runner: Runner = run_validation,
) -> dict[str, Any]:
    """预测多场比赛。返回完整报告，以及每场比赛对应的结构化预测和处理状态。

    force 为 true 时，已有的未开奖预测会被本次预测替换。
    """
    prompt = build_prompt(matches)
    model = model_name or SETTINGS.default_model
    logger.info("[predict] 开始预测，共 %d 场，模型 %s", len(matches), model)
    tracer = _ProgressTracer()
    started = time.time()
    try:
        result = runner(
            prompt=prompt,
            model_name=model_name,
            scenario=SKILL_NAME,
            config={"callbacks": [tracer], "recursion_limit": MAX_AGENT_STEPS},
        )
    except Exception:
        logger.exception("[predict] 预测失败：调用模型 %d 次，执行工具 %d 次，用时 %.1f 秒",
                         tracer.model_calls, tracer.tool_calls, time.time() - started)
        raise
    response = result["response"]
    logger.info(
        "[predict] 代理运行结束：调用模型 %d 次，执行工具 %d 次，用时 %.1f 秒，报告 %d 字，%s",
        tracer.model_calls, tracer.tool_calls, time.time() - started, len(response),
        "包含 prediction-record" if "prediction-record" in response else "没有 prediction-record",
    )

    report_path = None
    if save:
        report_path = _write_report(response, matches, model, prompt)

    raws = matchpred.extract_records(response)
    outcomes = _prepare(raws, matches)
    if save:
        matchpred.store_records(outcomes, records_dir, force=force, report=report_path)
    for outcome in outcomes:
        detail = "；".join(outcome["errors"])[:200] if outcome["errors"] else "记录格式合规"
        logger.info("[predict] 检查记录 %s：%s", outcome["label"], detail)
        for outcome in outcomes:
            # 已有不同的未开奖预测且未覆盖时，参与打分的是已保存的那份，返回它而不是本次的新预测。
            if outcome["status"] == "conflict":
                outcome["record"] = json.loads(outcome["path"].read_text(encoding="utf-8"))

    items = {id(match): _base_item(match, len(raws)) for match in matches}
    unparsed = []
    for outcome in outcomes:
        match = outcome.get("input")
        if match is None:
            raw = outcome["raw"]
            unparsed.append({
                "home": raw.get("home"), "away": raw.get("away"), "competition": raw.get("competition"),
                "stage": raw.get("stage"), "kickoff": raw.get("kickoff"), "match_id": outcome.get("match_id"),
                "status": outcome["status"], "prediction": _prediction_view(outcome["record"]) if outcome["status"] != "invalid" else None,
                "report": None,
                "message": "；".join(outcome["errors"]) or "这条预测记录没有对应到输入的比赛",
            })
            continue
        item = items[id(match)]
        record = outcome.get("record")
        if outcome["status"] == "invalid":
            item.update(status="invalid", message="；".join(outcome["errors"]))
            continue
        logger.info("[predict] %s vs %s：%s", item["home"], item["away"], outcome["status"])
        item.update(
            status=outcome["status"],
            match_id=outcome.get("match_id"),
            prediction=_prediction_view(record),
            report=record.get("report"),
            message={
                "saved": "预测已保存",
                "unchanged": "已有相同的预测，未重复保存",
                "locked": "这场比赛已有开奖记录，返回的是当时的预测",
                "replaced": "已替换此前未开奖的预测",
                "conflict": "这场比赛已有另一份未开奖的预测，返回的是已保存的那份；要替换请传 force",
            }.get(outcome["status"], ""),
        )

    return {
        "model": model,
        "prompt": prompt,
        "report": response,
        "predictions": list(items.values()) + unparsed,
    }


class _ProgressTracer(BaseCallbackHandler):
    """把代理的每一步写入日志：调用了几次模型、读了哪些文件、卡在哪一步。"""

    def __init__(self) -> None:
        self.started = time.time()
        self.model_calls = 0
        self.tool_calls = 0

    def on_llm_start(self, serialized, prompts, **kwargs) -> None:
        self.model_calls += 1
        logger.info("[predict] 第 %d 次调用模型（已用时 %.1f 秒）", self.model_calls, time.time() - self.started)

    def on_llm_end(self, response, **kwargs) -> None:
        message = response.generations[0][0].message
        calls = [str(call.get("name")) for call in getattr(message, "tool_calls", None) or []]
        if calls:
            logger.info("[predict] 模型要求执行工具：%s", "、".join(calls))
        else:
            content = message.content if isinstance(message.content, str) else str(message.content)
            logger.info("[predict] 模型给出最终回复，%d 字", len(content))

    def on_tool_start(self, serialized, input_str, **kwargs) -> None:
        self.tool_calls += 1
        logger.info("[predict] 执行工具 %s %s", serialized.get("name"), str(input_str)[:160])


def _prepare(raws: list[dict], matches: list[dict]) -> list[dict]:
    """补上模型漏填的信息，把每条记录对应到输入的比赛，然后校验。"""
    inputs = {(_team_key(match["home"]), _team_key(match["away"])): match for match in matches}
    merged = []
    for raw in raws:
        match = inputs.get((_team_key(raw.get("home")), _team_key(raw.get("away"))))
        item = dict(raw)
        if match is not None:
            item["home"], item["away"] = match["home"], match["away"]
            if not matchpred.parse_date(item.get("kickoff")):
                item["kickoff"] = match.get("kickoff") or datetime.now().strftime("%Y-%m-%d")
            for key in ("competition", "stage"):
                if not item.get(key):
                    item[key] = match.get(key)
        merged.append((item, match))

    text = json.dumps([item for item, _ in merged], ensure_ascii=False)
    outcomes = matchpred.prepare_records(text)
    for outcome, (_, match) in zip(outcomes, merged):
        outcome["input"] = match
    return outcomes


def _base_item(match: dict, found: int) -> dict:
    return {
        "home": match["home"],
        "away": match["away"],
        "competition": match.get("competition"),
        "stage": match.get("stage"),
        "kickoff": match.get("kickoff"),
        "match_id": None,
        "status": "missing",
        "message": "模型没有为这场比赛生成有效的预测记录" if found else "模型的回复中没有 prediction-record 代码块",
        "prediction": None,
        "report": None,
    }


def _write_report(response: str, matches: list[dict], model: str, prompt: str) -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    first = matches[0]
    name = f"{datetime.now():%Y%m%d-%H%M%S}-{matchpred.slug(first['home'])}-vs-{matchpred.slug(first['away'])}.md"
    path = REPORTS_DIR / name
    path.write_text(f"<!-- model: {model} -->\n\n{prompt}\n\n---\n\n{response}\n", encoding="utf-8")
    return path


def record_results(
    results: list[dict], records_dir: Path = RECORDS_DIR, include_report: bool = True
) -> dict[str, Any]:
    """写入实际比分并打分，返回每场的结果和整体复盘报告。"""
    items = []
    for entry in results:
        status, path, record = matchpred.resolve_record(
            records_dir, entry["match_id"], entry["score"], entry.get("note"), bool(entry.get("force"))
        )
        item: dict[str, Any] = {"match_id": entry["match_id"], "status": status, "message": "", "scoring": None}
        if record is None:
            item["message"] = {
                "invalid_score": f"无法识别比分 “{entry['score']}”，请使用 2-1 这样的格式",
                "ambiguous": "match_id 匹配到多条记录，请写完整",
                "not_found": "没有找到对应的预测记录",
            }[status]
        else:
            result = record["result"]
            scoring = result["scoring"]
            item.update(
                home=record["home"],
                away=record["away"],
                predicted_score=record["scores"][0]["score"] if record.get("scores") else None,
                actual_score=f"{result['home']}-{result['away']}",
                scoring=scoring,
                message="已记录" if status == "resolved" else "这场比赛已有结果记录，未覆盖；需要更正时传入 force",
            )
        logger.info("[results] %s：%s%s", entry["match_id"], status,
                    f"，方向{'命中' if item['scoring']['outcome_hit'] else '未命中'}" if item.get("scoring") else "")
        items.append(item)

    payload: dict[str, Any] = {"results": items, "summary": None, "report": None}
    if include_report:
        records = matchpred.load_records(records_dir)
        report, signals = matchpred.build_report(records, MIN_SAMPLE)
        overall = matchpred.summarize(matchpred.resolved_cases(records))
        payload["report"] = report
        if overall:
            logger.info("[results] 已开奖 %d 场，方向命中率 %.0f%%，对数损失 %.3f（对照 %.3f），偏差信号 %d 条",
                        overall["n"], overall["hit_rate"], overall["log_loss"], overall["base_log_loss"], len(signals))
            payload["summary"] = {
                "resolved_matches": overall["n"],
                "outcome_hit_rate": round(overall["hit_rate"], 1),
                "mean_predicted_probability": round(overall["mean_prob"], 1),
                "mean_log_loss": round(overall["log_loss"], 3),
                "baseline_log_loss": round(overall["base_log_loss"], 3),
                "exact_score_rate": round(overall["exact_rate"], 1),
                "signals": [{"code": s["code"], "title": s["title"], "detail": s["detail"]} for s in signals],
            }
    return payload

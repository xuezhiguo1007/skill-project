#!/usr/bin/env python3
"""比分预测的记录、打分与诊断工具。只依赖标准库。

用法（在仓库根目录执行）：
  python skills/match-score-prediction/scripts/matchpred.py derive 1.6 1.2
  python skills/match-score-prediction/scripts/matchpred.py save --file 报告.md
  python skills/match-score-prediction/scripts/matchpred.py list [--pending]
  python skills/match-score-prediction/scripts/matchpred.py resolve <match_id> 2-1 --note "..."
  python skills/match-score-prediction/scripts/matchpred.py report [--min-n 4]
  python skills/match-score-prediction/scripts/matchpred.py pack [--min-n 4] [--out FILE]

每场比赛一个 JSON 文件，保存在 data/match-prediction/records/。
预测一经保存不可改写；开奖后由 resolve 写入实际比分和得分。

胜平负概率、比分概率和总进球区间不采用报告里手写的数值：保存时一律由 derive 按两队的
预期进球计算，保证三项结果互相一致。0.2.0 之前保存的记录没有 score_model 字段，是手写的。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

SCHEMA_VERSION = 1
SKILL_DIR = Path(__file__).resolve().parents[1]
DEFAULT_RECORDS_DIR = Path(
    os.environ.get("MATCHPRED_RECORDS_DIR")
    or SKILL_DIR.parents[1] / "data" / "match-prediction" / "records"
)
# 固定基准：始终预测主队获胜时使用的概率，用来判断预测是否比“不看比赛”更有信息量。
BASELINE = {"home": 45.0, "draw": 25.0, "away": 30.0}
BANDS = ("0-1", "2-3", "4+")
CONFIDENCES = ("高", "中", "低")
# 判定偏差信号所需的最少场次：已开奖预测每满这么多场复盘一次。
MIN_SAMPLE = 4
OUTCOME_NAMES = {"home": "主胜", "draw": "平局", "away": "客胜"}
# 比分由两队各自的预期进球按泊松分布计算：两队进球相互独立，均值等于各自的预期进球。
SCORE_MODEL = "poisson-v1"
MAX_GOALS = 10  # 每队最多计算到 10 球，截掉的部分按比例归一
MODEL_HEADER = re.compile(r"<!--\s*model:\s*(.+?)\s*-->")


# ---------------------------------------------------------------- 基础工具


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def skill_version() -> str:
    skill_file = SKILL_DIR / "SKILL.md"
    if not skill_file.exists():
        return "unknown"
    match = re.search(r'^version:\s*"?([^"\n]+)"?\s*$', skill_file.read_text(encoding="utf-8"), re.M)
    return match.group(1).strip() if match else "unknown"


def slug(name: str) -> str:
    value = re.sub(r"[^\w-]+", "-", name.lower()).strip("-")
    return value[:24].strip("-") or "team"


def parse_score(text: object) -> tuple[int, int] | None:
    """把 "2-1"、"2:1"、"2 – 1" 统一解析成 (2, 1)。"""
    match = re.fullmatch(r"\s*(\d+)\s*[-:：–—]\s*(\d+)\s*", str(text))
    return (int(match.group(1)), int(match.group(2))) if match else None


def parse_date(text: object) -> str | None:
    """接受 YYYY-MM-DD 或 ISO 时间，返回 YYYY-MM-DD。"""
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", str(text or ""))
    if not match:
        return None
    year, month, day = (int(part) for part in match.groups())
    try:
        return datetime(year, month, day).strftime("%Y-%m-%d")
    except ValueError:
        return None


def band_of(goals: int) -> str:
    return BANDS[0] if goals <= 1 else BANDS[1] if goals <= 3 else BANDS[2]


def _poisson(k: int, goals: float) -> float:
    return math.exp(-goals) * goals**k / math.factorial(k)


def _round_percent(values: dict[str, float]) -> dict[str, int]:
    """把合计为 100 的比例取整；四舍五入后合计可能差 1，把差值补到概率最大的一项上。"""
    rounded = {name: int(round(value)) for name, value in values.items()}
    drift = 100 - sum(rounded.values())
    if drift:
        biggest = max(rounded, key=lambda name: rounded[name])
        rounded[biggest] += drift
    return rounded


def derive(home_goals: float, away_goals: float, top: int = 5) -> dict:
    """由两队的预期进球计算胜平负概率、比分概率和总进球分布。

    返回的 probabilities、scores、total_goals_band 与预测记录中的同名字段格式相同，
    另附 total_goals（三个总进球区间各自的概率）和 over_2_5（合计 3 球及以上的概率），都是百分数。
    """
    matrix = {
        (home, away): _poisson(home, home_goals) * _poisson(away, away_goals)
        for home in range(MAX_GOALS + 1)
        for away in range(MAX_GOALS + 1)
    }
    total = sum(matrix.values())
    matrix = {score: prob / total for score, prob in matrix.items()}
    outcome = {"home": 0.0, "draw": 0.0, "away": 0.0}
    goals = {band: 0.0 for band in BANDS}
    over_2_5 = 0.0
    for (home, away), prob in matrix.items():
        outcome["home" if home > away else "away" if home < away else "draw"] += prob
        goals[band_of(home + away)] += prob
        if home + away >= 3:
            over_2_5 += prob
    # 概率相同时，总进球少的比分排在前面，再按主队进球数排序，保证每次输出顺序一致。
    ranked = sorted(matrix.items(), key=lambda item: (-item[1], sum(item[0]), item[0][0]))
    return {
        "expected_goals": {"home": home_goals, "away": away_goals},
        "probabilities": _round_percent({name: value * 100 for name, value in outcome.items()}),
        "scores": [{"score": f"{home}-{away}", "prob": round(prob * 100, 1)} for (home, away), prob in ranked[:top]],
        "total_goals_band": max(goals, key=lambda band: goals[band]),
        "total_goals": {band: round(value * 100, 1) for band, value in goals.items()},
        "over_2_5": round(over_2_5 * 100, 1),
    }


def stage_kind(stage: str) -> str:
    return "淘汰赛" if re.search(r"淘汰|附加赛|决赛|强|round of|knockout", stage, re.I) else "小组/联赛阶段"


def to_number(value: object) -> float | None:
    """接受 45、45.0、"45"、"45%"。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*%?\s*", str(value))
    return float(match.group(1)) if match else None


def cell(value: object, limit: int = 160) -> str:
    text = re.sub(r"\s*\n\s*", "；", str(value if value not in (None, "") else "-"))
    text = text.replace("|", "／")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def pct(value: float) -> str:
    return f"{value:.0f}%"


# ---------------------------------------------------------------- 记录的提取与校验


def extract_records(text: str) -> list[dict]:
    """从报告文本中取出所有 prediction-record 代码块；没有代码块时把整段文本当 JSON。"""
    found: list[dict] = []
    blocks = re.findall(r"```(?:prediction-record|json)[^\S\n]*\n(.*?)```", text, re.S)
    # 有代码块时只认代码块，避免把代码块外的同一个 JSON 再读一遍。
    candidates = blocks or [text]
    for block in candidates:
        for item in _load_json_items(block):
            if isinstance(item, dict) and "home" in item and "away" in item:
                found.append(item)
    return found


def _load_json_items(block: str) -> list:
    block = block.strip()
    try:
        return _as_list(json.loads(block))
    except json.JSONDecodeError:
        pass
    # 代码块前后混有说明文字时，按括号配对截取最外层的 JSON。
    starts = [index for index, char in enumerate(block) if char in "[{"]
    for start in starts:
        opener = block[start]
        closer = "]" if opener == "[" else "}"
        depth = 0
        for index in range(start, len(block)):
            if block[index] == opener:
                depth += 1
            elif block[index] == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return _as_list(json.loads(block[start : index + 1]))
                    except json.JSONDecodeError:
                        break
    return []


def _as_list(value: object) -> list:
    return value if isinstance(value, list) else [value]


def validate(raw: dict) -> tuple[dict, list[str]]:
    """返回 (规范化后的记录, 错误列表)。错误为空表示可以保存。"""
    record: dict = {"schema_version": SCHEMA_VERSION}
    errors: list[str] = []

    for key in ("competition", "stage", "home", "away", "confidence", "key_risk"):
        value = raw.get(key)
        record[key] = str(value).strip() if value is not None else ""
    for key in ("missing_data", "lessons_applied"):
        value = raw.get(key) or []
        if not isinstance(value, list):
            errors.append(f"{key} 必须是数组")
            value = []
        record[key] = [str(item).strip() for item in value if str(item).strip()]

    for key in ("competition", "stage", "home", "away"):
        if not record[key]:
            errors.append(f"缺少必填字段 {key}")
    if record["home"] == record["away"]:
        errors.append("home 与 away 不能是同一支球队")

    kickoff = raw.get("kickoff")
    if not parse_date(kickoff):
        errors.append("kickoff 必须是 YYYY-MM-DD 或 ISO 时间")
    record["kickoff"] = str(kickoff or "").strip()

    neutral = raw.get("neutral", False)
    if not isinstance(neutral, bool):
        errors.append("neutral 必须是 true 或 false")
    record["neutral"] = neutral

    # 胜平负概率、比分概率和总进球区间都由预期进球计算，报告里手写的同名字段不采用。
    goals = raw.get("expected_goals") or {}
    record["expected_goals"] = (
        {name: to_number(goals.get(name)) for name in ("home", "away")} if isinstance(goals, dict) else {}
    )
    home_goals, away_goals = (record["expected_goals"].get(name) for name in ("home", "away"))
    if home_goals is None or away_goals is None or home_goals < 0 or away_goals < 0:
        errors.append("expected_goals 的 home 和 away 必须是不小于 0 的数字")
    elif home_goals + away_goals == 0:
        errors.append("expected_goals 的合计必须大于 0")
    else:
        derived = derive(home_goals, away_goals)
        record.update(
            probabilities=derived["probabilities"],
            scores=derived["scores"],
            total_goals_band=derived["total_goals_band"],
            score_model=SCORE_MODEL,
        )

    if record["confidence"] not in CONFIDENCES:
        errors.append("confidence 必须是 高 / 中 / 低")

    if raw.get("model"):
        record["model"] = str(raw["model"])
    return record, errors


def match_id_for(record: dict) -> str:
    date = parse_date(record.get("kickoff")) or datetime.now().strftime("%Y-%m-%d")
    return f"{date.replace('-', '')}-{slug(record['home'])}-vs-{slug(record['away'])}"


def prepare_records(text: str) -> list[dict]:
    """提取并校验记录，不写入任何文件。status 为 ready 或 invalid。"""
    records = extract_records(text)
    if not records:
        return [{
            "status": "invalid", "label": "?", "raw": {}, "record": None,
            "errors": ["未找到 prediction-record 记录。需要 ```prediction-record 代码块，或直接传入 JSON。"],
        }]
    outcomes = []
    for raw in records:
        record, errors = validate(raw)
        outcomes.append({
            "status": "invalid" if errors else "ready",
            "label": f"{raw.get('home', '?')} vs {raw.get('away', '?')}",
            "raw": raw,
            "record": record,
            "errors": list(dict.fromkeys(errors)),
        })
    return outcomes


def report_model(text: str) -> str | None:
    """取出报告开头的 <!-- model: 名称 -->。接口保存的报告在第一行写明实际使用的模型。"""
    match = MODEL_HEADER.match(text.lstrip())
    return match.group(1).strip() if match else None


def store_records(
    outcomes: list[dict],
    records_dir: Path,
    force: bool = False,
    report: Path | None = None,
    model: str | None = None,
) -> list[dict]:
    """写入已校验的记录，并把 status 更新为处理结果。

    saved：新保存；unchanged：已有相同预测；locked：已有已开奖的记录，保持不动；
    replaced：替换了未开奖的旧预测；conflict：已有不同的未开奖预测，且未允许覆盖。

    model 是实际生成这份预测的模型，写进记录的 model 字段，复盘报告按它分组统计。
    """
    if any(outcome["status"] == "ready" for outcome in outcomes):
        records_dir.mkdir(parents=True, exist_ok=True)
    version = skill_version()
    for outcome in outcomes:
        outcome.setdefault("path", None)
        if outcome["status"] != "ready":
            continue
        raw, record = outcome["raw"], outcome["record"]
        match_id = match_id_for(record)
        record.update(
            match_id=match_id,
            skill_version=str(raw.get("skill_version") or version),
            predicted_at=now_iso(),
            result=None,
        )
        if report is not None:
            record["report"] = _display_path(report)
        if model:
            record["model"] = str(model)
        path = records_dir / f"{match_id}.json"
        outcome.update(path=path, match_id=match_id)

        if path.exists():
            existing = json.loads(path.read_text(encoding="utf-8"))
            if existing.get("result") is not None:
                outcome.update(status="locked", record=existing)
            elif existing.get("probabilities") == record["probabilities"] and existing.get("scores") == record["scores"]:
                outcome.update(status="unchanged", record=existing)
            elif not force:
                outcome["status"] = "conflict"
            else:
                _write(path, {**existing, **record})
                outcome["status"] = "replaced"
            continue

        _write(path, record)
        outcome.update(status="saved")
    return outcomes


def save_records(text: str, records_dir: Path, force: bool = False, report: Path | None = None) -> int:
    outcomes = store_records(prepare_records(text), records_dir, force, report, model=report_model(text))
    for outcome in outcomes:
        _print_outcome(outcome)
    return 1 if any(outcome["status"] in ("invalid", "conflict") for outcome in outcomes) else 0


def _print_outcome(outcome: dict) -> None:
    label = outcome["label"]
    name = outcome["path"].name if outcome.get("path") else ""
    status = outcome["status"]
    if status == "invalid":
        print(f"✗ {label} 未保存：")
        for error in outcome["errors"]:
            print(f"    - {error}")
    elif status == "saved":
        print(f"✓ {label} 已保存：{name}（胜平负概率、比分和总进球区间已按预期进球计算）")
    elif status == "unchanged":
        print(f"- {label} 已有相同预测，跳过：{name}")
    elif status == "locked":
        print(f"- {label} 已开奖，保持原记录不动：{name}")
    elif status == "replaced":
        print(f"✓ {label} 已替换旧预测：{name}")
    elif status == "conflict":
        print(f"✗ {label} 已有不同预测，未覆盖（确认要替换请加 --force）：{name}")


def _display_path(path: Path) -> str:
    """仓库内的路径显示为相对路径，方便写进记录后在别的机器上也能用。"""
    try:
        return str(path.resolve().relative_to(SKILL_DIR.parents[1]))
    except ValueError:
        return str(path.resolve())


def _write(path: Path, record: dict) -> None:
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_records(records_dir: Path) -> list[dict]:
    records = []
    for path in sorted(records_dir.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print(f"警告：跳过无法解析的文件 {path.name}", file=sys.stderr)
            continue
        record.setdefault("match_id", path.stem)
        records.append(record)
    return records


def find_records(records_dir: Path, prefix: str) -> list[Path]:
    """返回 match_id 以 prefix 开头的记录文件。"""
    return sorted(records_dir.glob(f"{prefix}*.json"))


def outcome_of(home: int, away: int) -> str:
    return "home" if home > away else "away" if home < away else "draw"


def score_rank(record: dict, home: int, away: int) -> int | None:
    """实际比分在预测比分列表中排第几位；不在列表中返回 None。"""
    actual = f"{home}-{away}"
    return next((rank for rank, item in enumerate(record["scores"], 1) if item["score"] == actual), None)


def score_prediction(record: dict, home: int, away: int) -> dict:
    probs = record["probabilities"]
    outcome = outcome_of(home, away)
    predicted = max(probs, key=probs.get)
    expected = record.get("expected_goals") or {}
    expected_total = sum(expected.values()) if expected else None  # 保存时已校验为非负数字
    goals = home + away
    return {
        "outcome": outcome,
        "predicted_outcome": predicted,
        "outcome_hit": outcome == predicted,
        "outcome_prob": probs[predicted],
        "log_loss": round(-math.log(max(probs[outcome], 0.01) / 100), 4),
        "brier": round(sum((probs[name] / 100 - (name == outcome)) ** 2 for name in OUTCOME_NAMES), 4),
        "base_log_loss": round(-math.log(max(BASELINE[outcome], 0.01) / 100), 4),
        "exact_hit": record["scores"][0]["score"] == f"{home}-{away}",
        "score_rank": score_rank(record, home, away),
        "score_list_hit": any(item["score"] == f"{home}-{away}" for item in record["scores"]),
        "total_goals": goals,
        "total_goals_band": band_of(goals),
        "total_goals_band_hit": record.get("total_goals_band") == band_of(goals),
        "expected_total_goals": round(expected_total, 2) if expected_total is not None else None,
        "goals_error": round(goals - expected_total, 2) if expected_total is not None else None,
    }


def resolve_record(
    records_dir: Path, prefix: str, score: str, note: str | None, force: bool
) -> tuple[str, Path | None, dict | None]:
    """写入实际比分和得分。返回 (状态, 文件路径, 记录)。

    状态：resolved 刚写入；unchanged 已有结果且未要求覆盖；ambiguous 前缀匹配到多条；
    not_found 没有匹配的记录；invalid_score 比分格式无法识别。
    """
    pair = parse_score(score)
    if pair is None:
        return "invalid_score", None, None
    matches = find_records(records_dir, prefix)
    if not matches:
        return "not_found", None, None
    if len(matches) > 1:
        return "ambiguous", None, None
    path = matches[0]
    record = json.loads(path.read_text(encoding="utf-8"))
    if record.get("result") is not None and not force:
        return "unchanged", path, record

    home, away = pair
    record["result"] = {
        "home": home,
        "away": away,
        "scoring": score_prediction(record, home, away),
        "note": note or "",
        "resolved_at": now_iso(),
    }
    _write(path, record)
    return "resolved", path, record


# ---------------------------------------------------------------- 统计


def resolved_cases(records: list[dict]) -> list[dict]:
    return [record for record in records if record.get("result")]


def summarize(cases: list[dict]) -> dict | None:
    if not cases:
        return None
    scorings = [case["result"]["scoring"] for case in cases]
    mean = lambda key: sum(item[key] for item in scorings) / len(cases)
    # 实际比分在预测列表中排第几位。按记录重新计算，早期记录的得分里没有这一项。
    ranks = [score_rank(case, case["result"]["home"], case["result"]["away"]) for case in cases]
    hit = lambda size: sum(rank is not None and rank <= size for rank in ranks) / len(cases) * 100
    stated = lambda size: sum(sum(item["prob"] for item in case["scores"][:size]) for case in cases) / len(cases)
    return {
        "n": len(cases),
        "hit_rate": mean("outcome_hit") * 100,
        "mean_prob": mean("outcome_prob"),
        "log_loss": mean("log_loss"),
        "brier": mean("brier"),
        "base_log_loss": mean("base_log_loss"),
        "exact_rate": hit(1),
        "top2_rate": hit(2),
        "top3_rate": hit(3),
        "list_rate": hit(5),
        "exact_prob": stated(1),
        "top2_prob": stated(2),
        "top3_prob": stated(3),
        "list_prob": stated(5),
        "band_rate": mean("total_goals_band_hit") * 100,
    }


SCORE_RANGES = (("首选比分", "exact"), ("前两位比分", "top2"), ("前三位比分", "top3"), ("前五位比分", "list"))


def favorite_bucket(case: dict) -> str:
    prob = case["result"]["scoring"]["outcome_prob"]
    return "<40%" if prob < 40 else "40-49%" if prob < 50 else "50-59%" if prob < 60 else "60%以上"


SEGMENTS = (
    ("按预测方向", lambda case: OUTCOME_NAMES[case["result"]["scoring"]["predicted_outcome"]]),
    ("按置信度", lambda case: case.get("confidence") or "未填写"),
    ("按热门程度（预测方向的概率）", favorite_bucket),
    ("按赛事", lambda case: case.get("competition") or "未填写"),
    ("按阶段类型", lambda case: stage_kind(case.get("stage") or "")),
    ("按 skill 版本", lambda case: case.get("skill_version") or "unknown"),
    ("按比分计算方式", lambda case: case.get("score_model") or "手写"),
    ("按模型", lambda case: case.get("model") or "未记录"),
)

def detect_signals(cases: list[dict], min_n: int) -> list[dict]:
    """用固定阈值找出系统性偏差。阈值是经验值，只用于提示需要人工诊断的方向。"""
    signals: list[dict] = []

    def add(code: str, title: str, detail: str, related: list[dict]) -> None:
        signals.append({"code": code, "title": title, "detail": detail, "cases": related})

    overall = summarize(cases)
    if overall["n"] >= min_n:
        diff = overall["hit_rate"] - overall["mean_prob"]
        if abs(diff) >= 8:
            add("S1", "整体概率偏自信" if diff < 0 else "整体概率偏保守",
                f"预测方向平均概率 {overall['mean_prob']:.0f}%，实际命中率 {overall['hit_rate']:.0f}%（相差 {diff:+.0f} 个百分点，n={overall['n']}）", cases)

        draw_prob = sum(case["probabilities"]["draw"] for case in cases) / len(cases)
        draw_rate = sum(case["result"]["scoring"]["outcome"] == "draw" for case in cases) / len(cases) * 100
        diff = draw_prob - draw_rate
        if abs(diff) >= 8:
            add("S2", "平局概率偏低" if diff < 0 else "平局概率偏高",
                f"预测平局平均概率 {draw_prob:.0f}%，实际平局率 {draw_rate:.0f}%（相差 {diff:+.0f} 个百分点，n={len(cases)}）", cases)

    favorites = [case for case in cases if case["result"]["scoring"]["outcome_prob"] >= 60]
    if len(favorites) >= min_n:
        stats = summarize(favorites)
        diff = stats["hit_rate"] - stats["mean_prob"]
        if abs(diff) >= 10:
            add("S3", "热门方向过度自信" if diff < 0 else "热门方向信心不足",
                f"概率 60% 以上的预测：平均概率 {stats['mean_prob']:.0f}%，实际命中率 {stats['hit_rate']:.0f}%（相差 {diff:+.0f} 个百分点，n={stats['n']}）", favorites)

    with_goals = [case for case in cases if case["result"]["scoring"]["goals_error"] is not None]
    if len(with_goals) >= min_n:
        expected = sum(case["result"]["scoring"]["expected_total_goals"] for case in with_goals) / len(with_goals)
        actual = sum(case["result"]["scoring"]["total_goals"] for case in with_goals) / len(with_goals)
        diff = expected - actual
        if abs(diff) >= 0.4:
            add("S4", "预期进球偏高" if diff > 0 else "预期进球偏低",
                f"平均预期总进球 {expected:.2f}，实际 {actual:.2f}（相差 {diff:+.2f}，n={len(with_goals)}）", with_goals)

    high = [case for case in cases if case.get("confidence") == "高"]
    low = [case for case in cases if case.get("confidence") == "低"]
    if len(high) >= min_n and len(low) >= min_n:
        high_rate = summarize(high)["hit_rate"]
        low_rate = summarize(low)["hit_rate"]
        if high_rate - low_rate < 10:
            add("S5", "置信度没有区分度",
                f"高置信度命中率 {high_rate:.0f}%（n={len(high)}），低置信度命中率 {low_rate:.0f}%（n={len(low)}），差距不足 10 个百分点", high + low)

    return signals


def _segment_table(cases: list[dict], key, min_n: int = MIN_SAMPLE) -> list[str]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for case in cases:
        groups[key(case)].append(case)
    lines = ["| 分组 | 场次 | 方向命中率 | 平均预测概率 | 对数损失 | 首选比分命中 |", "|---|---|---|---|---|---|"]
    for name in sorted(groups, key=lambda item: -len(groups[item])):
        stats = summarize(groups[name])
        flag = "" if stats["n"] >= min_n else "（样本少）"
        lines.append(
            f"| {name}{flag} | {stats['n']} | {stats['hit_rate']:.0f}% | {stats['mean_prob']:.0f}% | {stats['log_loss']:.3f} | {stats['exact_rate']:.0f}% |"
        )
    return lines


def build_report(records: list[dict], min_n: int) -> tuple[str, list[dict]]:
    cases = resolved_cases(records)
    pending = len(records) - len(cases)
    lines = ["# 比分预测复盘报告", "", f"- 生成时间：{now_iso()}", f"- 已开奖：{len(cases)} 场；待开奖：{pending} 场"]
    if not cases:
        lines += ["", "还没有已开奖的预测。用 `resolve <match_id> <实际比分>` 记录结果后再复盘。"]
        return "\n".join(lines), []

    overall = summarize(cases)
    base_hit = sum(case["result"]["scoring"]["outcome"] == "home" for case in cases) / len(cases) * 100
    with_goals = [case for case in cases if case["result"]["scoring"]["goals_error"] is not None]
    expected = sum(case["result"]["scoring"]["expected_total_goals"] for case in with_goals) / len(with_goals) if with_goals else 0
    actual = sum(case["result"]["scoring"]["total_goals"] for case in with_goals) / len(with_goals) if with_goals else 0
    draw_prob = sum(case["probabilities"]["draw"] for case in cases) / len(cases)
    draw_rate = sum(case["result"]["scoring"]["outcome"] == "draw" for case in cases) / len(cases) * 100
    versions = sorted({case.get("skill_version") or "unknown" for case in cases})

    lines += [
        "",
        "## 总览",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 方向命中率 | {overall['hit_rate']:.0f}%（{round(overall['hit_rate'] * overall['n'] / 100)}/{overall['n']}） |",
        f"| 对照：始终预测主胜的命中率 | {base_hit:.0f}% |",
        f"| 平均对数损失（越低越好） | {overall['log_loss']:.3f} |",
        f"| 对照：固定概率（主 45 / 平 25 / 客 30）的对数损失 | {overall['base_log_loss']:.3f} |",
        f"| 平均 Brier 分数（越低越好） | {overall['brier']:.3f} |",
        f"| 总进球区间命中率 | {overall['band_rate']:.0f}% |",
        f"| 平均预期总进球 / 实际总进球 | {expected:.2f} / {actual:.2f} |",
        f"| 预测平局平均概率 / 实际平局率 | {draw_prob:.0f}% / {draw_rate:.0f}% |",
        f"| 涉及的 skill 版本 | {', '.join(versions)} |",
        "",
        "## 比分命中率",
        "",
        "命中率长期低于模型给出的概率，说明比分概率给高了；长期高于它，说明给低了。样本少于 30 场时两列的差距多半来自随机波动。",
        "",
        "| 范围 | 命中率 | 模型给出的平均概率 |",
        "|---|---|---|",
    ]
    for label, key in SCORE_RANGES:
        hits = round(overall[f"{key}_rate"] * overall["n"] / 100)
        lines.append(f"| {label}命中率 | {overall[f'{key}_rate']:.0f}%（{hits}/{overall['n']}） | {overall[f'{key}_prob']:.0f}% |")
    lines += [
        "",
        "## 分段统计",
        "",
    ]
    for title, key in SEGMENTS:
        lines += [f"### {title}", *_segment_table(cases, key), ""]

    signals = detect_signals(cases, min_n)
    lines += ["## 自动检测到的偏差信号", "", f"（每组至少 {min_n} 场才判定；阈值是经验值，只提示需要诊断的方向）", ""]
    if signals:
        lines += [f"- **{signal['code']} {signal['title']}**：{signal['detail']}" for signal in signals]
    else:
        lines.append("未检测到明显偏差，或样本量还不足以判定。")
    lines += ["", "## 已应用经验的生效情况", ""]
    applied: dict[str, list[dict]] = defaultdict(list)
    for case in cases:
        for lesson in case.get("lessons_applied") or []:
            applied[lesson].append(case)
    if applied:
        lines += ["| 经验编号 | 场次 | 方向命中率 | 平均预测概率 | 对数损失 |", "|---|---|---|---|---|"]
        for lesson in sorted(applied):
            stats = summarize(applied[lesson])
            lines.append(f"| {lesson} | {stats['n']} | {stats['hit_rate']:.0f}% | {stats['mean_prob']:.0f}% | {stats['log_loss']:.3f} |")
    else:
        lines.append("没有记录带有经验编号。")
    return "\n".join(lines) + "\n", signals


CASE_HEADER = ["| match_id | 赛事 / 阶段 | 对阵 | 主胜 / 平 / 客胜 | 比分（概率） | 预期进球 | 置信度 | 实际 | 关键风险 | 赛后备注 |",
               "|---|---|---|---|---|---|---|---|---|---|"]


def _case_row(case: dict) -> str:
    probs = case["probabilities"]
    scores = "、".join(f"{item['score']}（{item['prob']:g}%）" for item in case["scores"])
    goals = case.get("expected_goals") or {}
    expected = f"{goals.get('home', 0):g}-{goals.get('away', 0):g}" if goals else "-"
    result = case["result"]
    return " | ".join(
        [
            case["match_id"],
            cell(f"{case.get('competition', '')} / {case.get('stage', '')}"),
            f"{case['home']} vs {case['away']}",
            f"{probs['home']} / {probs['draw']} / {probs['away']}",
            cell(scores),
            expected,
            case.get("confidence", ""),
            f"{result['home']}-{result['away']}",
            cell(case.get("key_risk")),
            cell(result.get("note")),
        ]
    )


def build_pack(records: list[dict], min_n: int) -> str:
    report, signals = build_report(records, min_n)
    cases = resolved_cases(records)
    lines = [report, "---", "", "# 诊断证据包", "", "下面的案例表用于逐场核对：偏差是赛前可知的系统性错误，还是临场随机事件。完整记录在 data/match-prediction/records/<match_id>.json。", ""]
    for signal in signals:
        lines += [f"## 信号 {signal['code']}：{signal['title']}", "", signal["detail"], "", *CASE_HEADER]
        lines += [_case_row(case) for case in signal["cases"]]
        lines.append("")
    lines += ["## 全部已开奖案例", "", *CASE_HEADER]
    lines += [_case_row(case) for case in cases]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 命令行


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="比分预测的记录、打分与诊断工具")
    parser.add_argument("--records-dir", type=Path, default=DEFAULT_RECORDS_DIR, help="记录目录（默认 data/match-prediction/records）")
    commands = parser.add_subparsers(dest="command", required=True)

    save = commands.add_parser("save", help="从报告或 JSON 中提取预测记录并保存")
    save.add_argument("--file", type=Path, help="包含 prediction-record 代码块的文件；省略时从标准输入读取")
    save.add_argument("--force", action="store_true", help="已有不同的未开奖预测时替换它")

    listing = commands.add_parser("list", help="列出预测记录")
    listing.add_argument("--pending", action="store_true", help="只列出待开奖的记录")

    settle = commands.add_parser("resolve", help="记录实际比分并打分")
    settle.add_argument("match_id", help="match_id 或它的前缀")
    settle.add_argument("score", help="90 分钟内的实际比分，如 2-1")
    settle.add_argument("--note", help="赛后备注：比分为何与预测不同")
    settle.add_argument("--force", action="store_true", help="覆盖已记录的结果")

    review = commands.add_parser("report", help="输出整体与分段统计、偏差信号")
    review.add_argument("--min-n", type=int, default=MIN_SAMPLE, help=f"判定偏差信号所需的最少场次（默认 {MIN_SAMPLE}）")
    pack = commands.add_parser("pack", help="输出报告加逐场案例，供诊断使用")
    pack.add_argument("--min-n", type=int, default=MIN_SAMPLE, help=f"判定偏差信号所需的最少场次（默认 {MIN_SAMPLE}）")
    pack.add_argument("--out", type=Path, help="同时写入该文件")

    calc = commands.add_parser("derive", help="由两队的预期进球计算胜平负概率、比分概率和总进球区间")
    calc.add_argument("home_goals", type=float, help="主队预期进球，如 1.6")
    calc.add_argument("away_goals", type=float, help="客队预期进球，如 1.2")
    calc.add_argument("--top", type=int, default=5, help="列出概率最高的几个比分（默认 5）")
    calc.add_argument("--json", action="store_true", help="以 JSON 输出，字段与预测记录一致")

    args = parser.parse_args(argv)
    records_dir: Path = args.records_dir

    if args.command == "derive":
        if not all(0 <= value <= MAX_GOALS for value in (args.home_goals, args.away_goals)) or args.top < 1:
            parser.error("预期进球必须在 0 到 10 之间，--top 不小于 1")
        if args.home_goals + args.away_goals == 0:
            parser.error("两队的预期进球不能都是 0")
        result = derive(args.home_goals, args.away_goals, args.top)
        if args.json:
            fields = ("expected_goals", "probabilities", "scores", "total_goals_band", "total_goals", "over_2_5")
            print(json.dumps({field: result[field] for field in fields}, ensure_ascii=False, indent=2))
            return 0
        home, away = result["expected_goals"].values()
        probs = result["probabilities"]
        goals = "、".join(f"{band} {prob:g}%" for band, prob in result["total_goals"].items())
        print(f"预期进球：主队 {home:g}，客队 {away:g}（合计 {home + away:g}）")
        print(f"主胜 / 平局 / 客胜：{probs['home']}% / {probs['draw']}% / {probs['away']}%")
        print(f"总进球区间：{goals}；最可能的是 {result['total_goals_band']}；3 球及以上 {result['over_2_5']:g}%")
        print("比分概率：")
        for rank, item in enumerate(result["scores"], 1):
            print(f"  {rank}. {item['score']:<6}{item['prob']:g}%")
        return 0

    if args.command == "save":
        if args.file:
            text = args.file.read_text(encoding="utf-8")
        elif not sys.stdin.isatty():
            text = sys.stdin.read()
        else:
            parser.error("请用 --file 指定报告文件，或通过管道传入内容")
        return save_records(text, records_dir, args.force, args.file)

    if args.command == "list":
        records = load_records(records_dir)
        if args.pending:
            records = [record for record in records if not record.get("result")]
        print(f"共 {len(records)} 条{'待开奖' if args.pending else ''}记录：")
        for record in records:
            probs = record["probabilities"]
            top = record["scores"][0]["score"] if record.get("scores") else "?"
            status = "已开奖" if record.get("result") else "待开奖"
            print(f"  [{status}] {record['match_id']}  {record['home']} vs {record['away']}  "
                  f"{probs['home']}/{probs['draw']}/{probs['away']}  首选 {top}  置信度 {record.get('confidence', '-')}")
        return 0

    if args.command == "resolve":
        status, path, record = resolve_record(records_dir, args.match_id, args.score, args.note, args.force)
        if status == "invalid_score":
            print(f"无法识别比分 “{args.score}”，请使用 2-1 这样的格式。")
            return 1
        if status == "not_found":
            print(f"没有找到 match_id 以 “{args.match_id}” 开头的记录。可先用 list --pending 查看待开奖预测。")
            return 1
        if status == "ambiguous":
            print(f"match_id “{args.match_id}” 匹配到多条记录，请写得更完整：")
            for candidate in find_records(records_dir, args.match_id):
                print(f"  - {candidate.stem}")
            return 1
        if status == "unchanged":
            print(f"{path.stem} 已记录过结果，未覆盖（确认要更正请加 --force）。")
            return 1
        scoring = record["result"]["scoring"]
        verdict = "方向正确" if scoring["outcome_hit"] else "方向错误"
        print(f"✓ {record['home']} vs {record['away']}：实际 {record['result']['home']}-{record['result']['away']}，"
              f"{verdict}（对数损失 {scoring['log_loss']}）")
        return 0

    records = load_records(records_dir)
    if args.command == "report":
        print(build_report(records, args.min_n)[0], end="")
        return 0

    pack = build_pack(records, args.min_n)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(pack, encoding="utf-8")
        print(f"证据包已写入 {args.out}")
    else:
        print(pack, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())

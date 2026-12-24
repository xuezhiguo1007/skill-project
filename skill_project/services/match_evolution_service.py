"""比分预测 skill 的自进化：从已开奖预测中诊断偏差，提出修改，确认后写入 skill。

对应 skills/match-score-prediction/references/evolution-playbook.md 的第 3 到 7 步。
evolve 默认只返回诊断和修改建议；apply 为 true 时才写入文件，沿用“修改需要确认”的约定。
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from skill_project import SKILLS_DIR
from skill_project.core.config import SETTINGS
from skill_project.services import match_prediction_service as prediction
from skill_project.services.skill_service import run_validation

matchpred = prediction.matchpred
logger = prediction.logger
SKILL_DIR = SKILLS_DIR / prediction.SKILL_NAME
# 一次复盘最多修改的条目数，见 evolution-playbook.md 第 5 步。
MAX_CHANGES = 2
# text_edit 可以修改的文件。lessons.md 只能通过 lesson_add / lesson_revise 修改，
# CHANGELOG.md 和版本号由本模块维护。
TEXT_EDIT_TARGETS = ("SKILL.md", "template.md", "references/competitions.md")
LESSON_HEADING = re.compile(r"^### (L-\d{3}) (.+)$", re.M)
# 写进变更记录，用来判断下一次复盘的时机：每满 min_n 场已开奖预测复盘一次。
REVIEW_MARK = re.compile(r"^- 复盘范围：已开奖 (\d+) 场", re.M)
VERSION_LINE = re.compile(r'^version:[ \t]*"?([^"\n]+)"?[ \t]*$', re.M)
VERSION_FIELD = re.compile(r"^version\s*:", re.M)


# ---------------------------------------------------------------- 修改的数据结构


class LessonChange(BaseModel):
    """在 references/lessons.md 新增一条经验，或整条替换已有的经验。"""

    kind: Literal["lesson_add", "lesson_revise"]
    lesson_id: str | None = Field(default=None, description="lesson_revise 时必填，如 L-001")
    title: str = Field(min_length=1, description="经验的标题")
    status: Literal["生效", "复核中", "已撤销"]
    evidence: str = Field(min_length=1, description="偏差信号编号和具体数字，含样本量")
    rule: str = Field(min_length=1, description="预测时具体要做什么")
    scope: str = Field(min_length=1, description="适用范围，不限则写“全部赛事”")
    expected_effect: str = Field(default="", description="预期改善哪个指标")


class CompetitionChange(BaseModel):
    """在 references/competitions.md 新增一个赛事条目。"""

    kind: Literal["competition_add"]
    name: str = Field(min_length=1, description="赛事名称，作为条目的二级标题")
    competition_type: str = Field(min_length=1, description="国家队赛事 / 俱乐部跨国赛事 / 国内联赛 / 国内杯赛")
    format_notes: str = Field(min_length=1, description="赛制要点")
    factors: list[str] = Field(min_length=1, description="分析时必须检查的因素")
    summary: str = Field(min_length=1, description="写入变更记录的一句说明")
    evidence: str = Field(min_length=1)
    expected_effect: str = ""


class TextChange(BaseModel):
    """精确替换 SKILL.md、template.md 或 competitions.md 中的一段文字。"""

    kind: Literal["text_edit"]
    target: str = Field(description="文件路径：" + " / ".join(TEXT_EDIT_TARGETS))
    old_text: str = Field(min_length=1, description="要替换的原文，必须与文件中的文字完全一致且只出现一次")
    new_text: str = Field(min_length=1, description="替换后的文字")
    summary: str = Field(min_length=1, description="写入变更记录的一句说明")
    evidence: str = Field(min_length=1)
    expected_effect: str = ""


Change = Annotated[LessonChange | CompetitionChange | TextChange, Field(discriminator="kind")]
CHANGE_ADAPTER = TypeAdapter(Change)


class DiagnosisItem(BaseModel):
    signal: str = Field(default="", description="对应的偏差信号编号，如 S4")
    systematic: bool = Field(description="是否属于赛前可知的系统性错误")
    reasoning: str = Field(min_length=1, description="共同原因、赛前能否知道、是否已被已有条目覆盖")


# ---------------------------------------------------------------- 读取与校验


def read_version(skill_dir: Any) -> str:
    match = VERSION_LINE.search((skill_dir / "SKILL.md").read_text(encoding="utf-8"))
    return match.group(1).strip() if match else "unknown"


def check_review_window(changelog: str, resolved: int, min_n: int) -> None:
    """写入前的门槛：已开奖满 min_n 场，并且距上次自进化复盘又新增了 min_n 场。不满足时抛出 ValueError。"""
    if resolved < min_n:
        raise ValueError(f"已开奖 {resolved} 场，不满 {min_n} 场，按复盘流程不修改 skill")
    previous = REVIEW_MARK.search(changelog)
    if previous:
        last = int(previous.group(1))
        if resolved - last < min_n:
            raise ValueError(
                f"上次自进化复盘时已开奖 {last} 场，目前 {resolved} 场，新增 {resolved - last} 场。"
                f"每满 {min_n} 场复盘一次，这次不修改 skill"
            )


def parse_changes(raw_changes: list) -> list[dict]:
    """把模型给出的修改逐条解析成数据结构。格式不合规的保留在结果里，状态标为 invalid。"""
    items: list[dict] = []
    for index, raw in enumerate(raw_changes):
        item: dict = {"change": None, "status": "invalid", "message": "", "lesson_id": None, "summary": ""}
        if index >= MAX_CHANGES:
            item["message"] = f"一次复盘最多修改 {MAX_CHANGES} 处，这条没有采纳"
        elif isinstance(raw, BaseModel):
            # 调用方传回的、请求体已经解析过的修改。
            item.update(change=raw, status="valid")
        elif isinstance(raw, dict):
            try:
                item.update(change=CHANGE_ADAPTER.validate_python(raw), status="valid")
            except ValidationError as exc:
                item["message"] = "格式不合规：" + "；".join(
                    f"{'.'.join(str(part) for part in error['loc'])} {error['msg']}" for error in exc.errors()
                )
        else:
            item["message"] = "格式不合规：每条修改必须是一个对象"
        items.append(item)
    return items


def entries_offset(text: str) -> int:
    """返回经验条目起始处的下标：代码块之外第一条分隔线“---”之后。之前的内容是格式说明，其中的示例标题不算条目。"""
    in_fence = False
    offset = 0
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        elif not in_fence and line.strip() == "---":
            return offset + len(line)
        offset += len(line)
    return 0


def plan_changes(items: list[dict], skill_dir: Any, resolved: int) -> dict[str, str]:
    """校验每条修改，并算出写入后各文件的内容。状态为 invalid 的修改不会进入文件内容。

    直接修改 items 中每条的状态、说明和写入变更记录的摘要；返回 {文件名: 写入后的内容}。
    """
    contents = {
        name: (skill_dir / name).read_text(encoding="utf-8")
        for name in ("references/lessons.md", "references/competitions.md")
    }
    lessons = contents["references/lessons.md"]
    entries = lessons[entries_offset(lessons):]
    known = {match.group(1): match.group(2).strip() for match in LESSON_HEADING.finditer(entries)}
    next_number = max((int(lesson_id[2:]) for lesson_id in known), default=0) + 1
    today = f"{datetime.now():%Y-%m-%d}"

    for item in items:
        change = item["change"]
        if item["status"] != "valid":
            continue
        try:
            if isinstance(change, LessonChange):
                if change.kind == "lesson_add":
                    if change.status != "生效":
                        raise ValueError("新增经验的状态必须是“生效”")
                    lesson_id = f"L-{next_number:03d}"
                    entry = (
                        f"### {lesson_id} {change.title}\n\n"
                        f"- 状态：{change.status}\n"
                        f"- 来源：skill 版本 {read_version(skill_dir)}，{today}，复盘时已开奖 {resolved} 场\n"
                        f"- 证据：{change.evidence}\n- 规则：{change.rule}\n- 适用范围：{change.scope}\n"
                    )
                    contents["references/lessons.md"] = (
                        contents["references/lessons.md"].rstrip("\n") + "\n\n" + entry
                    )
                    next_number += 1
                else:
                    lesson_id = change.lesson_id or ""
                    if lesson_id not in known:
                        raise ValueError(f"references/lessons.md 中没有经验 {lesson_id or '（未填写）'}")
                    contents["references/lessons.md"] = replace_lesson(
                        contents["references/lessons.md"], lesson_id, change, skill_dir, today, resolved
                    )
                item["lesson_id"] = lesson_id
                item["summary"] = (
                    f"`references/lessons.md` 新增经验 {lesson_id}：{change.title}" if change.kind == "lesson_add"
                    else f"`references/lessons.md` 修订经验 {lesson_id}：{change.title}（状态：{change.status}）"
                )
            elif isinstance(change, CompetitionChange):
                text = contents["references/competitions.md"]
                if re.search(rf"^## {re.escape(change.name)}\s*$", text, re.M):
                    raise ValueError(f"references/competitions.md 中已有赛事“{change.name}”")
                factors = "\n".join(f"  {index}. {factor}" for index, factor in enumerate(change.factors, 1))
                contents["references/competitions.md"] = (
                    text.rstrip("\n") + f"\n\n## {change.name}\n\n- 类型：{change.competition_type}\n"
                    f"- 赛制要点：{change.format_notes}\n- 分析时必须检查的因素：\n{factors}\n"
                )
                item["summary"] = change.summary
            else:
                if change.target not in TEXT_EDIT_TARGETS:
                    raise ValueError(f"text_edit 只能修改 {'、'.join(TEXT_EDIT_TARGETS)}")
                current = contents.get(change.target) or (skill_dir / change.target).read_text(encoding="utf-8")
                found = current.count(change.old_text)
                if found != 1:
                    raise ValueError(
                        f"在 {change.target} 中找不到要替换的原文" if not found
                        else f"要替换的原文在 {change.target} 中出现了 {found} 次，无法确定替换哪一处"
                    )
                if change.target == "SKILL.md" and VERSION_FIELD.search(f"{change.old_text}\n{change.new_text}"):
                    raise ValueError("SKILL.md 的版本号由接口维护，不能通过 text_edit 修改")
                contents[change.target] = current.replace(change.old_text, change.new_text, 1)
                item["summary"] = change.summary
        except (ValueError, OSError) as exc:
            item.update(status="invalid", message=str(exc))
    return contents


def replace_lesson(text: str, lesson_id: str, change: LessonChange, skill_dir: Any, today: str, resolved: int) -> str:
    """保留经验编号和最初的来源，整条替换标题和内容。"""
    for match in LESSON_HEADING.finditer(text, entries_offset(text)):
        if match.group(1) != lesson_id:
            continue
        following = LESSON_HEADING.search(text, match.end())
        end = following.start() if following else len(text)
        origin = re.search(r"^- 来源：(.+)$", text[match.end():end], re.M)
        source = f"{origin.group(1).strip()}；{today} 修订（当时已开奖 {resolved} 场）" if origin else (
            f"skill 版本 {read_version(skill_dir)}，{today}，复盘时已开奖 {resolved} 场"
        )
        entry = (
            f"### {lesson_id} {change.title}\n\n- 状态：{change.status}\n- 来源：{source}\n"
            f"- 证据：{change.evidence}\n- 规则：{change.rule}\n- 适用范围：{change.scope}\n"
        )
        # 条目之间空一行；最后一条后面只保留一个换行。
        tail = text[end:]
        head = text[:match.start()].rstrip("\n") + "\n\n"
        return head + entry + ("\n\n" + tail.lstrip("\n") if tail.strip() else "")
    return text


def bump_version(version: str, minor: bool) -> str:
    """只新增经验或赛事条目时末位加 1；改动权重、步骤或模板时中间位加 1。"""
    parts = version.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValueError(f"SKILL.md 的版本号“{version}”无法识别，应为 x.y.z 的形式")
    major, middle, last = (int(part) for part in parts)
    return f"{major}.{middle + 1}.0" if minor else f"{major}.{middle}.{last + 1}"


def changelog_entry(items: list[dict], version: str, resolved: int, min_n: int, model: str | None) -> str:
    changes = [item["change"] for item in items]
    notes = [f"- {item['summary']}" for item in items]
    notes.append("- 依据：" + "；".join(dict.fromkeys(change.evidence for change in changes)))
    effects = list(dict.fromkeys(change.expected_effect for change in changes if change.expected_effect))
    if effects:
        notes.append("- 预期改善：" + "；".join(effects))
    notes.append(f"- 复盘范围：已开奖 {resolved} 场（复盘门槛 {min_n} 场）")
    notes.append("- 写入方式：自进化接口" + (f"，模型 {model}" if model else ""))
    return f"## {version}（{datetime.now():%Y-%m-%d}）\n\n" + "\n".join(notes) + "\n"


def write_changes(
    skill_dir: Any, contents: dict[str, str], items: list[dict], resolved: int, min_n: int, model: str | None
) -> dict[str, Any]:
    """写入校验通过的修改：各文件的内容、SKILL.md 的版本号和 CHANGELOG.md。任何一步出错都不写入文件。"""
    previous = read_version(skill_dir)
    version = bump_version(previous, any(isinstance(item["change"], TextChange) for item in items))
    skill_text, count = VERSION_LINE.subn(
        f'version: "{version}"',
        contents.get("SKILL.md") or (skill_dir / "SKILL.md").read_text(encoding="utf-8"),
        count=1,
    )
    if count != 1:
        raise ValueError("SKILL.md 中没有找到可识别的 version 字段，没有写入任何文件")

    changelog = (skill_dir / "CHANGELOG.md").read_text(encoding="utf-8")
    index = changelog.find("\n## ")
    if index == -1:
        raise ValueError("CHANGELOG.md 中没有找到版本条目的位置，没有写入任何文件")
    entry = changelog_entry(items, version, resolved, min_n, model)

    written = dict(contents, **{
        "SKILL.md": skill_text,
        "CHANGELOG.md": changelog[:index] + "\n" + entry + changelog[index:],
    })
    for name, text in written.items():
        path = skill_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return {"previous_version": previous, "version": version, "changelog": entry}


# ---------------------------------------------------------------- 诊断


def build_review_prompt(pack: str, skill_dir: Any, resolved: int, min_n: int) -> str:
    lessons = (skill_dir / "references" / "lessons.md").read_text(encoding="utf-8")
    today = f"{datetime.now():%Y-%m-%d}"
    return f"""今天是 {today}。请对足球比分预测 skill（match-score-prediction，当前版本 {read_version(skill_dir)}）做一次复盘诊断：从已开奖预测与实际结果的偏差中找出预测踩过的坑，并提出修改这个 skill 的建议。

## 背景

- 这个 skill 把每次预测保存成记录，开奖后打分。下面是已开奖 {resolved} 场的证据包：复盘报告、每个偏差信号的案例表和全部已开奖案例。
- 这次诊断对应 references/evolution-playbook.md 的第 3、4、7 步：判断偏差是不是系统性错误，选择最小的修改，复查已有经验。

## 证据包

{pack}
## 当前的经验条目（references/lessons.md）

{lessons}
## 诊断要求

1. 逐个信号回答三个问题：(a) 相关案例有没有共同的原因，可以从各场的“关键风险”、预期进球、比分概率和实际比分入手；(b) 这个原因在开球前能否知道。能知道的属于系统性错误，可以改进；红牌、折射进球这类临场事件属于随机波动，不能据此修改规则；(c) 这个原因是否已经被 lessons.md 或 competitions.md 中的条目覆盖。已覆盖但仍出错的，修订原条目，不新增。
2. 复查已应用的经验：报告“已应用经验的生效情况”中，应用某条经验后已满 {min_n} 场、偏差仍然存在的，用 lesson_revise 把它的状态改为“复核中”，并重新给出规则。
3. 只有存在赛前可知的系统性错误时才提出修改。证据不足时 changes 写成空数组。不要为了有进化而修改规则，不要根据一场冷门添加规则，不要写入与已有条目作用相反的经验。
4. 一次最多提出 {MAX_CHANGES} 处修改，按下面的优先顺序选择：lessons.md 新增或修订经验；competitions.md 补充赛事因素；SKILL.md 增加必须搜索的信息；调整权重表；修改模板（最后才考虑）。
5. 经验的 evidence 写明偏差信号编号、具体数字和样本量；rule 写明预测时具体要做什么。经验的“来源”由服务端填写，不需要输出。
6. 不要重写整个 SKILL.md。修改 SKILL.md、template.md 或 competitions.md 的已有内容时使用 text_edit，old_text 必须与文件中的文字完全一致。

## 运行约束

- 你只负责诊断和提出建议。不要写入或修改任何文件，不要运行保存或复盘的命令。
- 需要更多背景时，可以读取 skills/match-score-prediction 下的文件，以及证据包中案例对应的 data/match-prediction/records/<match_id>.json 和它指向的报告。
- 先用中文 Markdown 写出诊断说明，最后附上 proposal-record 代码块。

## 输出格式

报告末尾附一个 proposal-record 代码块，里面是一个 JSON 对象。下面列出了全部修改类型的写法，实际输出时只保留需要的类型，没有修改时 changes 写成 []：

```json
{{
  "conclusion": "一句话结论",
  "diagnosis": [
    {{"signal": "S4", "systematic": true, "reasoning": "共同的原因；赛前能否知道；是否已被已有条目覆盖"}}
  ],
  "changes": [
    {{
      "kind": "lesson_add",
      "title": "经验的标题",
      "status": "生效",
      "evidence": "偏差信号编号和具体数字，含样本量",
      "rule": "预测时具体要做什么",
      "scope": "适用范围，不限则写“全部赛事”",
      "expected_effect": "预期改善哪个指标"
    }},
    {{
      "kind": "lesson_revise",
      "lesson_id": "L-001",
      "title": "修订后的标题",
      "status": "复核中",
      "evidence": "...",
      "rule": "...",
      "scope": "...",
      "expected_effect": "..."
    }},
    {{
      "kind": "competition_add",
      "name": "赛事名称",
      "competition_type": "国内联赛",
      "format_notes": "赛制要点",
      "factors": ["分析时必须检查的因素"],
      "summary": "写入变更记录的一句说明",
      "evidence": "...",
      "expected_effect": "..."
    }},
    {{
      "kind": "text_edit",
      "target": "SKILL.md",
      "old_text": "要替换的原文，必须与文件中的文字完全一致",
      "new_text": "替换后的文字",
      "summary": "写入变更记录的一句说明",
      "evidence": "...",
      "expected_effect": "..."
    }}
  ]
}}
```
"""


def extract_proposal(text: str) -> dict:
    """取出回复里带 changes 的 JSON 对象，优先读代码块里的内容。"""
    blocks = re.findall(r"```(?:proposal-record|json)[^\S\n]*\n(.*?)```", text, re.S)
    decoder = json.JSONDecoder()
    for block in blocks or [text]:
        for start, char in enumerate(block):
            if char != "{":
                continue
            try:
                answer, _ = decoder.raw_decode(block, start)
            except ValueError:
                continue
            if isinstance(answer, dict) and isinstance(answer.get("changes"), list):
                return answer
    raise ValueError("模型的回复中没有可识别的 proposal-record JSON 对象")


def evolve(
    apply: bool = False,
    changes: list | None = None,
    min_n: int = matchpred.MIN_SAMPLE,
    model_name: str | None = None,
    records_dir: Any = prediction.RECORDS_DIR,
    skill_dir: Any = SKILL_DIR,
    runner: Any = run_validation,
) -> dict[str, Any]:
    """复盘已开奖的预测，诊断偏差并提出修改；apply 为 true 时写入 skill。

    - 不传 changes：调用模型诊断，返回诊断说明和修改建议。
    - 传入 changes：不调用模型，写入调用方确认（可以修改过）的修改，此时 apply 必须为 true。
    """
    records = matchpred.load_records(records_dir)
    resolved = len(matchpred.resolved_cases(records))
    # 信号里的 cases 是完整的记录，返回给调用方时只保留编号、标题和说明。
    signals = [{key: value for key, value in signal.items() if key != "cases"}
               for signal in matchpred.build_report(records, min_n)[1]]
    version = read_version(skill_dir)
    result: dict[str, Any] = {
        "model": None,
        "resolved_matches": resolved,
        "signals": signals,
        "pack": matchpred.build_pack(records, min_n),
        "conclusion": "",
        "diagnosis": [],
        "changes": [],
        "previous_version": version,
        "version": version,
        "applied": False,
        "changelog": None,
        "message": "",
    }
    changelog = (skill_dir / "CHANGELOG.md").read_text(encoding="utf-8")

    if changes is not None:
        if not apply:
            raise ValueError("传入 changes 时需要同时把 apply 设为 true；只查看修改建议时不要传 changes")
        check_review_window(changelog, resolved, min_n)
        items = parse_changes(changes)
        contents = plan_changes(items, skill_dir, resolved)
        rejected = [item for item in items if item["status"] == "invalid"]
        if rejected:
            raise ValueError("修改没有通过校验，没有写入任何文件。" + "；".join(
                f"{item['summary'] or f'第 {number} 处修改'}：{item['message']}" for number, item in enumerate(rejected, 1)
            ))
        result.update(changes=items, applied=True, message=f"已写入 {len(items)} 处修改",
                      **write_changes(skill_dir, contents, items, resolved, min_n, None))
        return result

    if resolved < min_n:
        result["message"] = f"已开奖 {resolved} 场，不满 {min_n} 场，按复盘流程不诊断也不修改 skill"
        return result
    if not signals:
        result["message"] = "已开奖的预测中没有检测到偏差信号，不需要修改 skill"
        return result
    if apply:
        check_review_window(changelog, resolved, min_n)

    model = model_name or SETTINGS.default_model
    prompt = build_review_prompt(result["pack"], skill_dir, resolved, min_n)
    logger.info("[evolve] 开始诊断，已开奖 %d 场，偏差信号 %d 条，模型 %s", resolved, len(signals), model)
    started = time.time()
    response = runner(
        prompt=prompt,
        model_name=model_name,
        scenario=prediction.SKILL_NAME,
        config={"recursion_limit": prediction.MAX_AGENT_STEPS},
    )["response"]
    logger.info("[evolve] 诊断结束，用时 %.1f 秒，回复 %d 字", time.time() - started, len(response))
    try:
        proposal = extract_proposal(response)
    except ValueError as exc:
        raise ValueError(f"{exc}，没有写入任何文件") from exc

    items = parse_changes(proposal["changes"])
    contents = plan_changes(items, skill_dir, resolved)
    diagnosis = []
    for raw in proposal.get("diagnosis") or []:
        try:
            diagnosis.append(DiagnosisItem.model_validate(raw).model_dump())
        except ValidationError:
            continue
    rejected = [item for item in items if item["status"] == "invalid"]
    result.update(model=model, conclusion=str(proposal.get("conclusion") or ""), diagnosis=diagnosis, changes=items)
    if not items:
        result["message"] = "模型诊断后认为现有证据不足以修改 skill，没有写入任何文件"
    elif not apply:
        result["message"] = "修改建议已经生成，尚未写入。确认后把 changes 原样传回，并把 apply 设为 true"
    elif rejected:
        result["message"] = f"有 {len(rejected)} 处修改没有通过校验，没有写入任何文件"
    else:
        result.update(applied=True, message=f"已按模型的诊断写入 {len(items)} 处修改",
                      **write_changes(skill_dir, contents, items, resolved, min_n, model))
    return result
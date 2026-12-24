from __future__ import annotations

from enum import Enum
from typing import Generic, TypeVar

from pydantic import BaseModel, Field

from skill_project.services import match_evolution_service as evolution
from skill_project.services.skill_service import SCENARIOS

# 比分预测自进化接口使用的修改类型和复盘门槛，与复盘流程保持同一份定义。
Change = evolution.Change
DiagnosisItem = evolution.DiagnosisItem
MAX_CHANGES = evolution.MAX_CHANGES
MIN_SAMPLE = evolution.matchpred.MIN_SAMPLE

T = TypeVar("T")


class ResCodeEnum(Enum):
    SUCCESS = (0, "Success")
    COMMON_ERROR = (1, "Server error")

    def __init__(self, code: int, message: str):
        self.code = code
        self.message = message


class CommonRes(BaseModel, Generic[T]):
    code: int = Field(default=ResCodeEnum.SUCCESS.code)
    message: str = Field(default=ResCodeEnum.SUCCESS.message)
    data: T | None = Field(default=None)

    @classmethod
    def success(cls, data: T | None = None) -> "CommonRes[T]":
        return cls(
            code=ResCodeEnum.SUCCESS.code,
            message=ResCodeEnum.SUCCESS.message,
            data=data,
        )

    @classmethod
    def error(
        cls,
        code: int = ResCodeEnum.COMMON_ERROR.code,
        message: str = ResCodeEnum.COMMON_ERROR.message,
    ) -> "CommonRes[T]":
        return cls(code=code, message=message, data=None)


class SkillItem(BaseModel):
    name: str
    description: str
    path: str


class ValidateSkillReq(BaseModel):
    prompt: str = Field(..., description="The user prompt passed to the LLM.")
    model: str | None = Field(default=None, description="Override the default model.")
    scenario: str | None = Field(
        default=None,
        description=f"Optional scenario label for bookkeeping: {', '.join(sorted(SCENARIOS))}",
    )


class ScenarioRunReq(BaseModel):
    scenario: str = Field(..., description=f"One of: {', '.join(sorted(SCENARIOS))}")
    model: str | None = Field(default=None, description="Override the default model.")


class DeepAgentProfileCheckReq(BaseModel):
    profile_key: str = Field(
        default="openai:gpt-5.4",
        description="Provider or provider:model key used to register a test profile.",
    )
    system_prompt_suffix: str = Field(
        default="Respond briefly.",
        description="Suffix used to validate HarnessProfileConfig serialization.",
    )
    excluded_tools: list[str] = Field(
        default_factory=lambda: ["execute"],
        description="Harness-level tools removed by the profile.",
    )
    excluded_middleware: list[str] = Field(
        default_factory=lambda: ["SummarizationMiddleware"],
        description="Middleware names removed by the profile.",
    )
    disable_general_purpose_subagent: bool = Field(
        default=True,
        description="Whether the test profile disables the general-purpose subagent.",
    )


class LangGraphSkillReq(BaseModel):
    user_request: str = Field(
        ..., description="The user request routed through the LangGraph skill flow."
    )
    model: str | None = Field(default=None, description="Override the default model.")


class ValidationResult(BaseModel):
    scenario: str | None = None
    title: str | None = None
    model: str
    prompt: str
    response: str


class DeepAgentProfileCheckResult(BaseModel):
    deepagents_version: str
    required_version: str
    supported: bool
    registered: bool
    profile_key: str
    config: dict
    message: str
    missing_symbols: list[str] = Field(default_factory=list)


class LangGraphSkillResult(BaseModel):
    user_request: str
    available_skills: list[str]
    selected_skill: str | None = None
    loaded_skills: list[str] = Field(default_factory=list)
    route_reason: str | None = None
    skill_context: str | None = None
    skill_result: str | None = None
    final_response: str | None = None


class EvolutionSkillItem(BaseModel):
    skill_id: str
    name: str
    description: str
    when_to_use: str
    trigger_keywords: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    example_queries: list[str] = Field(default_factory=list)
    usage_count: int
    version: int
    content: str
    created_at: str
    updated_at: str
    last_query: str


class EvolutionSkillEvolveReq(BaseModel):
    query: str = Field(..., description="Current user query used to evolve skills.")


class EvolutionSkillEvolveResult(BaseModel):
    action: str
    reason: str
    matched: bool
    matched_score: float
    skill: EvolutionSkillItem


class MatchInput(BaseModel):
    home: str = Field(..., min_length=1, description="主队名称")
    away: str = Field(..., min_length=1, description="客队名称")
    competition: str | None = Field(default=None, description="赛事名称，不传时由模型查证")
    stage: str | None = Field(default=None, description="阶段或轮次，不传时由模型查证")
    kickoff: str | None = Field(default=None, description="开球时间，YYYY-MM-DD 或 ISO 时间")


class MatchPredictReq(BaseModel):
    matches: list[MatchInput] = Field(
        ..., min_length=1, max_length=10, description="要预测的比赛，一次最多 10 场"
    )
    model: str | None = Field(default=None, description="Override the default model.")
    save: bool = Field(default=True, description="是否保存预测记录，保存后才能回填比分和复盘")
    force: bool = Field(default=False, description="已有未开奖的预测时，用本次预测替换它")
    web_research: bool = Field(
        default=True,
        description="是否先用联网 agent 检索每场比赛的赛前数据；关闭后模型只依据已掌握的信息预测",
    )


class MatchPrediction(BaseModel):
    outcome: str = Field(description="最可能的胜平负方向：主胜 / 平局 / 客胜")
    probabilities: dict[str, int] = Field(description="主胜 / 平局 / 客胜概率，合计 100")
    top_scores: list[dict] = Field(default_factory=list, description="比分及概率，按概率从高到低")
    expected_goals: dict[str, float] = Field(default_factory=dict)
    total_goals_band: str | None = None
    confidence: str | None = Field(default=None, description="高 / 中 / 低")
    key_risk: str | None = Field(default=None, description="最可能让预测失效的因素")


class MatchPredictItem(BaseModel):
    home: str | None = None
    away: str | None = None
    competition: str | None = None
    stage: str | None = None
    kickoff: str | None = None
    match_id: str | None = Field(default=None, description="回填比分时使用的记录编号")
    status: str = Field(
        description=(
            "saved 新保存；unchanged 与已有预测相同；locked 已开奖，返回当时的预测；"
            "replaced 已替换旧预测；conflict 已有不同的未开奖预测，返回已保存的那份；"
            "ready 未保存（save 为 false）；missing 没有生成预测记录；invalid 预测记录不合规"
        )
    )
    message: str = ""
    prediction: MatchPrediction | None = None
    report: str | None = Field(default=None, description="完整分析报告的保存路径")
    web_research: dict | None = Field(
        default=None,
        description=(
            "联网检索的情况：status 为 ok / failed / started（比赛已开球，未检索）；"
            "ok 时 found 是查到的项目数，missing 是没查到的项目；未启用联网检索时为 null"
        ),
    )


class MatchPredictResult(BaseModel):
    model: str
    prompt: str
    report: str = Field(description="模型输出的完整分析报告")
    predictions: list[MatchPredictItem]


class MatchResultInput(BaseModel):
    match_id: str = Field(..., description="预测接口返回的 match_id，或它的前缀")
    score: str = Field(..., description="90 分钟内的实际比分，如 2-1")
    note: str | None = Field(default=None, description="赛后备注")
    force: bool = Field(default=False, description="覆盖已记录的结果")


class MatchResultReq(BaseModel):
    results: list[MatchResultInput] = Field(..., min_length=1)


class MatchResultItem(BaseModel):
    match_id: str
    status: str = Field(description="resolved / unchanged / not_found / ambiguous / invalid_score")
    message: str = ""
    home: str | None = None
    away: str | None = None
    predicted_score: str | None = None
    actual_score: str | None = None
    scoring: dict | None = Field(default=None, description="方向、比分是否命中，以及对数损失等指标")


class MatchResultSummary(BaseModel):
    resolved_matches: int
    outcome_hit_rate: float = Field(description="方向命中率（%）")
    mean_predicted_probability: float = Field(description="预测方向的平均概率（%）")
    mean_log_loss: float = Field(description="越低越好")
    baseline_log_loss: float = Field(description="固定概率 45/25/30 的对数损失，用作对照")
    exact_score_rate: float = Field(description="首选比分命中率（%）")
    signals: list[dict] = Field(default_factory=list, description="样本量足够且偏差明显的分组")


class MatchResult(BaseModel):
    results: list[MatchResultItem]
    summary: MatchResultSummary | None = None
    report: str | None = Field(default=None, description="复盘报告，含分段统计和偏差信号")


class MatchEvolveItem(BaseModel):
    change: Change | None = Field(default=None, description="修改的内容；格式不合规时为 null")
    status: str = Field(description="valid 可以写入；invalid 没有通过校验，原因见 message")
    message: str = ""
    lesson_id: str | None = Field(default=None, description="新增或修订的经验编号")
    summary: str = Field(default="", description="写入变更记录的说明")


class MatchEvolveReq(BaseModel):
    apply: bool = Field(default=False, description="false 时只返回诊断和修改建议；true 时把修改写入 skill")
    changes: list[Change] | None = Field(
        default=None,
        min_length=1,
        max_length=MAX_CHANGES,
        description="确认后的修改，把诊断结果里的 changes 原样传回；省略时由模型诊断生成",
    )
    min_n: int = Field(
        default=MIN_SAMPLE,
        ge=1,
        description="判定偏差信号和触发复盘所需的已开奖场次；两次写入之间也要新增这么多场",
    )
    model: str | None = Field(default=None, description="诊断时使用的模型，省略时用默认模型")


class MatchEvolveResult(BaseModel):
    model: str | None = Field(default=None, description="诊断时使用的模型；写入调用方确认的修改时为 null")
    resolved_matches: int = Field(description="已开奖的预测场次")
    signals: list[dict] = Field(default_factory=list, description="证据包中的偏差信号")
    pack: str = Field(description="诊断证据包：复盘报告、各信号的案例表和全部已开奖案例")
    conclusion: str = Field(description="模型的一句话结论")
    diagnosis: list[DiagnosisItem] = Field(default_factory=list, description="模型对每个偏差信号的判断")
    changes: list[MatchEvolveItem] = Field(default_factory=list, description="修改建议及其校验结果")
    previous_version: str = Field(description="诊断前的 skill 版本")
    version: str = Field(description="写入后的 skill 版本；没有写入时与 previous_version 相同")
    applied: bool = Field(description="是否已经写入 skill")
    changelog: str | None = Field(default=None, description="写入变更记录的条目")
    message: str = Field(description="这次处理结果的说明")

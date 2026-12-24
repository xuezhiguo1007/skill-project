from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter

from skill_project.api.schemas import (
    CommonRes,
    MatchEvolveReq,
    MatchEvolveResult,
    MatchPredictReq,
    MatchPredictResult,
    MatchResult,
    MatchResultReq,
    ResCodeEnum,
)
from skill_project.services import match_evolution_service as evolution
from skill_project.services import match_prediction_service as service


class MatchPredictionAPI:
    """比分预测的三个接口：批量预测、回填实际比分并评估、复盘并改进 skill。"""

    def __init__(
        self,
        records_dir: Path | None = None,
        runner: service.Runner | None = None,
        researcher: service.Researcher | None = None,
        skill_dir: Path | None = None,
        evolver: service.Runner | None = None,
    ) -> None:
        self.records_dir = records_dir or service.RECORDS_DIR
        self.runner = runner or service.run_validation
        # 省略时使用配置里的联网 agent 检索赛前数据。
        self.researcher = researcher
        # 自进化接口读写的 skill 目录和负责诊断的代理。
        self.skill_dir = skill_dir or evolution.SKILL_DIR
        self.evolver = evolver or service.run_validation
        self.router = APIRouter()
        self._register_routes()

    def _register_routes(self) -> None:
        self.router.add_api_route(
            "/api/v1/match-prediction/predict",
            self.predict,
            methods=["POST"],
            response_model=CommonRes[MatchPredictResult],
            summary="批量预测比赛比分",
            description=(
                "传入 1 到 10 场对阵，返回每场的胜平负概率、比分概率和完整分析报告。"
                "默认先用联网 agent 检索每场比赛的赛前数据（排名、伤停、近况、交锋等，附来源），"
                "传 web_research 为 false 可以关闭。"
                "save 为 true 时保存预测记录，之后用回填接口写入实际比分。"
                "同一场比赛重复调用时返回已有的预测，不覆盖；传 force 为 true 可替换未开奖的预测。"
            ),
        )
        self.router.add_api_route(
            "/api/v1/match-prediction/results",
            self.record_results,
            methods=["POST"],
            summary="回填实际比分并评估预测",
            description=(
                "传入预测接口返回的 match_id 和实际比分，返回每场的命中情况，"
                "以及全部已开奖预测的复盘报告和偏差信号。"
            ),
        )
        self.router.add_api_route(
            "/api/v1/match-prediction/evolve",
            self.evolve,
            methods=["POST"],
            response_model=CommonRes[MatchEvolveResult],
            summary="复盘已开奖的预测并改进预测 skill",
            description=(
                "从已开奖预测与实际结果的偏差中诊断问题，由模型提出对 match-score-prediction skill 的修改，"
                "吸取此前预测踩过的坑。"
                "默认只返回证据包、诊断和修改建议，不改动任何文件；"
                "把 apply 设为 true 时直接按诊断结果写入，或者把确认（可修改）后的 changes 传回并设 apply 为 true。"
                "写入时同时升级 skill 版本并更新变更记录。"
                "已开奖不满 min_n 场、没有偏差信号，或距上次自进化复盘新增的已开奖场次不足 min_n 场时，不做修改。"
            ),
        )

    def predict(self, req: MatchPredictReq) -> CommonRes[MatchPredictResult]:
        """同步执行：预测需要调用模型，耗时可达到分钟级。"""
        logging.info("[match_predict] matches=%d model=%s", len(req.matches), req.model)
        try:
            result = service.predict_matches(
                [match.model_dump() for match in req.matches],
                model_name=req.model,
                save=req.save,
                force=req.force,
                records_dir=self.records_dir,
                runner=self.runner,
                web_research=req.web_research,
                researcher=self.researcher,
            )
            return CommonRes.success(MatchPredictResult(**result))
        except Exception as exc:
            logging.exception("[match_predict] failed")
            return CommonRes.error(code=ResCodeEnum.COMMON_ERROR.code, message=str(exc))

    def record_results(self, req: MatchResultReq) -> CommonRes[MatchResult]:
        logging.info("[match_results] results=%d", len(req.results))
        try:
            result = service.record_results(
                [entry.model_dump() for entry in req.results], records_dir=self.records_dir
            )
            return CommonRes.success(MatchResult(**result))
        except Exception as exc:
            logging.exception("[match_results] failed")
            return CommonRes.error(code=ResCodeEnum.COMMON_ERROR.code, message=str(exc))

    def evolve(self, req: MatchEvolveReq) -> CommonRes[MatchEvolveResult]:
        """同步执行：诊断需要调用模型，耗时可达到分钟级。"""
        logging.info("[match_evolve] apply=%s confirmed_changes=%s model=%s",
                     req.apply, len(req.changes) if req.changes is not None else None, req.model)
        try:
            result = evolution.evolve(
                apply=req.apply,
                changes=req.changes,
                min_n=req.min_n,
                model_name=req.model,
                records_dir=self.records_dir,
                skill_dir=self.skill_dir,
                runner=self.evolver,
            )
            return CommonRes.success(MatchEvolveResult(**result))
        except Exception as exc:
            logging.exception("[match_evolve] failed")
            return CommonRes.error(code=ResCodeEnum.COMMON_ERROR.code, message=str(exc))

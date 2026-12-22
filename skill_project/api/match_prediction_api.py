from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter

from skill_project.api.schemas import (
    CommonRes,
    MatchPredictReq,
    MatchPredictResult,
    MatchResult,
    MatchResultReq,
    ResCodeEnum,
)
from skill_project.services import match_prediction_service as service


class MatchPredictionAPI:
    """比分预测的两个接口：批量预测、回填实际比分并评估。"""

    def __init__(
        self,
        records_dir: Path | None = None,
        runner: service.Runner | None = None,
        researcher: service.Researcher | None = None,
    ) -> None:
        self.records_dir = records_dir or service.RECORDS_DIR
        self.runner = runner or service.run_validation
        # 省略时使用配置里的联网 agent 检索赛前数据。
        self.researcher = researcher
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

from fastapi import FastAPI

from skill_project.api.deep_agent_api import DeepAgentAPI
from skill_project.api.evolution_skill_api import EvolutionSkillAPI
from skill_project.api.langgraph_api import LangGraphAPI
from skill_project.api.match_prediction_api import MatchPredictionAPI
from skill_project.api.lifespan import lifespan_manager
from skill_project.api.schemas import CommonRes
from skill_project.core.config import SETTINGS
from skill_project.hongloumeng_schedule.api import router as hongloumeng_router

app = FastAPI(
    title=SETTINGS.api_title,
    description=SETTINGS.api_description,
    version=SETTINGS.api_version,
    lifespan=lifespan_manager,
)


@app.get("/health")
async def health() -> CommonRes[dict[str, str]]:
    return CommonRes.success({"status": "ok"})


deep_agent_api = DeepAgentAPI()
evolution_skill_api = EvolutionSkillAPI()
langgraph_api = LangGraphAPI()
match_prediction_api = MatchPredictionAPI()

app.include_router(deep_agent_api.router)
app.include_router(evolution_skill_api.router)
app.include_router(langgraph_api.router)
app.include_router(match_prediction_api.router)
app.include_router(hongloumeng_router)

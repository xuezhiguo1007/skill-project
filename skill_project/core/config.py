from __future__ import annotations

import os
import tomllib

from pydantic import BaseModel, Field

from skill_project import PROJECT_ROOT

ENV_NAME = "APP_ENV"
DEFAULT_ENV = "local"
SUPPORTED_ENVS = {"dev", "test", "local", "prod"}
CONFIG_DIR = PROJECT_ROOT / "config"


class Settings(BaseModel):
    env: str = Field(default=DEFAULT_ENV)
    api_title: str = Field(default="Skill Project")
    api_version: str = Field(default="0.1.0")
    api_description: str = Field(
        default="A FastAPI wrapper for validating local skills with an LLM."
    )
    default_model: str = Field(default="glm-5.1")
    openai_api_key: str = Field(default="")
    openai_base_url: str | None = Field(default="")
    # 联网 agent：预测比分前用它检索赛前数据。没有配置密钥或 bot_id 时预测流程不联网。
    # 密钥写在 config/<env>.toml 的 [web_agent] 中，也可以用环境变量 WEB_AGENT_API_KEY 覆盖。
    web_agent_base_url: str = Field(
        default="https://open.feedcoopapi.com/agent_api/agent/chat/completion"
    )
    web_agent_bot_id: str = Field(default="")
    web_agent_service_name: str = Field(default="ask_echo")
    web_agent_api_key: str = Field(default="")


def resolve_env() -> str:
    env = os.getenv(ENV_NAME, DEFAULT_ENV).strip().lower() or DEFAULT_ENV
    if env not in SUPPORTED_ENVS:
        raise RuntimeError(
            f"Unsupported {ENV_NAME}={env!r}. Expected one of: {', '.join(sorted(SUPPORTED_ENVS))}."
        )
    return env


def load_settings() -> Settings:
    env = resolve_env()
    config_path = CONFIG_DIR / f"{env}.toml"
    if not config_path.exists():
        raise RuntimeError(f"Config file not found: {config_path}")

    with config_path.open("rb") as fp:
        payload = tomllib.load(fp)

    config_data = payload.get("app", {})
    llm_data = payload.get("llm", {})
    web_agent_data = dict(payload.get("web_agent", {}))
    if os.environ.get("WEB_AGENT_API_KEY"):
        web_agent_data["api_key"] = os.environ["WEB_AGENT_API_KEY"]
    return Settings(
        env=env,
        **config_data,
        **llm_data,
        **{f"web_agent_{key}": value for key, value in web_agent_data.items()},
    )


SETTINGS = load_settings()

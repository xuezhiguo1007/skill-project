from __future__ import annotations

from typing import Any, Callable

import requests

from skill_project.core.config import SETTINGS


class WebAgentError(RuntimeError):
    """联网 agent 的请求没有拿到可用的回复。"""


class WebAgentClient:
    """字节联网 agent 的最小客户端。回复是 OpenAI 风格的 chat.completion，这里只取回复正文。"""

    def __init__(
        self,
        api_key: str,
        bot_id: str,
        base_url: str = SETTINGS.web_agent_base_url,
        service_name: str = SETTINGS.web_agent_service_name,
        timeout: float = 120,
        post: Callable[..., Any] = requests.post,
    ) -> None:
        self.bot_id = bot_id
        self.base_url = base_url
        self.timeout = timeout
        self._post = post
        self._headers = {"Authorization": f"Bearer {api_key}", "ServiceName": service_name}

    def ask(self, content: str) -> str:
        """发送一条用户消息，返回 agent 回复的正文。"""
        try:
            response = self._post(
                self.base_url,
                headers=self._headers,
                json={
                    "bot_id": self.bot_id,
                    "messages": [{"role": "user", "content": content}],
                    "stream": False,
                },
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise WebAgentError(f"联网 agent 请求失败：{exc}") from exc
        if response.status_code != 200:
            raise WebAgentError(f"联网 agent 返回 HTTP {response.status_code}：{response.text[:200]}")
        try:
            text = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise WebAgentError("联网 agent 的返回格式无法识别") from exc
        if not isinstance(text, str) or not text.strip():
            raise WebAgentError("联网 agent 返回了空内容")
        return text


def create_web_agent_client() -> WebAgentClient | None:
    """按配置创建客户端。没有配置密钥或 bot_id 时返回 None，由调用方决定如何处理。"""
    if not (SETTINGS.web_agent_api_key and SETTINGS.web_agent_bot_id):
        return None
    return WebAgentClient(
        api_key=SETTINGS.web_agent_api_key,
        bot_id=SETTINGS.web_agent_bot_id,
        base_url=SETTINGS.web_agent_base_url,
        service_name=SETTINGS.web_agent_service_name,
    )

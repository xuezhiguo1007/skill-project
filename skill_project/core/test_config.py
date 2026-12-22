"""配置加载的测试：联网 agent 的配置段和环境变量覆盖。

运行：python -m unittest skill_project/core/test_config.py
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from skill_project.core import config


class LoadSettingsTests(unittest.TestCase):
    def _load(self, text: str, env: dict[str, str] | None = None) -> config.Settings:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(config, "CONFIG_DIR", Path(tmp)):
            (Path(tmp) / "local.toml").write_text(text, encoding="utf-8")
            # 先清掉本机的 WEB_AGENT_API_KEY，避免它影响没有指定环境变量的用例。
            environment = {key: value for key, value in os.environ.items() if key != "WEB_AGENT_API_KEY"}
            with mock.patch.dict(os.environ, {**environment, **(env or {})}, clear=True):
                return config.load_settings()

    def test_web_agent_section_is_loaded(self) -> None:
        settings = self._load('[llm]\ndefault_model = "m"\n[web_agent]\nbot_id = "bot-1"\napi_key = "from-file"\n')

        self.assertEqual(settings.default_model, "m")
        self.assertEqual((settings.web_agent_bot_id, settings.web_agent_api_key), ("bot-1", "from-file"))

    def test_environment_variable_wins(self) -> None:
        settings = self._load('[web_agent]\nbot_id = "bot-1"\napi_key = "from-file"\n', env={"WEB_AGENT_API_KEY": "from-env"})

        self.assertEqual(settings.web_agent_api_key, "from-env")

    def test_web_agent_is_optional(self) -> None:
        settings = self._load("[app]\n")

        self.assertEqual((settings.web_agent_api_key, settings.web_agent_bot_id), ("", ""))
        self.assertEqual(settings.web_agent_base_url, "https://open.feedcoopapi.com/agent_api/agent/chat/completion")


if __name__ == "__main__":
    unittest.main()

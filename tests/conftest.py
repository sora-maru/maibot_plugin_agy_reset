from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agy_reset_core.models import NormalizedEvent
from agy_reset_core.service import ResetService
from plugin import create_plugin


@pytest.fixture
def plugin(tmp_path):
    plugin = create_plugin()
    plugin.set_plugin_config({})
    plugin._ctx = SimpleNamespace(
        paths=SimpleNamespace(data_dir=tmp_path),
        llm=SimpleNamespace(generate=AsyncMock(return_value={"success": True, "response": "已宣布重置额度。"})),
        send=SimpleNamespace(text=AsyncMock(return_value=True), custom=AsyncMock(return_value=True)),
        chat=SimpleNamespace(get_all_streams=AsyncMock(return_value=[]), get_group_streams=AsyncMock(return_value=[]),
                             get_private_streams=AsyncMock(return_value=[]), get_stream_by_user_id=AsyncMock(return_value=None),
                             open_session=AsyncMock(return_value={"stream": {"stream_id": "private"}})),
    )
    plugin.service = ResetService(plugin.ctx, plugin.config, tmp_path / "state.json")
    return plugin


@pytest.fixture
def event():
    return NormalizedEvent(dedup_key="x:123", tweet_id="123", kind="reset", text="Quota reset 🚀",
                           at="2026-12-28T18:30:00Z", models=["Gemini"], plans=["Pro"], url="https://x.com/user/status/123")

"""Codex subscription provider integration.

The provider must consume ChatGPT/Codex OAuth credentials from a Hermes-style
auth store and configure LangChain's OpenAI client for the Codex Responses API
backend, without asking for a normal OpenAI API key.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from langchain_core.messages import HumanMessage, SystemMessage

from tradingagents.llm_clients.api_key_env import get_api_key_env
from tradingagents.llm_clients.factory import create_llm_client
from tradingagents.llm_clients.openai_client import CodexSubscriptionChatOpenAI
from tradingagents.llm_clients.validators import validate_model


def _secret_value(value):
    return value.get_secret_value() if hasattr(value, "get_secret_value") else value


@pytest.mark.unit
def test_codex_subscription_loads_hermes_auth_store(monkeypatch, tmp_path: Path):
    auth_file = tmp_path / "auth.json"
    auth_file.write_text(
        json.dumps(
            {
                "providers": {
                    "openai-codex": {
                        "base_url": "https://chatgpt.com/backend-api/codex",
                        "tokens": {
                            "access_token": "codex-access-token",
                            "refresh_token": "codex-refresh-token",
                        },
                    }
                }
            }
        )
    )
    monkeypatch.setenv("TRADINGAGENTS_CODEX_AUTH_FILE", str(auth_file))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("TRADINGAGENTS_CODEX_ACCESS_TOKEN", raising=False)

    llm = create_llm_client(provider="codex_subscription", model="gpt-5.5").get_llm()

    assert str(llm.openai_api_base) == "https://chatgpt.com/backend-api/codex"
    assert _secret_value(llm.openai_api_key) == "codex-access-token"
    assert llm.streaming is True
    assert llm.use_responses_api is True


@pytest.mark.unit
def test_codex_subscription_env_token_overrides_auth_file(monkeypatch, tmp_path: Path):
    auth_file = tmp_path / "auth.json"
    auth_file.write_text(json.dumps({"providers": {"openai-codex": {"tokens": {"access_token": "file-token"}}}}))
    monkeypatch.setenv("TRADINGAGENTS_CODEX_AUTH_FILE", str(auth_file))
    monkeypatch.setenv("TRADINGAGENTS_CODEX_ACCESS_TOKEN", "env-token")
    monkeypatch.setenv("TRADINGAGENTS_CODEX_BASE_URL", "https://codex.example/backend")

    llm = create_llm_client(provider="codex_subscription", model="account-specific-model").get_llm()

    assert str(llm.openai_api_base) == "https://codex.example/backend"
    assert _secret_value(llm.openai_api_key) == "env-token"


@pytest.mark.unit
def test_codex_subscription_reports_missing_credentials(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("TRADINGAGENTS_CODEX_AUTH_FILE", str(tmp_path / "missing.json"))
    monkeypatch.delenv("TRADINGAGENTS_CODEX_ACCESS_TOKEN", raising=False)

    with pytest.raises(ValueError, match="Codex subscription credentials not found"):
        create_llm_client(provider="codex_subscription", model="gpt-5.5").get_llm()


@pytest.mark.unit
def test_codex_subscription_moves_system_messages_to_instructions():
    llm = CodexSubscriptionChatOpenAI(
        model="gpt-5.5",
        api_key="token",
        base_url="https://chatgpt.com/backend-api/codex",
        use_responses_api=True,
    )

    payload = llm._get_request_payload(
        [SystemMessage(content="system rules"), HumanMessage(content="hello")]
    )

    assert payload["instructions"] == "system rules"
    assert payload["stream"] is True
    assert payload["store"] is False
    assert all(item.get("role") != "system" for item in payload["input"])
    assert payload["input"] == [{"content": "hello", "role": "user", "type": "message"}]


@pytest.mark.unit
def test_codex_subscription_is_not_standard_openai_api_key(monkeypatch):
    monkeypatch.delenv("TRADINGAGENTS_CODEX_ACCESS_TOKEN", raising=False)
    assert get_api_key_env("codex_subscription") is None
    assert validate_model("codex_subscription", "account-specific-model") is True

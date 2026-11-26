"""ChatGPT/Codex subscription OAuth credential support.

This module deliberately keeps the Codex subscription path separate from the
ordinary OpenAI API-key path. The Codex backend accepts OAuth access tokens at
``https://chatgpt.com/backend-api/codex`` and speaks the OpenAI Responses API
shape, but those tokens are not normal OpenAI API keys.
"""

from __future__ import annotations

import base64
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

DEFAULT_CODEX_BASE_URL = "https://chatgpt.com/backend-api/codex"
CODEX_OAUTH_CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
CODEX_OAUTH_TOKEN_URL = "https://auth.openai.com/oauth/token"
CODEX_ACCESS_TOKEN_REFRESH_SKEW_SECONDS = 120


class CodexSubscriptionAuthError(ValueError):
    """Raised when Codex subscription credentials cannot be resolved."""


@dataclass(frozen=True)
class CodexCredentials:
    api_key: str
    base_url: str = DEFAULT_CODEX_BASE_URL
    source: str = "unknown"


def default_auth_file() -> Path:
    """Return the Codex token file: $TRADINGAGENTS_CODEX_AUTH_FILE, else the
    file written by ``codex-login`` (~/.tradingagents/codex_auth.json) when it
    exists, else a Hermes auth store ($HERMES_HOME or ~/.hermes)."""

    configured = os.getenv("TRADINGAGENTS_CODEX_AUTH_FILE", "").strip()
    if configured:
        return Path(configured).expanduser()

    own = Path.home() / ".tradingagents" / "codex_auth.json"
    if own.exists():
        return own

    hermes_home = os.getenv("HERMES_HOME", "").strip()
    if hermes_home:
        return Path(hermes_home).expanduser() / "auth.json"

    return Path.home() / ".hermes" / "auth.json"


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError as exc:
        raise CodexSubscriptionAuthError(
            f"Codex subscription credentials not found at {path}. Set "
            "TRADINGAGENTS_CODEX_ACCESS_TOKEN or TRADINGAGENTS_CODEX_AUTH_FILE."
        ) from exc
    except json.JSONDecodeError as exc:
        raise CodexSubscriptionAuthError(f"Codex auth file is not valid JSON: {path}") from exc
    if not isinstance(data, dict):
        raise CodexSubscriptionAuthError(f"Codex auth file must contain a JSON object: {path}")
    return data


def _provider_state(auth_store: dict[str, Any]) -> dict[str, Any]:
    providers = auth_store.get("providers")
    if not isinstance(providers, dict):
        return {}
    state = providers.get("openai-codex")
    return state if isinstance(state, dict) else {}


def _pool_state(auth_store: dict[str, Any]) -> dict[str, Any]:
    """Return the first usable credential-pool entry, if Hermes stored one."""

    pool = auth_store.get("credential_pool")
    if not isinstance(pool, dict):
        return {}
    entries = pool.get("openai-codex")
    if isinstance(entries, dict):
        entries = entries.get("entries") or entries.get("credentials")
    if not isinstance(entries, list):
        return {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        tokens = entry.get("tokens") if isinstance(entry.get("tokens"), dict) else entry
        if isinstance(tokens, dict) and tokens.get("access_token"):
            return {"tokens": tokens, "base_url": entry.get("base_url")}
    return {}


def _tokens_from_state(state: dict[str, Any]) -> dict[str, str]:
    tokens = state.get("tokens") if isinstance(state.get("tokens"), dict) else state
    if not isinstance(tokens, dict):
        return {}
    return {
        key: value.strip()
        for key, value in tokens.items()
        if key in {"access_token", "refresh_token"} and isinstance(value, str) and value.strip()
    }


def _jwt_exp(access_token: str) -> int | None:
    """Decode a JWT exp claim without verifying the signature.

    OAuth access tokens are bearer secrets; signature verification is unnecessary
    for a local expiry check. Non-JWT test tokens simply return ``None`` and are
    treated as not-expiring by this helper.
    """

    parts = access_token.split(".")
    if len(parts) < 2:
        return None
    payload = parts[1]
    payload += "=" * (-len(payload) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload.encode("ascii"))
        data = json.loads(decoded)
    except Exception:
        return None
    exp = data.get("exp")
    return int(exp) if isinstance(exp, int | float) else None


def access_token_is_expiring(access_token: str, skew_seconds: int = CODEX_ACCESS_TOKEN_REFRESH_SKEW_SECONDS) -> bool:
    exp = _jwt_exp(access_token)
    if exp is None:
        return False
    return exp <= int(time.time()) + int(skew_seconds)


def refresh_codex_tokens(refresh_token: str, *, timeout_seconds: float = 20.0) -> dict[str, str]:
    """Refresh Codex OAuth tokens using OpenAI's Codex OAuth client id."""

    if not refresh_token:
        raise CodexSubscriptionAuthError(
            "Codex access token is expired and no refresh_token is available. "
            "Sign in again with `codex-login` (or `hermes auth add openai-codex`)."
        )

    response = requests.post(
        CODEX_OAUTH_TOKEN_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": CODEX_OAUTH_CLIENT_ID,
        },
        timeout=max(5.0, float(timeout_seconds)),
    )
    if response.status_code == 429:
        raise CodexSubscriptionAuthError(
            "Codex token refresh was rate-limited by the provider (429). Credentials may "
            "still be valid; retry after the usage limit resets."
        )
    if response.status_code != 200:
        code = ""
        message = f"Codex token refresh failed with status {response.status_code}."
        try:
            payload = response.json()
            error = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(error, dict):
                code = str(error.get("code") or error.get("type") or "")
                message = str(error.get("message") or message)
            elif isinstance(error, str):
                code = error
                message = str(payload.get("error_description") or payload.get("message") or message)
        except Exception:
            pass
        if code == "refresh_token_reused":
            message = (
                "Codex refresh token was already consumed by another client. "
                "Sign in again with `codex-login` (or `hermes auth add openai-codex`)."
            )
        raise CodexSubscriptionAuthError(message)

    payload = response.json()
    access_token = payload.get("access_token")
    if not isinstance(access_token, str) or not access_token.strip():
        raise CodexSubscriptionAuthError("Codex token refresh response was missing access_token.")
    updated = {"access_token": access_token.strip(), "refresh_token": refresh_token}
    rotated_refresh = payload.get("refresh_token")
    if isinstance(rotated_refresh, str) and rotated_refresh.strip():
        updated["refresh_token"] = rotated_refresh.strip()
    return updated


def _save_refreshed_provider_tokens(path: Path, auth_store: dict[str, Any], tokens: dict[str, str]) -> None:
    """Persist refreshed tokens back to a Hermes-style provider singleton."""

    providers = auth_store.setdefault("providers", {})
    if not isinstance(providers, dict):
        return
    state = providers.setdefault("openai-codex", {})
    if not isinstance(state, dict):
        return
    state["tokens"] = {**_tokens_from_state(state), **tokens}
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(auth_store, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def resolve_codex_credentials(*, auth_file: Path | None = None) -> CodexCredentials:
    """Resolve runtime credentials for the Codex subscription provider.

    Precedence:
    1. ``TRADINGAGENTS_CODEX_ACCESS_TOKEN`` for explicitly supplied bearer token.
    2. Hermes-compatible ``auth.json`` provider state for ``openai-codex``.
    3. Hermes credential-pool fallback for ``openai-codex``.
    """

    env_token = os.getenv("TRADINGAGENTS_CODEX_ACCESS_TOKEN", "").strip()
    env_base_url = os.getenv("TRADINGAGENTS_CODEX_BASE_URL", "").strip().rstrip("/")
    if env_token:
        return CodexCredentials(
            api_key=env_token,
            base_url=env_base_url or DEFAULT_CODEX_BASE_URL,
            source="TRADINGAGENTS_CODEX_ACCESS_TOKEN",
        )

    path = auth_file or default_auth_file()
    auth_store = _load_json(path)
    state = _provider_state(auth_store) or _pool_state(auth_store)
    tokens = _tokens_from_state(state)
    access_token = tokens.get("access_token", "")
    refresh_token = tokens.get("refresh_token", "")
    if not access_token:
        raise CodexSubscriptionAuthError(
            f"Codex subscription credentials not found in {path}. Run "
            "`hermes auth add openai-codex`, or set TRADINGAGENTS_CODEX_ACCESS_TOKEN."
        )

    if access_token_is_expiring(access_token):
        refreshed = refresh_codex_tokens(refresh_token)
        access_token = refreshed["access_token"]
        if _provider_state(auth_store):
            _save_refreshed_provider_tokens(path, auth_store, refreshed)

    state_base_url = state.get("base_url") if isinstance(state.get("base_url"), str) else ""
    base_url = state_base_url.rstrip("/") if state_base_url else DEFAULT_CODEX_BASE_URL
    return CodexCredentials(
        api_key=access_token,
        base_url=env_base_url or base_url,
        source=str(path),
    )

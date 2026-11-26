#!/usr/bin/env python3
"""Sign TradingAgents into a ChatGPT/Codex subscription (OpenAI device-code flow).

Usage (on the server):  docker exec -it tradingagents-mcp codex-login
                        docker exec tradingagents-mcp codex-login --status

Writes {"providers": {"openai-codex": {...}}} to $TRADINGAGENTS_CODEX_AUTH_FILE.
TradingAgents refreshes the access token itself and saves rotated tokens back
to this file, so the login keeps working without Hermes.
"""

import base64
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ISSUER = "https://auth.openai.com"
CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
TOKEN_URL = f"{ISSUER}/oauth/token"
BASE_URL = "https://chatgpt.com/backend-api/codex"
AUTH_FILE = Path(os.environ.get("TRADINGAGENTS_CODEX_AUTH_FILE",
                                Path.home() / ".tradingagents" / "codex_auth.json"))


def _post(url, *, json_body=None, form=None):
    if json_body is not None:
        data, ctype = json.dumps(json_body).encode(), "application/json"
    else:
        data, ctype = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": ctype, "User-Agent": "tradingagents-codex-login"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read() or b"{}")
        except Exception:
            body = {}
        return e.code, body


def _jwt_claims(token):
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except Exception:
        return {}


def status():
    if not AUTH_FILE.exists():
        print(f"Not signed in ({AUTH_FILE} missing). Run: codex-login")
        return 1
    state = json.loads(AUTH_FILE.read_text()).get("providers", {}).get("openai-codex", {})
    tok = state.get("tokens", {}).get("access_token", "")
    c = _jwt_claims(tok)
    exp = c.get("exp")
    email = (c.get("https://api.openai.com/profile") or {}).get("email", "?")
    when = dt.datetime.fromtimestamp(exp, dt.timezone.utc).isoformat() if exp else "?"
    print(f"Signed in as {email}; access token expires {when} (auto-refreshed); "
          f"last login {state.get('last_refresh', '?')}")
    return 0


def save(tokens):
    AUTH_FILE.parent.mkdir(parents=True, exist_ok=True)
    store = {"providers": {"openai-codex": {
        "tokens": {"access_token": tokens["access_token"],
                   "refresh_token": tokens.get("refresh_token", "")},
        "base_url": BASE_URL, "auth_mode": "chatgpt",
        "last_refresh": dt.datetime.now(dt.timezone.utc).isoformat()}}}
    tmp = AUTH_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(store, indent=2, sort_keys=True) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(AUTH_FILE)


def login():
    code, dev = _post(f"{ISSUER}/api/accounts/deviceauth/usercode", json_body={"client_id": CLIENT_ID})
    if code != 200 or not dev.get("user_code"):
        sys.exit(f"Device code request failed ({code}): {dev}")
    interval = max(3, int(dev.get("interval", 5)))
    print("\nTo sign TradingAgents into Codex:\n")
    print(f"  1. Open   {ISSUER}/codex/device")
    print(f"  2. Enter  {dev['user_code']}\n")
    print("Waiting for sign-in (up to 15 min, Ctrl+C to cancel)...", flush=True)
    deadline = time.time() + 15 * 60
    while time.time() < deadline:
        time.sleep(interval)
        code, resp = _post(f"{ISSUER}/api/accounts/deviceauth/token",
                           json_body={"device_auth_id": dev["device_auth_id"], "user_code": dev["user_code"]})
        if code == 200:
            break
        if code not in (403, 404):
            sys.exit(f"Polling failed ({code}): {resp}")
    else:
        sys.exit("Timed out after 15 minutes.")
    code, tokens = _post(TOKEN_URL, form={
        "grant_type": "authorization_code", "code": resp["authorization_code"],
        "redirect_uri": f"{ISSUER}/deviceauth/callback", "client_id": CLIENT_ID,
        "code_verifier": resp["code_verifier"]})
    if code != 200 or not tokens.get("access_token"):
        sys.exit(f"Token exchange failed ({code}): {tokens}")
    save(tokens)
    print(f"\nSigned in. Saved to {AUTH_FILE}")
    status()


if __name__ == "__main__":
    try:
        sys.exit(status() if "--status" in sys.argv else login())
    except KeyboardInterrupt:
        sys.exit("\nCancelled.")

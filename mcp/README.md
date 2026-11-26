# TradingAgents MCP server

Exposes TradingAgents to MCP clients (Claude Code, claude.ai) over streamable HTTP
at `/mcp`. Every request needs `Authorization: Bearer $MCP_TOKEN`; `/healthz` is open.

## Tools
| Tool | What it does |
|---|---|
| `start_analysis` | Queue a full analysis (ticker, date, analysts, debate/risk rounds). Returns a job id. |
| `get_analysis` | Job status, current agent stage, and the final rating + decision when done. |
| `list_analyses` | Recent jobs. |
| `list_reports` / `get_report` | Saved reports on disk (including CLI runs), by section. |
| `get_decision_memory` | The persistent decision/reflection log. |
| `server_info` | Provider, models and defaults. |

Analyses take ~2-20 minutes and run one at a time (`MCP_MAX_PARALLEL_JOBS`).

## Codex subscription login
`codex-login` runs OpenAI's device-code flow and writes
`$TRADINGAGENTS_CODEX_AUTH_FILE` (default `~/.tradingagents/codex_auth.json`).
TradingAgents refreshes and saves rotated tokens there itself, so no Hermes install is needed.

    docker exec -it tradingagents-mcp codex-login          # sign in
    docker exec tradingagents-mcp codex-login --status     # check

GPT-5.x models are no longer served to ChatGPT accounts; list what your plan offers with
`GET https://chatgpt.com/backend-api/codex/models?client_version=99.0.0`
(headers: bearer token + `ChatGPT-Account-ID`).

## Run
    cd mcp && MCP_TOKEN=$(openssl rand -hex 32) docker compose up -d --build

## Connect
Claude Code:

    claude mcp add --transport http --scope user tradingagents https://<host>/mcp \
      --header "Authorization: Bearer <MCP_TOKEN>"

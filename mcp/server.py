"""MCP server exposing the TradingAgents framework over streamable HTTP.

Analyses take several minutes, so they run as background jobs:
start one with `start_analysis`, then poll `get_analysis`.
All requests must carry `Authorization: Bearer <MCP_TOKEN>`.
"""

from __future__ import annotations

import datetime as dt
import hmac
import json
import os
import re
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal, Optional

import uvicorn
from langchain_core.callbacks import BaseCallbackHandler
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from tradingagents.default_config import DEFAULT_CONFIG

TOKEN = os.environ.get("MCP_TOKEN", "")
if len(TOKEN) < 24:
    raise SystemExit("MCP_TOKEN must be set (>= 24 chars)")

HOME = Path(DEFAULT_CONFIG["results_dir"]).parent
RESULTS_DIR = Path(DEFAULT_CONFIG["results_dir"])
MEMORY_LOG = Path(DEFAULT_CONFIG["memory_log_path"])
JOBS_FILE = HOME / "mcp_jobs.json"
MAX_PARALLEL = int(os.environ.get("MCP_MAX_PARALLEL_JOBS", "1"))

ALL_ANALYSTS = ["market", "social", "news", "fundamentals"]
REPORT_SECTIONS = [
    "market_report", "sentiment_report", "news_report", "fundamentals_report",
    "investment_debate_state", "investment_plan", "trader_investment_decision",
    "risk_debate_state", "final_trade_decision",
]
TICKER_RE = re.compile(r"^[A-Za-z0-9.\-^=]{1,20}$")

# ---------------------------------------------------------------- jobs ----

def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


_jobs: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=MAX_PARALLEL)


def _save_jobs() -> None:
    with _lock:
        data = json.dumps(_jobs, indent=2, default=str)
    tmp = JOBS_FILE.with_suffix(".tmp")
    tmp.write_text(data)
    tmp.replace(JOBS_FILE)


def _load_jobs() -> None:
    if not JOBS_FILE.exists():
        return
    try:
        _jobs.update(json.loads(JOBS_FILE.read_text()))
    except Exception:
        return
    # Anything that was mid-flight when the server stopped is gone.
    for j in _jobs.values():
        if j["status"] in ("queued", "running"):
            j["status"] = "failed"
            j["error"] = "server restarted while job was running"


def _update(job_id: str, **fields: Any) -> None:
    with _lock:
        _jobs[job_id].update(fields)
    _save_jobs()


class _ProgressTracker(BaseCallbackHandler):
    """Records which LangGraph node is currently calling the LLM."""

    def __init__(self, job_id: str):
        self.job_id = job_id
        self.last = None

    def on_chat_model_start(self, serialized, messages, **kw):
        self._mark(kw)

    def on_llm_start(self, serialized, prompts, **kw):
        self._mark(kw)

    def _mark(self, kw):
        node = (kw.get("metadata") or {}).get("langgraph_node")
        if node and node != self.last:
            self.last = node
            with _lock:
                job = _jobs[self.job_id]
                job["stage"] = node
                if node not in job["stages_seen"]:
                    job["stages_seen"].append(node)


def _detect_asset_type(ticker: str) -> str:
    try:
        from cli.utils import detect_asset_type
        return detect_asset_type(ticker).value
    except Exception:
        return "crypto" if ticker.upper().endswith(("-USD", "-USDT", "USDT")) else "stock"


def _run_job(job_id: str) -> None:
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    job = _jobs[job_id]
    _update(job_id, status="running", started_at=_utcnow().isoformat() + "Z")
    t0 = time.time()
    try:
        config = DEFAULT_CONFIG.copy()
        config["max_debate_rounds"] = job["params"]["debate_rounds"]
        config["max_risk_discuss_rounds"] = job["params"]["risk_rounds"]
        if job["params"].get("output_language"):
            config["output_language"] = job["params"]["output_language"]
        graph = TradingAgentsGraph(
            selected_analysts=job["params"]["analysts"],
            debug=False,
            config=config,
            callbacks=[_ProgressTracker(job_id)],
        )
        final_state, signal = graph.propagate(
            job["ticker"], job["trade_date"], asset_type=job["params"]["asset_type"]
        )
        _update(
            job_id,
            status="completed",
            stage="done",
            signal=signal,
            final_trade_decision=final_state.get("final_trade_decision"),
            report_path=str(
                RESULTS_DIR / job["ticker"] / "TradingAgentsStrategy_logs"
                / f"full_states_log_{job['trade_date']}.json"
            ),
        )
    except Exception as e:  # noqa: BLE001
        _update(job_id, status="failed", error=f"{type(e).__name__}: {e}",
                traceback=traceback.format_exc()[-4000:])
    finally:
        _update(job_id, finished_at=_utcnow().isoformat() + "Z",
                duration_s=round(time.time() - t0))


def _public(job: dict[str, Any], full: bool = False) -> dict[str, Any]:
    keys = ["id", "ticker", "trade_date", "status", "stage", "signal", "created_at",
            "started_at", "finished_at", "duration_s", "error", "params"]
    out = {k: job.get(k) for k in keys if job.get(k) is not None}
    if full:
        out["stages_seen"] = job.get("stages_seen")
        out["final_trade_decision"] = job.get("final_trade_decision")
    return out


# ----------------------------------------------------------------- mcp ----

mcp = FastMCP(
    "tradingagents",
    instructions=(
        "TradingAgents multi-agent LLM research framework running on racknerd. "
        "Analyses take ~5-20 minutes: call start_analysis, then poll get_analysis "
        "every minute or so. Past results are in list_reports/get_report and the "
        "decision memory log. Output is research, not financial advice."
    ),
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


@mcp.tool()
def start_analysis(
    ticker: str,
    trade_date: Optional[str] = None,
    analysts: Optional[list[Literal["market", "social", "news", "fundamentals"]]] = None,
    debate_rounds: int = 1,
    risk_rounds: int = 1,
    output_language: Optional[str] = None,
) -> dict:
    """Queue a full TradingAgents analysis (analysts -> bull/bear debate -> trader -> risk team -> portfolio manager).

    ticker: e.g. NVDA, SPY, 0700.HK, BTC-USD. trade_date: YYYY-MM-DD (default: today, UTC).
    analysts: subset of market/social/news/fundamentals (default all; fundamentals dropped for crypto).
    debate_rounds / risk_rounds: 1-5, more rounds = deeper but slower and costlier.
    Returns a job id; poll get_analysis(job_id).
    """
    ticker = ticker.strip().upper()
    if not TICKER_RE.match(ticker):
        raise ValueError(f"invalid ticker: {ticker!r}")
    trade_date = trade_date or dt.date.today().isoformat()
    dt.date.fromisoformat(trade_date)
    if not (1 <= debate_rounds <= 5 and 1 <= risk_rounds <= 5):
        raise ValueError("debate_rounds and risk_rounds must be 1-5")
    asset_type = _detect_asset_type(ticker)
    chosen = list(dict.fromkeys(analysts or ALL_ANALYSTS))
    if asset_type == "crypto":
        chosen = [a for a in chosen if a != "fundamentals"]
    if not chosen:
        raise ValueError("at least one analyst is required")

    job_id = uuid.uuid4().hex[:12]
    with _lock:
        _jobs[job_id] = {
            "id": job_id, "ticker": ticker, "trade_date": trade_date,
            "status": "queued", "stage": None, "stages_seen": [],
            "created_at": _utcnow().isoformat() + "Z",
            "params": {"analysts": chosen, "debate_rounds": debate_rounds,
                       "risk_rounds": risk_rounds, "asset_type": asset_type,
                       "output_language": output_language},
        }
    _save_jobs()
    _pool.submit(_run_job, job_id)
    running = sum(1 for j in _jobs.values() if j["status"] in ("queued", "running"))
    return {"job_id": job_id, "status": "queued", "jobs_in_queue": running,
            "hint": "poll get_analysis(job_id); typical runtime 5-20 min"}


@mcp.tool()
def get_analysis(job_id: str) -> dict:
    """Status of an analysis job. When completed, includes the signal and the full final trade decision."""
    job = _jobs.get(job_id)
    if not job:
        raise ValueError(f"unknown job_id {job_id}")
    out = _public(job, full=True)
    if job["status"] == "running" and job.get("started_at"):
        start = dt.datetime.fromisoformat(job["started_at"].rstrip("Z"))
        out["elapsed_s"] = round((_utcnow() - start).total_seconds())
    return out


@mcp.tool()
def list_analyses(limit: int = 20) -> list[dict]:
    """Recent analysis jobs started through this server, newest first."""
    jobs = sorted(_jobs.values(), key=lambda j: j["created_at"], reverse=True)
    return [_public(j) for j in jobs[:limit]]


@mcp.tool()
def list_reports(ticker: Optional[str] = None) -> list[dict]:
    """Saved analysis reports on disk (including runs made from the CLI), optionally filtered by ticker."""
    out = []
    if not RESULTS_DIR.exists():
        return out
    for tdir in sorted(RESULTS_DIR.iterdir()):
        if not tdir.is_dir() or (ticker and tdir.name.upper() != ticker.strip().upper()):
            continue
        for f in sorted((tdir / "TradingAgentsStrategy_logs").glob("full_states_log_*.json")):
            date = f.stem.removeprefix("full_states_log_")
            out.append({"ticker": tdir.name, "trade_date": date,
                        "size_kb": round(f.stat().st_size / 1024, 1)})
    return out


@mcp.tool()
def get_report(
    ticker: str,
    trade_date: str,
    sections: Optional[list[str]] = None,
) -> dict:
    """Read a saved report. sections: any of market_report, sentiment_report, news_report,
    fundamentals_report, investment_debate_state, investment_plan, trader_investment_decision,
    risk_debate_state, final_trade_decision (default: final_trade_decision + investment_plan)."""
    ticker = ticker.strip().upper()
    if not TICKER_RE.match(ticker):
        raise ValueError("invalid ticker")
    dt.date.fromisoformat(trade_date)
    path = RESULTS_DIR / ticker / "TradingAgentsStrategy_logs" / f"full_states_log_{trade_date}.json"
    if not path.exists():
        raise ValueError(f"no report for {ticker} on {trade_date}")
    data = json.loads(path.read_text())
    sections = sections or ["final_trade_decision", "investment_plan"]
    bad = [s for s in sections if s not in REPORT_SECTIONS]
    if bad:
        raise ValueError(f"unknown sections {bad}; valid: {REPORT_SECTIONS}")
    return {"ticker": ticker, "trade_date": trade_date, **{s: data.get(s) for s in sections}}


@mcp.tool()
def get_decision_memory(ticker: Optional[str] = None, max_chars: int = 20000) -> str:
    """The persistent decision log (past ratings, realised returns vs benchmark, reflections). Optionally filter by ticker."""
    if not MEMORY_LOG.exists():
        return "(memory log is empty)"
    text = MEMORY_LOG.read_text()
    if ticker:
        t = ticker.strip().upper()
        entries = re.split(r"(?m)^(?=\[\d{4}-\d{2}-\d{2} \| )", text)
        text = "".join(e for e in entries if e.startswith("[") and f"| {t} |" in e.split("\n", 1)[0])
        text = text or f"(no entries for {t})"
    return text[-max_chars:]


@mcp.tool()
def server_info() -> dict:
    """LLM provider/models and defaults this TradingAgents instance uses."""
    keys = ["llm_provider", "deep_think_llm", "quick_think_llm", "max_debate_rounds",
            "max_risk_discuss_rounds", "output_language", "data_vendors"]
    return {**{k: DEFAULT_CONFIG.get(k) for k in keys}, "max_parallel_jobs": MAX_PARALLEL,
            "analysts": ALL_ANALYSTS}


# ---------------------------------------------------------------- http ----

class BearerAuth(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.url.path == "/healthz":
            return JSONResponse({"ok": True})
        header = request.headers.get("authorization", "")
        supplied = header[7:] if header.lower().startswith("bearer ") else ""
        if not supplied or not hmac.compare_digest(supplied.encode(), TOKEN.encode()):
            return JSONResponse({"error": "unauthorized"}, status_code=401,
                                headers={"WWW-Authenticate": "Bearer"})
        return await call_next(request)


def main() -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    _load_jobs()
    _save_jobs()
    app = mcp.streamable_http_app()
    app.add_middleware(BearerAuth)
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8765")),
                proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()

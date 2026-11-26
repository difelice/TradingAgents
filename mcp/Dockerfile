# TradingAgents MCP server. Build from the repo root:
#   docker build -f mcp/Dockerfile -t tradingagents-mcp .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /home/appuser/app
COPY . .
RUN pip install --no-cache-dir . "mcp>=1.20,<2" uvicorn \
 && useradd --create-home appuser \
 && install -d -m 0755 -o appuser -g appuser /home/appuser/.tradingagents \
 && install -m 0755 mcp/codex_login.py /usr/local/bin/codex-login \
 && chown -R appuser:appuser /home/appuser

USER appuser
ENV HOME=/home/appuser PYTHONPATH=/home/appuser/app \
    TRADINGAGENTS_CODEX_AUTH_FILE=/home/appuser/.tradingagents/codex_auth.json
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8765/healthz')"
ENTRYPOINT ["python", "/home/appuser/app/mcp/server.py"]

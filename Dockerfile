FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=3000 \
    PR_AGENT_HOST=0.0.0.0 \
    AI_REVIEW_REPO_MEMORY=/data/repo_memory \
    AI_REVIEW_LOG_PATH=/data/pr-agent.log

RUN apt-get update \
    && apt-get install -y --no-install-recommends git curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY . .

RUN useradd -r -u 10001 -m appuser \
    && mkdir -p /data \
    && chown -R appuser:appuser /data /app
USER appuser

EXPOSE 3000
CMD ["python", "-m", "pr_agent.servers.github_app"]

# syntax=docker/dockerfile:1.7
# Image một agent A2A @prod: skill đã kéo từ MLflow (build/<skill>, do xuat_skill.py) + skillops + Claude CLI.
# Không gateway, không MLflow, không Redis lúc chạy. Dùng build.sh (xuất skill rồi build), hoặc tay:
#   docker build -f dong-goi-image/Dockerfile --build-arg SKILL=doi-soat-yeu-cau -t doi-soat-yeu-cau:1.0.3 .
# Context = gốc repo; Dockerfile.dockerignore cạnh file này chỉ cho vào những gì cần (BuildKit).

ARG PYTHON=python:3.11-slim

# ── tầng 1: venv skillops + thư viện của skill, Claude CLI bản native ─────────────────────────────────
FROM ${PYTHON} AS build
ARG SKILL
ARG CLAUDE_VERSION=2.1.347
RUN test -n "${SKILL}" || (echo "thiếu --build-arg SKILL" && exit 1)
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates bash \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY setup.py MANIFEST.in README.md requirements.txt requirements-api.txt requirements-deploy.txt requirements-dev.txt ./
COPY skillops ./skillops
COPY dong-goi-image/requirements/${SKILL}.txt /tmp/agent-requirements.txt
RUN python -m venv /opt/skillops \
    && /opt/skillops/bin/pip install --no-cache-dir ".[api]" -r /tmp/agent-requirements.txt
# bản native (không cần Node), ghim phiên bản; agent gọi `claude -p` với ANTHROPIC_API_KEY
RUN curl -fsSL https://claude.ai/install.sh | bash -s "${CLAUDE_VERSION}" \
    && cp -L /root/.local/bin/claude /usr/local/bin/claude \
    && /usr/local/bin/claude --version

# ── tầng 2: image chạy ───────────────────────────────────────────────────────────────────────────────
FROM ${PYTHON}
ARG SKILL
ARG AGENT_VERSION=""
ARG MLFLOW_VERSION=""
ARG SKILL_DIGEST=""
LABEL org.opencontainers.image.title="${SKILL}" \
      org.opencontainers.image.description="Agent A2A ${SKILL} (skillops, bản @prod đóng sẵn, không cần MLflow)" \
      org.opencontainers.image.version="${AGENT_VERSION}" \
      skillops.skill="${SKILL}" \
      skillops.mlflow.version="${MLFLOW_VERSION}" \
      skillops.digest="${SKILL_DIGEST}"
# git: tự clone kho bằng cloneUrl + PAT (doi-soat), cũng là git http-backend của Job kiểm tra;
# tini: PID 1, gom tiến trình con (claude, graphify, git) và chuyển SIGTERM
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates tini \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /opt/skillops /opt/skillops
COPY --from=build /usr/local/bin/claude /usr/local/bin/claude
# user chạy: không root; /work là chỗ gắn PVC không gian tạm (doi-soat)
RUN useradd --uid 10001 --create-home --home-dir /home/agent --shell /usr/sbin/nologin agent \
    && mkdir -p /work /app && chown agent:agent /work
WORKDIR /app
COPY dong-goi-image/chay_agent.py /app/chay_agent.py
COPY dong-goi-image/kiem-tra /app/kiem-tra
COPY dong-goi-image/agents/${SKILL}.yaml /app/agent/project.yaml
COPY dong-goi-image/build/${SKILL} /app/agent/bundle
ENV PATH=/opt/skillops/bin:/usr/local/bin:/usr/bin:/bin \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/home/agent \
    DISABLE_AUTOUPDATER=1 \
    AGENT_SKILL=${SKILL} \
    AGENT_PROJECT=/app/agent/project.yaml \
    AGENT_BUNDLE=/app/agent/bundle \
    AGENT_PORT=8080
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=2).status==200 else 1)"
ENTRYPOINT ["tini", "--", "python", "/app/chay_agent.py"]

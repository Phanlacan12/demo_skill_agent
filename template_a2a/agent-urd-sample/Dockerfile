# Image agent-urd-sample — agent mẫu A2A 1.0 (dự thảo A2A 0.3): kiểm URD theo biểu mẫu. Tự đủ, không cần image nền riêng.
#   docker build --build-arg VERSION=0.6.0 -t agent-urd-sample:0.6.0 .
# VERSION phải bằng agentVersion trong agent-card.yaml.

# ── tầng 1: cài thư viện vào venv ───────────────────────────────────────────────────────────────────────────────────
FROM python:3.12-slim AS build
COPY requirements.txt /build/requirements.txt
RUN python -m venv /opt/agent && /opt/agent/bin/pip install --no-cache-dir -r /build/requirements.txt

# ── tầng 2: image chạy ─────────────────────────────────────────────────────────────────────────────────────────────
FROM python:3.12-slim
ARG VERSION=0.6.0
LABEL org.opencontainers.image.title="agent-urd-sample" \
      org.opencontainers.image.description="Agent mẫu A2A: kiểm URD theo biểu mẫu" \
      org.opencontainers.image.version="${VERSION}"
# git + ca-certificates: tự lấy kho bằng PAT (card repo.access: [pat])
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /opt/agent /opt/agent
# user triển khai: không phải root, không home, không shell đăng nhập
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin agent \
    && mkdir -p /app && chown agent /app
ENV PATH=/opt/agent/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    AGENT_PORT=8080
WORKDIR /app
COPY --chown=10001:10001 app.py agent-card.yaml agent-card-gateway.yaml bieu-mau-urd.yaml /app/
COPY --chown=10001:10001 urd_agent /app/urd_agent
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=2).status==200 else 1)"
ENTRYPOINT ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080", "--no-server-header"]

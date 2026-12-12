# Image agent A2A agent-phan-loai-van-ban — hợp đồng Agent Review agent-a2a/v1 1.8.0, gọi LLM cách direct (B5).
# Theo chuẩn image của hợp đồng (mục 10 hướng dẫn tích hợp): build 2 tầng, thư viện ghim phiên bản, user 10001 không
# home / không shell, chạy được với root chỉ đọc (--read-only, /tmp là tmpfs) và --cap-drop ALL, HEALTHCHECK /health.
#
# Build từ GỐC repo (context = .), sau `python pipeline.py package --version N` (agent/build/ đã có):
#   make agent-image V=N
#   = docker build -f agent/Dockerfile --build-arg VERSION=1.N.0 --build-arg SKILL_VERSION=N -t agent-phan-loai-van-ban:1.N.0 .
# VERSION phải bằng agentVersion trong agent/build/agent-card.yaml (app.py từ chối khởi động nếu lệch skill.lock.json).
# Danh sách tệp được đưa vào context: agent/Dockerfile.dockerignore (danh sách cho phép).

# ── tầng 1: cài thư viện vào venv ───────────────────────────────────────────────────────────────────────────────────
FROM python:3.11-slim AS build
COPY agent/requirements.txt /build/requirements.txt
RUN python -m venv /opt/agent && /opt/agent/bin/pip install --no-cache-dir -r /build/requirements.txt

# ── tầng 2: image chạy ──────────────────────────────────────────────────────────────────────────────────────────────
FROM python:3.11-slim
ARG VERSION=0.0.0
ARG SKILL_VERSION=0
LABEL org.opencontainers.image.title="agent-phan-loai-van-ban" \
      org.opencontainers.image.description="Agent A2A: phân loại văn bản đến (skill phan-loai-van-ban, MLflow Skill Registry)" \
      org.opencontainers.image.version="${VERSION}" \
      vn.vnpt.agent-review.contract="agent-a2a/v1 1.8.0" \
      vn.vnpt.agent-review.llm-access="direct" \
      vn.vnpt.skill.registry-version="${SKILL_VERSION}"
COPY --from=build /opt/agent /opt/agent
# user triển khai: không phải root, không home, không shell đăng nhập
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin agent \
    && mkdir -p /app && chown agent /app
ENV PATH=/opt/agent/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    LOG_LEVEL=INFO \
    LOG_FORMAT=json \
    LANGSMITH_TRACING=false \
    LANGCHAIN_TRACING_V2=false
WORKDIR /app/agent
COPY --chown=10001:10001 skillops /app/skillops
COPY --chown=10001:10001 agent/app.py /app/agent/app.py
COPY --chown=10001:10001 agent/build /app/agent/build
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=2).status==200 else 1)"
ENTRYPOINT ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080", "--no-server-header", "--no-access-log"]

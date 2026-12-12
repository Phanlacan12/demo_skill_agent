#!/usr/bin/env bash
# Demo end-to-end: v1 bị gate chặn -> v2 lên @prod -> v3 (skill có script) thay v2 -> serve API
# Cần: pip install -e ".[api]" ở gốc repo, MLflow server đang chạy (docker compose up -d ở gốc repo)
set -e
cd "$(dirname "$0")"
ROOT="$(cd ../.. && pwd)"
[ -f "$ROOT/.env" ] || cp "$ROOT/.env.example" "$ROOT/.env"
set -a; source "$ROOT/.env"; set +a
export SKILLOPS_CONFIG=skillops.yaml   # mọi lệnh skillops bên dưới dùng config này

until curl -sf "$MLFLOW_TRACKING_URI/health" >/dev/null; do
  echo "chờ MLflow server tại $MLFLOW_TRACKING_URI ..."; sleep 2
done

echo "== 1. Skill v1: register -> eval -> promote (kỳ vọng bị chặn) =="
skillops all --skill skills/v1/phan-loai-van-ban || true   # mã 1 = không lên prod, đúng kỳ vọng

echo "== 2. Skill v2: register -> eval -> promote (kỳ vọng lên prod) =="
skillops all --skill skills/v2/phan-loai-van-ban || true   # lần chạy sau: @prod đang tốt hơn nên giữ nguyên

echo "== 3. Skill v3 (có scripts/, references/, assets/): chấm local -> register -> eval -> promote =="
skillops eval --skill skills/v3/phan-loai-van-ban
skillops all  --skill skills/v3/phan-loai-van-ban

echo "== 4. Serve @prod (lớp ClassifyAPI kế thừa SkillAPI, khai báo ở api.class) =="
skillops serve --port 8000 &
PID=$!; trap "kill $PID" EXIT
until curl -s localhost:8000/health >/dev/null; do sleep 1; done
curl -s localhost:8000/health; echo
curl -s -X POST localhost:8000/v1/classify -H 'Content-Type: application/json' \
  -d '{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'; echo

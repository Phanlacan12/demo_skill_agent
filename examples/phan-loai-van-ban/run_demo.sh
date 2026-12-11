#!/usr/bin/env bash
# Demo end-to-end:
#   Phát triển: v1 bị gate chặn -> v2 lên @prod
#   Ship:       bật gateway + deploy v2 thành API
#               -> v3 (skill có script) thay v2 trên @prod
#               -> deploy v3: dựng API mới, kiểm tra, chuyển traffic, tắt API v2
# Cần: pip install -e ".[api,deploy]" ở gốc repo; MLflow server và Redis đang chạy
#      (docker compose up -d ở gốc repo, thông tin kết nối trong .env)
# Chạy canary thay cho blue-green: ROLLOUT_STRATEGY=canary CANARY_STEP_INTERVAL_S=5 ./run_demo.sh
set -e
cd "$(dirname "$0")"
ROOT="$(cd ../.. && pwd)"
[ -f "$ROOT/.env" ] || cp "$ROOT/.env.example" "$ROOT/.env"
# nạp .env nhưng không ghi đè biến đã đặt sẵn (vd ROLLOUT_STRATEGY=canary ./run_demo.sh)
while IFS='=' read -r k v; do
  [[ $k =~ ^[A-Z_][A-Z0-9_]*$ ]] && [ -z "${!k+x}" ] && export "$k=$v"
done < "$ROOT/.env"
export SKILLOPS_CONFIG=skillops.yaml   # mọi lệnh skillops bên dưới dùng config này
GW="http://localhost:8000"             # deploy.gateway_port trong skillops.yaml
TEXT='{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'

until curl -sf "$MLFLOW_TRACKING_URI/health" >/dev/null; do
  echo "chờ MLflow server tại $MLFLOW_TRACKING_URI ..."; sleep 2
done
until python -c 'import redis, os; redis.Redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0")).ping()' 2>/dev/null; do
  echo "chờ Redis tại ${REDIS_URL:-redis://localhost:6379/0} ..."; sleep 2
done

BODY=$(mktemp)
classify() {  # gọi qua gateway, in kèm bản API đã trả lời
  curl -s -D - -o "$BODY" -X POST "$GW/v1/classify" -H 'Content-Type: application/json' -d "$TEXT" \
    | grep -i '^x-upstream' | tr -d '\r'
  cat "$BODY"; echo
}

echo "== 1. Skill v1: register -> eval -> promote (kỳ vọng bị chặn) =="
skillops all --skill skills/v1/phan-loai-van-ban || true   # mã 1 = không lên prod, đúng kỳ vọng

echo "== 2. Skill v2: register -> eval -> promote (kỳ vọng lên prod) =="
skillops all --skill skills/v2/phan-loai-van-ban || true   # lần chạy sau: @prod đang tốt hơn nên giữ nguyên

echo "== 3. Bật gateway, đóng gói bản @prod hiện tại thành API =="
skillops gateway &
GW_PID=$!
cleanup() {
  echo "== Dọn dẹp: tắt các API đã deploy và gateway =="
  skillops undeploy >/dev/null || true
  kill "$GW_PID" 2>/dev/null || true
  rm -f "$BODY"
}
trap cleanup EXIT
until curl -sf "$GW/gateway/health" >/dev/null; do sleep 1; done
skillops deploy
classify

echo "== 4. Skill v3 (có scripts/, references/, assets/): chấm local -> register -> eval -> promote =="
skillops eval --skill skills/v3/phan-loai-van-ban
skillops all  --skill skills/v3/phan-loai-van-ban

echo "== 5. Deploy @prod mới (${ROLLOUT_STRATEGY:-bluegreen}) trong lúc vẫn có traffic =="
CODES=$(mktemp)
( while true; do
    curl -s -o /dev/null -w '%{http_code}\n' -X POST "$GW/v1/classify" -H 'Content-Type: application/json' -d "$TEXT"
    sleep 0.2
  done >"$CODES" ) &
LOAD_PID=$!
skillops deploy || true
kill "$LOAD_PID" 2>/dev/null; wait "$LOAD_PID" 2>/dev/null || true
echo "Mã HTTP client nhận được trong lúc chuyển bản (số lần, mã):"
sort "$CODES" | uniq -c; rm -f "$CODES"
classify

echo "== 6. Trạng thái service (đọc từ Redis + kiểm tra /health từng API) =="
skillops status

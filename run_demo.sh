#!/usr/bin/env bash
# Demo end-to-end:
#   v1 bị gate chặn -> v2 lên @prod -> bật gateway + deploy v2 thành API
#   -> v3 (skill có script) thay v2 trên @prod -> deploy v3: dựng API mới, kiểm tra, chuyển traffic, tắt API v2
# Cần MLflow server và Redis đang chạy: docker compose up -d (thông tin kết nối trong .env)
# Chạy canary thay cho blue-green: ROLLOUT_STRATEGY=canary CANARY_STEP_INTERVAL_S=5 ./run_demo.sh
set -e
cd "$(dirname "$0")"
[ -f .env ] || cp .env.example .env
# nạp .env nhưng không ghi đè biến đã đặt sẵn (vd ROLLOUT_STRATEGY=canary ./run_demo.sh), giống load_dotenv
while IFS='=' read -r k v; do
  [[ $k =~ ^[A-Z_][A-Z0-9_]*$ ]] && [ -z "${!k+x}" ] && export "$k=$v"
done < .env
GW="http://localhost:${GATEWAY_PORT:-8000}"
TEXT='{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'

until curl -sf "$MLFLOW_TRACKING_URI/health" >/dev/null; do
  echo "chờ MLflow server tại $MLFLOW_TRACKING_URI ..."; sleep 2
done
until python -c 'from skillops.state import StateStore; StateStore().ping()' 2>/dev/null; do
  echo "chờ Redis tại ${REDIS_URL:-redis://localhost:6379/0} ..."; sleep 2
done

BODY=$(mktemp)
classify() {  # gọi qua gateway, in kèm bản API đã trả lời
  curl -s -D - -o "$BODY" -X POST "$GW/v1/classify" -H 'Content-Type: application/json' -d "$TEXT" \
    | grep -i '^x-upstream' | tr -d '\r'
  cat "$BODY"; echo
}

echo "== 1. Skill v1: register -> eval -> promote (kỳ vọng bị chặn) =="
python pipeline.py all --skill skills/v1/phan-loai-van-ban || true   # mã 1 = không lên prod, đúng kỳ vọng

echo "== 2. Skill v2: register -> eval -> promote (kỳ vọng lên prod) =="
python pipeline.py all --skill skills/v2/phan-loai-van-ban || true   # lần chạy sau: @prod đang tốt hơn nên giữ nguyên

echo "== 3. Bật gateway, đóng gói bản @prod hiện tại thành API =="
python pipeline.py gateway &
GW_PID=$!
cleanup() {
  echo "== Dọn dẹp: tắt các API đã deploy và gateway =="
  python pipeline.py undeploy >/dev/null || true
  kill "$GW_PID" 2>/dev/null || true
  rm -f "$BODY"
}
trap cleanup EXIT
until curl -sf "$GW/gateway/health" >/dev/null; do sleep 1; done
python pipeline.py deploy
classify

echo "== 4. Skill v3 (có scripts/, references/, assets/): chấm local -> register -> eval -> promote =="
python pipeline.py eval --skill skills/v3/phan-loai-van-ban
python pipeline.py all  --skill skills/v3/phan-loai-van-ban

echo "== 5. Deploy @prod mới (${ROLLOUT_STRATEGY:-bluegreen}) trong lúc vẫn có traffic =="
CODES=$(mktemp)
( while true; do
    curl -s -o /dev/null -w '%{http_code}\n' -X POST "$GW/v1/classify" -H 'Content-Type: application/json' -d "$TEXT"
    sleep 0.2
  done >"$CODES" ) &
LOAD_PID=$!
python pipeline.py deploy || true
kill "$LOAD_PID" 2>/dev/null; wait "$LOAD_PID" 2>/dev/null || true
echo "Mã HTTP client nhận được trong lúc chuyển bản (số lần, mã):"
sort "$CODES" | uniq -c; rm -f "$CODES"
classify

echo "== 6. Trạng thái service (đọc từ Redis + kiểm tra /health từng API) =="
python pipeline.py status

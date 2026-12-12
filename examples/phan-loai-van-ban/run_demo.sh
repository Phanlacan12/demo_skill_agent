#!/usr/bin/env bash
# Demo end-to-end hai luồng:
#   Phát triển (skillops.yaml): v1 bị gate chặn -> v2 lên @prod
#   Ship (../projects/van-thu.yaml): bật gateway của project, deploy skill vào project
#        -> v3 thay v2 trên @prod -> deploy v3: dựng API mới, kiểm tra, chuyển traffic, tắt API v2
# Cần: pip install -e ".[api,deploy]" ở gốc repo; MLflow server và Redis đang chạy
#      (docker compose up -d ở gốc repo, thông tin kết nối trong .env)
# Chạy canary thay cho blue-green: ROLLOUT_STRATEGY=canary CANARY_STEP_INTERVAL_S=5 ./run_demo.sh
# Deploy thêm skill vào project thứ hai (dùng chung Redis, gateway :8001): DEMO_SECOND_PROJECT=1 ./run_demo.sh
set -e
cd "$(dirname "$0")"
ROOT="$(cd ../.. && pwd)"
[ -f "$ROOT/.env" ] || cp "$ROOT/.env.example" "$ROOT/.env"
# nạp .env nhưng không ghi đè biến đã đặt sẵn (vd ROLLOUT_STRATEGY=canary ./run_demo.sh)
while IFS='=' read -r k v; do
  [[ $k =~ ^[A-Z_][A-Z0-9_]*$ ]] && [ -z "${!k+x}" ] && export "$k=$v"
done < "$ROOT/.env"
export SKILLOPS_CONFIG=skillops.yaml           # config của skill (luồng phát triển)
PROJECT=../projects/van-thu.yaml               # project mà người deploy chọn (luồng ship)
GW="http://localhost:8000"                     # gateway.port trong van-thu.yaml
URL="$GW/phan-loai-van-ban/v1/classify"        # gateway định tuyến theo tên skill
TEXT='{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'

until curl -sf "$MLFLOW_TRACKING_URI/health" >/dev/null; do
  echo "chờ MLflow server tại $MLFLOW_TRACKING_URI ..."; sleep 2
done
until python -c 'import redis, os; redis.Redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0")).ping()' 2>/dev/null; do
  echo "chờ Redis tại ${REDIS_URL:-redis://localhost:6379/0} ..."; sleep 2
done

BODY=$(mktemp)
classify() {  # gọi qua gateway, in kèm bản API đã trả lời
  curl -s -D - -o "$BODY" -X POST "${1:-$URL}" -H 'Content-Type: application/json' -d "$TEXT" \
    | grep -i '^x-upstream' | tr -d '\r'
  cat "$BODY"; echo
}

echo "== 1. [Phát triển] Skill v1: register -> eval -> promote (kỳ vọng bị chặn) =="
skillops all --skill skills/v1/phan-loai-van-ban || true   # mã 1 = không lên prod, đúng kỳ vọng

echo "== 2. [Phát triển] Skill v2: register -> eval -> promote (kỳ vọng lên prod) =="
skillops all --skill skills/v2/phan-loai-van-ban || true   # lần chạy sau: @prod đang tốt hơn nên giữ nguyên

echo "== 3. [Ship] Bật gateway của project van-thu, deploy skill vào project =="
skillops --project "$PROJECT" gateway &
GW_PID=$!
GW2_PID=""
cleanup() {
  echo "== Dọn dẹp: tắt các API đã deploy và gateway =="
  skillops --project "$PROJECT" undeploy >/dev/null || true
  [ -n "$GW2_PID" ] && skillops --project ../projects/thu-nghiem.yaml undeploy >/dev/null || true
  kill "$GW_PID" $GW2_PID 2>/dev/null || true
  rm -f "$BODY"
}
trap cleanup EXIT
until curl -sf "$GW/gateway/health" >/dev/null; do sleep 1; done
skillops --project "$PROJECT" deploy     # skill = SKILLOPS_CONFIG, project = van-thu
classify

echo "== 4. [Phát triển] Skill v3 (có scripts/, references/, assets/): chấm local -> register -> eval -> promote =="
skillops eval --skill skills/v3/phan-loai-van-ban
skillops all  --skill skills/v3/phan-loai-van-ban

echo "== 5. [Ship] Deploy @prod mới (${ROLLOUT_STRATEGY:-bluegreen}) vào van-thu trong lúc vẫn có traffic =="
CODES=$(mktemp)
( while true; do
    curl -s -o /dev/null -w '%{http_code}\n' -X POST "$URL" -H 'Content-Type: application/json' -d "$TEXT"
    sleep 0.2
  done >"$CODES" ) &
LOAD_PID=$!
skillops --project "$PROJECT" deploy || true
kill "$LOAD_PID" 2>/dev/null; wait "$LOAD_PID" 2>/dev/null || true
echo "Mã HTTP client nhận được trong lúc chuyển bản (số lần, mã):"
sort "$CODES" | uniq -c; rm -f "$CODES"
classify

if [ -n "${DEMO_SECOND_PROJECT:-}" ]; then
  echo "== 5b. [Ship] Deploy cùng skill vào project thu-nghiem (gateway :8001, chung Redis) =="
  skillops --project ../projects/thu-nghiem.yaml gateway &
  GW2_PID=$!
  until curl -sf "http://localhost:8001/gateway/health" >/dev/null; do sleep 1; done
  skillops --project ../projects/thu-nghiem.yaml deploy
  classify "http://localhost:8001/phan-loai-van-ban/v1/classify"
fi

echo "== 6. [Ship] Trạng thái project van-thu (đọc từ Redis + kiểm tra /health từng API) =="
skillops --project "$PROJECT" status

#!/usr/bin/env bash
# Demo end-to-end theo hai vai trò, mỗi vai chạy trong thư mục của mình:
#   [Dev]    phat-trien-skill/  (skillops.yaml: kho, agent, eval)
#            v1 bị gate chặn -> v2 lên @prod -> ... -> v3 thay v2 trên @prod
#   [Deploy] trien-khai/        (van-thu.yaml: project, gateway, đóng gói API)
#            bật gateway, deploy skill theo TÊN; không đọc gì trong phat-trien-skill/
# Bàn giao giữa hai vai chỉ là: tên skill + version mang @prod trong MLflow.
# Cần: pip install -e ".[api,deploy]" ở gốc repo; MLflow server và Redis đang chạy
#      (docker compose up -d ở gốc repo, thông tin kết nối trong .env)
# Chạy canary thay cho blue-green: ROLLOUT_STRATEGY=canary CANARY_STEP_INTERVAL_S=5 ./run_demo.sh
# Deploy thêm vào project thu-nghiem (đóng gói API gốc, gateway :8001): DEMO_SECOND_PROJECT=1 ./run_demo.sh
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
DEV_DIR="$HERE/phat-trien-skill"     # thư mục của người phát triển skill
SHIP_DIR="$HERE/trien-khai"          # thư mục của người deploy
[ -f "$ROOT/.env" ] || cp "$ROOT/.env.example" "$ROOT/.env"
# nạp .env nhưng không ghi đè biến đã đặt sẵn (vd ROLLOUT_STRATEGY=canary ./run_demo.sh)
while IFS='=' read -r k v; do
  [[ $k =~ ^[A-Z_][A-Z0-9_]*$ ]] && [ -z "${!k+x}" ] && export "$k=$v"
done < "$ROOT/.env"
unset SKILLOPS_CONFIG SKILLOPS_PROJECT
SKILL=phan-loai-van-ban
GW="http://localhost:8000"                     # gateway.port trong van-thu.yaml
URL="$GW/$SKILL/v1/classify"                   # van-thu đóng gói bằng ClassifyAPI
TEXT='{"text":"Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'

# mỗi vai chỉ thấy thư mục của mình và config của mình
dev()  { (cd "$DEV_DIR"  && skillops --config skillops.yaml "$@"); }
ship() { (cd "$SHIP_DIR" && skillops "$@"); }

until curl -sf "$MLFLOW_TRACKING_URI/health" >/dev/null; do
  echo "chờ MLflow server tại $MLFLOW_TRACKING_URI ..."; sleep 2
done
until python -c 'import redis, os; redis.Redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0")).ping()' 2>/dev/null; do
  echo "chờ Redis tại ${REDIS_URL:-redis://localhost:6379/0} ..."; sleep 2
done

BODY=$(mktemp)
call() {  # gọi qua gateway, in kèm bản API đã trả lời
  curl -s -D - -o "$BODY" -X POST "${1:-$URL}" -H 'Content-Type: application/json' -d "$TEXT" \
    | grep -i '^x-upstream' | tr -d '\r'
  cat "$BODY"; echo
}
release() {  # [Dev] register -> eval chính thức -> promote một thư mục skill
  local v
  v=$(dev register --skill "skills/$1/$SKILL")
  dev eval --version "$v" >/dev/null
  if dev promote --version "$v"; then
    echo ">> [Bàn giao] $SKILL version $v đang mang @prod"
  else
    echo ">> version $v không lên @prod (gate chặn hoặc @prod đang tốt hơn)"
  fi
}

echo "== 1. [Dev] Skill v1: register -> eval -> promote (kỳ vọng bị gate chặn) =="
dev all --skill "skills/v1/$SKILL" || true   # mã 1 = không lên prod, đúng kỳ vọng

echo "== 2. [Dev] Skill v2: register -> eval --version (ghi agent đã eval) -> promote =="
release v2

echo "== 3. [Deploy] Bật gateway của project van-thu, deploy skill theo tên =="
(cd "$SHIP_DIR" && exec skillops --project van-thu.yaml gateway) &
GW_PID=$!
GW2_PID=""
cleanup() {
  echo "== Dọn dẹp: tắt các API đã deploy và gateway =="
  ship --project van-thu.yaml undeploy >/dev/null || true
  [ -n "$GW2_PID" ] && ship --project thu-nghiem.yaml undeploy >/dev/null || true
  kill "$GW_PID" $GW2_PID 2>/dev/null || true
  rm -f "$BODY"
}
trap cleanup EXIT
until curl -sf "$GW/gateway/health" >/dev/null; do sleep 1; done
ship --project van-thu.yaml deploy --skill "$SKILL"     # version mang @prod, API ClassifyAPI
call

echo "== 4. [Dev] Skill v3 (có scripts/, references/, assets/): eval local -> release =="
dev eval --skill "skills/v3/$SKILL" >/dev/null
release v3

echo "== 5. [Deploy] Deploy @prod mới (${ROLLOUT_STRATEGY:-bluegreen}) vào van-thu trong lúc vẫn có traffic =="
CODES=$(mktemp)
( while true; do
    curl -s -o /dev/null -w '%{http_code}\n' -X POST "$URL" -H 'Content-Type: application/json' -d "$TEXT"
    sleep 0.2
  done >"$CODES" ) &
LOAD_PID=$!
ship --project van-thu.yaml deploy --skill "$SKILL" || true
kill "$LOAD_PID" 2>/dev/null; wait "$LOAD_PID" 2>/dev/null || true
echo "Mã HTTP client nhận được trong lúc chuyển bản (số lần, mã):"
sort "$CODES" | uniq -c; rm -f "$CODES"
call

if [ -n "${DEMO_SECOND_PROJECT:-}" ]; then
  echo "== 5b. [Deploy] Cùng skill vào project thu-nghiem: đóng gói khác (API gốc /v1/invoke), gateway :8001 =="
  (cd "$SHIP_DIR" && exec skillops --project thu-nghiem.yaml gateway) &
  GW2_PID=$!
  until curl -sf "http://localhost:8001/gateway/health" >/dev/null; do sleep 1; done
  ship --project thu-nghiem.yaml deploy --skill "$SKILL"
  call "http://localhost:8001/$SKILL/v1/invoke"
fi

echo "== 6. [Deploy] Trạng thái project van-thu (Redis + /health từng API) =="
ship --project van-thu.yaml status

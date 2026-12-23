#!/usr/bin/env bash
# Đưa agent thẩm định SAD / LLD / Sizing ra Internet qua ngrok: ngrok -> gateway -> bản build.
#   bash public_ngrok.sh [thu-nghiem.yaml|tham-dinh.yaml]   # bật (mặc định thu-nghiem.yaml)
#   bash public_ngrok.sh stop [file project]                # tắt ngrok, gateway, agent
# Cần: docker compose up -d (MLflow, Redis) và một lần `ngrok config add-authtoken <token>`.
# tham-dinh.yaml cần thêm SMOKE_ANTHROPIC_KEY trong .env (chạy thử một lệnh với AI thật lúc deploy).
set -euo pipefail
cd "$(dirname "$0")"
ROOT=$(cd ../../.. && pwd)
ENV_FILE=$ROOT/.env
SKILLOPS=$ROOT/.venv/bin/skillops
mkdir -p logs

ACTION=start
if [ "${1:-}" = stop ]; then ACTION=stop; shift; fi
PROJECT=${1:-thu-nghiem.yaml}
[ -f "$PROJECT" ] || { echo "Không thấy file project $PROJECT"; exit 1; }
PORT=$(awk '/^gateway:/ {g=1} g && /^ *port:/ {print $2; exit}' "$PROJECT")
# các agent của project: "<agent_code>/<agent_version>" theo thứ tự trong mục skills
AGENTS=$(awk '/^ *agent_code:/ {c=$2} /^ *agent_version:/ {print c "/" $2}' "$PROJECT")

# tắt đúng tiến trình mà script này đã bật (pid ghi trong logs/)
stop_pid() {
  local file=logs/$1.pid pid
  [ -f "$file" ] || return 0
  pid=$(cat "$file")
  if ps -p "$pid" -o command= 2>/dev/null | grep -q "$2"; then
    kill "$pid"
    while kill -0 "$pid" 2>/dev/null; do sleep 0.2; done
  fi
  rm -f "$file"
}

if [ "$ACTION" = stop ]; then
  stop_pid ngrok "ngrok http"
  "$SKILLOPS" --project "$PROJECT" undeploy 2>>logs/public.log
  stop_pid gateway "skillops"
  echo "Đã tắt."
  exit 0
fi

ngrok config check >/dev/null 2>&1 || {
  echo "ngrok chưa có authtoken. Lấy ở https://dashboard.ngrok.com/get-started/your-authtoken rồi chạy:"
  echo "  ngrok config add-authtoken <token>"
  exit 1
}

# tắt ngrok, gateway mà script này đã bật lần trước (pid trong logs/)
stop_pid ngrok "ngrok http"
stop_pid gateway "skillops"

# ngrok khác (VD tunnel của agent URD) đang giữ API localhost:4040: địa chỉ đọc ở dưới sẽ là của tunnel đó
if curl -s -o /dev/null localhost:4040/api/tunnels; then
  echo "Đang có một ngrok khác chạy (localhost:4040). Tắt nó trước, hoặc dùng gói ngrok cho nhiều phiên."
  exit 1
fi

# khoá: sinh lần đầu, giữ nguyên các lần sau
has_env() { grep -q "^$1=." "$ENV_FILE" 2>/dev/null; }
[ -f agent-llm.pem ] || (umask 077 && openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out agent-llm.pem 2>/dev/null)
has_env DOC_A2A_KEY || printf '\n# X-API-Key BE dùng để gọi agent thẩm định SAD / LLD / Sizing\nDOC_A2A_KEY=%s\n' "$(openssl rand -hex 24)" >>"$ENV_FILE"
has_env DOC_LLM_PRIVATE_KEY_FILE || echo "DOC_LLM_PRIVATE_KEY_FILE=agent-llm.pem" >>"$ENV_FILE"

# ngrok trước: địa chỉ công khai phải có trong card
nohup ngrok http "$PORT" --traffic-policy-file ngrok-policy.yml --inspect=false --log logs/ngrok.log >/dev/null 2>&1 &
echo $! >logs/ngrok.pid
URL=
for _ in $(seq 40); do
  URL=$(curl -s localhost:4040/api/tunnels | grep -oE '"public_url": *"https://[^"]+' | grep -oE 'https://.*' | head -1 || true)
  [ -n "$URL" ] && break
  kill -0 "$(cat logs/ngrok.pid)" 2>/dev/null || break
  sleep 0.5
done
[ -n "$URL" ] || { echo "ngrok không mở được:"; grep -iE "err|fail" logs/ngrok.log | tail -3; rm -f logs/ngrok.pid; exit 1; }
export DOC_GATEWAY_PUBLIC_URL=$URL

nohup "$SKILLOPS" --project "$PROJECT" gateway >logs/gateway.log 2>&1 &
echo $! >logs/gateway.pid
for _ in $(seq 60); do curl -sf "localhost:$PORT/gateway/health" >/dev/null && break; sleep 0.5; done
for agent in $AGENTS; do
  "$SKILLOPS" --project "$PROJECT" deploy --skill "${agent%%/*}" 2>>logs/public.log
done

for agent in $AGENTS; do
  BASE=$URL/$agent
  printf '\nBE đăng ký địa chỉ: %s/\n' "$BASE"
  echo "Kiểm từ Internet:"
  echo "  health          $(curl -s -o /dev/null -w '%{http_code}' "$BASE/health")  (mong 200)"
  echo "  card            $(curl -s -o /dev/null -w '%{http_code}' "$BASE/.well-known/agent-card.json")  (mong 200)"
  echo "  /a2a không khoá $(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' -d '{}' "$BASE/a2a")  (mong 401)"
done
echo
echo "X-API-Key: DOC_A2A_KEY (doc-audit), URD_A2A_KEY (urd-audit), DOISOAT_A2A_KEY (doi-soat-yeu-cau) trong $ENV_FILE"
echo "Trang nội bộ    $(curl -s -o /dev/null -w '%{http_code}' "$URL/gateway/status")  (mong 404)"

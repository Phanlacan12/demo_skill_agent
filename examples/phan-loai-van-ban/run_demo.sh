#!/usr/bin/env bash
# Demo end-to-end của ví dụ phân loại văn bản đến, theo hai vai, chạy từng màn hoặc chạy hết.
# Agent mặc định là Claude qua Claude Code CLI (agent.model = claude-cli:sonnet trong skillops.yaml);
# SKILL_MODEL=offline để chạy không cần claude (CI): khi đó v4 cho kết quả như v3 và không lên @prod.
# Kịch bản trình bày (lời dẫn, chỉ gì trên MLflow UI, cách kiểm tra): KICH-BAN-DEMO.md
#
#   bash examples/phan-loai-van-ban/run_demo.sh <màn>
#
#   chuan-bi    kiểm tra máy trước buổi demo (claude đăng nhập, MLflow, Redis, kho trống, cache)
#   a1          [Dev]    skill theo chuẩn SkillOps (cấu trúc thư mục, SKILL.md)
#   a2          [Dev]    v1: register -> eval -> promote, gate chặn
#   a3          [Dev]    v2: eval trên máy -> register -> eval --version -> promote: @prod = v2
#   b1          [Deploy] bật gateway van-thu, deploy @prod, gọi thử, nghiệm thu
#   a4          [Dev]    v3: eval trên máy rồi release: @prod = v3
#   b2          [Deploy] deploy v3 (blue-green) trong lúc có traffic
#   a5          [Dev]    đọc kết quả từng mẫu của bản @prod: nhóm lỗi = văn bản không khớp từ khóa
#   a6          [Dev]    v4 (chỉ sửa SKILL.md + tài liệu: agent tự suy luận khi không khớp từ khóa) -> @prod = v4
#   a7          [Dev]    (tùy chọn) cùng v4, đổi model haiku: điểm và latency khác, đều được ghi lại
#   b3          [Deploy] deploy v4 bằng canary trong lúc có traffic: câu trả lời đổi theo version
#   b4          [Deploy] nghiệm thu sau deploy: checklist + status + header
#   b5          [Deploy] diễn tập rollback rồi deploy lại
#   b6          [Deploy] cổng kiểm soát: version chưa eval không deploy được
#   b7          [Deploy] (tùy chọn) cùng skill vào project thu-nghiem: gateway :8001, API gốc /v1/invoke
#   don-dep     gỡ skill khỏi các project, tắt gateway
#   tat-ca      chạy hết a1 -> b6 theo thứ tự rồi dọn dẹp (tổng duyệt, làm nóng cache Claude)
#
# Cần: Linux / macOS / WSL2 (deploy dùng process group), venv đã cài `pip install -e ".[api,deploy]"`
#      và đang bật; `claude` đã đăng nhập; `docker compose up -d` ở gốc repo (MLflow :5001, Redis).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
DEV_DIR="$HERE/phat-trien-skill"
SHIP_DIR="$HERE/trien-khai"
[ -f "$ROOT/.env" ] || cp "$ROOT/.env.example" "$ROOT/.env"
while IFS='=' read -r k v; do  # nạp .env, không ghi đè biến đã đặt
  [[ $k =~ ^[A-Z_][A-Z0-9_]*$ ]] && [ -z "${!k+x}" ] && export "$k=$v"
done < "$ROOT/.env"
unset SKILLOPS_CONFIG SKILLOPS_PROJECT

SKILL=phan-loai-van-ban
P=van-thu.yaml
GW="http://localhost:8000"
URL="$GW/$SKILL/v1/classify"
DE='Báo cáo sự cố phần mềm eOffice không gửi được văn bản'          # khớp từ khóa
KHO='Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027'   # không khớp từ khóa nào
export PYTHONIOENCODING=utf-8
export CANARY_STEP_INTERVAL_S="${CANARY_STEP_INTERVAL_S:-10}"   # van-thu.yaml: mỗi bước canary chờ bao lâu

say()  { printf '\n\033[1;34m== %s ==\033[0m\n' "$*"; }
note() { printf '\033[0;33m>> %s\033[0m\n' "$*"; }
show() { printf '\033[2m$ %s\033[0m\n' "$*"; }
run()  { show "$*"; "$@"; }
dev()  { (cd "$DEV_DIR" && run skillops --config skillops.yaml "$@"); }
ship() { (cd "$SHIP_DIR" && run skillops --project "$P" "$@"); }
ui()   { printf '\033[1;32m[MLflow UI] %s\033[0m\n' "$*"; }   # việc cần làm trên giao diện web

release() {  # [Dev] register -> eval --version -> promote; in version
  local dir="skills/$1/$SKILL" v
  v=$( (cd "$DEV_DIR" && skillops --config skillops.yaml register --skill "$dir") )
  show "skillops --config skillops.yaml register --skill $dir   # -> version $v"
  dev eval --version "$v" >/dev/null
  if dev promote --version "$v"; then
    note "[Bàn giao] $SKILL version $v đang mang @prod"
  else
    note "version $v KHÔNG lên @prod (gate chặn hoặc @prod đang tốt hơn)"
  fi
}

call() {  # gọi qua gateway, in header cho biết bản nào trả lời
  local body
  body=$(python -c 'import json,sys; print(json.dumps({"text": sys.argv[1]}, ensure_ascii=False))' "$1")
  show "curl -i -X POST $URL -d '$body'"
  curl -s -D - -o /tmp/skillops_demo_body -X POST "$URL" \
    -H 'Content-Type: application/json' -d "$body" | grep -i '^x-upstream' | tr -d '\r'
  cat /tmp/skillops_demo_body; echo
}

gateway_start() {
  if curl -sf "$GW/gateway/health" >/dev/null 2>&1; then note "gateway van-thu đã chạy"; return; fi
  mkdir -p "$SHIP_DIR/logs"
  show "skillops --project $P gateway &     # log: trien-khai/logs/gateway.log"
  (cd "$SHIP_DIR" && { nohup skillops --project "$P" gateway >logs/gateway.log 2>&1 &
   echo $! >.gateway.pid; })   # $! = PID của gateway, file nằm trong trien-khai/ (don-dep đọc ở đó)
  until curl -sf "$GW/gateway/health" >/dev/null 2>&1; do sleep 1; done
  note "gateway sống: $GW/gateway/health"
}

TRAFFIC_LOG=""
TRAFFIC_PID=""
traffic_start() {  # client giả: gọi liên tục một câu, ghi mã HTTP + version + đơn vị
  TRAFFIC_LOG=$(mktemp)
  local body
  body=$(python -c 'import json,sys; print(json.dumps({"text": sys.argv[1]}, ensure_ascii=False))' "$1")
  note "client giả gọi liên tục: \"$1\""
  ( while true; do
      python - "$URL" "$body" <<'PY' || true
import json, sys, time, httpx
try:
    r = httpx.post(sys.argv[1], content=sys.argv[2].encode(),
                   headers={"Content-Type": "application/json"}, timeout=180)
    dv = r.json().get("don_vi") if r.status_code == 200 else "-"
    print(time.strftime("%T"), f"HTTP {r.status_code}", f"v{r.headers.get('x-upstream-version')}", dv, flush=True)
except Exception as e:
    print(time.strftime("%T"), "LỖI", type(e).__name__, flush=True)
PY
      sleep 0.3
    done ) >"$TRAFFIC_LOG" 2>/dev/null &
  TRAFFIC_PID=$!
  sleep 2
}
traffic_tail() {  # để client gọi thêm một lúc sau khi chuyển bản: thấy câu trả lời của bản mới
  local n="${TRAFFIC_TAIL_S:-20}"
  note "client tiếp tục gọi thêm ${n}s sau khi chuyển bản"
  sleep "$n"
}
traffic_stop() {
  kill "$TRAFFIC_PID" 2>/dev/null || true; wait "$TRAFFIC_PID" 2>/dev/null || true
  note "client nhận được trong lúc chuyển bản (số lần | mã | version | đơn vị):"
  cut -d' ' -f2- "$TRAFFIC_LOG" | sort | uniq -c
  rm -f "$TRAFFIC_LOG"
}

# ---------------------------------------------------------------- các màn
chuan_bi() {
  say "Chuẩn bị: kiểm tra máy trước buổi demo"
  local bad=0
  python -c 'import sys; assert sys.version_info[:2] >= (3, 11)' \
    && note "Python $(python -V 2>&1 | cut -d' ' -f2)" || { note "Cần Python 3.11 (venv)"; bad=1; }
  command -v skillops >/dev/null && note "skillops: $(command -v skillops)" || { note "Chưa cài skillops"; bad=1; }
  if command -v claude >/dev/null; then
    note "claude $(claude --version 2>/dev/null | head -1)"
    if echo 'Trả lời đúng một chữ: ok' | (cd /tmp && claude -p --model sonnet --tools "" \
         --no-session-persistence --output-format json) | grep -q '"is_error":false'; then
      note "claude -p --model sonnet: đã đăng nhập, gọi được"
    else note "claude -p lỗi: chạy 'claude' một lần để đăng nhập"; bad=1; fi
  else note "Chưa có Claude Code CLI (claude)"; bad=1; fi
  curl -sf "$MLFLOW_TRACKING_URI/health" >/dev/null \
    && note "MLflow: $MLFLOW_TRACKING_URI" || { note "MLflow chưa chạy: docker compose up -d"; bad=1; }
  python -c 'import redis, os; redis.Redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0")).ping()' 2>/dev/null \
    && note "Redis: ${REDIS_URL:-redis://localhost:6379/0}" || { note "Redis chưa chạy"; bad=1; }
  local n
  n=$(python - <<'PY' 2>/dev/null || echo "?"
import os
from mlflow import MlflowClient
c = MlflowClient(os.environ["MLFLOW_TRACKING_URI"])
try:
    print(len(c.search_skill_versions(filter_string="name='phan-loai-van-ban'")))
except Exception:
    print(0)
PY
)
  if [ "$n" = "0" ]; then note "Skill Registry: chưa có version nào của $SKILL (số version sẽ khớp slide)"
  else note "Skill Registry đã có $n version của $SKILL: số version sẽ lệch slide, @prod cũ ảnh hưởng promote (xem mục Làm sạch trong kịch bản)"; fi
  local c1 c2
  c1=$( (ls "$DEV_DIR/.llm_cache" 2>/dev/null || true) | wc -l | tr -d ' ')
  c2=$( (ls "$SHIP_DIR/.llm_cache" 2>/dev/null || true) | wc -l | tr -d ' ')
  note "Cache Claude: dev $c1 lời gọi, deploy $c2 lời gọi (0 = chưa tổng duyệt: eval sẽ chậm)"
  return $bad
}

a1() {
  say "A1. [Dev] Skill theo chuẩn Agent Skills + agent Claude dùng nó thế nào"
  run find "$DEV_DIR/skills/v3/$SKILL" -type f -not -path '*/__pycache__/*' | sed "s#$DEV_DIR/##"
  run sed -n '1,10p' "$DEV_DIR/skills/v3/$SKILL/SKILL.md"
  note "Agent = deepagent + Claude (claude -p): đọc SKILL.md -> chạy script -> trả JSON."
  note "Từng bước của agent xem ở tab Traces của run eval (màn A2 trở đi)."
}

a2() {
  say "A2. [Dev] v1 (3 phòng, chưa có CNTT): register -> eval -> promote"
  dev all --skill "skills/v1/$SKILL" || note "mã thoát $? : gate chặn, v1 không lên @prod (đúng kỳ vọng)"
  ui "Experiments > skill-phan-loai-van-ban > run phan-loai-van-ban-r1-v1: Overview, Artifacts, Traces"
  ui "Skills > phan-loai-van-ban > Version 1: status Draft, tag stage=rejected"
}

a3() {
  say "A3. [Dev] v2 (thêm Phòng Kỹ thuật - CNTT): eval trên máy trước, đạt thì release"
  run diff -u "$DEV_DIR/skills/v1/$SKILL/assets/bang-dinh-tuyen.json" \
              "$DEV_DIR/skills/v2/$SKILL/assets/bang-dinh-tuyen.json" | head -40 || true
  dev eval --skill "skills/v2/$SKILL"
  release v2
  ui "Experiments: tick phan-loai-van-ban-r1-v1 và -r2-v2 > Compare (accuracy 0.47 -> 0.76)"
  ui "Skills > phan-loai-van-ban: Version 2 Active, alias @prod; Metadata: accuracy, agent, eval_run_id"
}

b1() {
  say "B1. [Deploy] Project van-thu: bật gateway, deploy skill theo TÊN (@prod)"
  run sed -n '/^rollout:/,/^log:/p' "$SHIP_DIR/$P"
  gateway_start
  ship deploy --skill "$SKILL"
  call "$DE"
  ship status --skill "$SKILL"
  note "Trình duyệt: $GW/gateway/status (như status), $GW/gateway/health"
}

a4() {
  say "A4. [Dev] v3 (chuẩn hóa văn bản, từ điển nội bộ): eval rồi release"
  dev eval --skill "skills/v3/$SKILL"
  release v3
  ui "Skills > phan-loai-van-ban: Version 3 Active @prod, Version 2 Deprecated"
}

b2() {
  say "B2. [Deploy] Deploy @prod mới (blue-green) trong lúc client vẫn gọi"
  traffic_start "$DE"
  ship deploy --skill "$SKILL" || true
  traffic_tail
  traffic_stop
  call "$DE"
}

a5() {
  say "A5. [Dev] @prod (v3) đạt gate nhưng chưa hoàn hảo: đọc kết quả từng mẫu để tìm nhóm lỗi"
  ui "Skills > phan-loai-van-ban > Version 3 > Metadata: eval_run_id -> mở run đó"
  ui "Run > Artifacts > eval/results.json: các mẫu accuracy = 0 đều có ly_do 'không khớp, dùng mặc định'"
  ui "Run > Traces: mở trace ca 'hợp đồng lao động': agent chạy script, script trả Văn phòng"
  run grep -n '"nhom": "khong-tu-khoa"\|"nhom": "doi-chung"' "$DEV_DIR/data/eval.jsonl"
  call "$KHO"
}

a6() {
  say "A6. [Dev] v4: chỉ sửa SKILL.md + tài liệu tham khảo, script và bảng từ khóa giữ nguyên"
  run diff -u "$DEV_DIR/skills/v3/$SKILL/SKILL.md" "$DEV_DIR/skills/v4/$SKILL/SKILL.md" || true
  dev eval --skill "skills/v4/$SKILL"
  release v4
  ui "Run v4 > Traces > ca 'hợp đồng lao động': script 'không khớp' -> read_file tài liệu -> suy luận"
  ui "Experiments: tick r1-v1 .. r4-v4 > Compare: accuracy 0.47 -> 0.76 -> 0.82 -> 1.0"
}

a7() {
  say "A7. [Dev] (tùy chọn) Cùng skill v4, cùng goldset, đổi model: haiku"
  (cd "$DEV_DIR" && SKILL_MODEL=claude-cli:haiku \
    run skillops --config skillops.yaml eval --skill "skills/v4/$SKILL")
  note "MLflow UI: tick run v4 (sonnet) và v4 (haiku) -> Compare: param model, accuracy, latency_p50_ms"
}

b3() {
  say "B3. [Deploy] Deploy v4 bằng canary (10% -> 50% -> 100%), client gọi văn bản khó"
  traffic_start "$KHO"
  ship deploy --skill "$SKILL" --strategy canary || true
  traffic_tail
  traffic_stop
  call "$KHO"
}

b4() {
  say "B4. [Deploy] Nghiệm thu sau deploy"
  ship status --skill "$SKILL"
  call "$DE"
  call "$KHO"
  note "Đạt khi: prod_version = routing.stable.version, warnings rỗng, deployments đều live + có heartbeat,"
  note "header X-Upstream-Version = version đó, câu không khớp từ khóa trả 'suy luận: ...'"
  ui "Skills > phan-loai-van-ban: version mang @prod trùng X-Upstream-Version; Content digest trùng /health"
}

b5() {
  say "B5. [Deploy] Diễn tập rollback (không đổi @prod), rồi deploy lại"
  ship rollback --skill "$SKILL" || true
  ship status --skill "$SKILL"
  note "status cảnh báo: @prod là v4 nhưng đang phục vụ v3 (rollback có chủ đích)"
  call "$KHO"
  note "Quay về bản @prod:"
  ship deploy --skill "$SKILL"
  call "$KHO"
}

b6() {
  say "B6. [Deploy] Cổng kiểm soát: đăng ký một version nhưng KHÔNG eval, thử deploy nó"
  local v
  v=$( (cd "$DEV_DIR" && skillops --config skillops.yaml register --skill "skills/v4/$SKILL") )
  note "version $v vừa đăng ký (draft, chưa có tag agent / điểm)"
  ship deploy --skill "$SKILL" --version "$v" || note "mã thoát $? : từ chối, bản đang chạy không bị đụng tới"
}

b7() {
  say "B7. [Deploy] Cùng skill vào project thu-nghiem: đóng gói khác (API gốc /v1/invoke), gateway :8001"
  if ! curl -sf "http://localhost:8001/gateway/health" >/dev/null 2>&1; then
    show "skillops --project thu-nghiem.yaml gateway &"
    (cd "$SHIP_DIR" && { nohup skillops --project thu-nghiem.yaml gateway >logs/gateway-thu-nghiem.log 2>&1 &
     echo $! >.gateway-thu-nghiem.pid; })
    until curl -sf "http://localhost:8001/gateway/health" >/dev/null 2>&1; do sleep 1; done
  fi
  (cd "$SHIP_DIR" && run skillops --project thu-nghiem.yaml deploy --skill "$SKILL")
  run curl -s -X POST "http://localhost:8001/$SKILL/v1/invoke" -H 'Content-Type: application/json' \
    -d "{\"text\": \"$KHO\"}"; echo
}

don_dep() {
  say "Dọn dẹp: gỡ skill khỏi các project, tắt gateway"
  ship undeploy || true
  (cd "$SHIP_DIR" && skillops --project thu-nghiem.yaml undeploy >/dev/null 2>&1) || true
  local f
  for f in "$SHIP_DIR/.gateway.pid" "$SHIP_DIR/.gateway-thu-nghiem.pid"; do
    [ -f "$f" ] && { kill "$(cat "$f")" 2>/dev/null || true; rm -f "$f"; }
  done
  return 0
}

tat_ca() {
  local t0=$SECONDS s
  chuan_bi || { note "Máy chưa sẵn sàng"; exit 2; }
  trap don_dep EXIT
  for s in a1 a2 a3 b1 a4 b2 a5 a6 b3 b4 b5 b6; do
    local t=$SECONDS
    "$s"
    note "màn $s: $((SECONDS - t))s"
  done
  note "Xong sau $((SECONDS - t0))s"
}

case "${1:-}" in
  chuan-bi) chuan_bi ;;
  a1|a2|a3|a4|a5|a6|a7|b1|b2|b3|b4|b5|b6|b7) "$1" ;;
  don-dep) don_dep ;;
  tat-ca) tat_ca ;;
  *) sed -n '2,27p' "$0"; exit 2 ;;
esac

#!/usr/bin/env bash
# Đóng một agent @prod thành image, build local (không CI):
#   1. xuat_skill.py kéo bản @prod (hoặc version chỉ định) từ MLflow -> build/<skill>
#   2. docker buildx build (mặc định linux/amd64, máy chủ k8s thường là amd64)
#   3. kiểm image: công cụ trong image, agent lên được khi KHÔNG có mạng (không cần MLflow/Redis),
#      /health đúng version + digest của MLflow, card đúng agentVersion
#   4. PUSH=1 mới đẩy lên registry
#
#   dong-goi-image/build.sh doi-soat-yeu-cau            # bản @prod
#   dong-goi-image/build.sh doi-soat-yeu-cau 15         # version 15
#   REGISTRY=registry.vnpt.vn/agent PUSH=1 dong-goi-image/build.sh doc-audit
#
# Biến: REGISTRY (mặc định local), PLATFORM (linux/amd64), PUSH (0), PYTHON (.venv/bin/python của repo),
#       MLFLOW_TRACKING_URI (http://localhost:5001), CLAUDE_VERSION (2.1.347).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
SKILL="${1:?cách dùng: build.sh <doc-audit|sizing-audit|urd-audit|doi-soat-yeu-cau> [version]}"
VERSION="${2:-}"
PY="${PYTHON:-$ROOT/.venv/bin/python}"
PLATFORM="${PLATFORM:-linux/amd64}"
REGISTRY="${REGISTRY:-local}"
CLAUDE_VERSION="${CLAUDE_VERSION:-2.1.347}"
export MLFLOW_DISABLE_AGENT_HINT=1

[ -f "$HERE/agents/$SKILL.yaml" ] || { echo "không có agents/$SKILL.yaml" >&2; exit 2; }

echo "== 1. xuất skill từ MLflow"
summary="$("$PY" "$HERE/xuat_skill.py" "$SKILL" ${VERSION:+--version "$VERSION"} | tail -1)"
field() { "$PY" -c "import json,sys; print(json.loads(sys.argv[1])[sys.argv[2]])" "$summary" "$1"; }
MLFLOW_VERSION="$(field version)"
DIGEST="$(field digest)"
AGENT_VERSION="$(field agent_version)"
IMAGE="$REGISTRY/$SKILL:$AGENT_VERSION-v$MLFLOW_VERSION"
echo "   skills:/$SKILL/$MLFLOW_VERSION digest ${DIGEST:0:12} -> $IMAGE"

echo "== 2. build $PLATFORM"
docker buildx build --platform "$PLATFORM" --load \
  -f "$HERE/Dockerfile" \
  --build-arg SKILL="$SKILL" \
  --build-arg AGENT_VERSION="$AGENT_VERSION" \
  --build-arg MLFLOW_VERSION="$MLFLOW_VERSION" \
  --build-arg SKILL_DIGEST="$DIGEST" \
  --build-arg CLAUDE_VERSION="$CLAUDE_VERSION" \
  -t "$IMAGE" -t "$REGISTRY/$SKILL:$AGENT_VERSION" \
  "$ROOT"

echo "== 3. kiểm image"
docker run --rm --platform "$PLATFORM" --entrypoint sh "$IMAGE" -c \
  'claude --version && git --version && (command -v graphify >/dev/null && graphify --version || echo "graphify: không có (không cần)")'
# khoá thử (không phải khoá thật), chỉ để agent khởi động được
tmp="$(mktemp -d "$HERE/build/.kiem-tra.XXXXXX")"
trap 'docker rm -f "dong-goi-kiem-$$" >/dev/null 2>&1 || true; rm -rf "$tmp"' EXIT
"$PY" -c "from skillops.a2a.envelope import generate_keypair; import sys; open(sys.argv[1],'wb').write(generate_keypair()[0])" \
  "$tmp/agent-llm.pem"
chmod 644 "$tmp/agent-llm.pem"
# như Pod trong k8s/base/deployment.yaml: root filesystem chỉ đọc, /tmp /home/agent /work ghi được
docker run -d --name "dong-goi-kiem-$$" --platform "$PLATFORM" --network none \
  --read-only --tmpfs /tmp --tmpfs /home/agent:uid=10001,gid=10001 --tmpfs /work:uid=10001,gid=10001 \
  -e PUBLIC_URL=https://kiem-tra.invalid \
  -e A2A_API_KEY="kiem-tra-$("$PY" -c 'import secrets; print(secrets.token_hex(20))')" \
  -e MIN_FREE_GB=0 \
  -v "$tmp/agent-llm.pem:/run/secrets/a2a/agent-llm.pem:ro" \
  "$IMAGE" >/dev/null
ok=""
for _ in $(seq 1 60); do
  if health="$(docker exec "dong-goi-kiem-$$" python -c \
      "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=2).read().decode())" 2>/dev/null)"; then
    ok=1; break
  fi
  sleep 2
done
if [ -z "$ok" ]; then
  echo "agent không lên (không mạng):" >&2; docker logs "dong-goi-kiem-$$" 2>&1 | tail -30 >&2; exit 1
fi
card="$(docker exec "dong-goi-kiem-$$" python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8080/.well-known/agent-card.json', timeout=2).read().decode())")"
"$PY" - "$health" "$card" "$MLFLOW_VERSION" "$DIGEST" "$AGENT_VERSION" "$SKILL" <<'PY'
import json, sys
health, card = json.loads(sys.argv[1]), json.loads(sys.argv[2])
version, digest, agent_version, skill = int(sys.argv[3]), sys.argv[4], sys.argv[5], sys.argv[6]
problems = []
if health.get("status") != "UP": problems.append(f"health {health.get('status')}")
if health.get("version") != version: problems.append(f"health version {health.get('version')} != {version}")
if health.get("digest") != digest: problems.append("digest khác MLflow")
if card.get("version") != agent_version: problems.append(f"card version {card.get('version')} != {agent_version}")
url = card["supportedInterfaces"][0]["url"]
if url != f"https://kiem-tra.invalid/{skill}/{agent_version}/a2a": problems.append(f"card url {url}")
from skillops.a2a.schema import ContractSchema
problems += [f"card sai hợp đồng: {e}" for e in ContractSchema().errors("AgentCard", card)[:3]]
if problems:
    sys.exit("KIỂM TRƯỢT: " + "; ".join(problems))
print(f"   agent lên khi không có mạng; health v{version} digest {digest[:12]}; card {skill}@{agent_version} đúng hợp đồng")
PY

if [ "${PUSH:-0}" = "1" ]; then
  echo "== 4. push"
  docker push "$IMAGE"
  docker push "$REGISTRY/$SKILL:$AGENT_VERSION"
fi
echo "Xong: $IMAGE (và :$AGENT_VERSION)"

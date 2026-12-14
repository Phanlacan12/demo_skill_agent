# Lệnh terminal của buổi demo, theo HUONG-DAN-DEMO.md. Copy từng lệnh, paste vào đúng terminal.
#   Terminal Dev:     examples/phan-loai-van-ban/phat-trien-skill
#   Terminal Deploy:  examples/phan-loai-van-ban/trien-khai
#   Terminal Gateway: examples/phan-loai-van-ban/trien-khai
#   Terminal Client:  examples/phan-loai-van-ban/trien-khai

# ============================================================ 1. Chuẩn bị (gốc repo)
make venv && source .venv/bin/activate
cp .env.example .env
docker compose up -d && until curl -sf localhost:5001/health; do sleep 3; done

python -V
skillops --help | head -3
claude --version
echo 'Trả lời đúng một chữ: ok' | claude -p --model sonnet --tools "" \
  --no-session-persistence --output-format json
curl -sf localhost:5001/health && echo " MLflow OK"
docker exec skillops_redis redis-cli ping
ls examples/phan-loai-van-ban/phat-trien-skill/.llm_cache | wc -l
ls examples/phan-loai-van-ban/trien-khai/.llm_cache | wc -l

# Làm sạch kho (XÓA dữ liệu MLflow + Redis)
docker compose down -v && docker compose up -d

# Mở các terminal
cd examples/phan-loai-van-ban/phat-trien-skill && source ../../../.venv/bin/activate   # Terminal Dev
cd examples/phan-loai-van-ban/trien-khai && source ../../../.venv/bin/activate         # Terminal Deploy, Gateway, Client
export URL=http://localhost:8000/phan-loai-van-ban/v1/classify                          # Terminal Deploy, Client

# ============================================================ A1. Skill theo chuẩn (Terminal Dev)
find skills/v3/phan-loai-van-ban -type f -not -path '*/__pycache__/*'
sed -n '1,10p' skills/v3/phan-loai-van-ban/SKILL.md

# ============================================================ A4. v1 trượt gate (Terminal Dev)
skillops --config skillops.yaml all --skill skills/v1/phan-loai-van-ban
echo "mã thoát $?"

# ============================================================ A5. v2 lên @prod (Terminal Dev)
diff -u skills/v1/phan-loai-van-ban/assets/bang-dinh-tuyen.json \
        skills/v2/phan-loai-van-ban/assets/bang-dinh-tuyen.json | head -40
skillops --config skillops.yaml eval --skill skills/v2/phan-loai-van-ban
skillops --config skillops.yaml register --skill skills/v2/phan-loai-van-ban
skillops --config skillops.yaml eval --version 2
skillops --config skillops.yaml promote --version 2

# ============================================================ B1. Deploy lần đầu
# Terminal Gateway
skillops --project van-thu.yaml gateway

# Terminal Deploy
sed -n '/^rollout:/,/^log:/p' van-thu.yaml
curl -s localhost:8000/gateway/health; echo
skillops --project van-thu.yaml deploy --skill phan-loai-van-ban
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'
skillops --project van-thu.yaml status --skill phan-loai-van-ban

# ============================================================ A6. v3 lên @prod (Terminal Dev)
skillops --config skillops.yaml eval --skill skills/v3/phan-loai-van-ban
skillops --config skillops.yaml register --skill skills/v3/phan-loai-van-ban
skillops --config skillops.yaml eval --version 3
skillops --config skillops.yaml promote --version 3

# ============================================================ B2. Blue-green trong lúc có traffic
# Terminal Client
while true; do
  curl -s -m 180 -X POST $URL -H 'Content-Type: application/json' \
    -d '{"text": "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}' -w ' HTTP %{http_code}\n'
  sleep 0.3
done | tee logs/client.log

# Terminal Deploy
skillops --project van-thu.yaml deploy --skill phan-loai-van-ban

# Terminal Client: Ctrl+C rồi đếm
sed -E 's/^\{"don_vi":"([^"]*)".*"skill_version":([0-9]+)\} HTTP ([0-9]+)$/HTTP \3 v\2 \1/' logs/client.log | sort | uniq -c

# Terminal Deploy
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'

# ============================================================ A7. Phân tích lỗi
# Terminal Dev
grep -n '"nhom": "khong-tu-khoa"\|"nhom": "doi-chung"' data/eval.jsonl

# Terminal Deploy
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027"}'

# ============================================================ A8. v4 lên @prod (Terminal Dev)
diff -u skills/v3/phan-loai-van-ban/SKILL.md skills/v4/phan-loai-van-ban/SKILL.md
skillops --config skillops.yaml eval --skill skills/v4/phan-loai-van-ban
skillops --config skillops.yaml register --skill skills/v4/phan-loai-van-ban
skillops --config skillops.yaml eval --version 4
skillops --config skillops.yaml promote --version 4

# ============================================================ A9. (Tùy chọn) Đổi model haiku (Terminal Dev)
SKILL_MODEL=claude-cli:haiku skillops --config skillops.yaml eval --skill skills/v4/phan-loai-van-ban

# ============================================================ B3. Canary v4 trong lúc có traffic
# Terminal Client
while true; do
  curl -s -m 180 -X POST $URL -H 'Content-Type: application/json' \
    -d '{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027"}' -w ' HTTP %{http_code}\n'
  sleep 0.3
done | tee logs/client.log

# Terminal Deploy
CANARY_STEP_INTERVAL_S=10 skillops --project van-thu.yaml deploy --skill phan-loai-van-ban --strategy canary

# Terminal Client: Ctrl+C rồi đếm
sed -E 's/^\{"don_vi":"([^"]*)".*"skill_version":([0-9]+)\} HTTP ([0-9]+)$/HTTP \3 v\2 \1/' logs/client.log | sort | uniq -c

# Terminal Deploy
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027"}'

# ============================================================ B4. Nghiệm thu (Terminal Deploy)
skillops --project van-thu.yaml status --skill phan-loai-van-ban
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Báo cáo sự cố phần mềm eOffice không gửi được văn bản"}'
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027"}'

# ============================================================ B5. Rollback (Terminal Deploy)
skillops --project van-thu.yaml rollback --skill phan-loai-van-ban
skillops --project van-thu.yaml status --skill phan-loai-van-ban
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027"}'
skillops --project van-thu.yaml deploy --skill phan-loai-van-ban
curl -i -X POST $URL -H 'Content-Type: application/json' \
  -d '{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027"}'

# ============================================================ B6. Bản chưa eval không lên prod được
# Terminal Dev
skillops --config skillops.yaml register --skill skills/v4/phan-loai-van-ban

# Terminal Deploy
skillops --project van-thu.yaml deploy --skill phan-loai-van-ban --version 5
echo "mã thoát $?"

# ============================================================ B7. (Tùy chọn) Project thứ hai
# Terminal Gateway thứ hai
skillops --project thu-nghiem.yaml gateway

# Terminal Deploy
skillops --project thu-nghiem.yaml deploy --skill phan-loai-van-ban
curl -s -X POST http://localhost:8001/phan-loai-van-ban/v1/invoke -H 'Content-Type: application/json' \
  -d '{"text": "Công văn về việc rà soát hợp đồng lao động thời vụ năm 2027"}'; echo

# ============================================================ Dọn dẹp
# Terminal Deploy
skillops --project van-thu.yaml undeploy
skillops --project thu-nghiem.yaml undeploy

# Gốc repo
docker compose down

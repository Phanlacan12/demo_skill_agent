# Đóng agent @prod thành image và chạy trên k8s

Thư mục này đóng từng agent A2A (`doc-audit`, `sizing-audit`, `urd-audit`, `doi-soat-yeu-cau`) thành **một image tự đủ**:

- bản skill **@prod đã qua gate** được kéo từ MLflow và nằm sẵn trong image;
- container chỉ chạy agent A2A: **không cần gateway, MLflow hay Redis** lúc chạy;
- AI theo chế độ **`llm: direct`** (mặc định): **BE gửi API key trong từng lệnh**, agent dùng khoá đó làm `ANTHROPIC_API_KEY`. Pod không giữ khoá AI nào (xem mục 1.1).

Thư mục độc lập với phần còn lại của repo. Nó không sửa `skillops/`, `examples/` hay cách deploy bằng gateway trên máy dev. Thư mục chỉ **đọc** MLflow lúc build và dùng thư viện skillops y như tiến trình agent sau gateway.

```
xuat_skill.py     kéo bản @prod (hoặc --version) từ MLflow -> build/<skill>/{skill/, bundle.json}
chay_agent.py     entrypoint của image: dựng agent từ bundle (BundleRegistry thay cho MLflow)
build.sh          xuất -> docker build -> kiểm image -> (PUSH=1) đẩy lên registry
Dockerfile        một Dockerfile chung (ARG SKILL); Dockerfile.dockerignore chỉ cho vào đúng thứ cần
agents/*.yaml     cấu hình một agent (định danh, khoá, sức chứa), giữ y như khi chạy sau gateway
requirements/     thư viện riêng của từng skill
kiem-tra/         công cụ kiểm "có thông với BE không" (kiem_ket_noi.py) + lệnh mẫu bịa
k8s/              base + overlays/<skill> (kustomize), ingress.yaml, kiem-tra/job.yaml
helm/agent-a2a/   chart Helm một agent; helm/values-<skill>*.yaml cho từng agent / cluster
tests/            pytest dong-goi-image/tests
```

## 0. Hiện trạng (2026-12-24)

Trên cluster `k8s-ktht-ai` (Helm, mỗi agent một namespace, NodePort trên IP `10.171.132.139`, Pod chỉ chạy
trên worker-08 .. worker-15, `llm: direct`: BE gửi API key trong từng lệnh):

| Agent | Địa chỉ BE gọi | Image | Skill (MLflow) | Namespace / release |
|---|---|---|---|---|
| doi-soat-yeu-cau@1.0.4 | `http://10.171.132.139:30830/doi-soat-yeu-cau/1.0.4` | `ghcr.io/phanlacan12/doi-soat-yeu-cau:1.0.4-v16` | v16 (4.1.0) | `agent-doi-soat-yeu-cau` / `doi-soat-yeu-cau`, `/work` PVC 20Gi |
| sizing-audit@0.1.0 | `http://10.171.132.139:30831/sizing-audit/0.1.0` | `ghcr.io/phanlacan12/sizing-audit:0.1.0-v1` | `sizing-audit` v1 (thẩm định sizing, 37 tiêu chí) | `agent-sizing-audit` / `sizing-audit` |

Image trên ghcr.io để **public** (cluster kéo không cần Secret): `doi-soat-yeu-cau:1.0.4-v16`, `sizing-audit:0.1.0-v1`,
`doc-audit:0.2.1-v7` (bản 96 tiêu chí, chưa deploy lên cluster), `urd-audit:0.1.1-v3` (chưa deploy). Mỗi image còn tag
`:<agentVersion>`. Tag `doc-audit:0.3.0-v8` / `:0.3.0` là bản thử trước khi đổi tên (cùng skill với sizing-audit), không dùng nữa.

Song song, gateway :8020 trên máy dev (qua ngrok) vẫn phục vụ BE các bản cũ: `doc-audit@0.2.0` (v7),
`doi-soat-yeu-cau@1.0.3` (v15), `urd-audit@0.1.0` (v3), ở chế độ `agent` (Claude CLI của máy). Bản trên k8s có
`agentVersion` riêng nên BE đăng ký là phiên bản mới, không đè bản trên gateway.

**sizing-audit** là skill của repo `sizing_skill_agent` (`phat-trien-skill/skills/v1/doc-audit`, bản thu hẹp về
thẩm định sizing hạ tầng: 37 tiêu chí, Sizing là đối tượng bắt buộc, SAD / LLD là căn cứ), khai báo lại thành agent
riêng: thư mục skill `skills/v1/sizing-audit`, `SKILL.md` `name: sizing-audit`, card `agentCode: sizing-audit`,
`agentVersion` / `version: 0.1.0`, `integration.code: SIZAUDIT` (tối đa 8 ký tự hoa / số), `skillops.yaml`
`skill.name: sizing-audit` (experiment `skill-sizing-audit`), đường dẫn checklist trong `doc_audit_scorers.py`.
Tên lớp / tệp bên trong (`scripts/doc_audit_agent.py`, `DocAuditAgent`) giữ nguyên. Đăng ký trên MLflow là
`skills:/sizing-audit/1` (register + eval, gate đạt, **chưa gắn alias `@prod`**), xuất bằng
`xuat_skill.py sizing-audit --version 1`. Repo `sizing_skill_agent` chưa đổi theo: bản đã đổi tên nằm trong MLflow
(artifact của version 1). Goldset của repo ghi đường dẫn Windows (`E:/source/...`): eval trên máy dev phải đổi sang
đường dẫn bộ `trien-khai/smoke` tại chỗ. Cảnh báo `eval.sample.wrong` khi `lat_nghiem_trong = 0` là báo nhầm của
runner (chỉ số này càng thấp càng tốt); xem dòng `eval.done` (`gate_passed`).

Lệnh cài lại đúng hiện trạng (khoá đọc từ `.env` của repo, pem như bảng ở mục 3.1):

```bash
helm upgrade --install doi-soat-yeu-cau dong-goi-image/helm/agent-a2a \
  -f dong-goi-image/helm/values-doi-soat-yeu-cau-nodeport.yaml -n agent-doi-soat-yeu-cau --create-namespace \
  --set secrets.a2aApiKey="$DOISOAT_A2A_KEY" \
  --set-file secrets.agentLlmPem=examples/doi-soat-yeu-cau/trien-khai/agent-llm.pem
helm upgrade --install sizing-audit dong-goi-image/helm/agent-a2a \
  -f dong-goi-image/helm/values-sizing-audit.yaml -f dong-goi-image/helm/values-sizing-audit-nodeport.yaml \
  -n agent-sizing-audit --create-namespace \
  --set secrets.a2aApiKey="$DOC_A2A_KEY" \
  --set-file secrets.agentLlmPem=examples/tham-dinh-sad-lld/trien-khai/agent-llm.pem
```

Trường `model` trong `/health` (vd `claude-cli:claude-sonnet-5-5`) là model dùng khi eval của skill, chỉ để nhận
diện; ở chế độ `direct` mỗi lượt dùng đúng `providerType` / `model` / khoá BE gửi trong `directLlm`.

## 1. BE vẫn thấy đúng agent cũ, dù không có gateway

Các bản đang chạy xem mục 0. Bản trên k8s dùng cùng khoá (`agent-llm.pem`, X-API-Key) với bản cùng agent sau gateway, nhưng `agentVersion` riêng (1.0.4), nên BE đăng ký là phiên bản mới. `sizing-audit` là agent mới (`agentCode` mới), dùng chung X-API-Key và pem với doc-audit.

Trước đây, gateway ghi nhớ task nào đang ở bản nào và trả card cho BE. Bản image giữ nguyên mọi thứ BE thấy:

| BE thấy | Bản image làm gì |
|---|---|
| Địa chỉ `<gốc>/<skill>/<agentVersion>/{.well-known/agent-card.json, health, a2a}` | Ingress bỏ tiền tố `/<skill>/<agentVersion>` rồi chuyển tới agent (phục vụ ở `/`). BE chỉ đổi host. |
| Card, `supportedInterfaces[0].url = <gốc>/<skill>/<ver>/a2a` | Card tự dựng như sau gateway, với `PUBLIC_URL` = gốc BE gọi. |
| Nội dung card (khai báo, `keyId`, khoá công khai) | Cùng bundle @prod, cùng file `agent-llm.pem`, nên phần khai báo và khoá **giống hệt** card đang chạy qua ngrok (đã kiểm). Giữ cùng `agent_version` thì BE không phải đăng ký lại; tăng `agent_version` (như 1.0.4) thì BE đăng ký phiên bản mới. |
| `X-API-Key` (401 khi sai, nhận 2 khoá khi xoay) | Secret mang đúng khoá BE đang dùng. |
| `messageId` gửi lặp, `GetTask`, `CancelTask` đúng task | **1 replica**: mọi task nằm trong một tiến trình, không cần gateway ghi nhớ. |
| `-32005` khi đủ việc, `-32001` khi mất task | `max_active_tasks` như cũ; Pod khởi động lại thì `-32001`, giống gateway khi mất bản giữ task. |
| Agent gọi ra: tải tệp, callback, clone git, Anthropic | Pod cần **egress** tới BE, git host, `api.anthropic.com`. |

### 1.1 API key do BE gửi (`llm: direct`)

Đây là cách 2 của hợp đồng A2A, skillops đã hỗ trợ sẵn:

1. Card công bố `llmAccess.modes: [direct]`, `providerTypes: [anthropic_api, claude_cli]` và khoá công khai RSA của agent (`keyId`, `publicKeyJwk`).
2. Với mỗi lệnh, BE đóng phong bì API key bằng khoá công khai đó, gửi trong `directLlm.credential`, kèm `providerType` và `model`.
3. Agent mở phong bì bằng `agent-llm.pem` (Secret), kiểm phong bì đúng lệnh, đúng agent, chưa hết hạn, rồi dựng AI cho riêng lượt đó:
   - `claude_cli`: chạy `claude -p`. Tiến trình `claude` **chỉ** nhận `ANTHROPIC_API_KEY` của lệnh (khoá `sk-ant-oat…` thì đặt vào `CLAUDE_CODE_OAUTH_TOKEN`), không thừa hưởng khoá nào của Pod.
   - `anthropic_api`: gọi thẳng Messages API bằng khoá đó.
4. Lệnh không mang `directLlm` thì lượt kết thúc `FAILED` với `AGT-004`. Khoá bị nhà cung cấp từ chối thì `AGT-003`.

Chế độ đọc từ biến `A2A_LLM_MODE` (ConfigMap): `direct` mặc định, `agent` để dùng model đã eval với `ANTHROPIC_API_KEY` cố định của Pod. Đổi chế độ không phải build lại image, và card không đổi.

Chỗ khác gateway: không có blue-green, canary hay smoke tự động. Đổi image thì Pod cũ chờ hết task (preStop) rồi mới tắt, Pod mới lên sau. Trong lúc đó `health` báo DOWN.

## 2. Build image (trên máy dev có MLflow)

Cần: MLflow đang chạy (`http://localhost:5001`), Docker, `.venv` của repo.

```bash
dong-goi-image/build.sh doi-soat-yeu-cau            # bản @prod
dong-goi-image/build.sh doc-audit
dong-goi-image/build.sh urd-audit 3                 # chỉ định version
# bản chưa gắn @prod (vd sizing-audit v1): set -a; . ./.env; set +a  (khoá S3 của kho artifact MLflow) rồi
REGISTRY=ghcr.io/phanlacan12 PUSH=1 dong-goi-image/build.sh sizing-audit 1

# build + đẩy lên GitHub Container Registry (package public của tài khoản phanlacan12)
gh auth token | docker login ghcr.io -u Phanlacan12 --password-stdin   # token gh cần quyền write:packages
REGISTRY=ghcr.io/phanlacan12 PUSH=1 dong-goi-image/build.sh doi-soat-yeu-cau
```

Image đang có trên ghcr.io: xem mục 0. Tên trên ghcr.io phải viết thường; package mới tạo là private, đổi sang public trong GitHub (Package settings) để cluster kéo không cần Secret.

- Tên image: `<REGISTRY>/<skill>:<agentVersion>-v<version MLflow>`, kèm tag `:<agentVersion>`.
- `PLATFORM` mặc định `linux/amd64` (máy chủ k8s). Mac ARM build bằng giả lập nên chậm hơn.
- Bản chưa eval chính thức (thiếu tag `agent`) bị từ chối, như khi deploy.
- Các tuỳ chọn cache của người viết skill (`cache_dir`, `pipeline_cache_dir`) bị bỏ, nên image không lưu tài liệu khách hàng.

`build.sh` tự kiểm image trước khi báo xong:

- `claude`, `git`, `graphify` chạy được;
- agent lên được **khi không có mạng** (`--network none`), tức là không cần MLflow hay Redis;
- agent chạy được với root filesystem chỉ đọc, như Pod trong k8s;
- `/health` đúng version và digest trong MLflow;
- card đúng `agentVersion` và đúng hợp đồng.

### Thử đường BE đi ngay trên máy dev (tuỳ chọn)

Chạy container sau một nginx có cùng rule rewrite như `k8s/ingress.yaml`, rồi dùng công cụ ở mục 4:

```bash
docker network create thu-agent
docker run -d --name thu-agent --network thu-agent --network-alias agent \
  --read-only --tmpfs /tmp --tmpfs /home/agent:uid=10001,gid=10001 --tmpfs /work:uid=10001,gid=10001 \
  -e PUBLIC_URL=http://localhost:18081 -e A2A_API_KEY="$DOISOAT_A2A_KEY" -e MIN_FREE_GB=0 \
  -v <thư mục có agent-llm.pem đọc được>/agent-llm.pem:/run/secrets/a2a/agent-llm.pem:ro \
  ghcr.io/phanlacan12/doi-soat-yeu-cau:1.0.4-v16
cat > /tmp/thu-agent.conf <<'EOF'
server {
  listen 80;
  resolver 127.0.0.11 valid=10s;      # DNS của Docker (proxy_pass có biến); ingress-nginx không cần
  client_max_body_size 1m;
  location ~ ^/doi-soat-yeu-cau/1\.0\.4(/|$)(.*) { proxy_pass http://agent:8080/$2$is_args$args; }
}
EOF
docker run -d --name thu-ingress --network thu-agent -p 127.0.0.1:18081:80 \
  -v /tmp/thu-agent.conf:/etc/nginx/conf.d/default.conf:ro nginx:alpine
.venv/bin/python dong-goi-image/kiem-tra/kiem_ket_noi.py nhanh \
  --url http://localhost:18081/doi-soat-yeu-cau/1.0.4 --key "$DOISOAT_A2A_KEY" \
  --so-sanh https://unearth-woozy-daunting.ngrok-free.dev/doi-soat-yeu-cau/1.0.3
docker rm -f thu-agent thu-ingress && docker network rm thu-agent
```

## 3. Deploy lên k8s

Có hai cách: Helm (mục 3.0, gọn nhất) hoặc kustomize (mục 3.1–3.2).

### 3.0 Bằng Helm: `helm/agent-a2a`

Chart mặc định là doi-soat-yeu-cau@1.0.4 (`ghcr.io/phanlacan12/doi-soat-yeu-cau:1.0.4-v16`), mỗi agent một namespace riêng:

```bash
helm upgrade --install doi-soat-yeu-cau dong-goi-image/helm/agent-a2a \
  -n agent-doi-soat-yeu-cau --create-namespace \
  --set ingress.host=<host BE gọi> \
  --set secrets.a2aApiKey="$DOISOAT_A2A_KEY" \
  --set-file secrets.agentLlmPem=examples/doi-soat-yeu-cau/trien-khai/agent-llm.pem
helm test doi-soat-yeu-cau -n agent-doi-soat-yeu-cau --logs     # kiem_ket_noi nhanh qua Ingress
```

- Agent khác thì thêm `-f dong-goi-image/helm/values-<agent>.yaml` (`sizing-audit`, `doc-audit`, `urd-audit`), với namespace riêng `agent-<agent>`.
- sizing-audit trên k8s-ktht-ai (NodePort 30831, worker-08 .. 15): thêm cả `-f dong-goi-image/helm/values-sizing-audit-nodeport.yaml`, namespace `agent-sizing-audit`; BE gọi `http://10.171.132.139:30831/sizing-audit/0.1.0`.
- Chart tạo Deployment (1 replica, Recreate, preStop chờ hết task), Service, ConfigMap, Secret, Ingress (bỏ tiền tố `/<code>/<version>`), PVC cho `/work` (doi-soat, 20Gi) và một Pod cho `helm test`.
- `publicUrl` để trống thì lấy `https://<ingress.host>`. Card trỏ `<publicUrl>/<code>/<version>/a2a`.
- Khoá truyền bằng `--set` / `--set-file`, **đừng ghi vào file values được commit**. Nếu đã có Secret sẵn thì dùng `--set secrets.create=false --set secrets.existingSecret=<tên>`.
- Image hiện public nên `imagePullSecrets` để trống. Image private thì tạo Secret `docker-registry` (xem mục 3.1), rồi `--set 'imagePullSecrets[0].name=ghcr-pull'`.
- Rancher: token có thể không được tạo namespace. Khi đó nhờ quản trị tạo namespace (`agent-doi-soat-yeu-cau`, `agent-sizing-audit`) trong project của bạn, rồi bỏ `--create-namespace`.
- **Chỗ chạy:** `affinity` + `tolerations` trong values áp cho cả Pod agent lẫn Pod `helm test`. Trên k8s-ktht-ai hai file `values-*-nodeport.yaml` ghim vào worker-08 .. 15 (worker-08 chưa có trong cluster) và chịu taint `workload.vnpt.vn/elasticsearch` của worker-13 .. 15. Bỏ khối `tolerations` thì Pod chỉ vào worker-09 .. 12.
- **Tên máy chủ BE chỉ có trong `/etc/hosts`:** BE gửi URL tệp, khe kết quả, webhook theo địa chỉ công khai của nó (`AR_PUBLIC_STORE_URL`, `AR_A2A_PUBLIC_WEBHOOK_URL`). Trên cluster `k8s-ktht-ai` địa chỉ đó là `http://agent-review.ktht-ai.local`, tên mà DNS của cluster không biết, nên lượt hỏng ngay với `AGT-001 ConnectError "Name or service not known"`. Khai `hostAliases` (IP Ingress của BE), như trong `helm/values-doi-soat-yeu-cau-nodeport.yaml`, rồi kiểm bằng `ra-ngoai --be http://agent-review.ktht-ai.local`.
- `helm uninstall` giữ lại PVC (`helm.sh/resource-policy: keep`). Không cần nữa thì xoá tay bằng `kubectl delete pvc`.

### 3.1 Chuẩn bị Secret, cấu hình, image

Với mỗi agent, trong `k8s/overlays/<skill>/`:

```bash
cd dong-goi-image/k8s/overlays/doi-soat-yeu-cau
cp secrets.env.example secrets.env          # điền A2A_API_KEY (đúng khoá BE đang dùng); direct: không cần khoá AI
cp <pem đang dùng của agent> agent-llm.pem   # giữ keyId -> card không đổi (xem bảng dưới)
```

Cả `secrets.env` và `*.pem` đều nằm trong `.gitignore`. **Không commit.** Nếu muốn, có thể bỏ `secretGenerator` và tạo Secret `<skill>-secrets` bằng `kubectl create secret generic`.

| Agent | pem đang dùng (sau gateway) | Khoá A2A trong `.env` của repo |
|---|---|---|
| doc-audit | `examples/tham-dinh-sad-lld/trien-khai/agent-llm.pem` | `DOC_A2A_KEY` |
| sizing-audit | `examples/tham-dinh-sad-lld/trien-khai/agent-llm.pem` (chung với doc-audit) | `DOC_A2A_KEY` |
| urd-audit | `examples/tham-dinh-urd/trien-khai/agent-llm.pem` | `URD_A2A_KEY` |
| doi-soat-yeu-cau | `examples/doi-soat-yeu-cau/trien-khai/agent-llm.pem` | `DOISOAT_A2A_KEY` |

Có thể dùng pem mới (`openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out agent-llm.pem`). Khi đó khoá công khai trong card đổi, nên phải đăng ký lại agent với BE.

Trong `kustomization.yaml` của overlay, sửa:

- `images.newName` / `newTag`: image đã đẩy lên registry mà cluster kéo được (`build.sh` in tên);
- `PUBLIC_URL`: gốc địa chỉ BE gọi, ví dụ `https://agents.vnpt.vn`, **không** kèm `/<skill>/<ver>`.

Image trên ghcr.io hiện public, manifest không khai `imagePullSecrets`. Nếu chuyển image về private (hoặc dùng registry riêng), tạo Secret `ghcr-pull` rồi thêm `imagePullSecrets: [{name: ghcr-pull}]` vào `k8s/base/deployment.yaml` và `k8s/kiem-tra/job.yaml`. Tạo một PAT classic **chỉ có quyền `read:packages`**, đừng dùng token của `gh` vì token đó quyền rộng hơn nhiều:

```bash
kubectl -n agent-review create secret docker-registry ghcr-pull \
  --docker-server=ghcr.io --docker-username=Phanlacan12 --docker-password=<PAT read:packages>
```

Dùng registry khác thì đổi `images.newName` trong overlay.

### 3.2 Apply

```bash
kubectl apply -f dong-goi-image/k8s/namespace.yaml
kubectl apply -k dong-goi-image/k8s/overlays/doi-soat-yeu-cau
kubectl apply -k dong-goi-image/k8s/overlays/doc-audit
kubectl apply -k dong-goi-image/k8s/overlays/sizing-audit
kubectl apply -k dong-goi-image/k8s/overlays/urd-audit
kubectl apply -f dong-goi-image/k8s/ingress.yaml        # sửa host, ingressClassName, TLS trước
kubectl -n agent-review get pods,svc,ingress
```

Những điểm đã đặt sẵn trong manifest:

- `replicas: 1` và `strategy: Recreate`. **Không tăng replica**, xem mục 1.
- `preStop` chờ hết task đang chạy, `terminationGracePeriodSeconds: 3600`.
- Chạy user 10001, `readOnlyRootFilesystem`. `/home/agent` và `/tmp` là emptyDir.
- doi-soat dùng PVC `doi-soat-yeu-cau-work` (20Gi, **ổ đĩa**, không tmpfs) gắn tại `/work`. Agent từ chối lượt mới (`-32005`) khi đĩa trống dưới `MIN_FREE_GB` (8): lượt đầu luôn có ~20 GB, lượt thứ hai chỉ chạy khi còn đủ 8 GB. `MIN_FREE_GB` phải nhỏ hơn dung lượng PVC. Kho mã (cộng graph) lớn hơn ~19 GB sẽ hỏng vì hết chỗ: khi đó tăng `workspace.persistence.size`.
- Trên k8s-ktht-ai Pod chỉ chạy trên worker-08 .. worker-15 (`affinity` + toleration taint elasticsearch của worker-13 .. 15 trong `values-doi-soat-yeu-cau-nodeport.yaml`). PVC `lvm-thin-hdd` là ổ cục bộ, dính vào node Pod chạy lần đầu: đổi danh sách node hoặc dung lượng thì xoá PVC (`kubectl delete pvc doi-soat-yeu-cau-work`, sau khi `tasks.active == 0`) rồi `helm upgrade` lại.
- Ingress: `rewrite-target /$2`, `proxy-body-size 1m` (lớn hơn `maxRequestBytes` 256 KiB của card), `proxy-read-timeout 120`.

## 4. Kiểm tra có thông không: `kiem-tra/kiem_ket_noi.py`

Công cụ đóng vai BE và dùng lại các mục của bộ kiểm hợp đồng A2A (`skillops.a2a.conformance`). Đây chính là bộ dùng để chứng minh tiến trình agent và gateway "BE không phân biệt được".

Kết quả in thành bảng PASS / FAIL, mỗi FAIL kèm gợi ý sửa. Mã thoát là 0 khi mọi mục PASS. Có sẵn trong image ở `/app/kiem-tra/`.

Nên chạy theo thứ tự: `nhanh` → `ra-ngoai` → `day-du` (nếu cần) → đổi URL trên BE → BE chạy một lượt thật.

**Mức 1, `nhanh`** (không gọi AI). Chạy từ máy bất kỳ, qua đúng địa chỉ BE gọi:

```bash
.venv/bin/python dong-goi-image/kiem-tra/kiem_ket_noi.py nhanh \
  --url https://agents.vnpt.vn/doi-soat-yeu-cau/1.0.4 --key "$DOISOAT_A2A_KEY" \
  --so-sanh https://unearth-woozy-daunting.ngrok-free.dev/doi-soat-yeu-cau/1.0.3
```

| Mục | Kiểm gì |
|---|---|
| A0 | `health` không cần khoá trả `UP` |
| A1 | Card đúng schema; URL `/a2a` khớp địa chỉ gọi (bắt lỗi rewrite hoặc `PUBLIC_URL`); đúng định danh; không lộ khoá bí mật |
| BE19 | Card hợp với BE đang chạy hợp đồng 1.9.0 (`repo.access` không có `upload`) |
| ERR | Bảng mã lỗi JSON-RPC, kể cả 413 khi thân quá trần |
| ERR-KEY | Khoá sai hoặc thiếu trả 401 `-32001`; khoá đúng (và khoá đang xoay) được nhận |
| SO-SANH | Card giống bản BE đang dùng qua gateway: phần khai báo và khoá trùng, chỉ khác host (và `agentVersion` nếu đã tăng, vd 1.0.3 → 1.0.4). Agent mới hoặc bản đổi khai báo (sizing-audit so với doc-audit 0.2.0: agentCode, đầu vào, tên, mô tả) thì mục này FAIL là đúng; khi đó so từng trường và xác nhận chỉ khác ở chỗ cố ý đổi, khoá công khai / `keyId` / `llmAccess` vẫn trùng |

**Mức 2, `ra-ngoai`.** Chạy trong Pod để kiểm đường agent gọi ra và môi trường:

```bash
kubectl -n agent-doi-soat-yeu-cau exec deploy/doi-soat-yeu-cau -- \
  python /app/kiem-tra/kiem_ket_noi.py ra-ngoai --be https://<host BE> --git https://<git host>
```

Mức này kiểm:

- biến môi trường và pem;
- `claude`, `git`, `graphify` chạy được;
- HTTPS tới `api.anthropic.com`, BE, git host;
- `/work` là ổ đĩa (không phải tmpfs) và đủ trống.

Ở chế độ `direct`, Pod không cần `ANTHROPIC_API_KEY`. Muốn thử một lời gọi `claude -p` rất ngắn bằng một khoá (khoá chỉ truyền cho lệnh kiểm, không lưu vào Pod): `kubectl exec ... -- env ANTHROPIC_API_KEY=sk-ant-... python /app/kiem-tra/kiem_ket_noi.py ra-ngoai --goi-ai`.

**Mức 3, `day-du`.** Một lượt thật như BE, chạy thành Job trong cluster. Mức này tốn lời gọi AI (doi-soat khoảng 15 lời gọi).

Agent có tuỳ chọn chạy không AI (sizing-audit, doc-audit: `khong-llm`) thì thêm `--khong-ai khong-llm`: lượt A2 bật tuỳ chọn đó và không gửi `directLlm`, nên chạy trọn một lượt thật (tải tệp E1, SendMessage, GetTask, callback, khe kết quả) mà không tốn lời gọi AI và không cần `ANTHROPIC_API_KEY`. B5 vẫn kiểm bằng lệnh gốc (cần AI, không khoá → `AGT-004`).

```bash
NS=agent-doi-soat-yeu-cau
# khoá AI mà Job (đóng vai BE) gửi cho agent trong directLlm, như BE thật (không cần khi --khong-ai)
kubectl -n $NS create secret generic kiem-tra-anthropic --from-literal=ANTHROPIC_API_KEY=sk-ant-...
NAMESPACE=$NS SKILL=doi-soat-yeu-cau IMAGE=ghcr.io/phanlacan12/doi-soat-yeu-cau:1.0.4-v16 \
  URL=https://agents.vnpt.vn/doi-soat-yeu-cau/1.0.4 \
  envsubst < dong-goi-image/k8s/kiem-tra/job.yaml | kubectl apply -f -
kubectl -n $NS logs -f job/kiem-tra-doi-soat-yeu-cau
```

Mặc định Job gửi `providerType: claude_cli`, `model: claude-sonnet-5-5`. Đổi bằng `--provider anthropic_api` / `--model ...`, hoặc thêm `--khong-ai khong-llm` (sizing-audit), trong `command` của Job. Job chạy trên cluster có ghim node thì thêm `affinity` / `tolerations` như values của agent.

Job dựng một nền tảng giả. Nền tảng này phục vụ tệp đầu vào bịa, nhận callback, và giao kho mã bằng **`cloneUrl` + PAT** qua `git http-backend`, giống BE thật. Sau đó Job gửi lệnh qua Ingress và kiểm:

| Mục | Kiểm gì |
|---|---|
| B5 | Lệnh không mang API key bị từ chối `AGT-004` (không tốn AI) |
| A2 | `SendMessage` mang API key trong `directLlm`, `messageId` gửi lặp, lượt `COMPLETED` |
| A3 | `GetTask` |
| P3 | Callback về BE |
| E2 | Ghi `result` và artifact vào khe |
| GIT | Agent clone bằng đúng PAT |

## 5. Vận hành

Lệnh dưới theo cách đang dùng trên k8s-ktht-ai (Helm, release = tên agent, namespace `agent-<agent>`). Với kustomize: namespace `agent-review`, Deployment `<skill>-agent`, `kubectl apply -k` thay cho `helm upgrade`.

- **Nâng bản skill:** register, eval (promote nếu muốn gateway dùng luôn) trên máy dev. Sau đó `REGISTRY=ghcr.io/phanlacan12 PUSH=1 build.sh <skill> [version]`, đổi `image.tag` trong `helm/values-<skill>*.yaml`, rồi `helm upgrade` (lệnh ở mục 0). Nên nâng lúc `tasks.active == 0`, vì Recreate chờ task chạy xong. Ghi đè cùng tag thì thêm `--set image.pullPolicy=Always --set-string podAnnotations.redeployedAt=$(date +%s)`.
- **Đổi khai báo card** (`agentVersion` mới): sửa `agents/<skill>.yaml`, `agent.version` + `image.tag` trong values (và path trong `k8s/ingress.yaml` nếu dùng Ingress), build lại, rồi đăng ký phiên bản mới với BE.
- **Rollback:** `helm rollback <release> -n <namespace>` (hoặc đặt lại `image.tag` cũ).
- **Đổi Secret:** `helm upgrade` với khoá mới; checksum trong annotation làm Pod tự khởi động lại.
- **Đổi dung lượng / node của `/work`** (doi-soat): PVC `lvm-thin-hdd` là ổ cục bộ, không thu nhỏ được và dính vào node: `kubectl -n agent-doi-soat-yeu-cau scale deploy/doi-soat-yeu-cau --replicas=0`, `kubectl delete pvc doi-soat-yeu-cau-work`, rồi `helm upgrade`.
- **Log:** `kubectl -n <namespace> logs deploy/<release>` (JSON). Health đầy đủ: `curl http://10.171.132.139:<nodePort>/<agent>/<agentVersion>/health`.

## 6. Test

```bash
.venv/bin/python -m pytest dong-goi-image/tests -q
```

Phạm vi test:

- bundle và `BundleRegistry`;
- bộ kiểm hợp đồng BE đầy đủ (A0–A4, ERR, P3, E1, E2, B5) chạy vào agent dựng từ bundle, đặt sau proxy bỏ tiền tố giống Ingress, với MLflow bị chặn;
- card qua gateway và card của image giống hệt;
- `kiem_ket_noi nhanh` PASS hoặc FAIL đúng mục (khoá sai, URL sai, card có `upload`);
- nền tảng giả giao kho bằng `cloneUrl` + PAT;
- `day-du` gửi đúng khoá BE trong `directLlm` (nhà cung cấp Anthropic giả);
- mở thẳng kiểu NodePort (agent tự bỏ tiền tố `/<code>/<version>`);
- mọi `agents/*.yaml` mặc định `llm: direct`.

Kiểm trên cluster (sau mỗi lần deploy): `nhanh` từ máy dev, `helm test <release> -n <namespace>`,
`kubectl exec deploy/<release> -- python /app/kiem-tra/kiem_ket_noi.py ra-ngoai --be http://agent-review.ktht-ai.local`,
và (sizing-audit) Job `day-du --khong-ai khong-llm`.

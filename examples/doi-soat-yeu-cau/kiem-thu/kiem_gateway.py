"""Đóng vai BE gọi agent đối soát qua địa chỉ gateway (đúng địa chỉ BE đăng ký).

    export DOISOAT_A2A_KEY=...        # X-API-Key của project
    # project llm: direct (trien-khai/thu-nghiem.yaml): bộ kiểm hợp đồng đầy đủ, AI giả
    python kiem_gateway.py hop-dong --url http://localhost:8031/doi-soat-yeu-cau/0.0.3
    # project llm: agent (trien-khai/doi-soat.yaml): một lượt thật,
    # AI là Claude CLI của máy agent
    python kiem_gateway.py mot-luot --url http://localhost:8030/doi-soat-yeu-cau/1.0.3

hop-dong: skillops.a2a.conformance (A0–A4, ERR, P3, E1, E2, B5) với AI giả
(fake_anthropic_doisoat.py); lệnh mẫu = srs.json + kho mã của bộ mẫu (mau/).
mot-luot: A0 health, A1 card, rồi SendMessage một lệnh (srs.md + kho mã, không
directLlm), chờ callback cuối, kiểm ResultDocument và in kết luận từng yêu cầu.
Mã thoát 0 khi đạt.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from fake_anthropic_doisoat import FakeAnthropic

from skillops.a2a.conformance import Client, Conformance, Target
from skillops.a2a.testing import CommandSpec

HERE = Path(__file__).resolve().parent
MAU = HERE / "mau"
AGENT_CODE = "doi-soat-yeu-cau"


def target(url: str) -> Target:
    """Target từ địa chỉ `<gateway>/<agentCode>/<agentVersion>` và khoá trong môi
    trường.
    """
    key = os.environ.get("DOISOAT_A2A_KEY", "")
    if not key:
        sys.exit("Thiếu DOISOAT_A2A_KEY (X-API-Key của project)")
    url = url.rstrip("/")
    version = url.rsplit("/", 1)[-1]
    return Target(url, (key,), (AGENT_CODE, version))


def hop_dong(url: str) -> int:
    """Bộ kiểm hợp đồng đầy đủ, AI giả (gateway phải là project llm: direct)."""
    provider = FakeAnthropic().start()
    try:
        llm = {
            "model": "claude-sonnet-5-5",
            "api_key": "sk-ant-thu",
            "base_url": provider.url,
        }
        spec = CommandSpec(
            {"srs": [MAU / "srs.json"]},
            repositories={"ho-so": MAU / "code"},
            direct_llm=llm,
        )
        results = Conformance(target(url), spec, provider.set_delay).run()
    finally:
        provider.close()
    for r in results:
        print(r)
    return 0 if all(r.ok for r in results) else 1


def mot_luot(url: str) -> int:
    """Một lượt thật qua gateway, không mang directLlm (project llm: agent)."""
    spec = CommandSpec({"srs": [MAU / "srs.md"]}, repositories={"ho-so": MAU / "code"})
    client = Client(target(url), spec)
    try:
        health = client.get("health").json()
        card = client.get(".well-known/agent-card.json").json()
        print("A0 health:", health)
        print(
            "A1 card:",
            card["name"],
            card["version"],
            card["supportedInterfaces"][0]["url"],
        )
        run = client.run(client.command(none=True))
        print("Trạng thái:", run.state, "| số callback:", len(run.updates))
        result = client.platform.read_json(f"{run.command_id}/result")
        if run.state != "COMPLETED" or result is None:
            print("Lỗi:", client.platform.read_json(f"{run.command_id}/error.json"))
            return 1
        errors = client.schema.errors("ResultDocument", result)
        print("ResultDocument đúng schema:", not errors, errors[:2])
        for item in result["items"]:
            code, verdict = item["criterionCode"], item["verdict"]
            print(f"  {code:6} {verdict:12} {item['reason'][:110]}")
        print(
            "usage:",
            {k: result["usage"].get(k) for k in ("calls", "failedCalls", "models")},
        )
        return 0 if not errors else 1
    finally:
        client.close()


def main() -> None:
    """Dòng lệnh."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("che_do", choices=["hop-dong", "mot-luot"])
    ap.add_argument(
        "--url", required=True, help="<gateway>/doi-soat-yeu-cau/<agentVersion>"
    )
    args = ap.parse_args()
    sys.exit(hop_dong(args.url) if args.che_do == "hop-dong" else mot_luot(args.url))


if __name__ == "__main__":
    main()

"""Eval theo đường prod A2A (`eval.mode: a2a`, H7 của docs/chuan-hoa-a2a.md).

Mỗi mẫu goldset là một lệnh mẫu (CommandSpec: cột input chứa dict hoặc đường dẫn
YAML). `A2AEvalAgent.invoke` chạy lệnh đó qua đúng các lớp của prod: FakePlatform
(URL ký sẵn, webhook) -> A2ACore -> TaskExecutor -> agent.review(ctx), LLM là
model của agent (FixedLlmFactory). Câu trả lời cho scorer:

    {"state": "COMPLETED" | "FAILED" | ...,
     "verdicts": {criterionCode: verdict},
     "result": ResultDocument | None, "error": ErrorDocument | None,
     "schema_errors": [...]}

Scorer có sẵn (skillops.evaluation.scorers): `verdict_accuracy` (verdict đúng / số
tiêu chí trong đáp án),
`a2a_result_valid` (COMPLETED và result đúng schema).

    eval:
      mode: a2a
      dataset: data/goldset.jsonl   # {"command": {...}, "expected": {"BM-01": "pass"}}
      input_field: command
      expected_field: expected
      scorers: [verdict_accuracy, a2a_result_valid]
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Any

from skillops.a2a.card import AgentCard, load_declaration
from skillops.a2a.core import A2ACore
from skillops.a2a.envelope import DirectKey, generate_keypair
from skillops.a2a.io import PushNotifier
from skillops.a2a.llm import AUTH_ERRORS, FixedLlmFactory
from skillops.a2a.runtime import BuildInfo, RunEnv, TaskExecutor
from skillops.a2a.schema import ContractSchema
from skillops.a2a.testing import CommandSpec, FakePlatform
from skillops.agent import AgentResult

EVAL_AGENT_VERSION = "0.0.0-eval"
CASE_TIMEOUT_S = 1800


class A2AEvalAgent:
    """Bọc một agent skillops để eval chạy từng mẫu như một lượt A2A thật."""

    def __init__(self, agent: Any, skill_dir: Path, root: Path) -> None:
        """agent: agent đã dựng (có review); root: gốc đường dẫn của lệnh mẫu."""
        self.agent = agent
        self.skill_dir = Path(skill_dir)
        self.root = Path(root)
        decl = load_declaration(self.skill_dir)
        if decl is None:
            raise ValueError(
                f"eval.mode=a2a nhưng {self.skill_dir} không có a2a/agent-card.yaml"
            )
        self.key = DirectKey(generate_keypair()[0])
        card = AgentCard.compose(decl, self.skill_dir.name, EVAL_AGENT_VERSION)
        cli = shutil.which("claude") is not None
        self.card = card.with_direct_key(self.key.key_id, self.key.public_jwk, cli)
        env = RunEnv(
            self.card,
            BuildInfo(self.skill_dir.name, None, ""),
            llm_factory=FixedLlmFactory(getattr(agent, "model", None), "eval"),
            auth_errors=AUTH_ERRORS,
        )
        executor = TaskExecutor(env, self.skill_dir)
        self.platform = FakePlatform()
        self.core = A2ACore(
            self.card,
            lambda task: executor.run(agent, task),
            PushNotifier,
            start=lambda fn: fn(),
        )

    def spec(self, text: str) -> CommandSpec:
        """Ô input của goldset -> lệnh mẫu: JSON object, hoặc đường dẫn YAML."""
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict):
            return CommandSpec.from_dict(data, self.root)
        return CommandSpec.load(self.root / text.strip())

    def invoke(self, text: str) -> AgentResult:
        """Chạy một mẫu như một lượt A2A, trả AgentResult cho scorer."""
        t0 = time.perf_counter()
        agent = (self.card.code, self.card.version)
        cmd = self.platform.build(self.spec(text), agent, self.key)
        task = self.core.send_message(self.platform.send_params(cmd))
        final = self.platform.wait_final(task["id"], CASE_TIMEOUT_S)
        cid = cmd["correlation"]["commandId"]
        result = self.platform.read_json(f"{cid}/result")
        error = self.platform.read_json(f"{cid}/error.json")
        out = {
            "state": str(final["status"]["state"]).removeprefix("TASK_STATE_"),
            "verdicts": {
                str(i.get("criterionCode")): i.get("verdict")
                for i in (result or {}).get("items") or []
            },
            "result": result,
            "error": error,
            "schema_errors": (
                ContractSchema().errors("ResultDocument", result) if result else []
            ),
        }
        ms = round((time.perf_counter() - t0) * 1000, 1)
        return AgentResult(json.dumps(out, ensure_ascii=False), out, True, ms, 1)

    def close(self) -> None:
        """Tắt nền tảng giả."""
        self.platform.close()

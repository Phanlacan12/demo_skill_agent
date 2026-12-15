"""skillops: quản lý phiên bản skill của AI agent trên MLflow Skill Registry.

    from skillops import ConfigLoader, SkillOps

    ops = SkillOps(ConfigLoader().load("skillops.yaml"))
    ops.run_all("skills/v3/phan-loai-van-ban")

Các lớp nặng (SkillOps, SkillAgent, SkillService, DeploymentAppFactory, Evaluator)
được import trễ:
`import skillops` không kéo theo mlflow / deepagents / fastapi.
"""

import importlib
from typing import TYPE_CHECKING, Any

from skillops.config import (
    API_MODEL,
    CLAUDE_CLI_MODEL,
    OFFLINE_MODEL,
    A2AConfig,
    AgentConfig,
    ApiConfig,
    ConfigLoader,
    EvalConfig,
    LogConfig,
    MlflowConfig,
    ServeConfig,
    SkillConfig,
    SkillOpsConfig,
)
from skillops.deploy.project import (
    ProjectConfig,
    ProjectLoader,
    RolloutStrategy,
    SkillPackaging,
)

if TYPE_CHECKING:
    from skillops.a2a.factory import DeploymentAppFactory
    from skillops.agent import (
        AgentResult,
        ApiSkillAgent,
        BaseAgent,
        ClaudeCliSkillAgent,
        Prediction,
        SkillAgent,
        SkillSpec,
    )
    from skillops.claude_cli import ClaudeCli, ClaudeCliChatModel
    from skillops.deploy.deployer import Deployer
    from skillops.deploy.gateway import Gateway, GatewayApp
    from skillops.evaluation import Evaluator
    from skillops.pipeline import SkillOps
    from skillops.service import SkillService

__version__ = "0.1.0"

_LAZY = {
    "SkillOps": "skillops.pipeline",
    "SkillAgent": "skillops.agent",
    "ApiSkillAgent": "skillops.agent",
    "ClaudeCliSkillAgent": "skillops.agent",
    "SkillSpec": "skillops.agent",
    "ClaudeCli": "skillops.claude_cli",
    "ClaudeCliChatModel": "skillops.claude_cli",
    "BaseAgent": "skillops.agent",
    "Prediction": "skillops.agent",
    "AgentResult": "skillops.agent",
    "SkillService": "skillops.service",
    "DeploymentAppFactory": "skillops.a2a.factory",
    "Evaluator": "skillops.evaluation",
    "Deployer": "skillops.deploy.deployer",
    "Gateway": "skillops.deploy.gateway",
    "GatewayApp": "skillops.deploy.gateway",
}

__all__ = [
    "API_MODEL",
    "A2AConfig",
    "CLAUDE_CLI_MODEL",
    "OFFLINE_MODEL",
    "AgentConfig",
    "AgentResult",
    "ApiConfig",
    "ApiSkillAgent",
    "BaseAgent",
    "ClaudeCli",
    "ClaudeCliChatModel",
    "ClaudeCliSkillAgent",
    "ConfigLoader",
    "Deployer",
    "DeploymentAppFactory",
    "EvalConfig",
    "Evaluator",
    "Gateway",
    "GatewayApp",
    "LogConfig",
    "MlflowConfig",
    "Prediction",
    "ProjectConfig",
    "ProjectLoader",
    "RolloutStrategy",
    "ServeConfig",
    "SkillAgent",
    "SkillConfig",
    "SkillOps",
    "SkillOpsConfig",
    "SkillPackaging",
    "SkillService",
    "SkillSpec",
]


def __getattr__(name: str) -> Any:
    """Import trễ các lớp nặng khi được truy cập lần đầu (PEP 562)."""
    if name in _LAZY:
        return getattr(importlib.import_module(_LAZY[name]), name)
    raise AttributeError(f"module 'skillops' has no attribute {name!r}")

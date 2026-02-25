from dataclasses import dataclass, field
from pathlib import Path

import yaml

TASKQ_HOME = Path.home() / ".taskq"
DB_PATH = TASKQ_HOME / "taskq.db"
LOG_DIR = TASKQ_HOME / "logs"
CONFIG_PATH = TASKQ_HOME / "config.yaml"


@dataclass
class DaemonConfig:
    poll_interval: int = 30
    task_timeout: int = 3600


@dataclass
class QuotaConfig:
    weekly_budget_usd: float | None = None  # None = no cap


@dataclass
class SchedulingConfig:
    default_class: str = "batch"
    default_priority: int = 0
    max_retries: int = 3


@dataclass
class AgentConfig:
    default_type: str = "claude"
    claude_binary: str = "claude"


@dataclass
class Config:
    daemon: DaemonConfig = field(default_factory=DaemonConfig)
    quota: QuotaConfig = field(default_factory=QuotaConfig)
    scheduling: SchedulingConfig = field(default_factory=SchedulingConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)


def load_config() -> Config:
    """Load config from ~/.taskq/config.yaml, falling back to defaults."""
    if not CONFIG_PATH.exists():
        return Config()
    raw = yaml.safe_load(CONFIG_PATH.read_text()) or {}
    return Config(
        daemon=DaemonConfig(**raw.get("daemon", {})),
        quota=QuotaConfig(**raw.get("quota", {})),
        scheduling=SchedulingConfig(**raw.get("scheduling", {})),
        agent=AgentConfig(**raw.get("agent", {})),
    )


def ensure_dirs() -> None:
    """Create ~/.taskq and ~/.taskq/logs if they don't exist."""
    TASKQ_HOME.mkdir(exist_ok=True)
    LOG_DIR.mkdir(exist_ok=True)

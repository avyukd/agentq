from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
import json
import uuid


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class SchedulingClass(StrEnum):
    INTERACTIVE = "interactive"
    BATCH = "batch"
    LATENT = "latent"


SCHEDULING_CLASS_ORDER = {
    SchedulingClass.INTERACTIVE: 0,
    SchedulingClass.BATCH: 1,
    SchedulingClass.LATENT: 2,
}


@dataclass
class Task:
    id: str
    status: TaskStatus
    priority: int
    scheduling_class: SchedulingClass
    agent_type: str
    working_dir: str
    prompt: str
    agent_flags: list[str] | None
    estimated_cost_usd: float | None
    actual_cost_usd: float | None
    earliest_start: datetime | None
    deadline: datetime | None
    attempts: int
    max_retries: int
    last_error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None

    @staticmethod
    def new_id() -> str:
        return str(uuid.uuid4())

    @staticmethod
    def from_row(row) -> "Task":
        return Task(
            id=row["id"],
            status=TaskStatus(row["status"]),
            priority=row["priority"],
            scheduling_class=SchedulingClass(row["scheduling_class"]),
            agent_type=row["agent_type"],
            working_dir=row["working_dir"],
            prompt=row["prompt"],
            agent_flags=json.loads(row["agent_flags"]) if row["agent_flags"] else None,
            estimated_cost_usd=row["estimated_cost_usd"],
            actual_cost_usd=row["actual_cost_usd"],
            earliest_start=_parse_dt(row["earliest_start"]),
            deadline=_parse_dt(row["deadline"]),
            attempts=row["attempts"],
            max_retries=row["max_retries"],
            last_error=row["last_error"],
            created_at=_parse_dt(row["created_at"]),
            started_at=_parse_dt(row["started_at"]),
            finished_at=_parse_dt(row["finished_at"]),
        )


@dataclass
class TaskRun:
    id: int
    task_id: str
    started_at: datetime | None
    finished_at: datetime | None
    exit_code: int | None
    cost_usd: float | None
    input_tokens: int | None
    output_tokens: int | None
    cache_creation_tokens: int | None
    cache_read_tokens: int | None
    num_turns: int | None
    duration_ms: int | None
    session_id: str | None
    result_subtype: str | None
    stdout_path: str | None
    stderr_path: str | None

    @staticmethod
    def from_row(row) -> "TaskRun":
        return TaskRun(
            id=row["id"],
            task_id=row["task_id"],
            started_at=_parse_dt(row["started_at"]),
            finished_at=_parse_dt(row["finished_at"]),
            exit_code=row["exit_code"],
            cost_usd=row["cost_usd"],
            input_tokens=row["input_tokens"],
            output_tokens=row["output_tokens"],
            cache_creation_tokens=row["cache_creation_tokens"],
            cache_read_tokens=row["cache_read_tokens"],
            num_turns=row["num_turns"],
            duration_ms=row["duration_ms"],
            session_id=row["session_id"],
            result_subtype=row["result_subtype"],
            stdout_path=row["stdout_path"],
            stderr_path=row["stderr_path"],
        )


@dataclass
class RunResult:
    """Parsed from claude --output-format json."""

    exit_code: int
    cost_usd: float
    input_tokens: int
    output_tokens: int
    cache_creation_tokens: int
    cache_read_tokens: int
    num_turns: int
    duration_ms: int
    session_id: str
    result_subtype: str
    result_text: str
    is_error: bool


def _parse_dt(val: str | None) -> datetime | None:
    if val is None:
        return None
    return datetime.fromisoformat(val)

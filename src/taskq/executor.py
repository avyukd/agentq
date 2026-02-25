import json
import subprocess
from pathlib import Path

from taskq.config import LOG_DIR, Config
from taskq.models import RunResult, Task


class ExecutionError(Exception):
    pass


def execute_task(task: Task, config: Config, run_id: int) -> RunResult:
    """Run claude CLI as subprocess, capture output, parse JSON result."""
    stdout_path, stderr_path = _setup_log_files(task.id, run_id)
    cmd = _build_command(task, config)

    with open(stdout_path, "w") as out_f, open(stderr_path, "w") as err_f:
        try:
            proc = subprocess.run(
                cmd,
                cwd=task.working_dir,
                stdout=out_f,
                stderr=err_f,
                timeout=config.daemon.task_timeout,
            )
        except subprocess.TimeoutExpired:
            raise ExecutionError(
                f"Task {task.id} timed out after {config.daemon.task_timeout}s"
            )

    stdout_text = stdout_path.read_text()
    return _parse_result(stdout_text, proc.returncode)


def _build_command(task: Task, config: Config) -> list[str]:
    """Build the claude CLI command list."""
    cmd = [config.agent.claude_binary]
    cmd += ["-p", task.prompt]
    cmd += ["--output-format", "json"]
    cmd += ["--dangerously-skip-permissions"]
    if task.agent_flags:
        cmd += task.agent_flags
    return cmd


def _setup_log_files(task_id: str, run_id: int) -> tuple[Path, Path]:
    """Create log dir and return (stdout_path, stderr_path)."""
    log_dir = LOG_DIR / task_id
    log_dir.mkdir(parents=True, exist_ok=True)
    return (log_dir / f"{run_id}.stdout", log_dir / f"{run_id}.stderr")


def _parse_result(stdout: str, exit_code: int) -> RunResult:
    """Parse claude's JSON output into RunResult."""
    try:
        data = json.loads(stdout)
        usage = data.get("usage", {})
        return RunResult(
            exit_code=exit_code,
            cost_usd=data.get("total_cost_usd", 0.0),
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cache_creation_tokens=usage.get("cache_creation_input_tokens", 0),
            cache_read_tokens=usage.get("cache_read_input_tokens", 0),
            num_turns=data.get("num_turns", 0),
            duration_ms=data.get("duration_ms", 0),
            session_id=data.get("session_id", ""),
            result_subtype=data.get("subtype", "unknown"),
            result_text=data.get("result", ""),
            is_error=data.get("is_error", exit_code != 0),
        )
    except (json.JSONDecodeError, KeyError):
        return RunResult(
            exit_code=exit_code,
            cost_usd=0.0,
            input_tokens=0,
            output_tokens=0,
            cache_creation_tokens=0,
            cache_read_tokens=0,
            num_turns=0,
            duration_ms=0,
            session_id="",
            result_subtype="parse_error",
            result_text=stdout[:500],
            is_error=True,
        )

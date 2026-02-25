import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import typer

from taskq.config import load_config, ensure_dirs
from taskq.db import get_connection, init_db
from taskq.models import Task, TaskRun, TaskStatus, SchedulingClass
from taskq.quota import cost_used_this_week, remaining_budget

app = typer.Typer(name="taskq", no_args_is_help=True)
daemon_app = typer.Typer(name="daemon", no_args_is_help=True)
app.add_typer(daemon_app, name="daemon")


def _get_conn():
    conn = get_connection()
    init_db(conn)
    return conn


@app.command()
def enqueue(
    prompt: str = typer.Option(None, "--prompt", help="Inline prompt"),
    prompt_file: Path = typer.Option(None, "--prompt-file", help="Read prompt from file"),
    working_dir: Path = typer.Option(".", "--working-dir", help="Working directory for agent"),
    priority: int = typer.Option(0, "--priority"),
    scheduling_class: str = typer.Option("batch", "--class", help="interactive|batch|latent"),
    agent: str = typer.Option("claude", "--agent"),
    estimated_cost: float = typer.Option(None, "--estimated-cost"),
    max_retries: int = typer.Option(3, "--max-retries"),
    agent_flag: list[str] = typer.Option([], "--agent-flag"),
    earliest_start: str = typer.Option(None, "--earliest-start", help="ISO 8601 timestamp"),
    deadline: str = typer.Option(None, "--deadline", help="ISO 8601 timestamp"),
) -> None:
    """Add a task to the queue."""
    if prompt is None and prompt_file is None:
        typer.echo("Error: provide --prompt or --prompt-file", err=True)
        raise typer.Exit(1)
    if prompt is not None and prompt_file is not None:
        typer.echo("Error: provide --prompt or --prompt-file, not both", err=True)
        raise typer.Exit(1)

    if prompt_file is not None:
        prompt = prompt_file.read_text().strip()

    # Validate scheduling class
    try:
        sc = SchedulingClass(scheduling_class)
    except ValueError:
        typer.echo(f"Error: invalid scheduling class '{scheduling_class}'", err=True)
        raise typer.Exit(1)

    resolved_dir = str(Path(working_dir).resolve())
    task_id = Task.new_id()
    flags_json = json.dumps(agent_flag) if agent_flag else None

    conn = _get_conn()
    conn.execute(
        """INSERT INTO tasks (id, status, priority, scheduling_class, agent_type,
           working_dir, prompt, agent_flags, estimated_cost_usd, max_retries,
           earliest_start, deadline)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            task_id, TaskStatus.QUEUED, priority, sc, agent,
            resolved_dir, prompt, flags_json, estimated_cost, max_retries,
            earliest_start, deadline,
        ),
    )
    conn.commit()
    conn.close()
    typer.echo(f"task_id: {task_id}")


@app.command("list")
def list_tasks(
    status: str = typer.Option(None, "--status", help="Filter by status"),
    scheduling_class: str = typer.Option(None, "--class", help="Filter by class"),
) -> None:
    """List tasks."""
    conn = _get_conn()
    query = "SELECT * FROM tasks WHERE 1=1"
    params: list = []
    if status:
        query += " AND status = ?"
        params.append(status)
    if scheduling_class:
        query += " AND scheduling_class = ?"
        params.append(scheduling_class)
    query += " ORDER BY created_at DESC"

    rows = conn.execute(query, params).fetchall()
    conn.close()

    if not rows:
        typer.echo("No tasks found.")
        return

    # Header
    typer.echo(f"{'ID':10} {'STATUS':10} {'CLASS':12} {'PRI':4} {'AGE':>8}  {'PROMPT'}")
    typer.echo("-" * 80)
    now = datetime.now(timezone.utc)
    for r in rows:
        task = Task.from_row(r)
        short_id = task.id[:8]
        age = _format_age(now, task.created_at)
        prompt_trunc = task.prompt[:50].replace("\n", " ")
        typer.echo(
            f"{short_id:10} {task.status.value:10} {task.scheduling_class.value:12} {task.priority:<4} {age:>8}  {prompt_trunc}"
        )


@app.command()
def status(task_id: str) -> None:
    """Show detailed status of a task."""
    conn = _get_conn()
    row = _find_task(conn, task_id)
    if row is None:
        typer.echo(f"Task not found: {task_id}", err=True)
        raise typer.Exit(1)

    task = Task.from_row(row)
    typer.echo(f"ID:          {task.id}")
    typer.echo(f"Status:      {task.status.value}")
    typer.echo(f"Class:       {task.scheduling_class.value}")
    typer.echo(f"Priority:    {task.priority}")
    typer.echo(f"Agent:       {task.agent_type}")
    typer.echo(f"Working Dir: {task.working_dir}")
    typer.echo(f"Prompt:      {task.prompt[:200]}")
    if task.agent_flags:
        typer.echo(f"Flags:       {task.agent_flags}")
    typer.echo(f"Est. Cost:   {_fmt_cost(task.estimated_cost_usd)}")
    typer.echo(f"Act. Cost:   {_fmt_cost(task.actual_cost_usd)}")
    typer.echo(f"Attempts:    {task.attempts}/{task.max_retries}")
    typer.echo(f"Created:     {task.created_at}")
    if task.started_at:
        typer.echo(f"Started:     {task.started_at}")
    if task.finished_at:
        typer.echo(f"Finished:    {task.finished_at}")
    if task.last_error:
        typer.echo(f"Last Error:  {task.last_error[:200]}")

    # Show runs
    runs = conn.execute(
        "SELECT * FROM task_runs WHERE task_id = ? ORDER BY id", (task.id,)
    ).fetchall()
    conn.close()

    if runs:
        typer.echo(f"\nRuns ({len(runs)}):")
        for r in runs:
            run = TaskRun.from_row(r)
            typer.echo(
                f"  #{run.id}: {run.result_subtype or '?'} | "
                f"cost=${run.cost_usd or 0:.4f} | "
                f"tokens={run.input_tokens or 0}in/{run.output_tokens or 0}out | "
                f"turns={run.num_turns or 0} | "
                f"exit={run.exit_code}"
            )


@app.command()
def cancel(task_id: str) -> None:
    """Cancel a queued or running task."""
    conn = _get_conn()
    row = _find_task(conn, task_id)
    if row is None:
        typer.echo(f"Task not found: {task_id}", err=True)
        raise typer.Exit(1)

    current_status = row["status"]
    if current_status not in (TaskStatus.QUEUED, TaskStatus.RUNNING):
        typer.echo(f"Cannot cancel task in '{current_status}' state", err=True)
        raise typer.Exit(1)

    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "UPDATE tasks SET status = ?, finished_at = ? WHERE id = ?",
        (TaskStatus.CANCELLED, now, row["id"]),
    )
    conn.commit()
    conn.close()
    typer.echo(f"Cancelled: {row['id']}")


@app.command()
def delete(task_id: str) -> None:
    """Delete a task and its runs."""
    conn = _get_conn()
    row = _find_task(conn, task_id)
    if row is None:
        typer.echo(f"Task not found: {task_id}", err=True)
        raise typer.Exit(1)

    full_id = row["id"]
    conn.execute("DELETE FROM task_runs WHERE task_id = ?", (full_id,))
    conn.execute("DELETE FROM tasks WHERE id = ?", (full_id,))
    conn.commit()
    conn.close()
    typer.echo(f"Deleted: {full_id}")


@app.command()
def logs(
    task_id: str,
    stderr: bool = typer.Option(False, "--stderr", help="Show stderr instead of stdout"),
    run: int = typer.Option(None, "--run", help="Specific run ID"),
    follow: bool = typer.Option(False, "--follow", "-f", help="Tail -f active log"),
) -> None:
    """Show logs for a task run."""
    conn = _get_conn()
    row = _find_task(conn, task_id)
    if row is None:
        typer.echo(f"Task not found: {task_id}", err=True)
        raise typer.Exit(1)

    full_id = row["id"]
    if run is not None:
        run_row = conn.execute(
            "SELECT * FROM task_runs WHERE task_id = ? AND id = ?", (full_id, run)
        ).fetchone()
    else:
        run_row = conn.execute(
            "SELECT * FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 1",
            (full_id,),
        ).fetchone()
    conn.close()

    if run_row is None:
        typer.echo("No runs found for this task.", err=True)
        raise typer.Exit(1)

    path = run_row["stderr_path"] if stderr else run_row["stdout_path"]
    if path is None or not Path(path).exists():
        typer.echo("Log file not found.", err=True)
        raise typer.Exit(1)

    if follow:
        subprocess.run(["tail", "-f", path])
    elif sys.stdout.isatty():
        pager = os.environ.get("PAGER", "less")
        subprocess.run([pager, path])
    else:
        typer.echo(Path(path).read_text())


@app.command()
def quota() -> None:
    """Show quota usage for current week."""
    config = load_config()
    conn = _get_conn()
    used = cost_used_this_week(conn)
    budget = config.quota.weekly_budget_usd
    rem = remaining_budget(conn, budget)
    conn.close()

    typer.echo(f"Weekly budget: {_fmt_cost(budget)}")
    typer.echo(f"Used (week):   ${used:.4f}")
    if rem is not None:
        typer.echo(f"Remaining:     ${rem:.4f}")
    else:
        typer.echo("Remaining:     unlimited")


# -- daemon subcommands (stubs, wired up in Phase 9) --

@daemon_app.command("start")
def daemon_start() -> None:
    """Start the daemon via launchctl."""
    from taskq.launchctl import install, is_running

    if is_running():
        typer.echo("Daemon is already running.")
        return
    try:
        install()
        typer.echo("Daemon started.")
    except RuntimeError as e:
        typer.echo(f"Error: {e}", err=True)
        raise typer.Exit(1)


@daemon_app.command("stop")
def daemon_stop() -> None:
    """Stop the daemon via launchctl."""
    from taskq.launchctl import uninstall

    uninstall()
    typer.echo("Daemon stopped.")


@daemon_app.command("status")
def daemon_status() -> None:
    """Check daemon status."""
    from taskq.launchctl import get_pid, is_running

    if is_running():
        pid = get_pid()
        pid_str = f" (PID {pid})" if pid else ""
        typer.echo(f"Daemon is running{pid_str}.")
    else:
        typer.echo("Daemon is not running.")


# -- helpers --

def _find_task(conn, task_id: str):
    """Find task by full ID or prefix match."""
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row:
        return row
    rows = conn.execute(
        "SELECT * FROM tasks WHERE id LIKE ?", (task_id + "%",)
    ).fetchall()
    if len(rows) == 1:
        return rows[0]
    if len(rows) > 1:
        typer.echo(f"Ambiguous ID prefix '{task_id}', matches {len(rows)} tasks", err=True)
        return None
    return None


def _format_age(now: datetime, created: datetime) -> str:
    if created is None:
        return "?"
    delta = now - created
    secs = int(delta.total_seconds())
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m"
    if secs < 86400:
        return f"{secs // 3600}h"
    return f"{secs // 86400}d"


def _fmt_cost(val: float | None) -> str:
    if val is None:
        return "—"
    return f"${val:.4f}"


def app_main():
    ensure_dirs()
    app()

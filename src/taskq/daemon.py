import logging
import os
import signal
import time
from datetime import datetime, timedelta, timezone

from taskq.config import LOG_DIR, TASKQ_HOME, Config, ensure_dirs, load_config
from taskq.db import get_connection, init_db
from taskq.executor import ExecutionError, execute_task
from taskq.models import TaskStatus
from taskq.scheduler import select_next_task

PID_FILE = TASKQ_HOME / "taskqd.pid"

logger = logging.getLogger("taskqd")


class Daemon:
    def __init__(self, config: Config):
        self.config = config
        self.conn = get_connection()
        init_db(self.conn)
        self._running = True

    def run(self) -> None:
        """Main loop."""
        self._write_pid()
        self._recover_stale_tasks()
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)

        logger.info(
            "taskqd started, poll_interval=%ds", self.config.daemon.poll_interval
        )

        while self._running:
            try:
                self._tick()
            except Exception:
                logger.exception("Error in scheduler tick")
            time.sleep(self.config.daemon.poll_interval)

        self._cleanup()

    def _tick(self) -> None:
        """One scheduler iteration."""
        task = select_next_task(self.conn, self.config)
        if task is None:
            return

        logger.info(
            "Executing task %s (class=%s, priority=%d)",
            task.id,
            task.scheduling_class,
            task.priority,
        )

        # Transition to running
        now = _now_iso()
        self.conn.execute(
            "UPDATE tasks SET status = ?, started_at = ?, attempts = attempts + 1 WHERE id = ?",
            (TaskStatus.RUNNING, now, task.id),
        )
        self.conn.commit()

        # Create run record to get run_id
        cur = self.conn.execute(
            "INSERT INTO task_runs (task_id, started_at) VALUES (?, ?)",
            (task.id, now),
        )
        run_id = cur.lastrowid
        self.conn.commit()

        try:
            result = execute_task(task, self.config, run_id)
        except ExecutionError as e:
            logger.error("Execution error for task %s: %s", task.id, e)
            self._handle_failure(task, run_id, str(e))
            return

        # Record result
        finished = _now_iso()
        stdout_path = str(LOG_DIR / task.id / f"{run_id}.stdout")
        stderr_path = str(LOG_DIR / task.id / f"{run_id}.stderr")

        self.conn.execute(
            """
            UPDATE task_runs SET
                finished_at = ?, exit_code = ?, cost_usd = ?,
                input_tokens = ?, output_tokens = ?,
                cache_creation_tokens = ?, cache_read_tokens = ?,
                num_turns = ?, duration_ms = ?,
                session_id = ?, result_subtype = ?,
                stdout_path = ?, stderr_path = ?
            WHERE id = ?
            """,
            (
                finished,
                result.exit_code,
                result.cost_usd,
                result.input_tokens,
                result.output_tokens,
                result.cache_creation_tokens,
                result.cache_read_tokens,
                result.num_turns,
                result.duration_ms,
                result.session_id,
                result.result_subtype,
                stdout_path,
                stderr_path,
                run_id,
            ),
        )

        if result.is_error or result.result_subtype != "success":
            logger.warning(
                "Task %s finished with %s", task.id, result.result_subtype
            )
            self._handle_failure(task, run_id, result.result_text[:500])
        else:
            logger.info(
                "Task %s completed, cost=$%.4f, turns=%d",
                task.id,
                result.cost_usd,
                result.num_turns,
            )
            self.conn.execute(
                "UPDATE tasks SET status = ?, actual_cost_usd = ?, finished_at = ? WHERE id = ?",
                (TaskStatus.DONE, result.cost_usd, finished, task.id),
            )
        self.conn.commit()

    def _handle_failure(self, task, run_id: int, error: str) -> None:
        """Transition task to failed or back to queued with backoff."""
        # attempts was already incremented in the DB
        row = self.conn.execute(
            "SELECT attempts FROM tasks WHERE id = ?", (task.id,)
        ).fetchone()
        attempts = row["attempts"]

        if attempts >= task.max_retries:
            self.conn.execute(
                "UPDATE tasks SET status = ?, last_error = ?, finished_at = ? WHERE id = ?",
                (TaskStatus.FAILED, error, _now_iso(), task.id),
            )
        else:
            backoff = 2**attempts * 30
            next_start = datetime.now(timezone.utc) + timedelta(seconds=backoff)
            self.conn.execute(
                "UPDATE tasks SET status = ?, last_error = ?, earliest_start = ? WHERE id = ?",
                (TaskStatus.QUEUED, error, next_start.isoformat(), task.id),
            )
        self.conn.commit()

    def _recover_stale_tasks(self) -> None:
        """On startup, re-queue any tasks stuck in 'running' state."""
        result = self.conn.execute(
            "UPDATE tasks SET status = ?, last_error = 'daemon restart recovery' WHERE status = ?",
            (TaskStatus.QUEUED, TaskStatus.RUNNING),
        )
        if result.rowcount > 0:
            logger.info("Recovered %d stale running tasks", result.rowcount)
        self.conn.commit()

    def _write_pid(self) -> None:
        PID_FILE.write_text(str(os.getpid()))

    def _handle_signal(self, signum, frame) -> None:
        logger.info("Received signal %d, shutting down", signum)
        self._running = False

    def _cleanup(self) -> None:
        PID_FILE.unlink(missing_ok=True)
        self.conn.close()
        logger.info("taskqd stopped")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    config = load_config()
    ensure_dirs()
    Daemon(config).run()

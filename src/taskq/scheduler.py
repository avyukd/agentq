import sqlite3
from datetime import datetime, timezone

from taskq.config import Config
from taskq.models import SchedulingClass, Task
from taskq.quota import can_afford


def get_eligible_tasks(conn: sqlite3.Connection) -> list[Task]:
    """Fetch queued tasks that are eligible to run, in scheduling order."""
    now = datetime.now(timezone.utc).isoformat()
    rows = conn.execute(
        """
        SELECT * FROM tasks
        WHERE status = 'queued'
          AND (earliest_start IS NULL OR earliest_start <= ?)
          AND attempts < max_retries
        ORDER BY
          CASE scheduling_class
            WHEN 'interactive' THEN 0
            WHEN 'batch' THEN 1
            WHEN 'latent' THEN 2
          END,
          priority DESC,
          created_at ASC
        """,
        (now,),
    ).fetchall()
    return [Task.from_row(r) for r in rows]


def select_next_task(conn: sqlite3.Connection, config: Config) -> Task | None:
    """Greedy scheduler: return first eligible task that fits budget."""
    tasks = get_eligible_tasks(conn)
    budget = config.quota.weekly_budget_usd

    for task in tasks:
        # Latent tasks with unknown cost are too risky
        if task.scheduling_class == SchedulingClass.LATENT and task.estimated_cost_usd is None:
            continue
        if can_afford(conn, budget, task.estimated_cost_usd):
            return task
    return None

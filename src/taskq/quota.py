import sqlite3
from datetime import datetime, timedelta, timezone


def get_week_start() -> str:
    """Return ISO 8601 timestamp for start of current week (Monday 00:00 UTC)."""
    now = datetime.now(timezone.utc)
    monday = now - timedelta(days=now.weekday())
    return monday.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


def cost_used_this_week(conn: sqlite3.Connection) -> float:
    """Sum cost_usd from task_runs where started_at >= start of current week."""
    week_start = get_week_start()
    row = conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0.0) FROM task_runs WHERE started_at >= ?",
        (week_start,),
    ).fetchone()
    return row[0]


def remaining_budget(conn: sqlite3.Connection, weekly_budget: float | None) -> float | None:
    """Returns remaining budget in USD, or None if uncapped."""
    if weekly_budget is None:
        return None
    used = cost_used_this_week(conn)
    return max(0.0, weekly_budget - used)


def can_afford(
    conn: sqlite3.Connection,
    weekly_budget: float | None,
    estimated_cost: float | None,
) -> bool:
    """Check if a task with estimated_cost can run within remaining budget."""
    rem = remaining_budget(conn, weekly_budget)
    if rem is None:
        return True
    if estimated_cost is None:
        return True  # caller decides policy for latent class
    return estimated_cost <= rem

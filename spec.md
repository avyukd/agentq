# TASKQ
## Local Quota-Aware Agent Scheduler
### Comprehensive v1 Specification

---

# 1. Purpose

TaskQ is a local, system-level daemon that schedules and executes CLI-based AI agent tasks (initially Claude Code) while tracking and optimizing quota usage.

It is designed to:

- Persist tasks locally
- Schedule tasks based on priority and scheduling class
- Track cost and token usage per run
- Drain weekly quota efficiently
- Run continuously as a global OS-level service
- Provide a clean, scriptable CLI

This system is explicitly single-machine and local-first.

---

# 2. Design Principles

1. Single-machine architecture
2. SQLite as the sole source of truth
3. Deterministic scheduling
4. Explicit task state transitions
5. Greedy quota-aware execution
6. No distributed infrastructure
7. Installable as a system daemon
8. Minimal external dependencies

---

# 3. High-Level Architecture

```
taskq (CLI)
  ↓
SQLite DB (~/.taskq/taskq.db)
  ↑
taskqd (daemon)
  ↓
claude code CLI (subprocess execution)
```

Single daemon process
Single SQLite database
Subprocess-based agent execution

---

# 4. Technology Stack

## Language
Python 3.13+ (entire v1 implemented in Python)

## Core Dependencies
- `sqlite3` (built-in)
- `typer` (CLI framework)
- `pyyaml` (config loading)
- `subprocess` (agent invocation)
- `datetime`/`time` for scheduling

## Why Python?
- Fast iteration
- Built-in SQLite
- No compilation step
- Easy CLI packaging

---

# 5. Installation Model

## 5.1 Homebrew (preferred)

```bash
brew tap avyukd/taskq
brew install taskq
brew services start taskq
```

Homebrew formula lives in `homebrew/Formula/taskq.rb`. Uses `virtualenv_install_with_resources` to install Python deps in isolation. The `service` block integrates with `brew services` for daemon management.

## 5.2 pipx

```bash
pipx install taskq
```

## 5.3 pip

```bash
pip install taskq
```

## 5.4 Project Layout

```
agentq/
├── pyproject.toml
├── spec.md
├── README.md
├── LICENSE
├── homebrew/
│   └── Formula/
│       └── taskq.rb
└── src/
    └── taskq/
        ├── __init__.py
        ├── cli.py
        ├── config.py
        ├── daemon.py
        ├── db.py
        ├── executor.py
        ├── launchctl.py
        ├── models.py
        ├── quota.py
        └── scheduler.py
```

### Entry Points

```toml
[project.scripts]
taskq = "taskq.cli:app_main"
taskqd = "taskq.daemon:main"
```

## 5.5 System-Level Service (macOS)

Managed via `taskq daemon start/stop/status`, which installs/uninstalls a macOS LaunchAgent at:

```
~/Library/LaunchAgents/com.taskq.daemon.plist
```

When installed via Homebrew, `brew services start taskq` handles this instead.

---

# 6. Storage Schema

Database path: `~/.taskq/taskq.db`

Uses hand-rolled migrations via a `_schema_version` table. No ORM — raw `sqlite3` with WAL mode and foreign keys enabled.

## 6.1 Tasks Table

```sql
CREATE TABLE tasks (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'queued',
    priority INTEGER NOT NULL DEFAULT 0,
    scheduling_class TEXT NOT NULL DEFAULT 'batch',
    agent_type TEXT NOT NULL DEFAULT 'claude',

    working_dir TEXT NOT NULL,
    prompt TEXT NOT NULL,
    agent_flags TEXT,                      -- JSON array of CLI flags

    estimated_cost_usd REAL,              -- optional, used for scheduling
    actual_cost_usd REAL,                 -- filled after completion

    earliest_start TEXT,                   -- ISO 8601
    deadline TEXT,                         -- ISO 8601

    attempts INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    last_error TEXT,

    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    started_at TEXT,
    finished_at TEXT
);
```

## 6.2 Task Runs Table

Each execution attempt is recorded with full cost and token metrics from Claude CLI's JSON output.

```sql
CREATE TABLE task_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    started_at TEXT,
    finished_at TEXT,
    exit_code INTEGER,
    cost_usd REAL,                        -- from total_cost_usd (estimated on subscription plans)
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_creation_tokens INTEGER,
    cache_read_tokens INTEGER,
    num_turns INTEGER,
    duration_ms INTEGER,
    session_id TEXT,
    result_subtype TEXT,                   -- success | error_max_turns | error_max_budget_usd | error_during_execution | parse_error
    stdout_path TEXT,                      -- path to log file
    stderr_path TEXT                       -- path to log file
);
```

**Note:** The `quota_snapshots` table from the original spec was dropped. There is no `/usage` command in Claude CLI to snapshot from. Quota is tracked by summing `cost_usd` from `task_runs`.

---

# 7. Task Model

Each task contains:

- `id` (UUID)
- `priority` (int, higher = runs first)
- `scheduling_class` (interactive | batch | latent)
- `agent_type` (claude)
- `working_dir` (absolute path)
- `prompt` (stored inline)
- `agent_flags` (optional, JSON array of extra CLI flags)
- `estimated_cost_usd` (optional, used for scheduling decisions)
- `max_retries` (default 3)
- `earliest_start` (optional, ISO 8601)
- `deadline` (optional, ISO 8601)

---

# 8. Scheduling Model

## 8.1 Eligibility

A task is eligible if:

- `status = queued`
- `earliest_start` is null OR <= current time
- `attempts < max_retries`

## 8.2 Scheduling Classes

**interactive**
- Attempt immediately
- If no quota available, fail or defer based on policy

**batch**
- Run when capacity available

**latent**
- Only consume leftover quota
- Intended for end-of-week quota drain
- Requires `estimated_cost_usd` to be set (tasks without cost estimates are skipped)

## 8.3 Ordering

Execution order:
1. interactive
2. batch
3. latent

Within each class:
1. `priority` descending
2. `created_at` ascending

## 8.4 Capacity Constraint

A task is runnable if:
```
estimated_cost_usd <= remaining_budget_usd
```

If `estimated_cost_usd` is null:
- Allowed in interactive or batch (unknown cost accepted)
- Not allowed in latent (too risky)

If `weekly_budget_usd` is null (uncapped): all tasks are runnable.

## 8.5 Scheduling Strategy

Greedy selection:
1. Iterate ordered eligible tasks
2. Run first task that fits remaining budget
3. Continue until budget exhausted or no eligible tasks

---

# 9. Quota Model

**Unit: US dollars.** Claude CLI reports `total_cost_usd` in its JSON output. On subscription plans, this is a calculated estimate based on token usage and model pricing — not an actual bill. It is the best available proxy for consumption.

Weekly budget defined as: `weekly_budget_usd` (configurable, default: unlimited)

Cost used this week:
```sql
SELECT COALESCE(SUM(cost_usd), 0.0) FROM task_runs WHERE started_at >= <monday_00:00_utc>
```

Remaining:
```
remaining_budget_usd = weekly_budget_usd - cost_used_this_week
```

All metrics are tracked per run for future heuristic tuning:
- `cost_usd` — estimated dollar cost
- `input_tokens`, `output_tokens` — token counts
- `cache_creation_tokens`, `cache_read_tokens` — cache metrics
- `num_turns` — agent turns
- `duration_ms` — wall clock time

---

# 10. Execution Model

Daemon invokes Claude CLI as a subprocess:
```bash
<claude_binary> -p "<prompt>" \
  --output-format json \
  --dangerously-skip-permissions \
  [additional agent_flags...]
```

**Key details:**
- Working directory is set via subprocess `cwd=` parameter (no `--working-dir` flag exists)
- Claude binary path is auto-detected: checks PATH, then `~/.local/bin/claude`, then `/usr/local/bin/claude`. Configurable via `agent.claude_binary`.
- Output is a single JSON blob with `total_cost_usd`, `usage` (token breakdown), `num_turns`, `duration_ms`, `session_id`, `subtype`
- `--output-format stream-json` is NOT used due to a known bug where the final result event may not arrive

Execution requirements:
- subprocess invocation from `working_dir`
- timeout enforcement (`task_timeout` config, default 3600s)
- stdout/stderr capture to log files (`~/.taskq/logs/<task_id>/<run_id>.{stdout,stderr}`)
- exit code capture
- JSON result parsing with graceful fallback for malformed output
- atomic DB update

On completion:
1. Insert into `task_runs` with all metrics
2. Update `tasks.actual_cost_usd`
3. Transition status to `done` or handle failure

---

# 11. Daemon Behavior

Loop interval: configurable (default 30 seconds)

Per loop:
1. Select next eligible task (greedy scheduler)
2. If none, sleep
3. Transition task to `running`, increment `attempts`
4. Create `task_runs` record
5. Execute via subprocess
6. Record results
7. Transition to `done` or handle failure
8. Sleep

Single-threaded execution in v1.

On startup:
- Re-queue any tasks stuck in `running` state (daemon restart recovery)
- Write PID file to `~/.taskq/taskqd.pid`

On shutdown (SIGTERM/SIGINT):
- Clean up PID file
- Close DB connection

---

# 12. Task State Machine

Valid transitions:
```
queued → running → done
queued → running → failed
queued → cancelled
running → failed
running → cancelled
```

No silent transitions.

---

# 13. CLI Interface

### Enqueue
```bash
taskq enqueue \
  --prompt "refactor the auth module" \
  --working-dir ~/projects/myapp \
  --priority 5 \
  --class interactive \
  --estimated-cost 0.50 \
  --agent-flag "--max-turns" --agent-flag "20"
```

Or from a file:
```bash
taskq enqueue --prompt-file prompt.txt --working-dir .
```

Returns:
```
task_id: <uuid>
```

### List
```bash
taskq list
taskq list --status queued
taskq list --class latent
```

### Status
```bash
taskq status <id>       # supports prefix matching
```

Shows task details + all run history with cost/token breakdowns.

### Logs
```bash
taskq logs <id>              # show latest run's stdout
taskq logs <id> --stderr     # show latest run's stderr
taskq logs <id> --run <n>    # show specific run
taskq logs <id> --follow     # tail -f active task log
```

Opens in pager (`less`) by default, prints to stdout if piped.

### Cancel
```bash
taskq cancel <id>
```

### Delete
```bash
taskq delete <id>
```

### Quota
```bash
taskq quota
```
Outputs:
- weekly budget
- cost used this week
- remaining budget

### Daemon Control
```bash
taskq daemon start           # install and start LaunchAgent
taskq daemon stop            # stop and uninstall LaunchAgent
taskq daemon status          # check if daemon is running + PID
```

---

# 14. Configuration

Config file: `~/.taskq/config.yaml`

All values have sensible defaults. Config is optional — the tool works out of the box.

```yaml
# Example config (all fields optional)
daemon:
  poll_interval: 30          # seconds between scheduler loops
  task_timeout: 3600         # max seconds per task execution

quota:
  weekly_budget_usd: null    # null = unlimited; set to cap weekly spend

scheduling:
  default_class: batch
  default_priority: 0
  max_retries: 3

agent:
  default_type: claude
  claude_binary: ""          # auto-detected if empty
```

---

# 15. Failure Handling

On failure:
1. `attempts += 1`
2. Exponential backoff: `2^attempts * 30` seconds
3. `earliest_start` updated to backoff time
4. Task transitions back to `queued`

If `attempts >= max_retries`:
- `status = failed`
- `last_error` populated with error details

No infinite retries.

---

# 16. Data Storage

All data lives locally:

- **Database:** `~/.taskq/taskq.db` (SQLite, WAL mode)
- **Logs:** `~/.taskq/logs/<task_id>/<run_id>.{stdout,stderr}`
- **Config:** `~/.taskq/config.yaml`
- **Daemon PID:** `~/.taskq/taskqd.pid`

---

# 17. Non-Goals (v1)

- Distributed workers
- Multi-machine coordination
- DAG workflows
- Multi-agent orchestration
- Optimal knapsack solver
- Web UI
- Parallel task execution

---

# 18. Stretch Goals

- Multi-agent support (not just Claude)
- Token-aware value optimization
- Parallel execution (schema supports it)
- Task dependency graph
- REST API
- Web dashboard
- Starvation prevention (priority aging)
- Adaptive burn-rate smoothing
- Agent plugin abstraction layer

---

*End of Specification*

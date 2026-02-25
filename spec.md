# TASKQ
## Local Quota-Aware Agent Scheduler
### Comprehensive v1 Specification

---

# 1. Purpose

TaskQ is a local, system-level daemon that schedules and executes CLI-based AI agent tasks (initially Claude Code) while tracking and optimizing quota usage.

It is designed to:

- Persist tasks locally
- Schedule tasks based on priority and scheduling class
- Track token usage accurately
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
Python (entire v1 implemented in Python)

## Core Components
- `sqlite3` (built-in)
- `argparse` or `typer` (CLI)
- `subprocess` (agent invocation)
- `threading` or simple loop
- `datetime`/`time` for scheduling

## Why Python?
- Fast iteration
- Built-in SQLite
- No compilation step
- Easy CLI packaging

Future rewrite in Go is possible but unnecessary for v1.

---

# 5. Installation Model

## 5.1 Python Packaging

### Project Layout

```
taskq/
├── taskq/
│   ├── __init__.py
│   ├── cli.py
│   ├── daemon.py
│   ├── scheduler.py
│   ├── executor.py
│   ├── quota.py
│   └── db.py
└── pyproject.toml
```

### pyproject.toml

```toml
[project]
name = "taskq"
version = "0.1.0"

[project.scripts]
taskq = "taskq.cli:main"
taskqd = "taskq.daemon:main"
```

### Install Globally

```bash
pip install .
```

Provides:
- `taskq` (CLI)
- `taskqd` (daemon)

If installed outside a virtual environment, binaries are globally accessible.

## 5.2 System-Level Service (macOS)

Database location:
```
~/.taskq/taskq.db
```

LaunchAgent Location:
```
~/Library/LaunchAgents/com.taskq.daemon.plist
```

### Example LaunchAgent

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN">
<plist version="1.0">
  <dict>
    <key>Label</key>
    <string>com.taskq.daemon</string>

    <key>ProgramArguments</key>
    <array>
      <string>/usr/local/bin/taskqd</string>
    </array>

    <key>RunAtLoad</key>
    <true/>

    <key>KeepAlive</key>
    <true/>

    <key>StandardOutPath</key>
    <string>/tmp/taskq.log</string>

    <key>StandardErrorPath</key>
    <string>/tmp/taskq.err</string>
  </dict>
</plist>
```

Load:
```bash
launchctl load ~/Library/LaunchAgents/com.taskq.daemon.plist
```

Unload:
```bash
launchctl unload ~/Library/LaunchAgents/com.taskq.daemon.plist
```

## 5.3 Stretch Goal: Homebrew Installation

Target UX:
```bash
brew install taskq
brew services start taskq
```

Requirements:
- Homebrew formula
- Automatic installation of LaunchAgent
- Integration with `brew services`
- Optionally ship as prebuilt binary (via pyinstaller)

---

# 6. Storage Schema

Database path:
```
~/.taskq/taskq.db
```

## 6.1 Tasks Table

```sql
CREATE TABLE tasks (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL,                  -- queued | running | done | failed | cancelled
    priority INTEGER NOT NULL DEFAULT 0,
    scheduling_class TEXT NOT NULL,        -- interactive | batch | latent
    agent_type TEXT NOT NULL,              -- claude

    working_dir TEXT NOT NULL,
    prompt TEXT NOT NULL,
    agent_flags TEXT,                      -- JSON array of CLI flags

    estimated_tokens INTEGER,
    actual_tokens INTEGER,

    earliest_start TIMESTAMP,
    deadline TIMESTAMP,

    attempts INTEGER DEFAULT 0,
    max_retries INTEGER DEFAULT 3,
    last_error TEXT,

    max_concurrent INTEGER DEFAULT 1,     -- futureproofing: concurrency slot limit

    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    started_at TIMESTAMP,
    finished_at TIMESTAMP
);
```

## 6.2 Task Runs Table

```sql
CREATE TABLE task_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    started_at TIMESTAMP,
    finished_at TIMESTAMP,
    exit_code INTEGER,
    tokens_used INTEGER,
    estimated_input_tokens INTEGER,
    estimated_output_tokens INTEGER,
    quota_usage_start REAL,               -- /usage snapshot before run
    quota_usage_end REAL,                 -- /usage snapshot after run
    quota_delta REAL,                     -- derived: end - start
    stdout_path TEXT,                     -- path to log file
    stderr_path TEXT,                     -- path to log file
    FOREIGN KEY (task_id) REFERENCES tasks(id)
);
```

## 6.3 Quota Snapshots Table

```sql
CREATE TABLE quota_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    source TEXT NOT NULL,                 -- 'usage_command' | 'estimated'
    raw_output TEXT,                      -- raw /usage output for debugging
    tokens_used REAL,
    tokens_limit REAL,
    pct_used REAL
);
```

---

# 7. Task Model

Each task contains:

- `id` (UUID)
- `priority` (int)
- `scheduling_class` (interactive | batch | latent)
- `agent_type` (claude)
- `working_dir`
- `prompt` (stored inline)
- `agent_flags` (optional, JSON array)
- `estimated_tokens` (recommended)
- `max_retries`
- `earliest_start` (optional)
- `deadline` (optional)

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

## 8.3 Ordering

Execution order:
1. interactive
2. batch
3. latent

Within each class:
1. `priority` descending
2. `created_at` ascending

## 8.4 Capacity Constraint

Let: `remaining_quota_tokens`

A task is runnable if:
```
estimated_tokens <= remaining_quota_tokens
```

If `estimated_tokens` is null:
- Allow only in interactive or batch
- Not allowed in latent by default

## 8.5 Scheduling Strategy

Greedy selection:
1. Iterate ordered tasks
2. Run first task that fits remaining quota
3. Continue until quota exhausted

Optional enhancement:
- Skip oversized task and try smaller tasks
- Prevent starvation via priority aging (future)

---

# 9. Quota Model

Weekly quota defined as: `weekly_limit_tokens`

Tokens used this week:
```sql
SUM(task_runs.tokens_used WHERE started_at within current week)
```

Remaining:
```
remaining_quota_tokens = weekly_limit_tokens - tokens_used_this_week
```

Estimated tokens used only for scheduling decisions.
Actual tokens recorded post-run.

Quota can be informed by:
- `/usage` command snapshots (preferred, captures real API-level usage)
- Token estimation from input/output sizes (fallback)

---

# 10. Execution Model

Daemon constructs:
```bash
claude --dangerously-skip-permissions \
  -p "<prompt>" \
  --output-format json \
  --max-turns 50
```

Execution requirements:
- subprocess invocation from `working_dir`
- timeout enforcement
- stdout/stderr capture to log files (`~/.taskq/logs/<task_id>/<run_id>.{stdout,stderr}`)
- exit code capture
- token usage extraction (estimated + quota snapshot)
- atomic DB update

On completion:
1. Insert into `task_runs`
2. Update `tasks.actual_tokens`
3. Transition status
4. Capture `/usage` snapshot

---

# 11. Daemon Behavior

Loop interval: 30–60 seconds (configurable)

Per loop:
1. Compute remaining quota
2. Fetch eligible tasks
3. Order by scheduling policy
4. Select runnable task
5. Execute one task
6. Record results
7. Sleep

Single-threaded execution in v1. Schema supports `max_concurrent` for future parallel execution.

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

On daemon restart:
- Running tasks older than threshold marked failed or re-queued (configurable).

---

# 13. CLI Interface

### Enqueue
```bash
taskq enqueue \
  --priority 5 \
  --class latent \
  --agent claude \
  --estimated-tokens 200000 \
  --working-dir ./8k-scanner \
  --prompt-file prompt.txt \
  --agent-flag "--dangerously-skip-permissions"
```
Returns:
```
task_id: <uuid>
```

### List
```bash
taskq list
```

### Status
```bash
taskq status <id>
```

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
- weekly limit
- tokens used
- tokens remaining
- last `/usage` snapshot time

### Daemon Control
```bash
taskq daemon start           # start daemon (or install LaunchAgent)
taskq daemon stop            # stop daemon
taskq daemon status          # check if daemon is running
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
  weekly_limit_tokens: null  # null = infer from /usage; set to override

scheduling:
  default_class: batch
  default_priority: 0
  max_retries: 3

agent:
  default_type: claude
  claude_binary: claude      # path to claude CLI
```

---

# 15. Failure Handling

On failure:
1. `attempts += 1`
2. Exponential backoff
3. `earliest_start` updated

If `attempts >= max_retries`:
- `status = failed`

No infinite retries.

---

# 16. Non-Goals (v1)

- Distributed workers
- Multi-machine coordination
- DAG workflows
- Multi-agent orchestration
- Optimal knapsack solver
- Web UI
- Parallel task execution (schema supports it, v1 doesn't implement it)

---

# 17. Stretch Goals

- Homebrew installation
- Multi-agent support
- Token-aware value optimization
- Parallel execution
- Task dependency graph
- REST API
- Web dashboard
- Starvation prevention
- Adaptive burn-rate smoothing
- Agent plugin abstraction layer

---

*End of Specification*

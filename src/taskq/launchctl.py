import os
import shutil
import subprocess
from pathlib import Path

PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / "com.taskq.daemon.plist"
LABEL = "com.taskq.daemon"

PLIST_TEMPLATE = """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{label}</string>
    <key>ProgramArguments</key>
    <array>
        <string>{taskqd_path}</string>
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
"""


def install() -> None:
    """Write plist and load the LaunchAgent."""
    taskqd = shutil.which("taskqd")
    if not taskqd:
        raise RuntimeError(
            "taskqd not found in PATH. Install taskq first: pip install ."
        )
    PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    PLIST_PATH.write_text(
        PLIST_TEMPLATE.format(label=LABEL, taskqd_path=taskqd)
    )
    subprocess.run(["launchctl", "load", str(PLIST_PATH)], check=True)


def uninstall() -> None:
    """Unload and remove the LaunchAgent."""
    subprocess.run(["launchctl", "unload", str(PLIST_PATH)], capture_output=True)
    PLIST_PATH.unlink(missing_ok=True)


def is_running() -> bool:
    """Check if the daemon is loaded in launchctl."""
    result = subprocess.run(
        ["launchctl", "list", LABEL], capture_output=True, text=True
    )
    return result.returncode == 0


def get_pid() -> int | None:
    """Get the daemon PID from the PID file."""
    from taskq.config import TASKQ_HOME

    pid_file = TASKQ_HOME / "taskqd.pid"
    if not pid_file.exists():
        return None
    try:
        pid = int(pid_file.read_text().strip())
        # Check if process is actually running
        os.kill(pid, 0)
        return pid
    except (ValueError, ProcessLookupError, PermissionError):
        return None

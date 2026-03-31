#!/usr/bin/env python3
"""
Codex Rotator — Automatic account rotation for OpenAI Codex Desktop App.

Monitors the Codex SQLite logs for rate limit errors and automatically
swaps auth.json to the next available account, then restarts the app.

Usage:
    codex-rotator save <name>         Save current logged-in account
    codex-rotator list                Show all accounts and their status
    codex-rotator switch <name>       Manually switch to a specific account
    codex-rotator next                Switch to the next available account
    codex-rotator reset [name|--all]  Mark account(s) as available
    codex-rotator daemon              Run background watcher (auto-switch on rate limit)
    codex-rotator status              Show which account is currently active
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# --- Paths ---
CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
CODEX_AUTH = CODEX_HOME / "auth.json"
CODEX_LOGS_DB = CODEX_HOME / "logs_1.sqlite"

ROTATOR_HOME = Path.home() / ".codex-rotator"
ACCOUNTS_DIR = ROTATOR_HOME / "accounts"
STATE_FILE = ROTATOR_HOME / "state.json"
DAEMON_PID_FILE = ROTATOR_HOME / "daemon.pid"
DAEMON_LOG_FILE = ROTATOR_HOME / "daemon.log"

# Rate limit detection.
# Real Codex rate limit logs look like:
#   INFO  | Turn error: You've hit your usage limit. Upgrade to Plus ...
#   TRACE | {"type":"error","error":{"type":"usage_limit_reached","resets_at":1775179303,...},"status_code":429,...}
RATE_LIMIT_PATTERNS = [
    r"You.ve hit your usage limit",
    r"usage_limit_reached", 
]
RATE_LIMIT_REGEX = re.compile("|".join(RATE_LIMIT_PATTERNS))

POLL_INTERVAL_SECONDS = 5
CODEX_APP_NAME = "Codex"


def ensure_dirs():
    ROTATOR_HOME.mkdir(parents=True, exist_ok=True)
    ACCOUNTS_DIR.mkdir(parents=True, exist_ok=True)


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"active_account": None, "accounts": {}}


def save_state(state: dict):
    STATE_FILE.write_text(json.dumps(state, indent=2, default=str))


def get_account_id_from_auth(auth_path: Path) -> str | None:
    try:
        data = json.loads(auth_path.read_text())
        tokens = data.get("tokens", {})
        if isinstance(tokens, dict):
            return tokens.get("account_id")
    except Exception:
        pass
    return None


# --- Commands ---


def cmd_save(name: str):
    """Save the currently logged-in Codex account under a name."""
    ensure_dirs()

    if not CODEX_AUTH.exists():
        print(f"Error: No auth.json found at {CODEX_AUTH}")
        print("Log into Codex first, then run this command.")
        sys.exit(1)

    account_dir = ACCOUNTS_DIR / name
    account_dir.mkdir(parents=True, exist_ok=True)

    dest = account_dir / "auth.json"
    shutil.copy2(CODEX_AUTH, dest)
    os.chmod(dest, 0o600)

    account_id = get_account_id_from_auth(dest)

    state = load_state()
    state["accounts"][name] = {
        "status": "available",
        "account_id": account_id,
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "cooldown_until": None,
        "last_activated": None,
    }

    # If no active account yet, mark this one
    if state["active_account"] is None:
        state["active_account"] = name

    save_state(state)
    print(f"Saved account '{name}' (account_id: {account_id or 'unknown'})")


def cmd_list():
    """List all saved accounts and their status."""
    state = load_state()
    accounts = state.get("accounts", {})

    if not accounts:
        print("No accounts saved yet. Use: codex-rotator save <name>")
        return

    now = datetime.now(timezone.utc)
    active = state.get("active_account")

    print(f"\n{'Name':<20} {'Status':<15} {'Active':<8} {'Cooldown Remaining':<25}")
    print("-" * 68)

    for name, info in accounts.items():
        status = info.get("status", "unknown")
        is_active = "*" if name == active else ""
        cooldown = ""

        if info.get("cooldown_until"):
            try:
                cd = datetime.fromisoformat(info["cooldown_until"])
                if cd > now:
                    remaining = cd - now
                    hours = int(remaining.total_seconds() // 3600)
                    minutes = int((remaining.total_seconds() % 3600) // 60)
                    cooldown = f"{hours}h {minutes}m"
                    status = "exhausted"
                else:
                    status = "available"
            except Exception:
                pass

        print(f"{name:<20} {status:<15} {is_active:<8} {cooldown:<25}")

    print()


def _do_switch(name: str, state: dict, restart_app: bool = True) -> bool:
    """Internal: swap auth.json and optionally restart Codex. Returns True on success."""
    account_dir = ACCOUNTS_DIR / name
    src_auth = account_dir / "auth.json"

    if not src_auth.exists():
        print(f"Error: No auth.json found for account '{name}'")
        return False

    # Backup current auth if it belongs to a known account
    current_active = state.get("active_account")
    if current_active and current_active != name:
        current_dir = ACCOUNTS_DIR / current_active
        current_dir.mkdir(parents=True, exist_ok=True)
        if CODEX_AUTH.exists():
            shutil.copy2(CODEX_AUTH, current_dir / "auth.json")

    # Swap in the new auth
    shutil.copy2(src_auth, CODEX_AUTH)
    os.chmod(CODEX_AUTH, 0o600)

    # Update state
    state["active_account"] = name
    if name in state["accounts"]:
        state["accounts"][name]["status"] = "available"
        state["accounts"][name]["last_activated"] = datetime.now(timezone.utc).isoformat()
    save_state(state)

    if restart_app:
        restart_codex_app()

    return True


def cmd_switch(name: str):
    """Manually switch to a specific account."""
    state = load_state()
    if name not in state.get("accounts", {}):
        print(f"Error: Account '{name}' not found. Use 'codex-rotator list' to see accounts.")
        sys.exit(1)

    if state.get("active_account") == name:
        print(f"Account '{name}' is already active.")
        return

    if _do_switch(name, state):
        print(f"Switched to account '{name}'. Codex app is restarting...")


def cmd_next():
    """Switch to the next available account (round-robin)."""
    state = load_state()
    accounts = state.get("accounts", {})
    if not accounts:
        print("No accounts saved. Use: codex-rotator save <name>")
        sys.exit(1)

    now = datetime.now(timezone.utc)
    current = state.get("active_account")
    names = list(accounts.keys())

    # Refresh cooldowns
    for n, info in accounts.items():
        if info.get("cooldown_until"):
            try:
                cd = datetime.fromisoformat(info["cooldown_until"])
                if cd <= now:
                    info["status"] = "available"
                    info["cooldown_until"] = None
            except Exception:
                pass

    # Find next available account after current
    start_idx = (names.index(current) + 1) if current in names else 0
    for i in range(len(names)):
        candidate = names[(start_idx + i) % len(names)]
        if accounts[candidate].get("status") == "available" and candidate != current:
            if _do_switch(candidate, state):
                print(f"Switched to account '{candidate}'. Codex app is restarting...")
            return

    print("No available accounts to switch to. All accounts are exhausted.")
    cmd_list()


def cmd_reset(name: str | None, reset_all: bool = False):
    """Mark account(s) as available again."""
    state = load_state()

    if reset_all:
        for info in state.get("accounts", {}).values():
            info["status"] = "available"
            info["cooldown_until"] = None
        save_state(state)
        print("All accounts marked as available.")
        return

    if not name:
        print("Usage: codex-rotator reset <name> or codex-rotator reset --all")
        return

    if name not in state.get("accounts", {}):
        print(f"Error: Account '{name}' not found.")
        sys.exit(1)

    state["accounts"][name]["status"] = "available"
    state["accounts"][name]["cooldown_until"] = None
    save_state(state)
    print(f"Account '{name}' marked as available.")


def cmd_status():
    """Show which account is currently active."""
    state = load_state()
    active = state.get("active_account")
    if active:
        print(f"Active account: {active}")
    else:
        print("No active account. Use: codex-rotator save <name>")


def _is_codex_running() -> bool:
    """Check if the Codex desktop app process is running."""
    result = subprocess.run(
        ["pgrep", "-f", "Codex.app"],
        capture_output=True,
    )
    return result.returncode == 0


def restart_codex_app():
    """Quit and relaunch the Codex desktop app, waiting for full shutdown."""
    try:
        # Quit Codex gracefully
        subprocess.run(
            ["osascript", "-e", f'tell application "{CODEX_APP_NAME}" to quit'],
            capture_output=True,
            timeout=5,
        )

        # Wait for the process to fully exit (up to 10 seconds)
        for _ in range(20):
            if not _is_codex_running():
                break
            time.sleep(0.5)

        # If still running, force kill
        if _is_codex_running():
            subprocess.run(["pkill", "-f", "Codex.app"], capture_output=True)
            time.sleep(2)

        # Relaunch with retries
        for attempt in range(3):
            subprocess.run(
                ["open", "-a", CODEX_APP_NAME],
                capture_output=True,
                timeout=5,
            )
            time.sleep(2)
            if _is_codex_running():
                return
        print("Warning: Codex may not have restarted. Please open it manually.")
    except Exception as e:
        print(f"Warning: Could not restart Codex app: {e}")
        print("Please restart Codex manually.")


def send_notification(title: str, message: str):
    """Send a macOS notification."""
    try:
        subprocess.run(
            [
                "osascript",
                "-e",
                f'display notification "{message}" with title "{title}"',
            ],
            capture_output=True,
            timeout=5,
        )
    except Exception:
        pass


def parse_cooldown_from_message(message: str) -> datetime | None:
    """Parse cooldown time from a rate limit log message.

    Tries multiple strategies:
    1. JSON payload with "resets_at" unix timestamp (most accurate)
    2. JSON payload with "resets_in_seconds"
    3. Human-readable date like "try again at Apr 3rd, 2026 4:21 AM"
    """
    from datetime import timedelta

    # Strategy 1: resets_at unix timestamp from JSON payload
    match = re.search(r'"resets_at"\s*:\s*(\d{10,})', message)
    if match:
        ts = int(match.group(1))
        return datetime.fromtimestamp(ts, tz=timezone.utc)

    # Strategy 2: resets_in_seconds from JSON payload
    match = re.search(r'"resets_in_seconds"\s*:\s*(\d+)', message)
    if match:
        seconds = int(match.group(1))
        return datetime.now(timezone.utc) + timedelta(seconds=seconds)

    # Strategy 3: "try again at Apr 3rd, 2026 4:21 AM" (strip ordinal suffixes)
    match = re.search(
        r"try again at\s+(.+?)\.?\s*$",
        message,
        re.IGNORECASE,
    )
    if match:
        date_str = match.group(1)
        # Remove ordinal suffixes: 3rd -> 3, 1st -> 1, 2nd -> 2, 4th -> 4
        date_str = re.sub(r"(\d+)(st|nd|rd|th)", r"\1", date_str)
        for fmt in ["%b %d, %Y %I:%M %p", "%B %d, %Y %I:%M %p", "%b %d, %Y %I %p"]:
            try:
                return datetime.strptime(date_str, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue

    return None


def get_last_log_id() -> int:
    """Get the most recent log ID from the Codex database."""
    if not CODEX_LOGS_DB.exists():
        return 0
    try:
        conn = sqlite3.connect(f"file:{CODEX_LOGS_DB}?mode=ro", uri=True)
        cursor = conn.execute("SELECT MAX(id) FROM logs")
        result = cursor.fetchone()
        conn.close()
        return result[0] or 0
    except Exception:
        return 0


def check_for_rate_limit(since_id: int) -> tuple[bool, str, int]:
    """
    Check Codex logs for rate limit errors since the given log ID.
    Returns (detected, message, new_last_id).
    """
    if not CODEX_LOGS_DB.exists():
        return False, "", since_id

    try:
        conn = sqlite3.connect(f"file:{CODEX_LOGS_DB}?mode=ro", uri=True)
        # Pre-filter in SQL for performance: only rows that contain our markers
        cursor = conn.execute(
            """
            SELECT id, feedback_log_body FROM logs
            WHERE id > ?
              AND (feedback_log_body LIKE '%hit your usage limit%'
                   OR feedback_log_body LIKE '%usage_limit_reached%')
            ORDER BY id ASC
            LIMIT 1
            """,
            (since_id,),
        )

        # Also grab the max id so we don't re-scan clean rows
        max_cursor = conn.execute("SELECT MAX(id) FROM logs")
        max_id = max_cursor.fetchone()[0] or since_id

        row = cursor.fetchone()
        if row:
            _, body = row
            # Also grab the TRACE-level JSON log nearby (has resets_at timestamp)
            # It's usually a few rows before/after the INFO log
            json_cursor = conn.execute(
                """
                SELECT feedback_log_body FROM logs
                WHERE id > ? AND id <= ?
                  AND feedback_log_body LIKE '%resets_at%'
                LIMIT 1
                """,
                (since_id, max_id),
            )
            json_row = json_cursor.fetchone()
            if json_row and json_row[0]:
                body = body + "\n" + json_row[0]
            conn.close()
            return True, body, max_id

        conn.close()
        return False, "", max_id
    except Exception as e:
        return False, str(e), since_id


def daemon_log(msg: str):
    """Write a line to the daemon log file."""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}\n"
    with open(DAEMON_LOG_FILE, "a") as f:
        f.write(line)
    print(line, end="")


def cmd_daemon():
    """Run the background watcher daemon."""
    ensure_dirs()
    state = load_state()

    if not state.get("accounts"):
        print("No accounts saved. Use: codex-rotator save <name>")
        sys.exit(1)

    if len(state["accounts"]) < 2:
        print("Need at least 2 accounts for rotation. Use: codex-rotator save <name>")
        sys.exit(1)

    # Write PID file
    DAEMON_PID_FILE.write_text(str(os.getpid()))

    def cleanup(signum=None, frame=None):
        daemon_log("Daemon stopping.")
        DAEMON_PID_FILE.unlink(missing_ok=True)
        sys.exit(0)

    signal.signal(signal.SIGTERM, cleanup)
    signal.signal(signal.SIGINT, cleanup)

    daemon_log(f"Daemon started (PID {os.getpid()}). Monitoring Codex logs...")
    daemon_log(f"Watching: {CODEX_LOGS_DB}")
    daemon_log(f"Accounts: {', '.join(state['accounts'].keys())}")
    daemon_log(f"Active: {state.get('active_account', 'none')}")
    daemon_log(f"Poll interval: {POLL_INTERVAL_SECONDS}s")

    last_log_id = get_last_log_id()
    daemon_log(f"Starting from log ID: {last_log_id}")

    send_notification("Codex Rotator", "Daemon started. Monitoring for rate limits...")

    while True:
        try:
            detected, message, last_log_id = check_for_rate_limit(last_log_id)

            if detected:
                state = load_state()
                current = state.get("active_account")
                daemon_log(f"Rate limit detected on account '{current}'!")
                daemon_log(f"Log message: {message[:200]}")

                # Mark current account as exhausted
                if current and current in state["accounts"]:
                    state["accounts"][current]["status"] = "exhausted"
                    cooldown = parse_cooldown_from_message(message)
                    if cooldown:
                        state["accounts"][current]["cooldown_until"] = cooldown.isoformat()
                        daemon_log(f"Cooldown until: {cooldown.isoformat()}")
                    else:
                        # Default: 24 hours cooldown if we can't parse the message
                        from datetime import timedelta
                        default_cd = datetime.now(timezone.utc) + timedelta(hours=24)
                        state["accounts"][current]["cooldown_until"] = default_cd.isoformat()
                        daemon_log("Could not parse cooldown. Defaulting to 24h.")

                    save_state(state)

                # Find next available account
                now = datetime.now(timezone.utc)
                names = list(state["accounts"].keys())
                switched = False

                for name in names:
                    if name == current:
                        continue
                    info = state["accounts"][name]
                    # Check if cooldown expired
                    if info.get("cooldown_until"):
                        try:
                            cd = datetime.fromisoformat(info["cooldown_until"])
                            if cd <= now:
                                info["status"] = "available"
                                info["cooldown_until"] = None
                        except Exception:
                            pass

                    if info.get("status") == "available":
                        daemon_log(f"Switching to account '{name}'...")
                        if _do_switch(name, state, restart_app=True):
                            daemon_log(f"Switched to '{name}'. Codex restarting.")
                            send_notification(
                                "Codex Rotator",
                                f"Rate limit hit. Switched to account '{name}'.",
                            )
                            switched = True
                            # Wait a bit for app to restart before resuming monitoring
                            time.sleep(10)
                            last_log_id = get_last_log_id()
                            break

                if not switched:
                    daemon_log("All accounts exhausted! No available accounts to switch to.")
                    send_notification(
                        "Codex Rotator",
                        "All accounts exhausted! No available accounts.",
                    )

            # Refresh cooldowns periodically
            state = load_state()
            now = datetime.now(timezone.utc)
            for name, info in state.get("accounts", {}).items():
                if info.get("cooldown_until"):
                    try:
                        cd = datetime.fromisoformat(info["cooldown_until"])
                        if cd <= now and info.get("status") == "exhausted":
                            info["status"] = "available"
                            info["cooldown_until"] = None
                            daemon_log(f"Account '{name}' cooldown expired. Now available.")
                            save_state(state)
                    except Exception:
                        pass

        except Exception as e:
            daemon_log(f"Error in daemon loop: {e}")

        time.sleep(POLL_INTERVAL_SECONDS)


def main():
    parser = argparse.ArgumentParser(
        description="Codex Rotator — Automatic account rotation for Codex Desktop App",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    subparsers = parser.add_subparsers(dest="command", help="Command to run")

    # save
    p_save = subparsers.add_parser("save", help="Save current logged-in account")
    p_save.add_argument("name", help="Name for this account (e.g., 'personal', 'work')")

    # list
    subparsers.add_parser("list", help="Show all accounts and status")

    # switch
    p_switch = subparsers.add_parser("switch", help="Switch to a specific account")
    p_switch.add_argument("name", help="Account name to switch to")

    # next
    subparsers.add_parser("next", help="Switch to next available account")

    # reset
    p_reset = subparsers.add_parser("reset", help="Mark account(s) as available")
    p_reset.add_argument("name", nargs="?", help="Account name to reset")
    p_reset.add_argument("--all", action="store_true", help="Reset all accounts")

    # status
    subparsers.add_parser("status", help="Show current active account")

    # daemon
    subparsers.add_parser("daemon", help="Run background watcher for auto-rotation")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(1)

    if args.command == "save":
        cmd_save(args.name)
    elif args.command == "list":
        cmd_list()
    elif args.command == "switch":
        cmd_switch(args.name)
    elif args.command == "next":
        cmd_next()
    elif args.command == "reset":
        cmd_reset(args.name, args.all)
    elif args.command == "status":
        cmd_status()
    elif args.command == "daemon":
        cmd_daemon()


if __name__ == "__main__":
    main()

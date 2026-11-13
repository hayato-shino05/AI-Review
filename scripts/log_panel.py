#!/usr/bin/env python3
import json
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path

CANDIDATES = [
    Path("/opt/AI-Review/pr-agent.log"),
    Path("/opt/devbox/opt/AI-Review/pr-agent.log"),
]
LOG_FILE = None
for c in CANDIDATES:
    if c.exists():
        LOG_FILE = str(c)
        break
if not LOG_FILE:
    LOG_FILE = "/opt/AI-Review/pr-agent.log"

COLORS = {
    "ERROR": "\033[0;31m",
    "CRITICAL": "\033[0;31m",
    "WARNING": "\033[1;33m",
    "INFO": "\033[0;32m",
    "DEBUG": "\033[0;34m",
    "RESET": "\033[0m",
    "TIMESTAMP": "\033[0;36m",
}


def parse_line(line: str):
    line = line.rstrip("\n")
    # Try structured format: TIMESTAMP | LEVEL | MODULE:LINE - MESSAGE
    m = re.match(
        r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}) \| (DEBUG|INFO|WARNING|ERROR|CRITICAL) \| (.+)$",
        line,
    )
    if m:
        return m.group(1), m.group(2), m.group(3)

    # Try JSON format from loguru
    try:
        data = json.loads(line)
        if isinstance(data, dict) and "record" in data:
            rec = data["record"]
            level = rec.get("level", {}).get("name", "INFO")
            msg = rec.get("message", "")
            file_info = rec.get("file", {}).get("name", "")
            line_no = rec.get("line", "")
            loc = f"{file_info}:{line_no}" if file_info else ""
            full_msg = f"{loc} - {msg}" if loc else msg
            ts = rec.get("time", {}).get("repr", datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:23])
            # Trim timezone suffix if present
            if "+" in ts:
                ts = ts.split("+")[0]
            return ts, level, full_msg
        elif isinstance(data, dict) and "text" in data:
            return None, None, data["text"].rstrip("\n")
    except Exception:
        pass

    return None, None, line


def main():
    print(f"{COLORS['TIMESTAMP']}{'='*88}{COLORS['RESET']}")
    print(f"{COLORS['TIMESTAMP']} 🛰️  AI-REVIEW LIVE LOG STREAM — HERDR PANEL (TAB 2){COLORS['RESET']}")
    print(f"{COLORS['TIMESTAMP']} Target: {LOG_FILE}{COLORS['RESET']}")
    print(f"{COLORS['TIMESTAMP']}{'='*88}{COLORS['RESET']}\n")

    cmd = ["tail", "-n", "100", "-f", LOG_FILE]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    try:
        if proc.stdout is not None:
            for raw_line in proc.stdout:
                ts, level, msg = parse_line(raw_line)
                if ts and level:
                    color = COLORS.get(str(level), COLORS["RESET"])
                    print(
                        f"{COLORS['TIMESTAMP']}{ts}{COLORS['RESET']} | "
                        f"{color}{level:<8}{COLORS['RESET']} | "
                        f"{msg}"
                    )
                else:
                    if raw_line.strip():
                        print(f"  {raw_line.rstrip()}")
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()


if __name__ == "__main__":
    main()

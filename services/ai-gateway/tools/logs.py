#!/usr/bin/env python3
"""What the gateway noted about its calls. Reads only; changes nothing.

    make logs                     what went wrong in the last day
    make logs SINCE=7d            in the last seven days (h for hours, 30d at most)
    make logs ALL=1               the good calls too
    make logs ID=gw_<32 letters>  everything about one request

Lines come from two places. Azure's saved logs go back 30 days, but take a few
minutes to arrive. The running container has the newest ones at once.

Only the fields in SHOWN are printed, so the output is safe to give to someone,
or to an assistant. What the reasons mean: docs/LOGS.md.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SETTINGS = Path(__file__).resolve().parent.parent / ".env.deploy"
NEEDED = ("AZURE_SUBSCRIPTION", "RESOURCE_GROUP", "APP_NAME")
QUERY_API = "https://api.loganalytics.io"
MOST = 1000

SHOWN = (
    "app", "app_version", "feature", "step", "reason", "which", "outcome", "status",
    "error", "missing", "invalid", "model", "stop_reason", "input_tokens", "output_tokens",
    "cost_micros", "first_event_ms", "total_ms", "request_id", "lab_request_id",
)  # fmt: skip


class Stop(Exception):
    pass


def settings() -> dict[str, str]:
    if not SETTINGS.exists():
        raise Stop("No .env.deploy here. Copy .env.deploy.example to .env.deploy and fill it in.")
    words = shlex.split(SETTINGS.read_text(), comments=True)
    found = dict(word.split("=", 1) for word in words if "=" in word)
    for name in NEEDED:
        # These end up inside a query, so only the letters Azure allows in names.
        if not re.fullmatch(r"[\w.()-]+", found.get(name, "")):
            raise Stop(f"{name} is missing or odd in .env.deploy.")
    return found


def azure(*args: str) -> str:
    done = subprocess.run(["az", *args, "--only-show-errors"], capture_output=True, text=True)
    if done.returncode:
        lines = [line for line in done.stderr.splitlines() if "ERROR" in line]
        raise Stop((lines or ["The Azure CLI failed. Run: az login"])[0])
    return done.stdout


def when(text: str) -> datetime:
    """Azure writes up to seven decimals, which older Pythons do not read."""
    whole = re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", text)
    if whole is None:
        raise ValueError(text)
    return datetime.fromisoformat(whole.group()).replace(tzinfo=timezone.utc)


def saved(found: dict[str, str], since: str, request_id: str | None) -> list[tuple[datetime, str]] | None:
    """None when the environment does not keep its logs."""
    app = ["--name", found["APP_NAME"], "--resource-group", found["RESOURCE_GROUP"]]
    account = ["--subscription", found["AZURE_SUBSCRIPTION"]]
    home = azure("containerapp", "show", *app, *account, "--query", "properties.environmentId", "-o", "tsv").strip()
    where = "properties.appLogsConfiguration.logAnalyticsConfiguration.customerId"
    workspace = azure("containerapp", "env", "show", "--ids", home, "--query", where, "-o", "tsv").strip()
    if not workspace:
        return None
    # The table appears with the first line saved, so an empty one stands in until then.
    query = (
        "union isfuzzy=true ContainerAppConsoleLogs_CL, "
        "(datatable(TimeGenerated:datetime, ContainerAppName_s:string, Log_s:string)[])"
        f" | where TimeGenerated > ago({since}) and ContainerAppName_s == '{found['APP_NAME']}'"
        " | where Log_s startswith '{'"
        + (f" and Log_s contains '{request_id}'" if request_id else "")
        + f" | top {MOST} by TimeGenerated desc | project TimeGenerated, Log_s"
    )
    answer = azure(
        "rest", "--method", "post", "--resource", QUERY_API,
        "--url", f"{QUERY_API}/v1/workspaces/{workspace}/query",
        "--body", json.dumps({"query": query}),
    )  # fmt: skip
    rows = json.loads(answer)["tables"][0]["rows"]
    if len(rows) == MOST:
        print(f"Only the newest {MOST} saved lines were read. Ask for a shorter time.", file=sys.stderr)
    return [(when(time), line) for time, line in rows]


def running(found: dict[str, str]) -> list[tuple[datetime, str]]:
    """The newest lines of the container. None are there while it sleeps."""
    try:
        text = azure(
            "containerapp", "logs", "show", "--name", found["APP_NAME"],
            "--resource-group", found["RESOURCE_GROUP"], "--subscription", found["AZURE_SUBSCRIPTION"],
            "--type", "console", "--tail", "300",
        )  # fmt: skip
    except Stop as stop:
        print(f"The running container could not be read: {stop}", file=sys.stderr)
        return []
    lines = []
    for raw in text.splitlines():
        try:
            row = json.loads(raw)
            lines.append((when(row["TimeStamp"]), row["Log"]))
        except (ValueError, KeyError, TypeError):
            continue
    return lines


def events(lines: list[tuple[datetime, str]]) -> list[tuple[datetime, dict]]:
    """Our own lines, oldest first, each once although both places may have it."""
    kept: dict[str, tuple[datetime, dict]] = {}
    for time, line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and isinstance(event.get("event"), str):
            # Without a request ID, equal lines may be different events.
            key = line if "request_id" in event else f"{time:%Y%m%d%H%M} {line}"
            kept.setdefault(key, (time, event))
    return sorted(kept.values(), key=lambda pair: pair[0])


def fine(event: dict) -> bool:
    return event["event"] == "registered" or (event["event"] == "call" and event.get("outcome") == "ok")


def show(time: datetime, event: dict) -> str:
    facts = [f"{name}={event[name]}" for name in SHOWN if event.get(name) not in (None, "", [])]
    return f"{time.astimezone():%Y-%m-%d %H:%M:%S}  {event['event']:<14} {' '.join(facts)}"


def main() -> int:
    ask = argparse.ArgumentParser(description="What the gateway noted about its calls.")
    ask.add_argument("--id", default="")
    ask.add_argument("--since", default="")
    ask.add_argument("--all", action="store_true")
    asked = ask.parse_args()
    if asked.id and not re.fullmatch(r"gw_[0-9a-f]{32}", asked.id):
        raise Stop("ID must be a whole request ID: gw_ and 32 letters and numbers.")
    since = asked.since or ("30d" if asked.id else "1d")
    length = re.fullmatch(r"([1-9]\d{0,2})([hd])", since)
    if length is None or int(length[1]) > (720 if length[2] == "h" else 30):
        raise Stop("SINCE must look like 6h or 7d, and be 30 days at most.")
    span = timedelta(hours=int(length[1]) * (1 if length[2] == "h" else 24))

    found = settings()
    kept = saved(found, since, asked.id or None)
    if kept is None:
        print("Logs are not saved yet, so this is only what the running container has.", file=sys.stderr)
    start = datetime.now(timezone.utc) - span
    newest = [(time, line) for time, line in running(found) if time >= start]
    every = events((kept or []) + newest)
    chosen = [
        (time, event) for time, event in every
        if (event.get("request_id") == asked.id if asked.id else asked.all or not fine(event))
    ]  # fmt: skip
    for time, event in chosen:
        print(show(time, event))
    if not chosen:
        what = f"Nothing about {asked.id}" if asked.id else ("No calls" if asked.all else "No problems")
        print(f"{what} in the last {since}. New lines can take a few minutes to arrive.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Stop as stop:
        print(f"Error: {stop}", file=sys.stderr)
        sys.exit(1)

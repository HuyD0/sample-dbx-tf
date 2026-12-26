#!/usr/bin/env -S uv run -q --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["duckdb==2.0.1"]
# ///
"""Copy the AI traces from Databricks to this Mac, and query the copy for nothing.

    make sync                      copy now
    make query                     which tables there are, and how old the copy is
    make query SQL="from calls"    any DuckDB SQL
    make sync-weekly               copy every Sunday at 10:00
    make sync-weekly OFF=1         stop doing that

The copy reads the tables' files directly, so no SQL warehouse is started.
How it is set up: docs/TRACES.md.
"""

from __future__ import annotations

import configparser
import json
import os
import plistlib
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import duckdb

PROFILE = "platform-dev"
CATALOG = "platform_dev"
SCHEMAS = ("ai_gateway_traces", "drill_traces")
DATABRICKS = "2ff814a6-3304-4ab8-85cb-cd0e6f879c1d"  # Azure's own ID for Databricks, the same for everyone

HOME = Path(os.environ.get("TRACES_HOME") or Path.home() / "Databricks traces")
COPY = HOME / "traces.duckdb"
LABEL = "com.cloud-foundations.traces"
JOB = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"

# One row for each call to a model, from the gateway's own notes (services/ai-gateway/service/traces.py).
CALLS = """
create view calls as
select time, attributes['gw.app']::varchar as app, attributes['gw.feature']::varchar as feature,
  attributes['gw.model']::varchar as model, attributes['gw.outcome']::varchar as outcome,
  attributes['gw.input_tokens']::bigint as input_tokens,
  attributes['gw.output_tokens']::bigint as output_tokens,
  attributes['gw.cost_micros']::bigint / 1e6 as usd,
  attributes['gw.total_ms']::bigint as total_ms, attributes['gw.request_id']::varchar as request_id
from ({spans}) where name = 'gateway.call' order by time
"""


LIST = "select schema_name as schema, table_name as table, estimated_size as rows from duckdb_tables() order by all"


class Stop(Exception):
    pass


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def host() -> str:
    path = Path(os.environ.get("DATABRICKS_CONFIG_FILE") or Path.home() / ".databrickscfg")
    settings = configparser.ConfigParser(interpolation=None)
    settings.read(path)
    if not settings.has_option(PROFILE, "host"):
        raise Stop(f"No {PROFILE} profile with a host in {path}.")
    return settings.get(PROFILE, "host").rstrip("/")


def token() -> str:
    done = subprocess.run(
        ["az", "account", "get-access-token", "--resource", DATABRICKS, "--query", "accessToken", "-o", "tsv"],
        capture_output=True, text=True,
    )  # fmt: skip
    if done.returncode or not done.stdout.strip():
        raise Stop("Not signed in to Azure. Run: az login")
    return done.stdout.strip()


def ask(address: str, key: str, path: str, **values: str) -> dict:
    url = f"{address}/api/2.1/unity-catalog/{path}?{urllib.parse.urlencode(values)}"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        raise Stop(f"Databricks answered {error.code} for {path} {' '.join(values.values())}.") from None
    except OSError as error:
        raise Stop(f"Databricks could not be reached: {error}") from None


def tables(address: str, key: str) -> list[tuple[str, str]]:
    """The real tables. The views need a warehouse, and hold nothing the tables do not."""
    if not ask(address, key, "metastore_summary").get("external_access_enabled"):
        raise Stop("External data access is off for the metastore. See docs/TRACES.md, Setting it up.")
    found, page = [], ""
    for schema in SCHEMAS:
        while True:
            answer = ask(address, key, "tables", catalog_name=CATALOG, schema_name=schema, page_token=page)
            found += [(schema, t["name"]) for t in answer.get("tables", []) if t["table_type"] == "MANAGED"]
            page = answer.get("next_page_token") or ""
            if not page:
                break
    if not found:
        raise Stop("Databricks listed no trace tables.")
    return found


def connect(address: str, key: str) -> duckdb.DuckDBPyConnection:
    db = duckdb.connect()
    db.execute("install unity_catalog; load unity_catalog; install azure; load azure")
    db.execute(f"create secret (type unity_catalog, token {text(key)}, endpoint {text(address)})")
    db.execute(f"attach '{CATALOG}' as source (type unity_catalog, read_only)")
    return db


def copy(db: duckdb.DuckDBPyConnection, found: list[tuple[str, str]]) -> int:
    """All or nothing: the old copy stays until a whole new one is ready."""
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    new = HOME / "traces.new.duckdb"
    new.unlink(missing_ok=True)
    db.execute(f"attach {text(str(new))} as copy (storage_version 'latest')")
    for schema in sorted({schema for schema, _ in found}):
        db.execute(f"create schema copy.{quoted(schema)}")

    def one(name: tuple[str, str]) -> int:
        table = ".".join(quoted(part) for part in name)
        with db.cursor() as own:
            try:
                own.execute(f"create table copy.{table} as from source.{table}")
            except duckdb.Error as error:
                raise Stop(f"{'.'.join(name)} could not be read: {str(error).splitlines()[0]}") from None
            return own.execute(f"select count(*) from copy.{table}").fetchone()[0]

    # Nearly all the time goes on waiting for Databricks, so several at once.
    with ThreadPoolExecutor(4) as pool:
        rows = sum(pool.map(one, found))
    spans = [f"from copy.{quoted(s)}.{quoted(t)}" for s, t in found if s == SCHEMAS[0] and t.endswith("_otel_spans")]
    if spans:
        db.execute("use copy")
        db.execute(CALLS.format(spans=" union all by name ".join(spans)).replace("copy.", ""))
        db.execute("use memory")
    db.execute("detach copy")
    new.chmod(0o600)
    keep(rows)
    new.replace(COPY)
    return rows


def count(path: Path) -> int:
    with duckdb.connect(str(path), read_only=True) as db:
        names = db.execute("select schema_name, table_name from duckdb_tables()").fetchall()
        return sum(db.execute(f"select count(*) from {quoted(s)}.{quoted(t)}").fetchone()[0] for s, t in names)


def keep(rows: int) -> None:
    """Fewer rows than last time means Databricks lost some, as after a rebuild. Keep the last copy too."""
    if COPY.exists() and count(COPY) > rows:
        old = HOME / f"traces.before-{datetime.now():%Y-%m-%d-%H%M%S}.duckdb"
        COPY.rename(old)
        print(f"Databricks has fewer rows than the last copy, which is kept as {old.name}.")


def sync() -> None:
    address, key = host(), token()
    found = tables(address, key)
    with connect(address, key) as db:
        rows = copy(db, found)
    print(
        f"{datetime.now():%Y-%m-%d %H:%M}  Copied {len(found)} tables, {rows} rows, {COPY.stat().st_size / 1e6:.1f} MB."
    )


def query(sql: str) -> None:
    if not COPY.exists():
        raise Stop("There is no copy yet. Run: make sync")
    age = datetime.now(UTC) - datetime.fromtimestamp(COPY.stat().st_mtime, UTC)
    print(f"Copied {age.days} days and {age.seconds // 3600} hours ago.", file=sys.stderr)
    with duckdb.connect(str(COPY), read_only=True) as db:
        try:
            answer = db.sql(sql or LIST)
        except duckdb.Error as error:
            raise Stop(str(error)) from None
        if answer is not None:
            answer.show(max_width=int(os.environ.get("COLUMNS") or 200), max_rows=200)


def weekly(off: bool) -> None:
    where = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{where}/{LABEL}"], capture_output=True)
    if off:
        JOB.unlink(missing_ok=True)
        print("The weekly copy is off. The files stay.")
        return
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    log = str(HOME / "sync.log")
    JOB.parent.mkdir(parents=True, exist_ok=True)
    JOB.write_bytes(plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [str(Path(__file__).resolve()), "sync", "--tell"],
        # A Mac that is asleep at this time does it when it wakes.
        "StartCalendarInterval": {"Weekday": 0, "Hour": 10, "Minute": 0},
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }))  # fmt: skip
    done = subprocess.run(["launchctl", "bootstrap", where, str(JOB)], capture_output=True, text=True)
    if done.returncode:
        raise Stop(f"macOS refused the weekly copy: {done.stderr.strip()}")
    print(f"Every Sunday at 10:00, or when the Mac next wakes. What it did: {log}")


def main(words: list[str]) -> None:
    if words[:1] == ["sync"]:
        sync()
    elif words == ["query"]:
        # From the environment, so that quotes in the SQL survive.
        query(os.environ.get("SQL", "").strip())
    elif words in (["weekly"], ["weekly", "off"]):
        weekly(words[1:] == ["off"])
    else:
        raise Stop("Use make sync, make query or make sync-weekly.")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Stop as stop:
        print(f"Error: {stop}", file=sys.stderr)
        if "--tell" in sys.argv:
            # Nobody is watching the weekly run. The words are fixed: an error may hold quotes.
            say = 'display notification "Run make sync to see why." with title "The trace copy failed"'
            subprocess.run(["osascript", "-e", say], capture_output=True)
        sys.exit(1)

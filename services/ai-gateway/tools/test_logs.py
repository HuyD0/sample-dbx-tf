"""Tests for tools/logs.py. They run offline, with a stand-in for the Azure command."""

import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent
ONE, TWO, THREE = ("gw_" + letter * 32 for letter in "abc")

AZ = """#!/usr/bin/env bash
printf '%s\\n' "$*" >>"$CLOUD/asked"
[ ! -e "$CLOUD/signed-out" ] || { echo "ERROR: Please run 'az login'" >&2; exit 1; }
case "$*" in
  "containerapp show"*) echo /environments/e ;;
  "containerapp env show"*) cat "$CLOUD/workspace" ;;
  "rest "*) cat "$CLOUD/saved" ;;
  "containerapp logs show"*) [ ! -e "$CLOUD/asleep" ] || { echo "ERROR: no replicas" >&2; exit 1; }; cat "$CLOUD/running" ;;
  *) exit 9 ;;
esac
"""


def ago(minutes):
    return (datetime.now(UTC) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.1234567Z")


def call(request_id, outcome="ok", **more):
    line = {"event": "call", "request_id": request_id, "app": "play", "outcome": outcome, **more}
    return json.dumps(line, separators=(",", ":"))


@pytest.fixture
def world(tmp_path):
    cloud, repo = tmp_path / "cloud", tmp_path / "repo"
    (repo / "tools").mkdir(parents=True)
    cloud.mkdir()
    shutil.copy(TOOLS / "logs.py", repo / "tools")
    (repo / ".env.deploy").write_text(
        "# mine\nAZURE_SUBSCRIPTION=s\nRESOURCE_GROUP=g # a group\nAPP_NAME=a\n"
    )
    (cloud / "az").write_text(AZ)
    (cloud / "az").chmod(0o755)

    class World:
        folder, settings = cloud, repo / ".env.deploy"

        def saved(self, *rows):
            (cloud / "saved").write_text(json.dumps({"tables": [{"rows": [list(r) for r in rows]}]}))

        def running(self, *rows):
            made = [json.dumps({"TimeStamp": time, "Log": line}) for time, line in rows]
            (cloud / "running").write_text("\n".join(["a warning", *made]) + "\n")

        def run(self, *args):
            return subprocess.run(
                [sys.executable, "tools/logs.py", *args], cwd=repo, capture_output=True, text=True,
                env={**os.environ, "PATH": f"{cloud}:{os.environ['PATH']}", "CLOUD": str(cloud)},
            )  # fmt: skip

        @property
        def asked(self):
            path = cloud / "asked"
            return path.read_text() if path.exists() else ""

    w = World()
    (cloud / "workspace").write_text("w-1\n")
    w.saved((ago(90), call(ONE)), (ago(60), call(TWO, "time_limit", total_ms=225000)))
    w.running((ago(60), call(TWO, "time_limit", total_ms=225000)), (ago(1), call(THREE, "stopping")))
    return w


def test_problems_from_both_places_once_each_oldest_first(world):
    done = world.run()
    assert done.returncode == 0, done.stderr
    rows = done.stdout.splitlines()
    assert [TWO in rows[0], THREE in rows[1], len(rows)] == [True, True, 2]
    assert "outcome=time_limit" in rows[0] and "total_ms=225000" in rows[0]


def test_all_and_one_request(world):
    assert len(world.run("--all").stdout.splitlines()) == 3
    one = world.run("--id", ONE)
    assert ONE in one.stdout and TWO not in one.stdout
    assert ONE in world.asked and "ago(30d)" in world.asked


def test_only_listed_fields_are_printed(world):
    world.saved((ago(5), call(ONE, "other", install="abc123", surprise="private")))
    out = world.run().stdout
    assert ONE in out and "abc123" not in out and "private" not in out


def test_old_lines_of_a_running_container_are_left_out(world):
    world.running((ago(180), call(THREE, "stopping")))
    assert THREE not in world.run("--since", "2h").stdout


def test_works_before_logs_are_saved_and_while_the_container_sleeps(world):
    (world.folder / "workspace").write_text("\n")
    done = world.run()
    assert THREE in done.stdout and "not saved yet" in done.stderr and "rest " not in world.asked
    (world.folder / "workspace").write_text("w-1\n")
    (world.folder / "asleep").touch()
    done = world.run()
    assert TWO in done.stdout and "no replicas" in done.stderr


def test_nothing_wrong_is_said_plainly(world):
    world.saved((ago(5), call(ONE)))
    world.running()
    assert "No problems in the last 1d" in world.run().stdout
    assert f"Nothing about {TWO}" in world.run("--id", TWO).stdout


@pytest.mark.parametrize("args", [
    ("--id", "gw_1"), ("--id", ONE + "' or 1==1"), ("--since", "31d"), ("--since", "721h"),
    ("--since", "1d) | take 5"), ("--since", "0d"),
])  # fmt: skip
def test_odd_input_never_reaches_azure(world, args):
    done = world.run(*args)
    assert done.returncode == 1 and done.stderr.startswith("Error: ")
    assert not world.asked


def test_failures_are_failures(world):
    (world.folder / "signed-out").touch()
    done = world.run()
    assert done.returncode == 1 and "az login" in done.stderr and "No problems" not in done.stdout
    world.settings.write_text("AZURE_SUBSCRIPTION=s\nRESOURCE_GROUP=g\nAPP_NAME=a'b\n")
    assert world.run().returncode == 1

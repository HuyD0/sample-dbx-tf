"""Tests for tools/deploy.sh. They run offline.

az, docker, curl and make are stand-ins that act on one small pretend cloud: a file holding the
live image, and the build each image reports. Git is real, with a second folder as GitHub.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent
IMAGE = "ghcr.io/example/ai-gateway"
OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64

STANDINS = {
    "make": 'echo "make $*" >>"$CLOUD/log"; [ ! -e "$CLOUD/checks-fail" ]',
    "sleep": "exec /bin/sleep 0.05",
    "az": """
case "$*" in
  *"containerapp show"*containers*) cat "$CLOUD/live" ;;
  *"containerapp show"*fqdn*) echo gateway.example ;;
  *"containerapp update"*)
    while [ "$1" != --image ]; do shift; done
    echo "live $2" >>"$CLOUD/log"
    [ ! -e "$CLOUD/azure-refuses" ] || { rm "$CLOUD/azure-refuses"; exit 1; }
    echo "$2" >"$CLOUD/live" ;;
  *) exit 9 ;;
esac""",
    "docker": """
echo "docker $1" >>"$CLOUD/log"
case "$1" in
  run) [ ! -e "$CLOUD/image-broken" ] ;;
  push) [ ! -e "$CLOUD/push-fails" ] ;;
  buildx) case "$4" in *:0000000) exit 1 ;; *:aaaaaaa) echo "$OLD" ;; *) echo "$NEW" ;; esac ;;
esac""",
    # The old image does not name its commit. The new one does, unless a test says otherwise.
    "curl": """
url="${!#}"; live="$(cat "$CLOUD/live")"
new=""; case "$live" in *"$NEW") new=yes ;; esac
case "$url" in
  */healthz)
    printf 'HTTP/2 204\\r\\n'
    if [ -e "$CLOUD/stale" ]; then echo "x-gateway-build: something-else"
    elif [ -n "$new" ]; then printf 'x-gateway-build: %s\\r\\n' "$(cat "$CLOUD/commit")"; fi
    printf 'code 204\\n' ;;
  */attest/challenge) if [ -n "$new" ] && [ -e "$CLOUD/new-is-broken" ]; then printf 500; else printf 200; fi ;;
  */messages) if [ -n "$new" ] && [ -e "$CLOUD/new-is-open" ]; then printf 200; else printf 401; fi ;;
esac""",
}


@pytest.fixture
def world(tmp_path):
    cloud, bin_, repo = tmp_path / "cloud", tmp_path / "bin", tmp_path / "repo"
    for folder in (cloud, bin_, repo / "tools", repo / "service"):
        folder.mkdir(parents=True)
    for name, body in STANDINS.items():
        (bin_ / name).write_text("#!/usr/bin/env bash\n" + body + "\n")
        (bin_ / name).chmod(0o755)
    shutil.copy(TOOLS / "deploy.sh", repo / "tools")
    (repo / ".gitignore").write_text(".env.*\n")
    (repo / ".env.deploy").write_text(
        f"AZURE_SUBSCRIPTION=s\nRESOURCE_GROUP=g\nAPP_NAME=a\nGATEWAY_IMAGE={IMAGE}\n"
    )
    (cloud / "live").write_text(f"{IMAGE}@{OLD}\n")
    (cloud / "log").write_text("")
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        "PATH": f"{bin_}:{os.environ['PATH']}",
        "CLOUD": str(cloud), "OLD": OLD, "NEW": NEW, "PATIENCE": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
    }  # fmt: skip

    class World:
        def git(self, *args):
            return subprocess.run(
                ["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True
            ).stdout.strip()

        def run(self, *args, answer="yes\n"):
            return subprocess.run(
                ["tools/deploy.sh", *args],
                cwd=repo, env=env, input=answer, capture_output=True, text=True, timeout=30,
            )  # fmt: skip

        def flag(self, name):
            (cloud / name).touch()

        live = property(lambda self: (cloud / "live").read_text().strip().split("@")[1])
        log = property(lambda self: (cloud / "log").read_text().splitlines())

    w = World()
    w.repo = repo
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "github")], env=env, check=True)
    w.git("init", "-q", "-b", "main")
    w.git("add", ".")
    w.git("commit", "-qm", "first")
    w.git("remote", "add", "origin", str(tmp_path / "github"))
    w.git("push", "-q", "origin", "main")
    (cloud / "commit").write_text(w.git("rev-parse", "--short=12", "HEAD"))
    return w


def test_deploy_checks_builds_and_switches_by_digest(world):
    done = world.run("deploy")
    assert done.returncode == 0, done.stderr
    assert world.live == NEW
    assert world.log == [
        "make check", "docker build", "docker run", "docker push", "docker buildx",
        f"live {IMAGE}@{NEW}",
    ]  # fmt: skip
    assert f"make rollback WHAT=services/ai-gateway TO={OLD}" in done.stdout
    assert f'image = "{IMAGE}@{NEW}"' in done.stdout


@pytest.mark.parametrize("answer", ["", "no\n", "y\n"])
def test_nothing_is_pushed_or_changed_without_a_yes(world, answer):
    assert world.run("deploy", answer=answer).returncode == 1
    assert world.live == OLD
    assert "docker push" not in world.log


def test_uncommitted_or_unpushed_work_is_refused(world):
    (world.repo / "service" / "new.py").write_text("x = 1\n")
    assert "uncommitted" in world.run("deploy").stderr
    world.git("add", "service/new.py")
    world.git("commit", "-qm", "not on GitHub")
    assert "not the newest commit" in world.run("deploy").stderr
    assert world.log == []


@pytest.mark.parametrize("problem", ["checks-fail", "image-broken", "push-fails"])
def test_a_problem_before_the_switch_leaves_the_app_alone(world, problem):
    world.flag(problem)
    assert world.run("deploy").returncode != 0
    assert world.live == OLD
    assert not [line for line in world.log if line.startswith("live")]


@pytest.mark.parametrize("problem", ["new-is-broken", "new-is-open", "azure-refuses"])
def test_a_bad_build_is_taken_back(world, problem):
    world.flag(problem)
    done = world.run("deploy")
    assert done.returncode == 1
    assert "The old build is live again" in done.stderr
    assert world.live == OLD


def test_an_answer_from_another_build_does_not_count(world):
    world.flag("stale")
    done = world.run("deploy")
    assert done.returncode == 1
    assert "== Live" not in done.stdout


@pytest.mark.parametrize("to", ["aaaaaaa", OLD])
def test_rollback_goes_to_a_commit_or_a_digest(world, to):
    assert world.run("deploy").returncode == 0
    done = world.run("rollback", to)
    assert done.returncode == 0, done.stderr
    assert world.live == OLD


@pytest.mark.parametrize("to", ["", "latest", "sha256:abc", "0000000", OLD])
def test_rollback_refuses_what_it_cannot_use(world, to):
    done = world.run("rollback", to)
    assert done.returncode == 1 and done.stderr.startswith("Error:")
    assert world.live == OLD
    assert not [line for line in world.log if line.startswith("live")]


def test_missing_settings_are_named(world):
    (world.repo / ".env.deploy").write_text("RESOURCE_GROUP=g\n")
    assert "AZURE_SUBSCRIPTION is not set" in world.run("deploy").stderr


def test_plan_says_what_is_live_and_what_is_new_and_changes_nothing(world):
    done = world.run("plan", answer="")
    assert done.returncode == 0, done.stderr
    commit = world.git("rev-parse", "--short=12", "HEAD")
    assert f"New:   {commit}  first" in done.stdout
    assert OLD in done.stdout
    assert "does not name its commit" in done.stdout
    assert world.log == []


def test_plan_says_when_there_is_nothing_to_deploy(world):
    world.run("deploy")
    done = world.run("plan", answer="")
    assert "Nothing to deploy." in done.stdout

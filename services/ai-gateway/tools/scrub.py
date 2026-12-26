#!/usr/bin/env python3
"""Fail if the repo holds something personal or secret.

Looks at every file git tracks, plus new files git does not ignore, for:

  guid       a GUID that could be a tenant, subscription or object ID
             (a placeholder GUID made of one repeated digit, such as the
             all-zero GUID, is allowed)
  email      an e-mail address that is not a noreply or example one
  home-path  an absolute path inside somebody's home folder
  key        text shaped like a provider key or token
             (allowed when it spells out FAKE, EXAMPLE, PLACEHOLDER or
             REDACTED in capitals, as a made-up test value does)

Usage:
  python3 tools/scrub.py            scan the repo this file lives in
  python3 tools/scrub.py FILE...    scan only these files

A value that is public and safe (for example a built-in Azure role ID) can be
listed in tools/scrub-allow.txt, one exact value per line.

Findings are printed with the match cut short, so a real secret is not copied
into the terminal or a log. Exit code 1 means something was found.

No third-party packages. Works on Python 3.9 and later.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALLOW_FILE = Path(__file__).resolve().parent / "scrub-allow.txt"
MAX_BYTES = 2_000_000

GUID = re.compile(
    r"(?<![0-9A-Fa-f-])"
    r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
    r"(?![0-9A-Fa-f-])"
)

# Words that mark key-shaped text as made up. Capitals only, so a real key,
# which is random letters and digits, will not hold one by chance.
FAKE_WORDS = ("FAKE", "EXAMPLE", "PLACEHOLDER", "REDACTED")

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
SAFE_EMAIL_LOCAL = {"noreply", "no-reply"}
SAFE_EMAIL_DOMAINS = {"example.com", "example.org", "example.net"}
SAFE_EMAIL_SUFFIXES = (
    ".example.com",
    ".example.org",
    ".example.net",
    ".example",
    ".test",
    ".invalid",
    ".noreply.github.com",
)

HOME_PATH = re.compile(
    r"(?:/Users/|/home/|[A-Za-z]:\\Users\\)(?!Shared\b)[A-Za-z0-9._-]+"
)

# Each pattern needs a long run of key-like characters after the prefix, so a
# prefix named in a sentence (as in this file's docs) is not a finding.
KEYS = [
    ("anthropic key", re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}")),
    ("openai project key", re.compile(r"sk-proj-[A-Za-z0-9_-]{16,}")),
    ("sk- key", re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9]{20,}")),
    ("github token", re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}")),
    ("github token", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("jwt", re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*")),
]


def load_allowed() -> set[str]:
    """Exact values that are known to be public. Blank lines and # comments are skipped."""
    if not ALLOW_FILE.exists():
        return set()
    allowed = set()
    for line in ALLOW_FILE.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            allowed.add(line.lower())
    return allowed


def short(text: str) -> str:
    """Enough of a match to find it in the file, not enough to reuse it."""
    return text[:6] + "..." if len(text) > 6 else text


def guid_is_placeholder(value: str) -> bool:
    """True for a GUID made of one repeated digit, such as all zeros or all ones."""
    return len(set(value.replace("-", ""))) == 1


def email_is_safe(address: str) -> bool:
    local, _, domain = address.lower().rpartition("@")
    if local in SAFE_EMAIL_LOCAL:
        return True
    return domain in SAFE_EMAIL_DOMAINS or domain.endswith(SAFE_EMAIL_SUFFIXES)


def scan_text(text: str, allowed: set[str]) -> list[tuple[int, str, str]]:
    """Return (line number, rule, shortened match) for each finding in text."""
    found = []
    for number, line in enumerate(text.splitlines(), start=1):
        for match in GUID.finditer(line):
            value = match.group(0).lower()
            if not guid_is_placeholder(value) and value not in allowed:
                found.append((number, "guid", short(value)))
        for match in EMAIL.finditer(line):
            value = match.group(0)
            if not email_is_safe(value) and value.lower() not in allowed:
                found.append((number, "email", short(value)))
        for match in HOME_PATH.finditer(line):
            value = match.group(0)
            if value.lower() not in allowed:
                found.append((number, "home-path", short(value)))
        for name, pattern in KEYS:
            for match in pattern.finditer(line):
                value = match.group(0)
                if not any(word in value for word in FAKE_WORDS):
                    found.append((number, "key (" + name + ")", short(value)))
    return found


def repo_files() -> list[Path]:
    """Tracked files plus new files that git does not ignore."""
    result = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        sys.stderr.write("scrub: git ls-files failed; run this inside the repo\n")
        raise SystemExit(2)
    names = [n for n in result.stdout.decode("utf-8", "surrogateescape").split("\0") if n]
    return [ROOT / n for n in names]


def scan_file(path: Path, allowed: set[str]) -> list[tuple[int, str, str]]:
    try:
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            return []
        data = path.read_bytes()
    except OSError:
        return []
    if b"\0" in data:
        return []  # binary
    return scan_text(data.decode("utf-8", "replace"), allowed)


def main(argv: list[str]) -> int:
    allowed = load_allowed()
    paths = [Path(a) for a in argv] if argv else repo_files()
    total = 0
    for path in paths:
        for number, rule, value in scan_file(path, allowed):
            try:
                shown = path.resolve().relative_to(ROOT)
            except ValueError:
                shown = path
            print(f"{shown}:{number}: {rule}: {value}")
            total += 1
    if total:
        print(f"scrub: {total} finding(s) in {len(paths)} file(s)")
        return 1
    print(f"scrub: clean ({len(paths)} file(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

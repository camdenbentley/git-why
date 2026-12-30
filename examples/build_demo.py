#!/usr/bin/env python3
"""Create a deterministic example repository for trying git-why."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def build(destination: Path, history_file: Optional[Path] = None) -> Path:
    history_file = history_file or Path(__file__).with_name("history.json")
    history = json.loads(history_file.read_text(encoding="utf-8"))
    destination = Path(destination)
    if destination.exists() and any(destination.iterdir()):
        raise SystemExit(f"Destination is not empty: {destination}")
    destination.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    for key in list(env):
        if key.startswith("GIT_"):
            del env[key]
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})

    def run(*args, extra=None):
        e = dict(env)
        if extra:
            e.update(extra)
        return subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args],
            cwd=str(destination), env=e, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )

    run("init", "-q")
    run("symbolic-ref", "HEAD", "refs/heads/main")
    run("remote", "add", "origin", "https://github.com/acme/shop.git")
    shas = {}
    for step in history:
        author = step["author"]
        email = author.lower().replace(" ", ".") + "@example.com"
        dates = {
            "GIT_AUTHOR_NAME": author,
            "GIT_AUTHOR_EMAIL": email,
            "GIT_COMMITTER_NAME": author,
            "GIT_COMMITTER_EMAIL": email,
            "GIT_AUTHOR_DATE": step["date"],
            "GIT_COMMITTER_DATE": step["date"],
        }
        if "revert" in step:
            run("revert", "--no-commit", shas[step["revert"]], extra=dates)
        if "rename" in step:
            old, new = step["rename"]
            (destination / new).parent.mkdir(parents=True, exist_ok=True)
            run("mv", old, new, extra=dates)
        for path, content in step.get("files", {}).items():
            p = destination / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        for change in step.get("replace", []):
            p = destination / change["path"]
            text = p.read_text(encoding="utf-8")
            if change["old"] not in text:
                raise RuntimeError(f"Example text not found in {p}: {change['old']}")
            p.write_text(text.replace(change["old"], change["new"], 1), encoding="utf-8")
        run("add", "-A", extra=dates)
        run("commit", "-q", "-m", step["message"].replace(
                "{REVERT}", "This reverts commit " + shas.get(step.get("revert", ""), "") + "."
            ), extra=dates)
        shas[step["id"]] = run("rev-parse", "HEAD").stdout.decode().strip()
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", nargs="?", default="/tmp/git-why-demo")
    args = parser.parse_args()
    path = build(Path(args.destination))
    print(f"Created example repository at {path}", file=sys.stderr)


if __name__ == "__main__":
    main()

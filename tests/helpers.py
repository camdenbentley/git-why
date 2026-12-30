import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from git_why import analyze, render


class RepoCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        self.counter = 0
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update({
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        })
        self.git("init", "-q")
        self.git("symbolic-ref", "HEAD", "refs/heads/main")

    def git(self, *args, author="Alice", date=None, check=True):
        env = dict(self.env)
        date = date or f"2026-01-{min(self.counter + 1, 28):02d}T12:00:00Z"
        env.update({
            "GIT_AUTHOR_NAME": author,
            "GIT_AUTHOR_EMAIL": author.lower() + "@example.com",
            "GIT_COMMITTER_NAME": author,
            "GIT_COMMITTER_EMAIL": author.lower() + "@example.com",
            "GIT_AUTHOR_DATE": date,
            "GIT_COMMITTER_DATE": date,
        })
        p = subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}", *args],
            cwd=str(self.root), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if check and p.returncode:
            raise AssertionError(f"git {args} failed: {p.stderr.decode(errors='replace')}")
        return p.stdout.decode("utf-8", errors="replace").strip()

    def write(self, path, content):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_bytes(content.encode("utf-8"))

    def read(self, path):
        return (self.root / path).read_text(encoding="utf-8")

    def commit(self, files=None, message="Update", author="Alice", date=None):
        for path, content in (files or {}).items():
            if content is None:
                (self.root / path).unlink()
            else:
                self.write(path, content)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message, author=author, date=date)
        self.counter += 1
        return self.git("rev-parse", "HEAD")

    def why(self, target="app.py", **kwargs):
        kwargs.setdefault("directory", str(self.root))
        kwargs.setdefault("as_of", "2026-02-01")
        return analyze(target, **kwargs)

    @staticmethod
    def subjects(d):
        return [c["subject"] for c in d["commits"]]


BASE = """import os

TIMEOUT = 5


def fetch(url):
    response = request(url, timeout=TIMEOUT)
    return response.json()


def unrelated():
    return "nothing to see"
"""

"""Read-only access to Git."""

from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional


class WhyError(Exception):
    """An expected error that can be shown to the user."""


def split_lines(text: str) -> List[str]:
    if not text:
        return []
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def iso_utc(timestamp: int) -> str:
    return datetime.fromtimestamp(int(timestamp), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value: str) -> datetime:
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise WhyError(f"Invalid date: {value!r}. Use YYYY-MM-DD or an ISO 8601 timestamp.") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def unquote_path(value: str) -> str:
    """Decode Git's C-style quoted paths."""
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        body = value[1:-1]
        out = bytearray()
        i = 0
        escapes = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
        while i < len(body):
            ch = body[i]
            if ch == "\\" and i + 1 < len(body):
                octal = body[i + 1:i + 4]
                if re.fullmatch(r"[0-7]{3}", octal):
                    out.append(int(octal, 8))
                    i += 4
                    continue
                nxt = body[i + 1]
                if nxt in escapes:
                    out.append(escapes[nxt])
                else:
                    out.extend(nxt.encode("utf-8"))
                i += 2
                continue
            out.extend(ch.encode("utf-8"))
            i += 1
        return out.decode("utf-8", errors="replace")
    return value


class Git:
    def __init__(self, directory: str = "."):
        path = Path(directory).expanduser()
        if not path.is_dir():
            raise WhyError(f"Directory does not exist: {directory}")
        self.cwd = path.resolve()
        top = self.run(["rev-parse", "--show-toplevel"], check=False)
        if top.returncode != 0:
            raise WhyError(f"Not inside a Git working tree: {directory}")
        self.root = Path(top.stdout.decode("utf-8", errors="surrogateescape").rstrip("\n"))

    def run(self, args: List[str], check: bool = True, input: Optional[bytes] = None):
        cmd = [
            "git", "--no-pager",
            "-c", "core.quotepath=false",
            "-c", "core.fsmonitor=false",
            "-c", "color.ui=false",
            "-c", "log.showSignature=false",
            "-c", "diff.noprefix=false",
            "-c", "diff.mnemonicPrefix=false",
            "-c", "i18n.logOutputEncoding=UTF-8",
        ] + args
        env = dict(os.environ)
        env.update({
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_PAGER": "cat",
            "LC_ALL": "C",
            "GIT_LITERAL_PATHSPECS": "1",
        })
        try:
            proc = subprocess.run(
                cmd, cwd=str(getattr(self, "root", self.cwd)),
                input=input if input is not None else b"",
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
            )
        except FileNotFoundError as exc:
            raise WhyError("Git was not found. Install Git and make sure it is on PATH.") from exc
        if check and proc.returncode != 0:
            msg = proc.stderr.decode("utf-8", errors="replace").strip()
            raise WhyError(msg or f"Git command failed: git {args[0]}")
        return proc

    def text(self, args: List[str], check: bool = True, input: Optional[bytes] = None) -> str:
        return self.run(args, check=check, input=input).stdout.decode("utf-8", errors="replace")

    def resolve(self, rev: str) -> str:
        if not rev or rev.startswith("-"):
            raise WhyError(f"Invalid revision: {rev!r}")
        p = self.run(["rev-parse", "--verify", "--quiet", rev + "^{commit}"], check=False)
        if p.returncode != 0:
            raise WhyError(f"Cannot resolve revision {rev!r}. The repository may have no commits.")
        return p.stdout.decode().strip()

    def normalize_path(self, path: str, directory: Optional[str] = None) -> str:
        base = Path(directory).expanduser().resolve() if directory else self.cwd
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = base / p
        # Keep the final component unresolved so a tracked symlink is itself inspected.
        p = Path(os.path.normpath(str(p)))
        parent = p.parent.resolve()
        p = parent / p.name
        try:
            rel = p.relative_to(self.root.resolve())
        except ValueError as exc:
            raise WhyError(f"Path is outside the repository: {path}") from exc
        result = rel.as_posix()
        if result in ("", "."):
            raise WhyError("Specify a file, not the repository root.")
        return result

    def object_type(self, rev: str, path: str) -> Optional[str]:
        # ls-tree distinguishes files, submodules and directories.
        data = self.run(["ls-tree", "-z", rev, "--", path]).stdout
        for entry in data.split(b"\0"):
            if not entry:
                continue
            meta, _, name = entry.partition(b"\t")
            if name.decode("utf-8", errors="replace") == path:
                parts = meta.decode().split()
                return parts[1]
        return None

    def read_file(self, rev: str, path: str) -> str:
        kind = self.object_type(rev, path)
        if kind == "tree":
            raise WhyError(f"{path} is a directory; specify a file.")
        if kind != "blob":
            raise WhyError(f"{path} is not a tracked file at {rev[:10]}.")
        data = self.run(["cat-file", "blob", f"{rev}:{path}"]).stdout
        if b"\0" in data[:8000]:
            raise WhyError(f"{path} is a binary file; git-why supports text files only.")
        return data.decode("utf-8", errors="replace")

    def metadata(self, shas: Iterable[str]) -> Dict[str, dict]:
        unique = list(dict.fromkeys(shas))
        if not unique:
            return {}
        data = self.run(
            ["cat-file", "--batch"],
            input=("\n".join(unique) + "\n").encode(),
        ).stdout
        result: Dict[str, dict] = {}
        pos = 0
        while pos < len(data):
            end = data.index(b"\n", pos)
            header = data[pos:end].decode("ascii", errors="replace").split()
            pos = end + 1
            if len(header) != 3:
                continue
            sha, kind, size_s = header
            size = int(size_s)
            content = data[pos:pos + size]
            pos += size + 1
            if kind != "commit":
                continue
            head, _, body = content.partition(b"\n\n")
            encoding = "utf-8"
            parents = []
            authors = {}
            for line in head.split(b"\n"):
                if line.startswith(b"encoding "):
                    encoding = line[9:].decode("ascii", errors="replace")
                elif line.startswith(b"parent "):
                    parents.append(line[7:].decode("ascii"))
            try:
                message = body.decode(encoding, errors="replace")
            except LookupError:
                message = body.decode("utf-8", errors="replace")
            for line in head.split(b"\n"):
                for key in (b"author ", b"committer "):
                    if line.startswith(key):
                        raw = line[len(key):].decode("utf-8", errors="replace")
                        parts = raw.rsplit(" ", 2)
                        identity = parts[0]
                        name = identity.rsplit(" <", 1)[0]
                        timestamp = int(parts[1]) if len(parts) == 3 and parts[1].lstrip("-").isdigit() else 0
                        authors[key.decode().strip()] = (name, timestamp)
            author, at = authors.get("author", ("", 0))
            _, ct = authors.get("committer", ("", at))
            message = message.strip("\n")
            result[sha] = {
                "sha": sha,
                "short": sha[:8],
                "parents": parents,
                "author": author,
                "date": iso_utc(at),
                "commit_date": iso_utc(ct),
                "subject": message.split("\n", 1)[0],
                "message": message,
            }
        return result

    def remotes(self) -> Dict[str, str]:
        result = {}
        for name in self.text(["remote"]).splitlines():
            url = self.text(["config", "--get", f"remote.{name}.url"], check=False).strip()
            if url:
                result[name] = url
        return result

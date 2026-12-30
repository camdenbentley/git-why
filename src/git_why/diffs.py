"""Parse unified diffs emitted by Git."""

from __future__ import annotations

import re
from typing import List, Tuple

from .gitio import unquote_path

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _strip_prefix(path: str) -> str:
    path = unquote_path(path.rstrip("\t"))
    if path.startswith("a/") or path.startswith("b/"):
        return path[2:]
    return path


def _split_header(rest: str) -> Tuple[str, str]:
    """Read old and new paths from a 'diff --git' line when possible."""
    if rest.startswith('"'):
        m = re.match(r'("(?:[^"\\]|\\.)*") (.*)', rest)
        if m:
            return _strip_prefix(m.group(1)), _strip_prefix(m.group(2))
    # Common case: both paths are identical.
    if len(rest) % 2 == 1:
        half = len(rest) // 2
        a, b = rest[:half], rest[half + 1:]
        if rest[half] == " " and a.startswith("a/") and b.startswith("b/") and a[2:] == b[2:]:
            return a[2:], b[2:]
    m = re.match(r"(a/.*) (b/.*)", rest)
    if m:
        return m.group(1)[2:], _strip_prefix(m.group(2))
    return "", ""


def parse_diff(text: str) -> dict:
    """Extract changed lines and paths, respecting hunk lengths."""
    added: List[str] = []
    removed: List[str] = []
    hunks: List[str] = []
    old_path = None
    new_path = None
    old_left = new_left = 0
    in_hunk = False
    renamed_from = renamed_to = None

    for line in text.split("\n"):
        if in_hunk and (old_left > 0 or new_left > 0):
            if line.startswith("\\"):
                hunks.append(line)
                continue
            if line.startswith("+"):
                added.append(line[1:])
                new_left -= 1
                hunks.append(line)
                continue
            if line.startswith("-"):
                removed.append(line[1:])
                old_left -= 1
                hunks.append(line)
                continue
            if line.startswith(" ") or line == "":
                old_left -= 1
                new_left -= 1
                hunks.append(line if line else " ")
                continue
            in_hunk = False

        if line.startswith("\\") and in_hunk:
            hunks.append(line)
            continue
        m = HUNK_RE.match(line)
        if m:
            old_left = int(m.group(2)) if m.group(2) is not None else 1
            new_left = int(m.group(4)) if m.group(4) is not None else 1
            in_hunk = True
            hunks.append(line)
            continue
        in_hunk = False
        if line.startswith("diff --git "):
            a, b = _split_header(line[len("diff --git "):])
            old_path = old_path or a or None
            new_path = new_path or b or None
        elif line.startswith("rename from ") or line.startswith("copy from "):
            renamed_from = unquote_path(line.split(" from ", 1)[1])
        elif line.startswith("rename to ") or line.startswith("copy to "):
            renamed_to = unquote_path(line.split(" to ", 1)[1])
        elif line.startswith("--- "):
            value = line[4:]
            if value != "/dev/null":
                old_path = _strip_prefix(value)
        elif line.startswith("+++ "):
            value = line[4:]
            if value != "/dev/null":
                new_path = _strip_prefix(value)

    if renamed_from is not None:
        old_path = renamed_from
    if renamed_to is not None:
        new_path = renamed_to
    return {
        "added": added,
        "removed": removed,
        "diff": "\n".join(hunks),
        "old_path": old_path,
        "new_path": new_path,
        "renamed": renamed_from is not None and renamed_to is not None,
    }


def parse_records(output: str) -> List[Tuple[str, str]]:
    """Split log output formatted with --format=%x00%H."""
    records = []
    for part in output.split("\x00"):
        if not part.strip():
            continue
        sha, _, rest = part.partition("\n")
        sha = sha.strip()
        if re.fullmatch(r"[0-9a-f]{40,64}", sha):
            records.append((sha, rest))
    return records


def parse_raw_changes(text: str) -> List[dict]:
    changes = []
    for line in text.split("\n"):
        if line.startswith("diff --git ") or line.startswith("@@"):
            break
        if not line.startswith(":"):
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status = parts[0].split()[-1]
        if status.startswith(("R", "C")) and len(parts) >= 3:
            changes.append({
                "status": status[0],
                "old": unquote_path(parts[1]),
                "new": unquote_path(parts[2]),
            })
        else:
            p = unquote_path(parts[1])
            changes.append({"status": status[0], "old": p, "new": p})
    return changes


def limit_context(diff: str, context: int) -> str:
    """Trim line-history hunks, which Git emits with the entire tracked range."""
    result = []
    hunks = []
    current = None
    for line in diff.split("\n"):
        m = HUNK_RE.match(line)
        if m:
            current = {
                "old": int(m.group(1)), "old_count": int(m.group(2) or 0) if m.group(2) is not None else 1,
                "new": int(m.group(3)), "new_count": int(m.group(4) or 0) if m.group(4) is not None else 1,
                "lines": [],
            }
            hunks.append(current)
        elif current is not None:
            current["lines"].append(line)

    for h in hunks:
        lines = h["lines"]
        changed = [i for i, line in enumerate(lines) if line.startswith(("+", "-"))]
        keep = set()
        for i in changed:
            for j in range(max(0, i - context), min(len(lines), i + context + 1)):
                keep.add(j)
            if i + 1 < len(lines) and lines[i + 1].startswith("\\"):
                keep.add(i + 1)
        if len(keep) == len(lines):
            result.append(f'@@ -{h["old"]},{h["old_count"]} +{h["new"]},{h["new_count"]} @@')
            result.extend(lines)
            continue

        old = h["old"] + (1 if h["old_count"] == 0 else 0)
        new = h["new"] + (1 if h["new_count"] == 0 else 0)
        group = []
        group_old = old
        group_new = new

        def flush():
            if not group:
                return
            oc = sum(1 for x in group if not x.startswith(("+", "\\")))
            nc = sum(1 for x in group if not x.startswith(("-", "\\")))
            os_ = group_old if oc else max(0, group_old - 1)
            ns_ = group_new if nc else max(0, group_new - 1)
            result.append(f"@@ -{os_},{oc} +{ns_},{nc} @@")
            result.extend(group)
            group.clear()

        for i, line in enumerate(lines):
            if i in keep:
                if not group:
                    group_old, group_new = old, new
                group.append(line)
            else:
                flush()
            if not line.startswith(("+", "\\")):
                old += 1
            if not line.startswith(("-", "\\")):
                new += 1
        flush()
    return "\n".join(result)

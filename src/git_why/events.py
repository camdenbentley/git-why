"""Detect reverts and code that was removed and later reintroduced."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Dict, List, Optional

REVERT_BODY = re.compile(
    r"\b(?:This (?:partially )?reverts commit|Reverts commit|Reverting commit)\s+([0-9a-f]{7,64})\b",
    re.I,
)
REVERT_SUBJECT = re.compile(r'^\s*Revert\s+"(.*)"\s*$')


def normalize(line: str) -> str:
    return " ".join(line.split())


def meaningful(line: str) -> bool:
    s = normalize(line)
    return len(s) >= 8 and sum(ch.isalnum() for ch in s) >= 5


def resolve_sha(prefix: str, known) -> str:
    prefix = prefix.lower()
    matches = [sha for sha in known if sha.startswith(prefix)]
    return matches[0] if len(matches) == 1 else prefix


def explicit_reverts(commit: dict, earlier: List[dict], known=None) -> List[dict]:
    """Find reverts declared by a commit message."""
    known = list(known or []) + [c["sha"] for c in earlier]
    results = []
    seen = set()
    for m in REVERT_BODY.finditer(commit["message"]):
        target = resolve_sha(m.group(1), known)
        if target not in seen:
            seen.add(target)
            results.append({"target": target, "confidence": "explicit"})
    if not results:
        m = REVERT_SUBJECT.match(commit.get("subject", ""))
        if m:
            for prev in reversed(earlier):
                if prev["subject"] == m.group(1):
                    results.append({"target": prev["sha"], "confidence": "subject"})
                    break
    return results


def detect_events(commits: List[dict], extra_reverts: Optional[List[dict]] = None) -> List[dict]:
    """Return events in chronological order. commits is newest first."""
    chronological = list(reversed(commits))
    events: List[dict] = []
    origins: Dict[str, str] = {}
    removed_lines: Dict[str, dict] = {}

    for index, c in enumerate(chronological):
        added = [normalize(x) for x in c["_added"]]
        removed = [normalize(x) for x in c["_removed"]]
        # Ignore lines that merely moved or changed indentation.
        a_count, r_count = Counter(added), Counter(removed)
        common = a_count & r_count
        net_added = list((a_count - common).elements())
        net_removed = list((r_count - common).elements())

        declared = explicit_reverts(c, chronological[:index])
        for d in declared:
            events.append({
                "type": "revert",
                "commit": c["sha"],
                "related": d["target"],
                "confidence": d["confidence"],
                "description": f'{c["short"]} reverts {d["target"][:8]} ({d["confidence"]} commit message).',
                "lines": [],
            })

        if not declared and (net_added or net_removed) and any(meaningful(x) for x in net_added + net_removed):
            # Look for an exact manual inversion of an earlier change.
            for prev in reversed(chronological[max(0, index - 30):index]):
                pa = Counter(normalize(x) for x in prev["_added"])
                pr = Counter(normalize(x) for x in prev["_removed"])
                overlap = pa & pr
                pa, pr = pa - overlap, pr - overlap
                if (pa or pr) and Counter(net_added) == pr and Counter(net_removed) == pa:
                    already = any(e["type"] in ("revert", "undo") and e["related"] == prev["sha"] for e in events)
                    if not already:
                        events.append({
                            "type": "undo",
                            "commit": c["sha"],
                            "related": prev["sha"],
                            "confidence": "diff",
                            "description": f'{c["short"]} applies the inverse of the changes in {prev["short"]}.',
                            "lines": [],
                        })
                        break

        groups: Dict[tuple, List[str]] = defaultdict(list)
        for line in dict.fromkeys(net_added):
            if meaningful(line) and line in removed_lines:
                info = removed_lines.pop(line)
                groups[(info["removed"], info.get("origin") or "")].append(line)

        for (removed_in, origin), lines in groups.items():
            source = f" originally added in {origin[:8]}," if origin else ""
            events.append({
                "type": "reintroduction",
                "commit": c["sha"],
                "related": removed_in,
                "origin": origin or None,
                "confidence": "diff",
                "description": f'{c["short"]} reintroduces {len(lines)} line(s),{source} removed in {removed_in[:8]}.'.replace(",,", ","),
                "lines": lines,
            })

        for line in dict.fromkeys(net_removed):
            if meaningful(line):
                removed_lines[line] = {"removed": c["sha"], "origin": origins.get(line)}
        for line in dict.fromkeys(net_added):
            if meaningful(line):
                origins[line] = c["sha"]

    seen_pairs = {(e["commit"], e["related"]) for e in events if e["type"] == "revert"}
    for ext in extra_reverts or []:
        for target in ext["targets"]:
            if (ext["sha"], target) not in seen_pairs:
                events.append({
                    "type": "revert",
                    "commit": ext["sha"],
                    "related": target,
                    "confidence": "explicit",
                    "description": f'{ext["sha"][:8]} reverts {target[:8]} (commit outside the selected history): {ext["subject"]}',
                    "lines": [],
                    "date": ext["date"],
                })
                seen_pairs.add((ext["sha"], target))
    return events

"""Collect and rank historical evidence for a file, line range or symbol."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional

from .diffs import limit_context, parse_diff, parse_raw_changes, parse_records
from .events import detect_events, explicit_reverts, normalize
from .gitio import Git, WhyError, iso_utc, parse_time, split_lines
from .refs import github_repo_from_url, parse_references, reference_identity, validate_repo
from .targets import find_symbol, list_symbols, parse_range, split_target

DIFF_FLAGS = [
    "--no-ext-diff", "--no-textconv", "--no-color",
    "--src-prefix=a/", "--dst-prefix=b/", "-M",
]

REASON_RE = re.compile(
    r"\b(because|since|due to|so that|in order to|avoid(?:s|ed|ing)?|prevent(?:s|ed)?|"
    r"workaround|work around|regression|compatib(?:le|ility)|legacy|otherwise|"
    r"instead|reason|root cause|caused?|causes|caused by|breaks?|broken|fails?|"
    r"failure|timeout|race condition|security|vulnerab\w*|decided|decision|"
    r"required|requires|deprecated|performance|workaround|incident|outage|"
    r"do not|don't|must not|hack|trade-?off|revert(?:s|ed)?)\b",
    re.I,
)
COSMETIC_RE = re.compile(
    r"^(?:style|chore\s*\(format\))(?:\([^)]*\))?\s*:|"
    r"^\s*(?:reformat(?:ting)?|format(?:ting)?|apply black|run black|run prettier|fix typo|fix typos|whitespace|lint(?:ing)?)\b",
    re.I,
)
MARKER_RE = re.compile(r"\b(TODO|FIXME|HACK|XXX|WORKAROUND|BUG)\b")


def open_repository(target: str, directory: Optional[str]) -> Git:
    if directory:
        return Git(directory)
    path, _, _ = split_target(target)
    candidate = Path(path).expanduser()
    parent = candidate.parent if candidate.is_absolute() else None
    if parent is not None and parent.exists():
        return Git(str(parent))
    return Git(".")


def locate(git: Git, target: str, rev: str, directory: Optional[str] = None):
    """Resolve a CLI target. Exact filenames containing ':' take precedence."""
    cwd = directory or str(git.cwd)

    def norm(p: str) -> str:
        return git.normalize_path(p, directory=cwd)

    if not target:
        raise WhyError("Specify a file.")
    whole = norm(target)
    kind = git.object_type(rev, whole)
    if kind is not None:
        return whole, None, None
    path, line_range, symbol = split_target(target)
    return norm(path), line_range, symbol


def detect_repo(git: Git, override: Optional[str] = None) -> Optional[str]:
    if override:
        valid = validate_repo(override)
        if not valid:
            raise WhyError("--github-repo must be in OWNER/REPO form.")
        return valid
    remotes = git.remotes()
    ordered = sorted(remotes, key=lambda n: (n != "origin", n != "upstream", n))
    for name in ordered:
        repo = github_repo_from_url(remotes[name])
        if repo:
            return repo
    return None


def _comment_part(line: str, suffix: str) -> Optional[str]:
    """Return the likely comment portion of a source line."""
    if suffix in (".md", ".rst", ".txt"):
        return line
    starts = []
    for marker in ("#", "//", "/*", "--", "<!--", ";", '"""', "'''"):
        idx = line.find(marker)
        if idx >= 0:
            starts.append(idx)
    stripped = line.lstrip()
    if stripped.startswith("*"):
        return stripped
    if not starts:
        return None
    return line[min(starts):]


def find_markers(lines: List[str], start: int, end: int, path: str, repo: Optional[str]) -> List[dict]:
    result = []
    suffix = PurePosixPath(path).suffix.lower()
    for number in range(start, end + 1):
        line = lines[number - 1]
        comment = _comment_part(line, suffix)
        if comment is None:
            continue
        matches = list(MARKER_RE.finditer(comment))
        if matches:
            text = comment[matches[0].start():].strip()
            result.append({
                "line": number,
                "tag": matches[0].group(1),
                "text": text,
                "references": [r["key"] for r in parse_references(text, repo)],
            })
    return result


def parse_blame(text: str) -> List[dict]:
    commits: Dict[str, dict] = {}
    lines = []
    current = None
    sha = ""
    final_line = 0
    for raw in text.split("\n"):
        if raw.startswith("\t"):
            if current is None:
                continue
            info = commits[sha]
            lines.append({
                "line": final_line,
                "original_line": current,
                "sha": sha,
                "author": info.get("author", ""),
                "date": iso_utc(int(info.get("author-time", "0"))),
                "summary": info.get("summary", ""),
                "path": info.get("filename", ""),
                "content": raw[1:],
            })
            current = None
            continue
        m = re.match(r"^([0-9a-f]{40,64}) (\d+) (\d+)(?: (\d+))?$", raw)
        if m:
            sha = m.group(1)
            current = int(m.group(2))
            final_line = int(m.group(3))
            commits.setdefault(sha, {})
        elif current is not None:
            key, _, value = raw.partition(" ")
            if key in ("author", "author-time", "summary", "filename"):
                commits[sha][key] = value
    return lines


def file_changes(git: Git, shas: List[str]) -> Dict[str, List[dict]]:
    """Get files changed by each commit, compared with its first parent."""
    result: Dict[str, List[dict]] = {sha: [] for sha in shas}
    if not shas:
        return result
    # --stdin accepts commit IDs; --first-parent limits merge commits to one diff.
    output = git.text(
        ["log", "--no-walk=unsorted", "--stdin", "--root", "-m", "--first-parent",
         "--name-status", "-M", "-z", "--format=%x00%H"],
        input=("\n".join(shas) + "\n").encode(),
    )
    tokens = output.split("\x00")
    i = 0
    current = None
    while i < len(tokens):
        token = tokens[i]
        i += 1
        t = token.lstrip("\n")
        if not t:
            continue
        if t in result and len(t) >= 40 and re.fullmatch(r"[0-9a-f]+", t):
            current = t
            continue
        if current is not None and re.fullmatch(r"[ACDMRTUXB]\d*", t):
            if t[0] in ("R", "C"):
                if i + 1 >= len(tokens):
                    break
                old, new = tokens[i], tokens[i + 1]
                i += 2
            else:
                if i >= len(tokens):
                    break
                old = new = tokens[i]
                i += 1
            result[current].append({"status": t[0], "old": old, "new": new})
    return result


def _lineage(git: Git, rev: str, path: str) -> List[dict]:
    output = git.text([
        "log", "--follow", "-M", "--raw", "--no-abbrev",
        "--no-ext-diff", "--no-color", "--format=%x00%H",
        rev, "--", path,
    ])
    lineage = []
    for sha, rest in parse_records(output):
        changes = parse_raw_changes(rest)
        if changes:
            change = changes[0]
        else:
            change = {"status": "M", "old": path, "new": path}
        lineage.append({"sha": sha, **change})
    return lineage


def _deleted_revision(git: Git, rev: str, path: str):
    if git.object_type(rev, path) is not None:
        return rev, None
    last = git.text(["log", "-1", "--format=%H", rev, "--", path]).strip()
    if not last:
        return rev, None
    meta = git.metadata([last])[last]
    for parent in meta["parents"]:
        if git.object_type(parent, path) == "blob":
            warning = (
                f"{path} was deleted or renamed in {last[:8]} ({meta['subject']}). "
                f"Showing the last version before that commit."
            )
            return parent, warning
    return rev, None


def _related_merges(git: Git, rev: str, commits: List[dict]) -> Dict[str, dict]:
    """Associate branch commits with the merge commit that brought them in.

    Pull request numbers often appear only in GitHub merge commit messages.
    """
    if not commits:
        return {}
    merges_text = git.text([
        "log", "--first-parent", "--merges", "-n", "300", "--format=%H", rev,
    ])
    merge_ids = merges_text.split()
    if not merge_ids:
        return {}
    merge_meta = git.metadata(merge_ids)
    # Only merges whose messages contain useful context are worth mapping.
    candidates = [
        merge_meta[m] for m in merge_ids
        if m in merge_meta and (
            parse_references(merge_meta[m]["message"]) or "\n" in merge_meta[m]["message"]
        )
    ]
    if not candidates:
        return {}

    graph_text = git.text(["rev-list", "--parents", "-n", "20000", rev])
    graph: Dict[str, List[str]] = {}
    for line in graph_text.splitlines():
        parts = line.split()
        if parts:
            graph[parts[0]] = parts[1:]

    wanted = {c["sha"] for c in commits}
    result: Dict[str, dict] = {}

    # Determine first-parent positions to avoid walking the entire main history.
    first_parent_order = {}
    cur = rev
    pos = 0
    while cur in graph and cur not in first_parent_order:
        first_parent_order[cur] = pos
        pos += 1
        parents = graph[cur]
        if not parents:
            break
        cur = parents[0]

    budget = 100000
    for merge in reversed(candidates):
        if not wanted:
            break
        parents = merge["parents"]
        if len(parents) < 2:
            continue
        base_pos = first_parent_order.get(parents[0])
        stack = list(parents[1:])
        visited = set()
        while stack and budget > 0:
            node = stack.pop()
            if node in visited:
                continue
            visited.add(node)
            budget -= 1
            if base_pos is not None and node in first_parent_order and first_parent_order[node] >= base_pos:
                continue
            if node == parents[0]:
                continue
            if node in wanted:
                wanted.remove(node)
                result[node] = {
                    "sha": merge["sha"],
                    "short": merge["short"],
                    "subject": merge["subject"],
                    "message": merge["message"],
                    "date": merge["date"],
                }
            stack.extend(graph.get(node, []))
        if budget <= 0:
            break
    return result


def score_commit(c: dict, is_origin: bool, event_shas: set, surviving: int) -> None:
    score = 10
    reasons = []
    message = c["message"]
    matches = sorted(set(m.group(0).lower() for m in REASON_RE.finditer(message)))
    if matches:
        score += min(24, 8 + 4 * (len(matches) - 1))
        reasons.append("explains a reason")
    body = message.partition("\n")[2].strip()
    if len(body) >= 40:
        score += min(12, 4 + len(body) // 80)
        reasons.append("detailed message")
    if c["references"]:
        score += min(16, 8 + 2 * len(c["references"]))
        reasons.append("references issues or documents")
    if is_origin:
        score += 18
        reasons.append("earliest recorded change")
    if c["sha"] in event_shas:
        score += 18
        reasons.append("involved in revert or reintroduction")
    if surviving:
        score += min(15, 4 + surviving)
        reasons.append("still present in blame")
    added = [normalize(x) for x in c["_added"]]
    removed = [normalize(x) for x in c["_removed"]]
    whitespace_only = bool(added or removed) and "".join(added).replace(" ", "") == "".join(removed).replace(" ", "")
    c["cosmetic"] = bool(whitespace_only or COSMETIC_RE.search(c["subject"]))
    if c["cosmetic"]:
        score = min(score - 12, 8)
        reasons.append("formatting or minor cleanup")
    elif c.get("renamed") and not added and not removed:
        score -= 3
    c["score"] = max(0, score)
    c["score_reasons"] = reasons


def analyze(
    target: str,
    directory: Optional[str] = None,
    symbol: Optional[str] = None,
    lines: Optional[str] = None,
    rev: str = "HEAD",
    limit: int = 100,
    context: int = 3,
    ignore_whitespace: bool = False,
    as_of: Optional[str] = None,
    max_cochange_files: int = 50,
    github_repo: Optional[str] = None,
) -> dict:
    if limit < 0:
        raise WhyError("--limit must be zero or greater.")
    if context < 0 or context > 20:
        raise WhyError("--context must be between 0 and 20.")
    if max_cochange_files < 1:
        raise WhyError("--max-cochange-files must be at least 1.")

    git = open_repository(target, directory)
    requested_rev = rev
    commit = git.resolve(rev)
    path, inline_range, inline_symbol = locate(git, target, commit, directory)

    selections = sum(x is not None for x in (inline_range, inline_symbol, symbol, lines))
    if selections > 1:
        raise WhyError("Choose only one line range or symbol.")
    chosen_symbol = symbol if symbol is not None else inline_symbol
    chosen_range = inline_range
    if lines is not None:
        chosen_range = parse_range(lines)

    warnings: List[str] = []
    commit, deleted_warning = _deleted_revision(git, commit, path)
    if deleted_warning:
        warnings.append(deleted_warning)
    content = git.read_file(commit, path)
    source = split_lines(content)
    repo = detect_repo(git, github_repo)

    symbol_info = None
    if chosen_symbol is not None:
        symbol_info = find_symbol(path, content, chosen_symbol)
        chosen_range = (symbol_info["start"], symbol_info["end"])

    if chosen_range:
        start, end = chosen_range
        if end > len(source):
            raise WhyError(f"Line range {start}-{end} is outside {path}, which has {len(source)} line(s).")
        scope = "symbol" if symbol_info else "lines"
    else:
        start, end = (1, len(source)) if source else (0, 0)
        scope = "file"

    if git.text(["rev-parse", "--is-shallow-repository"], check=False).strip() == "true":
        warnings.append("This is a shallow clone; earlier history may be missing. Fetch more history for a complete dossier.")

    if not deleted_warning:
        status = git.run(
            ["diff", "--no-ext-diff", "--no-textconv", "--quiet", commit, "--", path],
            check=False,
        )
        if status.returncode == 1 and requested_rev == "HEAD":
            warnings.append(
                "The working tree differs from HEAD for this file. "
                "The dossier and its line numbers refer to the committed version."
            )

    common = ["--format=%x00%H", "-p", f"-U{context}"] + DIFF_FLAGS
    if ignore_whitespace:
        common.append("-w")
    limit_args = [f"--max-count={limit + 1}"] if limit else []

    if scope == "file":
        output = git.text(["log", "--follow"] + common + limit_args + [commit, "--", path])
    else:
        output = git.text(["log"] + common + limit_args + [f"-L{start},{end}:{path}", commit])

    records = parse_records(output)
    limited = bool(limit and len(records) > limit)
    if limited:
        records = records[:limit]
        warnings.append(f"History limited to the {limit} most recent changes. Use --limit 0 to include all history.")

    lineage = _lineage(git, commit, path)
    lineage_by_sha = {entry["sha"]: entry for entry in lineage}

    shas = [sha for sha, _ in records]
    rename_ids = [e["sha"] for e in lineage if e["status"] in ("R", "C")]
    # External reverts: a later commit may revert a change while changing other paths.
    external_ids = git.text([
        "log", "-i", "-E", "--grep=reverts? commit", "--format=%H", commit,
    ]).split()
    meta = git.metadata(shas + rename_ids + external_ids)

    commits: List[dict] = []
    for sha, rest in records:
        parsed = parse_diff(rest)
        m = dict(meta[sha])
        entry = lineage_by_sha.get(sha)
        current_path = parsed["new_path"] or (entry["new"] if entry else path)
        old_path = parsed["old_path"] or (entry["old"] if entry else current_path)
        if entry:
            current_path = entry["new"]
            old_path = entry["old"]
        renamed = bool((entry and entry["status"] in ("R", "C")) or parsed["renamed"])
        m.update({
            "path": current_path,
            "old_path": old_path,
            "renamed": renamed,
            "additions": len(parsed["added"]),
            "deletions": len(parsed["removed"]),
            "diff": limit_context(parsed["diff"], context) if scope != "file" else parsed["diff"],
            "references": parse_references(m["message"], repo),
            "_added": parsed["added"],
            "_removed": parsed["removed"],
        })
        if ignore_whitespace and not parsed["added"] and not parsed["removed"] and not renamed:
            continue
        commits.append(m)
    shas = [c["sha"] for c in commits]

    selected = set(shas)
    extra_reverts = []
    for sha in reversed(external_ids):
        if sha in selected or sha not in meta:
            continue
        ext = meta[sha]
        targets = [
            d["target"] for d in explicit_reverts(ext, [], known=shas)
            if d["target"] in selected
        ]
        if targets:
            extra_reverts.append({**ext, "targets": targets})
    events = detect_events(commits, extra_reverts)

    renames = []
    for e in reversed(lineage):
        if e["status"] in ("R", "C") and e["sha"] in meta:
            mm = meta[e["sha"]]
            renames.append({
                "commit": e["sha"],
                "date": mm["date"],
                "author": mm["author"],
                "old_path": e["old"],
                "new_path": e["new"],
                "subject": mm["subject"],
                "type": "copy" if e["status"] == "C" else "rename",
            })
    # Line history can discover moves through a copied file.
    known_renames = {r["commit"] for r in renames}
    for c in reversed(commits):
        if c["renamed"] and c["sha"] not in known_renames:
            renames.append({
                "commit": c["sha"], "date": c["date"], "author": c["author"],
                "old_path": c["old_path"], "new_path": c["path"],
                "subject": c["subject"], "type": "rename",
            })

    merges = _related_merges(git, commit, commits)
    for c in commits:
        merge = merges.get(c["sha"])
        c["merge"] = merge

    # Blame describes the committed revision.
    blame_lines: List[dict] = []
    if source:
        blame_args = ["blame", "--root", "--porcelain", "-L", f"{start},{end}"]
        if ignore_whitespace:
            blame_args.append("-w")
        ignore_file = git.root / ".git-blame-ignore-revs"
        if ignore_file.is_file():
            blame_args.append(f"--ignore-revs-file={ignore_file}")
        blame_args += [commit, "--", path]
        blame_lines = parse_blame(git.text(blame_args))

    now = parse_time(as_of) if as_of else datetime.now(timezone.utc)
    for b in blame_lines:
        b["age_days"] = max(0, (now - parse_time(b["date"])).days)

    surviving = Counter(b["sha"] for b in blame_lines)
    by_author: Dict[str, dict] = {}
    for b in blame_lines:
        a = by_author.setdefault(b["author"], {
            "author": b["author"], "lines": 0,
            "oldest": b["date"], "newest": b["date"],
        })
        a["lines"] += 1
        a["oldest"] = min(a["oldest"], b["date"])
        a["newest"] = max(a["newest"], b["date"])
    blame_authors = sorted(by_author.values(), key=lambda a: (-a["lines"], a["author"]))
    for a in blame_authors:
        a["percent"] = round(100.0 * a["lines"] / len(blame_lines), 1)

    buckets = {"under_30_days": 0, "30_to_179_days": 0, "180_to_364_days": 0, "365_days_or_more": 0}
    for b in blame_lines:
        age = b["age_days"]
        if age < 30:
            buckets["under_30_days"] += 1
        elif age < 180:
            buckets["30_to_179_days"] += 1
        elif age < 365:
            buckets["180_to_364_days"] += 1
        else:
            buckets["365_days_or_more"] += 1

    markers = find_markers(source, start, end, path, repo) if source else []

    references: Dict[tuple, dict] = {}

    def aggregate(ref: dict, sha: Optional[str], marker_line: Optional[int] = None):
        identity = reference_identity(ref)
        if identity not in references:
            references[identity] = {**ref, "commits": [], "relations": [], "marker_lines": []}
        item = references[identity]
        if sha:
            if sha not in item["commits"]:
                item["commits"].append(sha)
            if ref["relation"] not in item["relations"]:
                item["relations"].append(ref["relation"])
        if marker_line is not None and marker_line not in item["marker_lines"]:
            item["marker_lines"].append(marker_line)
        if item["kind"] == "issue_or_pr" and ref["kind"] != "issue_or_pr":
            item["kind"] = ref["kind"]
            item["url"] = ref["url"]
        if ref["relation"] == "closes":
            item["relation"] = "closes"

    for c in commits:
        for ref in c["references"]:
            aggregate(ref, c["sha"])
        if c["merge"]:
            for ref in parse_references(c["merge"]["message"], repo):
                aggregate(ref, c["sha"])
    for marker in markers:
        for ref in parse_references(marker["text"], repo):
            aggregate(ref, None, marker["line"])

    # Co-changing files, normalized across observed renames.
    changes = file_changes(git, shas)
    aliases = {path, *[c["path"] for c in commits], *[c["old_path"] for c in commits]}
    canonical: Dict[str, str] = {}
    co_counts: Counter = Counter()
    co_last: Dict[str, str] = {}
    eligible = 0
    skipped_large = 0
    skipped_initial = 0

    def canon(p: str) -> str:
        return canonical.get(p, p)

    for c in commits:
        changed = changes.get(c["sha"], [])
        own = {c["path"], c["old_path"]}
        if not c["parents"]:
            skipped_initial += 1
        elif len(changed) > max_cochange_files:
            skipped_large += 1
        else:
            eligible += 1
            others = set()
            for ch in changed:
                if ch["new"] in own or ch["old"] in own:
                    continue
                other = canon(ch["new"])
                if other not in aliases:
                    others.add(other)
            for other in others:
                co_counts[other] += 1
                if other not in co_last or c["date"] > co_last[other]:
                    co_last[other] = c["date"]
        for ch in changed:
            if ch["status"] == "R":
                canonical[ch["old"]] = canon(ch["new"])

    cochanged = [
        {
            "path": p,
            "commits": count,
            "percent": round(100.0 * count / eligible, 1) if eligible else 0.0,
            "last_changed": co_last[p],
        }
        for p, count in co_counts.items()
    ]
    cochanged.sort(key=lambda x: (-x["commits"], x["path"]))

    event_shas = set()
    for e in events:
        event_shas.add(e["commit"])
        event_shas.add(e["related"])
    for index, c in enumerate(commits):
        score_commit(c, not limited and index == len(commits) - 1, event_shas, surviving[c["sha"]])

    months: Dict[str, dict] = {}
    author_commits: Counter = Counter()
    for c in reversed(commits):
        month = c["date"][:7]
        item = months.setdefault(month, {"month": month, "commits": 0, "additions": 0, "deletions": 0})
        item["commits"] += 1
        item["additions"] += c["additions"]
        item["deletions"] += c["deletions"]
        author_commits[c["author"]] += 1

    dates = sorted(c["date"] for c in commits)
    additions = sum(c["additions"] for c in commits)
    deletions = sum(c["deletions"] for c in commits)
    churn = {
        "commits": len(commits),
        "additions": additions,
        "deletions": deletions,
        "total_changes": additions + deletions,
        "authors": [{"author": a, "commits": n} for a, n in sorted(author_commits.items(), key=lambda x: (-x[1], x[0]))],
        "first_change": dates[0] if dates else None,
        "last_change": dates[-1] if dates else None,
        "cosmetic_commits": sum(1 for c in commits if c["cosmetic"]),
        "by_month": [months[k] for k in sorted(months)],
        "history_limited": limited,
    }

    for c in commits:
        del c["_added"]
        del c["_removed"]

    return {
        "schema_version": 1,
        "target": {
            "path": path,
            "scope": scope,
            "start": start,
            "end": end,
            "symbol": symbol_info["name"] if symbol_info else None,
            "revision": commit,
            "requested_revision": requested_rev,
            "github_repo": repo,
        },
        "as_of": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "code": [{"line": n, "content": source[n - 1]} for n in range(start, end + 1)] if source else [],
        "churn": churn,
        "commits": commits,
        "blame": {"authors": blame_authors, "age": buckets, "lines": blame_lines},
        "references": list(references.values()),
        "events": events,
        "renames": renames,
        "cochanged": cochanged,
        "cochange_basis": {
            "eligible_commits": eligible,
            "skipped_large_commits": skipped_large,
            "skipped_root_commits": skipped_initial,
        },
        "markers": markers,
        "github": [],
        "warnings": warnings,
        "budget": {"max_chars": None, "truncated": False, "omitted_commits": 0, "shortened_commits": 0},
    }


def symbols_for(target: str, directory: Optional[str] = None, rev: str = "HEAD") -> List[dict]:
    git = open_repository(target, directory)
    commit = git.resolve(rev)
    path = git.normalize_path(target, directory=directory or str(git.cwd))
    commit, _ = _deleted_revision(git, commit, path)
    return list_symbols(path, git.read_file(commit, path))

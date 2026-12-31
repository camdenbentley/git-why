"""Load and save local issue discussions for offline dossiers."""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

from .gitio import WhyError
from .refs import validate_repo

TEXT_FIELDS = ("title", "state", "author", "url", "body")
OPTIONAL_TEXT = ("state_reason", "created_at", "closed_at")
FIELDS = set(TEXT_FIELDS + OPTIONAL_TEXT) | {
    "repo", "number", "ticket", "kind", "labels", "comments", "commits"
}
KINDS = ("issue", "pull_request", "issue_or_pr", "discussion", "ticket", "decision")


def _text(value, where: str, nullable: bool = False):
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        raise WhyError(f"{where} must be a string.")
    return value


def normalize_entry(raw, where: str) -> dict:
    if not isinstance(raw, dict):
        raise WhyError(f"{where} must be an object.")
    unknown = set(raw) - FIELDS
    if unknown:
        raise WhyError(f"{where}: unknown field(s): {', '.join(sorted(unknown))}.")
    result = {}
    for key in TEXT_FIELDS:
        result[key] = _text(raw.get(key, ""), f"{where}.{key}")
    if not result["state"]:
        result["state"] = "unknown"
    for key in OPTIONAL_TEXT:
        result[key] = _text(raw.get(key), f"{where}.{key}", nullable=True)

    number = raw.get("number")
    ticket = raw.get("ticket")
    repo = raw.get("repo")
    if number is not None:
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise WhyError(f"{where}.number must be a positive integer.")
        result["number"] = number
    if repo is not None:
        if not isinstance(repo, str) or not validate_repo(repo):
            raise WhyError(f"{where}.repo must be in OWNER/REPO form.")
        if number is None:
            raise WhyError(f"{where}.repo requires number.")
        result["repo"] = repo
    if ticket is not None:
        if not isinstance(ticket, str) or not ticket.strip():
            raise WhyError(f"{where}.ticket must be a nonempty string.")
        result["ticket"] = ticket.strip().upper()
    if number is not None and ticket is not None:
        raise WhyError(f"{where} cannot specify both number and ticket.")

    commits = raw.get("commits", [])
    if not isinstance(commits, list):
        raise WhyError(f"{where}.commits must be a list of commit hashes.")
    for sha in commits:
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{7,64}", sha):
            raise WhyError(f"{where}.commits must contain hexadecimal hashes of 7 to 64 characters.")
    if "commits" in raw:
        result["commits"] = list(dict.fromkeys(sha.lower() for sha in commits))
    if number is None and ticket is None and not commits and not result["url"]:
        raise WhyError(f"{where} needs number, ticket, commits, or url.")

    kind = raw.get("kind")
    if kind is None:
        kind = "issue_or_pr" if number is not None else (
            "ticket" if ticket is not None else "decision")
    if not isinstance(kind, str) or kind not in KINDS:
        raise WhyError(f"{where}.kind must be one of {', '.join(KINDS)}.")
    result["kind"] = kind

    labels = raw.get("labels", [])
    if not isinstance(labels, list) or any(not isinstance(x, str) for x in labels):
        raise WhyError(f"{where}.labels must be a list of strings.")
    result["labels"] = list(labels)

    comments = raw.get("comments", [])
    if not isinstance(comments, list):
        raise WhyError(f"{where}.comments must be a list.")
    result["comments"] = []
    for i, comment in enumerate(comments):
        cw = f"{where}.comments[{i}]"
        if not isinstance(comment, dict):
            raise WhyError(f"{cw} must be an object.")
        extra = set(comment) - {"author", "created_at", "body"}
        if extra:
            raise WhyError(f"{cw}: unknown field(s): {', '.join(sorted(extra))}.")
        if "body" not in comment:
            raise WhyError(f"{cw}.body is required.")
        result["comments"].append({
            "author": _text(comment.get("author", ""), f"{cw}.author"),
            "created_at": _text(comment.get("created_at"), f"{cw}.created_at", nullable=True),
            "body": _text(comment["body"], f"{cw}.body"),
        })
    return result


def identity(entry: dict) -> tuple:
    if "number" in entry:
        return ("number", entry.get("repo", "").lower(), entry["number"],
                entry["kind"] == "discussion")
    if "ticket" in entry:
        return ("ticket", entry["ticket"])
    if entry.get("url"):
        return ("url", entry["url"])
    return ("commits", tuple(entry["commits"]), entry["title"])


def strip_output(entry: dict) -> dict:
    result = copy.deepcopy(entry)
    for key in ("key", "matched_commits", "offline"):
        result.pop(key, None)
    return result


def load(path: str, archive_only: bool = False) -> Tuple[List[dict], List[str]]:
    p = Path(path).expanduser()
    try:
        with p.open("rb") as handle:
            raw = handle.read(20_000_001)
        if len(raw) > 20_000_000:
            raise WhyError(f"{path}: discussion file is larger than 20 MB.")
        data = json.loads(raw.decode("utf-8-sig"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise WhyError(f"{path}: cannot read discussion file: {exc}.") from None
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise WhyError(f"{path}: expected a discussion archive or git-why JSON dossier with schema_version 1.")
    warnings = []
    if "discussions" in data and "target" not in data:
        unknown = set(data) - {"schema_version", "discussions"}
        if unknown:
            raise WhyError(f"{path}: unknown archive field(s): {', '.join(sorted(unknown))}.")
        if not isinstance(data["discussions"], list):
            raise WhyError(f"{path}: discussions must be a list.")
        entries = [normalize_entry(e, f"{path}: discussions[{i}]")
                   for i, e in enumerate(data["discussions"])]
    elif not archive_only and isinstance(data.get("target"), dict) and isinstance(data.get("github"), list):
        entries = []
        groups = [("github", data["github"]), ("discussions", data.get("discussions", []))]
        for name, group in groups:
            if not isinstance(group, list):
                raise WhyError(f"{path}: {name} must be a list.")
            for i, entry in enumerate(group):
                where = f"{path}: {name}[{i}]"
                if not isinstance(entry, dict):
                    raise WhyError(f"{where} must be an object.")
                entries.append(normalize_entry(strip_output(entry), where))
        budget = data.get("budget") or {}
        if isinstance(budget, dict) and budget.get("truncated"):
            warnings.append(f"{path}: the source dossier was shortened; some discussion content may be missing.")
    else:
        expected = "a discussion archive" if archive_only else "a discussion archive or git-why JSON dossier"
        raise WhyError(f"{path}: expected {expected}.")
    return entries, warnings


def merge(entries: List[List[dict]]) -> List[dict]:
    result = {}
    for group in entries:
        for entry in group:
            key = identity(entry)
            if key in result and result[key] != entry:
                raise WhyError(f"Conflicting discussion entries for {_display(entry)}.")
            result[key] = entry
    return list(result.values())


def _display(entry: dict) -> str:
    if "number" in entry:
        return f'{entry.get("repo", "")}#{entry["number"]}'
    if "ticket" in entry:
        return entry["ticket"]
    return entry.get("url") or entry.get("title") or "untitled discussion"


def matches(entry: dict, ref: dict, local_repo: Optional[str]) -> bool:
    if entry.get("url") and ref.get("url") and entry["url"] == ref["url"]:
        return True
    if "ticket" in entry:
        return ref["kind"] == "ticket" and ref["id"].upper() == entry["ticket"]
    if "number" not in entry:
        return False
    if ref["kind"] not in ("issue", "pull_request", "issue_or_pr", "discussion"):
        return False
    if ref.get("url") and not ref.get("repo"):
        # A GitLab issue can have the same number but is a different discussion.
        return False
    if str(entry["number"]) != str(ref["id"]):
        return False
    if (entry["kind"] == "discussion") != (ref["kind"] == "discussion"):
        return False
    ref_repo = (ref.get("repo") or local_repo or "").lower()
    entry_repo = entry.get("repo", "").lower()
    if entry_repo:
        return not ref_repo or entry_repo == ref_repo
    return not ref_repo or ref_repo == (local_repo or "").lower()


def apply(dossier: dict, entries: List[dict]) -> List[int]:
    """Attach matching archived discussions; return indices of references covered by them."""
    local_repo = dossier["target"].get("github_repo")
    scores = {c["sha"]: c["score"] for c in dossier["commits"]}
    output = []
    covered = set()
    for entry in entries:
        selected = []
        for i, ref in enumerate(dossier["references"]):
            if not matches(entry, ref, local_repo):
                continue
            # Without a known repository, do not guess between archived repositories.
            ref_repo = ref.get("repo") or local_repo
            if not ref_repo and "number" in entry:
                alternatives = [
                    e for e in entries
                    if "number" in e and matches(e, ref, local_repo)
                ]
                if len(alternatives) > 1 and not (entry.get("url") and entry.get("url") == ref.get("url")):
                    warning = f"Ambiguous offline discussions for {ref['key']}; use --github-repo OWNER/REPO."
                    if warning not in dossier["warnings"]:
                        dossier["warnings"].append(warning)
                    continue
            selected.append(i)
            covered.add(i)

        linked = []
        for index in selected:
            for sha in dossier["references"][index]["commits"]:
                if sha not in linked:
                    linked.append(sha)
        for prefix in entry.get("commits", []):
            found = [sha for sha in scores if sha.startswith(prefix)]
            if len(found) > 1:
                dossier["warnings"].append(
                    f"Ambiguous commit {prefix} in offline discussion {_display(entry)}; use a longer hash.")
            elif found and found[0] not in linked:
                linked.append(found[0])

        direct = any(
            len([sha for sha in scores if sha.startswith(prefix)]) == 1
            for prefix in entry.get("commits", [])
        )
        if not selected and not direct:
            continue
        item = copy.deepcopy(entry)
        item["key"] = dossier["references"][selected[0]]["key"] if selected else _display(entry)
        item["matched_commits"] = linked
        item["offline"] = True
        output.append(item)
        if entry.get("url"):
            for index in selected:
                ref = dossier["references"][index]
                if not ref.get("url"):
                    ref["url"] = entry["url"]

    output.sort(key=lambda e: -max([scores.get(s, 0) for s in e["matched_commits"]] or [0]))
    dossier["discussions"] = output
    if entries and not output:
        dossier["warnings"].append("No offline discussions matched the selected code.")
    return sorted(covered)


def save(path: str, dossier: dict) -> None:
    """Merge the current discussions into an archive, preserving entries for other files."""
    p = Path(path).expanduser()
    existing: List[dict] = []
    if p.exists() or p.is_symlink():
        existing, _ = load(path, archive_only=True)
    combined = {identity(e): e for e in existing}
    for entry in list(dossier.get("discussions", [])) + list(dossier.get("github", [])):
        normalized = normalize_entry(strip_output(entry), "saved discussion")
        combined[identity(normalized)] = normalized
    if not combined:
        dossier["warnings"].append("No discussions were available; the discussion archive was not written.")
        return

    temp = None
    try:
        fd, temp = tempfile.mkstemp(prefix=".git-why-", dir=str(p.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"schema_version": 1, "discussions": list(combined.values())},
                      handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temp, str(p))
        temp = None
    finally:
        if temp is not None:
            os.unlink(temp)

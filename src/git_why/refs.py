"""Extract issue, pull request and ticket references from commit messages."""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

URL_RE = re.compile(r"""https?://[^\s<>"'`\]]+""", re.I)

GH_URL_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/([\w.-]+)/([\w.-]+)/(issues|pull|pulls|discussions)/(\d+)(?:[/?#].*)?$",
    re.I,
)
GL_URL_RE = re.compile(
    r"^https?://gitlab\.com/(.+?)/-/(issues|merge_requests)/(\d+)(?:[/?#].*)?$",
    re.I,
)
JIRA_URL_RE = re.compile(r"^https?://[^/]+/(?:browse|issues)/([A-Z][A-Z0-9_]+-\d+)(?:[/?#].*)?$")

REPO_REF_RE = re.compile(r"(?<![\w/.-])([\w.-]+)/([\w.-]+)#(\d+)\b")
LOCAL_RE = re.compile(r"(?<![\w&#/#])#(\d+)\b")
GH_RE = re.compile(r"(?<![\w-])GH-(\d+)\b", re.I)
JIRA_RE = re.compile(r"(?<![\w/.-])([A-Z][A-Z0-9_]{1,20}-[1-9]\d*)(?![\w-])")
NAMED_RE = re.compile(
    r"(?<![\w-])(issue|pull request|pull-request|pr|ticket)\s*(?:number\s*|no\.?\s*)?#?(\d+)\b",
    re.I,
)

# Standards and encodings that look like Jira keys.
NON_TICKETS = {
    "UTF", "SHA", "ISO", "RFC", "HTTP", "HTTPS", "TLS", "SSL", "AES", "RSA",
    "MD", "COVID", "IPV", "IP", "CRC", "ECMA", "PEP", "CVE", "CWE", "X",
    "ASCII", "ANSI", "API", "GPT", "ES", "PYTHON", "JDK", "JS",
    "USB", "PCI", "IEEE", "DIN", "EN", "IS", "WCAG", "PART", "STEP", "V",
    "VERSION", "PY", "ARM", "X86", "SIMD", "AVX", "SSE", "OAUTH",
    "BASE", "HTML", "CSS", "EC", "EIP", "GH", "PR", "ISSUE", "FIX", "TODO",
}

CLOSE_RE = r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)"
RELATION_RE = re.compile(
    r"(?<!\w)(?P<verb>" + CLOSE_RE + r"|reverts?|see(?:\s+also)?|refs?|references?|related(?:\s+to)?|part\s+of|addresses?|tracks?)"
    r"\s*:?[ \t]*$",
    re.I,
)


def _relation(verb: str) -> str:
    v = verb.lower()
    if re.fullmatch(CLOSE_RE, v):
        return "closes"
    if v.startswith("revert"):
        return "reverts"
    return "mentions"


def _trim_url(url: str) -> str:
    url = url.rstrip(".,;:!?'\"")
    while url.endswith(")") and url.count(")") > url.count("("):
        url = url[:-1].rstrip(".,;:!?")
    return url


def github_repo_from_url(url: str) -> Optional[str]:
    """Return owner/repo for common GitHub HTTPS, SSH and scp-style remotes."""
    url = url.strip()
    patterns = [
        r"^(?:https?|ssh|git)://(?:[^@/]+@)?(?:www\.)?github\.com(?::\d+)?/([^/]+)/([^/]+?)(?:\.git)?/?$",
        r"^(?:[^@/:]+@)?github\.com:([^/]+)/([^/]+?)(?:\.git)?/?$",
    ]
    for pattern in patterns:
        m = re.match(pattern, url, re.I)
        if m:
            return validate_repo(m.group(1) + "/" + m.group(2))
    return None


def validate_repo(repo: str) -> Optional[str]:
    if not repo or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        return None
    owner, name = repo.split("/")
    if owner in (".", "..") or name in (".", ".."):
        return None
    return repo


def parse_references(message: str, repo: Optional[str] = None) -> List[dict]:
    """Parse references, deduplicating equivalent mentions."""
    found: List[Tuple[int, int, dict]] = []
    occupied: List[Tuple[int, int]] = []

    def add(start: int, end: int, ref: dict) -> None:
        if any(start < b and end > a for a, b in occupied):
            return
        occupied.append((start, end))
        found.append((start, end, ref))

    def github(owner_repo: Optional[str], number: str, kind: str = "issue_or_pr", url: Optional[str] = None) -> dict:
        n = int(number)
        target = owner_repo or repo
        path = "pull" if kind == "pull_request" else "issues"
        link = url or (f"https://github.com/{target}/{path}/{n}" if target else None)
        key = f"{target}#{n}" if owner_repo and (not repo or owner_repo.lower() != repo.lower()) else f"#{n}"
        return {"key": key, "kind": kind, "id": str(n), "repo": target, "url": link, "relation": "mentions"}

    for m in URL_RE.finditer(message):
        url = _trim_url(m.group(0))
        end = m.start() + len(url)
        gh = GH_URL_RE.match(url)
        gl = GL_URL_RE.match(url)
        ji = JIRA_URL_RE.match(url)
        if gh and validate_repo(gh.group(1) + "/" + gh.group(2)):
            kind = {"issues": "issue", "pull": "pull_request", "pulls": "pull_request", "discussions": "discussion"}[gh.group(3).lower()]
            ref = github(gh.group(1) + "/" + gh.group(2), gh.group(4), kind, url)
        elif gl:
            ref = {
                "key": f"{gl.group(1)}{'!' if gl.group(2) == 'merge_requests' else '#'}{gl.group(3)}",
                "kind": "merge_request" if gl.group(2) == "merge_requests" else "issue",
                "id": gl.group(3), "repo": None, "url": url, "relation": "mentions",
            }
        elif ji:
            ref = {"key": ji.group(1), "kind": "ticket", "id": ji.group(1), "repo": None, "url": url, "relation": "mentions"}
        else:
            ref = {"key": url, "kind": "url", "id": url, "repo": None, "url": url, "relation": "mentions"}
        add(m.start(), end, ref)

    for m in REPO_REF_RE.finditer(message):
        target = validate_repo(m.group(1) + "/" + m.group(2))
        if target and int(m.group(3)) > 0:
            add(m.start(), m.end(), github(target, m.group(3)))

    for m in NAMED_RE.finditer(message):
        if int(m.group(2)) <= 0:
            continue
        label = m.group(1).lower()
        if label == "ticket":
            add(m.start(), m.end(), {
                "key": "ticket-" + m.group(2), "kind": "ticket", "id": m.group(2),
                "repo": None, "url": None, "relation": "mentions",
            })
            continue
        kind = "issue" if label == "issue" else "pull_request"
        add(m.start(), m.end(), github(None, m.group(2), kind))

    for pattern in (GH_RE, LOCAL_RE):
        for m in pattern.finditer(message):
            if int(m.group(1)) > 0:
                add(m.start(), m.end(), github(None, m.group(1)))

    for m in JIRA_RE.finditer(message):
        key = m.group(1)
        if key.rsplit("-", 1)[0] in NON_TICKETS:
            continue
        add(m.start(), m.end(), {
            "key": key, "kind": "ticket", "id": key, "repo": None,
            "url": None, "relation": "mentions",
        })

    found.sort(key=lambda item: item[0])
    previous_end = 0
    previous_relation = "mentions"
    for start, end, ref in found:
        prefix = message[max(0, start - 80):start]
        rel = RELATION_RE.search(prefix)
        if rel:
            ref["relation"] = _relation(rel.group("verb"))
        elif previous_end and re.fullmatch(r"\s*(?:,\s*(?:and\s+)?|and\s+|&\s*)", message[previous_end:start]):
            ref["relation"] = previous_relation
        previous_end = end
        previous_relation = ref["relation"]

    merged: Dict[tuple, dict] = {}
    priorities = {"mentions": 0, "reverts": 1, "closes": 2}
    for _, _, ref in found:
        identity = reference_identity(ref)
        if identity in merged:
            old = merged[identity]
            if priorities[ref["relation"]] > priorities[old["relation"]]:
                old["relation"] = ref["relation"]
            if old["kind"] == "issue_or_pr" and ref["kind"] != "issue_or_pr":
                old["kind"] = ref["kind"]
                old["url"] = ref["url"]
        else:
            merged[identity] = ref
    return list(merged.values())


def reference_identity(ref: dict) -> tuple:
    if ref.get("repo") and ref["kind"] in ("issue", "pull_request", "issue_or_pr", "discussion"):
        return ("github", ref["repo"].lower(), ref["id"], ref["kind"] == "discussion")
    if ref["kind"] == "ticket":
        return ("ticket", ref["key"])
    return (ref["kind"], ref["key"])

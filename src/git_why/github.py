"""Optional enrichment from the GitHub REST API."""

from __future__ import annotations

import json
import os
import socket
from typing import Callable, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import __version__
from .gitio import WhyError
from .refs import validate_repo

API = "https://api.github.com"


class _SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Transferred repositories redirect within the API. Never send credentials
        # to another host.
        if not newurl.startswith(API + "/"):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class GitHubStop(Exception):
    pass


def enrich(dossier: dict, limit: int = 20, comments: bool = False, timeout: float = 10.0,
           opener: Optional[Callable] = None, skip: Optional[List[int]] = None) -> dict:
    """Fetch referenced GitHub issues and pull requests, recording failures as warnings."""
    if limit < 1:
        raise WhyError("--github-limit must be at least 1.")
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    open_url = opener or build_opener(_SafeRedirect()).open

    def get(path: str):
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"git-why/{__version__}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            headers["Authorization"] = "Bearer " + token
        request = Request(API + path, headers=headers, method="GET")
        try:
            with open_url(request, timeout=timeout) as response:
                raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError("response too large")
            return json.loads(raw.decode("utf-8"))
        except HTTPError as exc:
            remaining = exc.headers.get("X-RateLimit-Remaining") if exc.headers else None
            retry = exc.headers.get("Retry-After") if exc.headers else None
            code = exc.code
            try:
                exc.close()
            except Exception:
                pass
            if code == 429 or (code == 403 and (remaining == "0" or retry)):
                raise GitHubStop("GitHub rate limit reached; remaining references were not fetched.") from None
            if code in (401, 403):
                raise GitHubStop(f"GitHub denied access (HTTP {code}); remaining references were not fetched.") from None
            raise WhyError(f"GitHub returned HTTP {code}") from None
        except (URLError, socket.timeout, TimeoutError, OSError) as exc:
            raise GitHubStop("Could not reach GitHub; showing local Git evidence only.") from None
        except (ValueError, UnicodeError):
            raise WhyError("GitHub returned an invalid response") from None

    skipped = set(skip or [])
    refs = [r for i, r in enumerate(dossier["references"]) if i not in skipped]
    scores = {c["sha"]: c["score"] for c in dossier["commits"]}
    refs.sort(key=lambda r: -max([scores.get(s, 0) for s in r["commits"]] or [0]))
    selected = []
    unresolved = 0
    for ref in refs:
        if ref["kind"] not in ("issue", "pull_request", "issue_or_pr"):
            continue
        repo = validate_repo(ref.get("repo") or dossier["target"].get("github_repo") or "")
        if not repo:
            unresolved += 1
            continue
        selected.append((ref, repo))

    if unresolved:
        dossier["warnings"].append(
            f"Could not determine a GitHub repository for {unresolved} reference(s). "
            "Use --github-repo OWNER/REPO."
        )
    if len(selected) > limit:
        dossier["warnings"].append(
            f"GitHub lookup limited to {limit} of {len(selected)} references; increase --github-limit to fetch more."
        )

    fetched = []
    for ref, repo in selected[:limit]:
        owner, name = repo.split("/")
        endpoint = f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}/issues/{int(ref['id'])}"
        try:
            data = get(endpoint)
            if not isinstance(data, dict):
                raise WhyError("GitHub returned an unexpected response")
            pr = data.get("pull_request")
            is_pr = isinstance(pr, dict)
            state = data.get("state") or "unknown"
            if is_pr and pr.get("merged_at"):
                state = "merged"
            elif is_pr and state == "closed":
                state = "closed without merging"
            user = data.get("user") or {}
            body = data.get("body") or ""
            item = {
                "key": ref["key"],
                "repo": repo,
                "number": int(ref["id"]),
                "kind": "pull_request" if is_pr else "issue",
                "title": str(data.get("title") or ""),
                "state": state,
                "state_reason": data.get("state_reason"),
                "author": str(user.get("login") or "") if isinstance(user, dict) else "",
                "url": str(data.get("html_url") or ref.get("url") or ""),
                "created_at": data.get("created_at"),
                "closed_at": data.get("closed_at"),
                "labels": [
                    str(label.get("name", "")) if isinstance(label, dict) else str(label)
                    for label in (data.get("labels") or [])
                ],
                "body": str(body),
                "comments": [],
            }
            fetched.append(item)
            ref["kind"] = item["kind"]
            if item["url"]:
                ref["url"] = item["url"]
            if comments and data.get("comments"):
                try:
                    discussion = get(endpoint + "/comments?per_page=30")
                    if isinstance(discussion, list):
                        for comment in discussion:
                            if isinstance(comment, dict):
                                author = comment.get("user") or {}
                                item["comments"].append({
                                    "author": str(author.get("login") or "") if isinstance(author, dict) else "",
                                    "created_at": comment.get("created_at"),
                                    "body": str(comment.get("body") or ""),
                                })
                        if int(data.get("comments") or 0) > len(item["comments"]):
                            dossier["warnings"].append(
                                f"Only some comments for {repo}#{ref['id']} were fetched."
                            )
                except WhyError as exc:
                    dossier["warnings"].append(f"{repo}#{ref['id']} comments: {exc}.")
        except WhyError as exc:
            dossier["warnings"].append(f"{repo}#{ref['id']}: {exc}.")
        except GitHubStop as exc:
            dossier["warnings"].append(str(exc))
            break
    dossier["github"] = fetched
    return dossier

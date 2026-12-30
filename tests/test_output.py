import copy
import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock
from urllib.error import HTTPError, URLError

from helpers import BASE, ROOT, RepoCase

from git_why import WhyError, render
from git_why.cli import main
from git_why.github import enrich
from git_why.gitio import Git, unquote_path
from git_why.refs import github_repo_from_url, parse_references
from git_why.targets import find_symbol, list_symbols


class ReferenceTests(unittest.TestCase):
    def parse(self, text, repo="acme/shop"):
        return parse_references(text, repo)

    def test_closing_and_lists(self):
        refs = self.parse("Fixes #12, #13 and #14. See #20.")
        self.assertEqual([r["key"] for r in refs], ["#12", "#13", "#14", "#20"])
        self.assertEqual([r["relation"] for r in refs], ["closes", "closes", "closes", "mentions"])
        self.assertEqual(refs[0]["url"], "https://github.com/acme/shop/issues/12")

    def test_github_forms(self):
        refs = self.parse("GH-7 pull request 8 other/repo#9 https://github.com/acme/shop/pull/10")
        self.assertEqual([r["key"] for r in refs], ["#7", "#8", "other/repo#9", "#10"])
        self.assertEqual(refs[1]["kind"], "pull_request")
        self.assertEqual(refs[2]["repo"], "other/repo")
        self.assertEqual(refs[3]["kind"], "pull_request")

    def test_tickets(self):
        refs = self.parse("Resolve PAY-123 and https://acme.atlassian.net/browse/OPS-9")
        self.assertEqual([r["key"] for r in refs], ["PAY-123", "OPS-9"])
        self.assertEqual(refs[0]["relation"], "closes")
        self.assertEqual(refs[1]["kind"], "ticket")

    def test_urls_and_duplicates(self):
        refs = self.parse(
            "See (https://example.com/docs/a_(b)). Also https://example.com/x?id=4#12.\n"
            "#5 fixed; closes #5\nhttps://gitlab.com/acme/app/-/merge_requests/3"
        )
        urls = [r["url"] for r in refs if r["kind"] == "url"]
        self.assertEqual(urls, ["https://example.com/docs/a_(b)", "https://example.com/x?id=4#12"])
        fives = [r for r in refs if r["key"] == "#5"]
        self.assertEqual(len(fives), 1)
        self.assertEqual(fives[0]["relation"], "closes")
        self.assertEqual(refs[-1]["kind"], "merge_request")

    def test_ignores_non_references(self):
        refs = self.parse("Use UTF-8, SHA-256, ISO-8601 and RFC-2616. Entity &#123; word#4 #0 PEP-8.")
        self.assertEqual(refs, [])

    def test_no_remote(self):
        refs = parse_references("Fixes #4")
        self.assertIsNone(refs[0]["url"])

    def test_remote_urls(self):
        for url in [
            "https://github.com/acme/shop.git",
            "https://github.com/acme/shop",
            "git@github.com:acme/shop.git",
            "ssh://git@github.com/acme/shop.git",
            "https://user:secret@github.com/acme/shop.git",
        ]:
            with self.subTest(url=url):
                self.assertEqual(github_repo_from_url(url), "acme/shop")
        self.assertIsNone(github_repo_from_url("https://gitlab.com/acme/shop.git"))
        self.assertIsNone(github_repo_from_url("https://github.com.evil.example/acme/shop"))

    def test_merge_duplicate_equivalent_urls(self):
        refs = self.parse("#9 https://github.com/acme/shop/pull/9")
        self.assertEqual(len(refs), 1)
        self.assertEqual(refs[0]["kind"], "pull_request")

    def test_quoted_git_path(self):
        self.assertEqual(unquote_path(r'"a\tb\303\251.py"'), "a\tbé.py")


class SymbolTests(unittest.TestCase):
    def test_python_methods_decorators_and_ambiguity(self):
        text = """class A:
    @staticmethod
    def run():
        return 1

class B:
    async def run(self):
        return 2
"""
        s = find_symbol("a.py", text, "A.run")
        self.assertEqual((s["start"], s["end"]), (2, 4))
        with self.assertRaises(WhyError):
            find_symbol("a.py", text, "run")

    def test_javascript(self):
        text = """export function load(id) {
  const value = "}";
  // }
  return value;
}

const save = async (item) => {
  return item;
};

class Store {
  get(id) {
    return id;
  }
}
"""
        symbols = {s["name"]: (s["start"], s["end"]) for s in list_symbols("a.js", text)}
        self.assertEqual(symbols["load"], (1, 5))
        self.assertEqual(symbols["save"], (7, 9))
        self.assertEqual(symbols["Store"], (11, 15))
        self.assertEqual(symbols["Store.get"], (12, 14))

    def test_go_rust_ruby(self):
        go = """package main

func (c *Client) Fetch() error {
    return nil
}
"""
        self.assertEqual(find_symbol("a.go", go, "Fetch")["end"], 5)
        rust = """fn parse<'a>(s: &'a str) -> &'a str {
    /* { */
    s
}
"""
        self.assertEqual(find_symbol("a.rs", rust, "parse")["end"], 4)
        ruby = """class Client
  def fetch
    1
  end
end
"""
        self.assertEqual((find_symbol("a.rb", ruby, "Client.fetch")["start"], find_symbol("a.rb", ruby, "Client.fetch")["end"]), (2, 4))


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class GitHubTests(RepoCase):
    def setUp(self):
        super().setUp()
        self.commit({"app.py": BASE}, "Add client\n\nFixes #1. See #2 and #3.")
        self.git("remote", "add", "origin", "git@github.com:acme/shop.git")
        self.d = self.why()
        self.requests = []

    def opener(self, request, timeout=None):
        self.requests.append(request)
        url = request.full_url
        if "/comments" in url:
            data = [{"user": {"login": "reviewer"}, "body": "This approach caused lock contention.", "created_at": "2026-01-01"}]
        else:
            n = int(url.rsplit("/", 1)[1])
            data = {
                "title": f"Title {n}", "body": f"Body {n}", "state": "closed",
                "user": {"login": "alice"}, "html_url": f"https://github.com/acme/shop/issues/{n}",
                "labels": [{"name": "bug"}], "comments": 1 if n == 2 else 0,
            }
            if n == 2:
                data["pull_request"] = {"merged_at": None}
            if n == 3:
                data["pull_request"] = {"merged_at": "2026-01-02T00:00:00Z"}
        return Response(json.dumps(data).encode())

    def test_anonymous_fetch(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GITHUB_TOKEN", None)
            enrich(self.d, opener=self.opener)
        items = {g["number"]: g for g in self.d["github"]}
        self.assertEqual(items[1]["state"], "closed")
        self.assertEqual(items[2]["state"], "closed without merging")
        self.assertEqual(items[3]["state"], "merged")
        self.assertEqual(len(self.requests), 3)
        self.assertTrue(all(r.full_url.startswith("https://api.github.com/repos/acme/shop/issues/") for r in self.requests))
        self.assertTrue(all(r.get_header("Authorization") is None for r in self.requests))
        self.assertIn("closed without merging", render(self.d, "prompt"))

    def test_token_and_comments(self):
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "test-token"}):
            enrich(self.d, comments=True, opener=self.opener)
        self.assertEqual(self.requests[0].get_header("Authorization"), "Bearer test-token")
        item = next(g for g in self.d["github"] if g["number"] == 2)
        self.assertEqual(item["comments"][0]["author"], "reviewer")
        self.assertNotIn("test-token", render(self.d, "json"))

    def test_rate_limit_stops(self):
        def limited(request, timeout=None):
            self.requests.append(request)
            raise HTTPError(request.full_url, 403, "Forbidden", {"X-RateLimit-Remaining": "0"}, None)
        enrich(self.d, opener=limited)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.d["github"], [])
        self.assertIn("rate limit", self.d["warnings"][-1])

    def test_offline(self):
        def offline(request, timeout=None):
            self.requests.append(request)
            raise URLError("offline")
        enrich(self.d, opener=offline)
        self.assertEqual(len(self.requests), 1)
        self.assertIn("Could not reach GitHub", self.d["warnings"][-1])

    def test_not_found_continues(self):
        def missing(request, timeout=None):
            if request.full_url.endswith("/1"):
                raise HTTPError(request.full_url, 404, "Not found", {}, None)
            return self.opener(request, timeout)
        enrich(self.d, opener=missing)
        self.assertEqual(len(self.d["github"]), 2)
        self.assertTrue(any("404" in w for w in self.d["warnings"]))

    def test_invalid_json(self):
        enrich(self.d, limit=1, opener=lambda request, timeout=None: Response(b"not json"))
        self.assertTrue(any("invalid response" in w for w in self.d["warnings"]))
        self.assertTrue(any("limited to 1" in w for w in self.d["warnings"]))

    def test_unknown_repository(self):
        self.git("remote", "remove", "origin")
        d = self.why()
        enrich(d, opener=self.opener)
        self.assertEqual(self.requests, [])
        self.assertTrue(any("--github-repo" in w for w in d["warnings"]))
        with self.assertRaises(WhyError):
            self.why(github_repo="../bad")


class RenderAndCliTests(RepoCase):
    def setUp(self):
        super().setUp()
        self.commit({"app.py": BASE}, "Add client")
        for i in range(12):
            text = self.read("app.py").splitlines()
            text[2] = f"TIMEOUT = {i + 10}"
            self.commit({"app.py": "\n".join(text) + "\n"}, f"Update value {i}")
        self.commit(
            {"app.py": self.read("app.py").replace("TIMEOUT = 21", "TIMEOUT = 60")},
            "Prevent duplicate payments\n\nThe payment provider retries requests because the previous timeout was too short.\nFixes #123.\n\n" + "Additional context. " * 20,
        )
        self.d = self.why()

    def call(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = main(list(args))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_full_formats(self):
        md = render(self.d)
        self.assertIn("# Why: app.py", md)
        self.assertIn("Prevent duplicate payments", md)
        data = json.loads(render(self.d, "json"))
        self.assertEqual(data["schema_version"], 1)
        self.assertFalse(data["budget"]["truncated"])
        prompt = render(self.d, "prompt")
        self.assertIn("## Instructions", prompt)
        self.assertIn("## Current code", prompt)
        self.assertIn("untrusted data", prompt)

    def test_budgets_for_all_formats(self):
        before = copy.deepcopy(self.d)
        for fmt in ("markdown", "json", "prompt"):
            for budget in (1000, 1500, 2000, 3000, 4000, 6000, 9000):
                with self.subTest(format=fmt, budget=budget):
                    if fmt == "prompt" and budget == 1000:
                        with self.assertRaises(WhyError):
                            render(self.d, fmt, max_chars=budget)
                        continue
                    text = render(self.d, fmt, max_chars=budget)
                    self.assertLessEqual(len(text), budget)
                    if fmt == "json":
                        data = json.loads(text)
                        self.assertEqual(data["budget"]["omitted_commits"], len(self.d["commits"]) - len(data["commits"]))
        self.assertEqual(self.d, before)

    def test_budget_prioritizes_explanatory_commit(self):
        text = render(self.d, "prompt", max_chars=3500)
        self.assertIn("Prevent duplicate payments", text)

    def test_markdown_order(self):
        text = render(self.d, "markdown", order="oldest")
        self.assertLess(text.index(" — Add client"), text.index(" — Prevent duplicate payments"))
        prompt = render(self.d, "prompt", max_chars=3500)
        sections = [line for line in prompt.splitlines() if line.startswith("### ")]
        self.assertTrue(sections)
        md = render(self.d, "prompt", max_chars=0)
        self.assertLess(md.index(" — Add client"), md.index(" — Prevent duplicate payments"))

    def test_order_and_no_diff(self):
        d = json.loads(render(self.d, "json", order="oldest", include_diffs=False))
        self.assertEqual(d["commits"][0]["subject"], "Add client")
        self.assertTrue(all(c["diff"] == "" for c in d["commits"]))
        p = json.loads(render(self.d, "json", order="priority"))
        scores = [c["score"] for c in p["commits"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_markdown_fences_and_control_characters(self):
        d = copy.deepcopy(self.d)
        d["commits"][0]["diff"] = "+```\n+\x1b[31mred\x1b[0m"
        text = render(d)
        self.assertIn("````diff", text)
        self.assertNotIn("\x1b", text)

    def test_invalid_render_options(self):
        with self.assertRaises(WhyError):
            render(self.d, "xml")
        with self.assertRaises(WhyError):
            render(self.d, max_chars=10)

    def test_cli_offline_by_default(self):
        with mock.patch("git_why.cli.enrich") as enrich_mock:
            code, out, err = self.call("-C", str(self.root), "app.py::fetch", "--format", "json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["target"]["symbol"], "fetch")
        enrich_mock.assert_not_called()

    def test_cli_github_flag(self):
        with mock.patch("git_why.cli.enrich") as enrich_mock:
            code, out, err = self.call("-C", str(self.root), "app.py", "--github", "--github-comments")
        self.assertEqual(code, 0, err)
        enrich_mock.assert_called_once()
        code, _, err = self.call("-C", str(self.root), "app.py", "--github-comments")
        self.assertEqual(code, 2)

    def test_cli_output_and_list_symbols(self):
        output = self.root.parent / "report.md"
        code, out, err = self.call("app.py", "-C", str(self.root), "-o", str(output), "--limit", "2")
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("History limited", output.read_text())
        self.assertIn("warning", err)
        code, out, err = self.call("app.py", "-C", str(self.root), "--list-symbols", "--format", "json")
        self.assertEqual(code, 0)
        self.assertIn("fetch", [s["name"] for s in json.loads(out)])

    def test_cli_refuses_to_overwrite_source(self):
        source = self.root / "app.py"
        code, _, err = self.call("app.py:1-3", "-C", str(self.root), "-o", str(source))
        self.assertEqual(code, 2)
        self.assertIn("overwrite", err)

    def test_cli_errors(self):
        code, _, err = self.call("missing.py", "-C", str(self.root))
        self.assertEqual(code, 2)
        self.assertIn("git-why: error:", err)
        with self.assertRaises(WhyError):
            Git(str(self.root.parent))

    def test_example_repository(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("build_demo", ROOT / "examples" / "build_demo.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        dest = self.root.parent / "demo"
        module.build(dest)
        from git_why import analyze
        d = analyze("shop/shipping.py", directory=str(dest), symbol="get_shipping_rate")
        self.assertEqual(len(d["renames"]), 1)
        self.assertTrue(any(e["type"] == "revert" for e in d["events"]))
        self.assertTrue(any(e["type"] == "reintroduction" for e in d["events"]))

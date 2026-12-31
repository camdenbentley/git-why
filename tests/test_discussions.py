import contextlib
import io
import json
from unittest import mock

from helpers import RepoCase

from git_why import WhyError, render
from git_why.cli import main
from git_why import discussions


class DiscussionTests(RepoCase):
    def setUp(self):
        super().setUp()
        self.git("remote", "add", "origin", "https://github.com/acme/shop.git")
        self.sha = self.commit(
            {"app.py": "TIMEOUT = 30\n"},
            "Increase timeout\n\nFixes #42 and other/repo#7. See SHOP-101.",
        )
        self.archive = self.root.parent / "discussions.json"

    def store(self, entries, path=None):
        path = path or self.archive
        path.write_text(json.dumps({"schema_version": 1, "discussions": entries}), encoding="utf-8")
        return path

    def call(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(["-C", str(self.root), "app.py", *map(str, args)])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def data(self, *args):
        code, out, err = self.call("--format", "json", *args)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_offline_matching_and_rendering(self):
        self.store([
            {"repo": "ACME/shop", "number": 42, "title": "Timeout issue",
             "body": "Carrier was slow.", "comments": [{"author": "Bob", "body": "Use 30 seconds."}]},
            {"ticket": "SHOP-101", "title": "Shipping decision"},
            {"repo": "acme/shop", "number": 7, "title": "Wrong repository"},
            {"repo": "other/repo", "number": 7, "title": "External issue"},
            {"commits": [self.sha[:8]], "title": "Architecture decision"},
        ])
        with mock.patch("git_why.github.build_opener", side_effect=AssertionError("network used")):
            d = self.data("--discussions", self.archive)
        titles = {e["title"] for e in d["discussions"]}
        self.assertEqual(titles, {"Timeout issue", "Shipping decision", "External issue", "Architecture decision"})
        self.assertEqual(d["github"], [])
        for fmt in ("markdown", "prompt"):
            text = render(d, format=fmt)
            self.assertIn("## Offline discussions", text)
            self.assertIn("Use 30 seconds.", text)

    def test_reuse_saved_dossier(self):
        self.store([{"number": 42, "title": "Local issue", "body": "Original discussion"}])
        d = self.data("--discussions", self.archive)
        saved = self.root.parent / "dossier.json"
        saved.write_text(json.dumps(d), encoding="utf-8")
        again = self.data("--discussions", saved)
        self.assertEqual(again["discussions"], d["discussions"])
        d["budget"]["truncated"] = True
        saved.write_text(json.dumps(d), encoding="utf-8")
        again = self.data("--discussions", saved)
        self.assertTrue(any("shortened" in w for w in again["warnings"]))

    def fake_github(self):
        requests = []

        def open_url(request, timeout=None):
            url = request.full_url
            requests.append(url)
            number = int(url.rsplit("/", 1)[1])
            response = io.BytesIO(json.dumps({
                "title": f"Fetched {number}", "body": "Fetched explanation", "state": "open"
            }).encode())
            return response

        opener = mock.Mock()
        opener.open.side_effect = open_url
        return opener, requests

    def test_save_merge_and_reuse(self):
        self.store([{"number": 99, "title": "Unrelated discussion to preserve"}])
        opener, requests = self.fake_github()
        with mock.patch("git_why.github.build_opener", return_value=opener):
            self.data("--github", "--save-discussions", self.archive, "--max-chars", "1000")
        self.assertEqual(len(requests), 2)
        saved = json.loads(self.archive.read_text())["discussions"]
        self.assertEqual({e["number"] for e in saved}, {99, 42, 7})
        restored = self.data("--discussions", self.archive)
        self.assertEqual({e["body"] for e in restored["discussions"]}, {"Fetched explanation"})

    def test_offline_entries_skip_network_lookup(self):
        self.store([{"number": 42, "title": "Archived"}])
        opener, requests = self.fake_github()
        with mock.patch("git_why.github.build_opener", return_value=opener):
            d = self.data("--discussions", self.archive, "--github")
        self.assertEqual(requests, ["https://api.github.com/repos/other/repo/issues/7"])
        self.assertEqual(d["discussions"][0]["title"], "Archived")
        self.assertEqual(d["github"][0]["title"], "Fetched 7")

    def test_no_remote_and_ambiguity(self):
        self.git("remote", "remove", "origin")
        self.store([
            {"repo": "acme/one", "number": 42, "title": "One"},
            {"repo": "acme/two", "number": 42, "title": "Two"},
        ])
        d = self.data("--discussions", self.archive)
        self.assertEqual(d["discussions"], [])
        self.assertTrue(any("Ambiguous offline discussions" in w for w in d["warnings"]))
        d = self.data("--discussions", self.archive, "--github-repo", "acme/two")
        self.assertEqual([e["title"] for e in d["discussions"]], ["Two"])

    def test_gitlab_does_not_match_github_number(self):
        self.commit({"app.py": "TIMEOUT = 40\n"}, "See https://gitlab.com/acme/app/issues/80")
        d = self.why()
        refs = [r for r in d["references"] if r.get("url") and "gitlab.com" in r["url"]]
        self.assertTrue(refs)
        entries = [discussions.normalize_entry({"number": 80, "title": "GitHub"}, "test")]
        discussions.apply(d, entries)
        self.assertEqual(d["discussions"], [])

    def test_invalid_and_conflicting_archives(self):
        for entry in [
            {"title": "No identifier"},
            {"number": True},
            {"number": 1, "repo": "../bad"},
            {"number": 1, "comments": "bad"},
            {"commits": ["xyz"]},
            {"number": 1, "titel": "Typo"},
        ]:
            with self.subTest(entry=entry):
                self.store([entry])
                code, _, err = self.call("--discussions", self.archive)
                self.assertEqual(code, 2)
                self.assertIn("git-why: error:", err)
        self.store([{"number": 42, "title": "One"}])
        other = self.store([{"number": 42, "title": "Two"}], self.root.parent / "other.json")
        code, _, err = self.call("--discussions", self.archive, "--discussions", other)
        self.assertEqual(code, 2)
        self.assertIn("Conflicting", err)

    def test_protect_files(self):
        self.store([{"number": 42, "title": "One"}])
        original = self.archive.read_text()
        code, _, err = self.call("--discussions", self.archive, "-o", self.archive)
        self.assertEqual(code, 2)
        self.assertIn("overwrite", err)
        self.assertEqual(self.archive.read_text(), original)

        source = self.root / "app.py"
        with mock.patch("git_why.cli.enrich") as fetch:
            code, _, err = self.call("--github", "--save-discussions", source)
        self.assertEqual(code, 2)
        fetch.assert_not_called()
        self.assertEqual(source.read_text(), "TIMEOUT = 30\n")

        unrelated = self.root.parent / "notes.txt"
        unrelated.write_text("keep me", encoding="utf-8")
        code, _, _ = self.call("--discussions", self.archive, "--save-discussions", unrelated)
        self.assertEqual(code, 2)
        self.assertEqual(unrelated.read_text(), "keep me")
        self.assertEqual(self.call("--save-discussions", self.archive)[0], 2)

    def test_budget_reduces_offline_discussions(self):
        self.store([{"number": 42, "title": "Large", "body": "long discussion " * 1000,
                     "comments": [{"body": "comment " * 500}]}])
        d = self.data("--discussions", self.archive)
        for fmt in ("markdown", "json", "prompt"):
            text = render(d, format=fmt, max_chars=2000)
            self.assertLessEqual(len(text), 2000)
            if fmt == "json":
                json.loads(text)
        missing = self.root.parent / "missing.json"
        with self.assertRaises(WhyError):
            discussions.load(str(missing))

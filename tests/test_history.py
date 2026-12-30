import json
import unittest

from helpers import BASE, RepoCase
from git_why import WhyError


class HistoryTests(RepoCase):
    def setUp(self):
        super().setUp()
        self.first = self.commit({"app.py": BASE, "test_app.py": "initial test\n"}, "Add request client\n\nThe service needs a timeout. Fixes #12.")
        self.second = self.commit(
            {"app.py": BASE.replace("TIMEOUT = 5", "TIMEOUT = 30"), "test_app.py": "updated test\n"},
            "Increase timeout\n\nThe upstream API is slow during peak hours. PAY-42",
            author="Bob",
        )
        self.third = self.commit(
            {"app.py": self.read("app.py").replace('return "nothing to see"', 'return "changed value"')},
            "Change unrelated function",
        )

    def test_whole_file(self):
        d = self.why()
        self.assertEqual(self.subjects(d), ["Change unrelated function", "Increase timeout", "Add request client"])
        c = d["commits"][1]
        self.assertEqual(c["author"], "Bob")
        self.assertEqual(c["date"], "2026-01-02T12:00:00Z")
        self.assertEqual(c["sha"], self.second)
        self.assertIn("-TIMEOUT = 5", c["diff"])
        self.assertIn("+TIMEOUT = 30", c["diff"])
        self.assertEqual((c["additions"], c["deletions"]), (1, 1))
        self.assertEqual(d["target"]["scope"], "file")

    def test_range(self):
        d = self.why("app.py:3-3")
        self.assertEqual(self.subjects(d), ["Increase timeout", "Add request client"])
        self.assertNotIn("changed value", json.dumps(d["commits"]))
        self.assertEqual(d["churn"]["additions"], 2)
        self.assertEqual(d["churn"]["deletions"], 1)

    def test_single_line_and_separate_option(self):
        a = self.why("app.py:3")
        b = self.why("app.py", lines="3-3")
        self.assertEqual(a["commits"], b["commits"])

    def test_symbol_function(self):
        d = self.why("app.py", symbol="fetch")
        self.assertEqual(self.subjects(d), ["Add request client"])
        self.assertEqual(d["target"]["symbol"], "fetch")
        self.assertEqual((d["target"]["start"], d["target"]["end"]), (6, 8))

    def test_inline_symbol_and_constant(self):
        d = self.why("app.py::TIMEOUT")
        self.assertEqual(self.subjects(d), ["Increase timeout", "Add request client"])

    def test_symbol_moves_with_inserted_lines(self):
        self.commit({"app.py": "# new header\n# another line\n" + self.read("app.py")}, "Add header")
        self.commit({"app.py": self.read("app.py").replace("return response.json()", "return response.json() or {}")}, "Handle empty responses")
        d = self.why("app.py", symbol="fetch")
        self.assertEqual(self.subjects(d), ["Handle empty responses", "Add request client"])

    def test_blame(self):
        d = self.why("app.py:3-8")
        lines = {b["line"]: b for b in d["blame"]["lines"]}
        self.assertEqual(lines[3]["author"], "Bob")
        self.assertEqual(lines[3]["age_days"], 29)
        self.assertEqual(lines[6]["age_days"], 30)
        self.assertEqual(lines[6]["author"], "Alice")
        self.assertEqual(sum(a["lines"] for a in d["blame"]["authors"]), 6)
        self.assertEqual(d["blame"]["age"]["under_30_days"], 1)
        self.assertEqual(d["blame"]["age"]["30_to_179_days"], 5)

    def test_churn(self):
        self.commit({"app.py": self.read("app.py").replace("TIMEOUT = 30", "TIMEOUT   =   30")}, "Format app", date="2026-01-30T00:00:00Z")
        d = self.why()
        self.assertEqual(d["churn"]["commits"], 4)
        self.assertEqual(d["churn"]["cosmetic_commits"], 1)
        self.assertEqual(d["churn"]["authors"][0], {"author": "Alice", "commits": 3})
        self.assertEqual(d["churn"]["by_month"][0]["month"], "2026-01")

    def test_ignore_whitespace(self):
        self.commit({"app.py": self.read("app.py").replace("TIMEOUT = 30", "TIMEOUT=30").replace("    return response", "        return response")}, "Reindent")
        normal = self.why()
        ignored = self.why(ignore_whitespace=True)
        self.assertIn("Reindent", self.subjects(normal))
        self.assertNotIn("Reindent", self.subjects(ignored))

    def test_limit(self):
        d = self.why(limit=1)
        self.assertEqual(len(d["commits"]), 1)
        self.assertTrue(d["churn"]["history_limited"])
        self.assertTrue(any("--limit 0" in w for w in d["warnings"]))
        self.assertEqual(len(self.why(limit=0)["commits"]), 3)

    def test_revision(self):
        d = self.why(rev=self.first)
        self.assertEqual(len(d["commits"]), 1)
        self.assertIn("TIMEOUT = 5", d["code"][2]["content"])

    def test_subdirectory_and_absolute_paths(self):
        self.commit({"pkg/mod.py": "value = 1\n"}, "Add module")
        d = self.why("mod.py", directory=str(self.root / "pkg"))
        self.assertEqual(d["target"]["path"], "pkg/mod.py")
        d2 = self.why(str(self.root / "pkg/mod.py"))
        self.assertEqual(d2["target"]["path"], "pkg/mod.py")

    def test_dirty_worktree_warning(self):
        self.write("app.py", "# dirty\n" + self.read("app.py"))
        d = self.why()
        self.assertTrue(any("working tree" in w for w in d["warnings"]))
        self.assertEqual(d["code"][0]["content"], "import os")
        self.assertTrue(self.read("app.py").startswith("# dirty"))

    def test_markers_only_in_range(self):
        text = self.read("app.py").replace(
            "    return response.json()",
            "    # FIXME: retry on timeout (#88)\n    # TODO: document this\n    return response.json()",
        )
        text += "\n# HACK: outside selection\nTODO_LIST = []\n"
        self.commit({"app.py": text}, "Add comments")
        d = self.why(symbol="fetch")
        self.assertEqual([m["tag"] for m in d["markers"]], ["FIXME", "TODO"])
        self.assertEqual(d["markers"][0]["references"], ["#88"])
        ref = next(r for r in d["references"] if r["key"] == "#88")
        self.assertEqual(ref["marker_lines"], [d["markers"][0]["line"]])
        whole = self.why()
        self.assertEqual(len(whole["markers"]), 3)

    def test_cochanges(self):
        self.commit({
            "app.py": self.read("app.py").replace("TIMEOUT = 30", "TIMEOUT = 40"),
            "test_app.py": "third test\n",
            "bulk1": "1", "bulk2": "2", "bulk3": "3",
        }, "Bulk update")
        self.commit({
            "app.py": self.read("app.py").replace("TIMEOUT = 40", "TIMEOUT = 50"),
            "test_app.py": "fourth test\n",
        }, "Adjust timeout")
        d = self.why(max_cochange_files=3)
        self.assertEqual(d["cochanged"][0]["path"], "test_app.py")
        self.assertEqual(d["cochanged"][0]["commits"], 2)
        self.assertEqual(d["cochanged"][0]["percent"], 66.7)
        self.assertEqual(d["cochange_basis"]["skipped_large_commits"], 1)
        self.assertEqual(d["cochange_basis"]["skipped_root_commits"], 1)

    def test_cochanged_file_rename_is_normalized(self):
        self.commit({"app.py": self.read("app.py") + "A = 1\n", "test_app.py": "test a\n"}, "Change a")
        self.git("mv", "test_app.py", "test_client.py")
        self.commit({"app.py": self.read("app.py") + "B = 2\n"}, "Move tests")
        d = self.why()
        paths = {c["path"]: c["commits"] for c in d["cochanged"]}
        self.assertEqual(paths.get("test_client.py"), 3)
        self.assertNotIn("test_app.py", paths)

    def test_merge_references(self):
        self.git("checkout", "-q", "-b", "feature")
        feature = self.commit({"app.py": self.read("app.py").replace("TIMEOUT = 30", "TIMEOUT = 45")}, "Use longer timeout")
        self.git("checkout", "-q", "main")
        self.commit({"other.txt": "other\n"}, "Unrelated main change")
        self.git("merge", "-q", "--no-ff", "feature", "-m", "Merge pull request #91 from acme/feature")
        d = self.why(symbol="TIMEOUT")
        c = next(c for c in d["commits"] if c["sha"] == feature)
        self.assertEqual(c["merge"]["subject"], "Merge pull request #91 from acme/feature")
        self.assertIn("#91", [r["key"] for r in d["references"]])
        initial = next((c for c in d["commits"] if c["sha"] == self.first), None)
        if initial:
            self.assertIsNone(initial["merge"])

    def test_invalid_targets(self):
        for target in ["missing.py", "app.py:0-2", "app.py:8-3", "app.py:1-999", "app.py:3-", "../outside", "app.py::missing"]:
            with self.subTest(target=target):
                with self.assertRaises(WhyError):
                    self.why(target)
        with self.assertRaises(WhyError):
            self.why("app.py:1-2", symbol="fetch")
        with self.assertRaises(WhyError):
            self.why(rev="--help")
        with self.assertRaises(WhyError):
            self.why(rev="does-not-exist")

    def test_binary_empty_and_directory(self):
        self.commit({"data.bin": b"\x00\x01\x02", "dir/empty.txt": b"", "x.txt": "x"}, "Add special files")
        with self.assertRaises(WhyError):
            self.why("data.bin")
        with self.assertRaises(WhyError):
            self.why("dir")
        d = self.why("dir/empty.txt")
        self.assertEqual(len(d["commits"]), 1)
        with self.assertRaises(WhyError):
            self.why("dir/empty.txt:1")

    def test_special_filenames(self):
        names = ["space name.py", "unicodé.py", "glob[1].py", "colon:3", "-leading.py", 'quote"file.py']
        for name in names:
            with self.subTest(name=name):
                self.commit({name: "first unique line\nsecond line\n"}, "Create special file")
                self.commit({name: "first unique line\nsecond changed line\n"}, "Edit special file")
                d = self.why(name)
                self.assertEqual(len(d["commits"]), 2)
                self.assertEqual(d["commits"][0]["path"], name)
                ranged = self.why(name, lines="2")
                self.assertEqual(len(ranged["commits"]), 2)

    def test_deleted_file(self):
        self.commit({"app.py": None}, "Remove old client")
        d = self.why()
        self.assertTrue(any("was deleted" in w for w in d["warnings"]))
        self.assertEqual(d["commits"][0]["sha"], self.third)

    def test_diff_lines_resembling_headers(self):
        self.commit({"notes.txt": "start\n-- old comment\n++ old plus\nend\n"}, "Create notes")
        self.commit({"notes.txt": "start\n-- new comment\n++ new plus\nend"}, "Edit notes")
        d = self.why("notes.txt")
        c = d["commits"][0]
        self.assertEqual(c["additions"], 3)
        self.assertEqual(c["deletions"], 3)
        self.assertIn("+++ new plus", c["diff"])

    def test_context_limited(self):
        lines = [f"line number {i:02d}" for i in range(30)]
        self.commit({"many.txt": "\n".join(lines) + "\n"}, "Create many")
        lines[15] = "changed line number 15"
        self.commit({"many.txt": "\n".join(lines) + "\n"}, "Edit middle")
        d = self.why("many.txt:1-30", context=1)
        self.assertEqual(
            d["commits"][0]["diff"],
            "@@ -15,3 +15,3 @@\n line number 14\n-line number 15\n+changed line number 15\n line number 16",
        )
        zero = self.why("many.txt:1-30", context=0)
        self.assertEqual(zero["commits"][0]["diff"], "@@ -16,1 +16,1 @@\n-line number 15\n+changed line number 15")

    def test_no_diff_preserves_source_emails(self):
        d = self.why()
        self.assertNotIn("alice@example.com", json.dumps(d))


class RenameAndRevertTests(RepoCase):
    def test_renames_followed(self):
        self.commit({"old.py": BASE}, "Create client")
        self.git("mv", "old.py", "middle.py")
        self.commit(message="Move client")
        self.commit({"middle.py": BASE.replace("TIMEOUT = 5", "TIMEOUT = 10")}, "Change timeout")
        self.git("mv", "middle.py", "new.py")
        self.commit({"new.py": self.read("new.py").replace("TIMEOUT = 10", "TIMEOUT = 20")}, "Move and change timeout")

        for target in ["new.py", "new.py:3", "new.py::TIMEOUT"]:
            with self.subTest(target=target):
                d = self.why(target)
                self.assertIn("Create client", self.subjects(d))
                self.assertEqual(
                    [(r["old_path"], r["new_path"]) for r in d["renames"]],
                    [("old.py", "middle.py"), ("middle.py", "new.py")],
                )
                self.assertEqual(d["commits"][-1]["path"], "old.py")

    def test_explicit_revert_and_reintroduction(self):
        self.commit({"app.py": "value = original_value\nstable = 100\n"}, "Create value")
        changed = self.commit({"app.py": "value = experimental_value\nstable = 100\n"}, "Try experimental value")
        self.git("revert", "--no-edit", changed)
        self.counter += 1
        reverted = self.git("rev-parse", "HEAD")
        self.commit({"app.py": "value = experimental_value\nstable = 100\n"}, "Restore experimental value\n\nThe dependency now supports it.")
        d = self.why()
        reverts = [e for e in d["events"] if e["type"] == "revert"]
        self.assertEqual(len(reverts), 1)
        self.assertEqual(reverts[0]["commit"], reverted)
        self.assertEqual(reverts[0]["related"], changed)
        reintro = [e for e in d["events"] if e["type"] == "reintroduction"]
        self.assertTrue(any("value = experimental_value" in e["lines"] for e in reintro))

    def test_subject_only_revert(self):
        self.commit({"a.txt": "original content\n"}, "Initial")
        changed = self.commit({"a.txt": "replacement content\n"}, "Replace content")
        self.commit({"a.txt": "different content\n"}, 'Revert "Replace content"')
        d = self.why("a.txt")
        self.assertEqual(d["events"][0]["related"], changed)
        self.assertEqual(d["events"][0]["confidence"], "subject")

    def test_manual_undo(self):
        self.commit({"a.txt": "original content\n"}, "Initial")
        changed = self.commit({"a.txt": "replacement content\n"}, "Replace content")
        self.commit({"a.txt": "original content\n"}, "Go back to previous behavior")
        d = self.why("a.txt")
        undo = [e for e in d["events"] if e["type"] == "undo"]
        self.assertEqual(len(undo), 1)
        self.assertEqual(undo[0]["related"], changed)

    def test_indentation_is_not_reintroduction(self):
        self.commit({"a.txt": "important_call(argument)\nother_call(argument)\n"}, "Initial")
        self.commit({"a.txt": "    important_call(argument)\nother_call(argument)\n"}, "Indent call")
        d = self.why("a.txt")
        self.assertEqual(d["events"], [])

    def test_external_revert(self):
        self.commit({"a.txt": "original content\n"}, "Initial")
        changed = self.commit({"a.txt": "replacement content\n"}, "Replace content")
        self.git("revert", "--no-edit", changed)
        self.counter += 1
        d = self.why("a.txt", limit=2)
        self.assertEqual(len([e for e in d["events"] if e["type"] == "revert"]), 1)

        # A later revert can still be reported when the selected range no
        # longer contains the reverted lines.
        newer = self.commit({"a.txt": "another content line\noriginal content\n"}, "Add another line")
        self.commit({"other.txt": "record\n"}, f"Follow-up\n\nThis reverts commit {newer[:10]}.")
        d = self.why("a.txt")
        external = [e for e in d["events"] if e["related"] == newer]
        self.assertEqual(len(external), 1)
        self.assertIn("outside the selected history", external[0]["description"])


if __name__ == "__main__":
    unittest.main()

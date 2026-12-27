import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cbok.codeguard import match, source


class MatchTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Peer")
        self.git("config", "user.email", "peer@example.org")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", self.repo, "-c", "commit.gpgSign=false", *args],
            env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull},
        ).decode()

    def commit(self, path, text, mine=True):
        if text is not None:
            (self.repo / path).write_text(text)
        self.git("add", "--", path)
        author = "Me <me@example.org>" if mine else "Peer <peer@example.org>"
        self.git("commit", "-qm", "Keep LV padding\n\nResolves: ZSV-42", "--author", author)
        return self.git("rev-parse", "HEAD").strip()

    def match(self, base, path, diff, **options):
        changes = [dict({"old_path": path, "new_path": path, "diff": diff}, **options)]
        return match.match_changes(self.repo, base, changes, {"ME@example.org"})

    def test_shallow_checkout_must_not_attribute_old_lines_to_the_boundary_commit(self):
        original = self.commit("disk.py", "resize()\n")
        base = self.commit("other.py", "migrate()\n", mine=False)
        shallow = self.repo / "shallow"
        self.git("clone", "-q", "--depth=1", self.repo.as_uri(), str(shallow))
        changes = [dict(old_path="disk.py", diff="@@ -1 +1 @@\n-resize()\n+skip()\n")]
        client = mock.Mock()
        client.get.return_value = [dict(lines=["resize()"], commit=dict(id=original, author_email="me@example.org"))]
        source.attach_remote_blame(client, "zvf/example", shallow, base, changes)
        hits, warnings = match.match_changes(shallow, base, changes, {"me@example.org"})
        self.assertEqual([], warnings)
        self.assertEqual([original], [h["commit"] for h in hits])
        self.assertIn("ref=" + base, client.get.call_args.args[0])

    def test_old_path_and_base_win_over_checkout_and_diff_context(self):
        path = "old file.py"
        original = "def resize():\n    pad()\n    allocate()\n    flush()\n"
        base = self.commit(path, original)
        self.commit(path, "def resize():\n    return\n", mine=False)
        hits, warnings = self.match(
            base, path, "@@ -1,4 +1,3 @@\n def resize():\n+    update()\n"
            "-    pad()\n-    allocate()\n     flush()\n",
            new_path="new.py", renamed_file=True,
        )
        self.assertEqual([], warnings)
        hit, = hits
        self.assertEqual(("direct", 2, 2, base), (hit["kind"], hit["line"], hit["count"], hit["commit"]))
        self.assertEqual(("old file.py", "new.py", "resize"), (hit["path"], hit["new_path"], hit["function"]))
        self.assertEqual("    pad()", hit["code"])
        self.assertEqual("Keep LV padding", hit["subject"])
        self.assertIn("Resolves: ZSV-42", hit["message"])
        self.assertIn("    flush()", hit["context"])
        self.assertIn("+    update()", hit["diff"])

    def test_deleting_file_checks_each_removed_line_and_ignores_peer_lines(self):
        self.commit("--item", "a\npeer\nc\n", mine=False)
        base = self.commit("--item", "a\npeer\n-- remove\n")
        hits, warnings = self.match(base, "--item", "@@ -1,3 +0,0 @@\n-a\n-peer\n--- remove\n", deleted_file=True)
        self.assertEqual([], warnings)
        self.assertEqual([(3, 1)], [(h["line"], h["count"]) for h in hits])

    def test_unrelated_hunks_cannot_borrow_ownership_from_file_or_class(self):
        for path, text, replacement in [
            ("api.py", "class C:\n    def a(self):\n        pad()\n    def b(self):\n        tick()\n", "        tick()"),
            ("Api.java", "class C {\n    void a() {\n        pad();\n    }\n    void b() { tick(); }\n}\n", "    void b() { tick(); }"),
            ("Rec.java", "record V(int id) {\n    void a() {\n        pad();\n    }\n    void b() { tick(); }\n}\n", "    void b() { tick(); }"),
            ("Job.java", "class C { V job = new V() {\n    void a() {\n        pad();\n    }\n    void b() { tick(); }\n}; }\n", "    void b() { tick(); }"),
        ]:
            with self.subTest(path=path):
                self.commit(path, text.replace("pad", "skip"), mine=False)
                base = self.commit(path, text)
                hits, warnings = self.match(base, path, f"@@ -5 +5 @@\n-{replacement}\n+{replacement.replace('tick','skip')}\n")
                self.assertEqual(([], []), (hits, warnings))

    def test_inserted_early_return_can_bypass_untouched_logic(self):
        for path, text, addition in [
            ("api.py", "def run():\n    ready()\n    extend()\n", "    if done: return"),
            ("Api.java", 'class V {\n    public void run() { /* } */\n        log("}");\n        extend();\n    }\n}\n', "        if (done) return;"),
        ]:
            with self.subTest(path=path):
                self.commit(path, text.replace("extend", "skip"), mine=False)
                base = self.commit(path, text)
                hits, warnings = self.match(base, path, f"@@ -2,0 +3 @@\n+{addition}\n")
                self.assertEqual([], warnings)
                hit, = hits
                self.assertEqual(("related", "run"), (hit["kind"], hit["function"]))
                self.assertIn("extend", hit["code"])

    def test_new_sibling_method_is_not_a_change_to_its_neighbour(self):
        base = self.commit("api.py", "def run():\n    extend()\n")
        self.assertEqual(([], []), self.match(base, "api.py", "@@ -2,0 +3,2 @@\n+def peer():\n+    skip()\n"))

    def test_only_rename_is_silent_but_symlink_retargeting_is_low_priority(self):
        (self.repo / "schema.sql").symlink_to("old.sql")
        base = self.commit("schema.sql", None)
        self.assertEqual(([], []), self.match(base, "schema.sql", "", renamed_file=True, new_path="other.sql"))
        diff = "@@ -1 +1 @@\n-old.sql\n\\ No newline at end of file\n+new.sql\n\\ No newline at end of file\n"
        hits, warnings = self.match(base, "schema.sql", diff)
        self.assertEqual([], warnings)
        self.assertEqual(["link"], [h["kind"] for h in hits])

    def test_bad_or_incomplete_data_cannot_turn_into_a_clean_scan(self):
        base = self.commit("app.py", "run()\n")
        diff = "@@ -1 +1 @@\n-run()\n+stop()\n"
        for revision, path, patch, options in [
            ("0" * 40, "app.py", diff, {}),
            ("--all", "app.py", diff, {}),
            (base, "missing", diff, {}),
            (base, "app.py", diff.replace("-run", "-other"), {}),
            (base, "app.py", diff.replace("-1 ", "-1,2 "), {}),
            (base, "app.py", "", {}),
            (base, "app.py", diff, {"collapsed": True}),
            (base, "app.py", diff, {"too_large": True}),
            (base, "app.py", "bad data", {}),
        ]:
            with self.subTest(revision=revision, path=path, patch=patch, options=options):
                hits, warnings = self.match(revision, path, patch, **options)
                self.assertEqual([], hits)
                self.assertTrue(warnings)

    def test_gitlab_drops_incomplete_utf8_in_legacy_context_without_shifting_lines(self):
        path = "messages.properties"
        (self.repo / path).write_bytes(b"legacy=\xe4\xbd?\nname=original\n")
        base = self.commit(path, None)
        diff = "@@ -1,2 +1,2 @@\n legacy=?\n-name=original\n+name=changed\n"
        hits, warnings = self.match(base, path, diff)
        self.assertEqual([], warnings)
        self.assertEqual([2], [hit["line"] for hit in hits])
        _, warnings = self.match(base, path, diff.replace("legacy=?", "legacy=x"))
        self.assertTrue(warnings)

    def test_new_file_has_no_previous_author(self):
        self.assertEqual(([], []), self.match("b" * 40, "new", "@@ -0,0 +1 @@\n+ok\n", new_file=True))

    def test_remote_blame_substitutes_only_for_the_supplied_file(self):
        sha = "a" * 40
        blame = [
            {"commit": {"id": "c"*40, "author_email": "peer@example.org", "message": "init"},
             "lines": ["def run():", "    ready()"]},
            {"commit": {"id": sha, "author_email": "me@example.org", "message": "old\n\nZSV-42"},
             "lines": ["    pad()"]},
        ]
        patch = "@@ -2,2 +2,2 @@\n     ready()\n-    pad()\n+    skip()\n"
        hits, warnings = self.match("b"*40, "new.py", patch, blame=blame)
        self.assertEqual([], warnings)
        hit, = hits
        self.assertEqual(("direct", sha, "old", 3), (hit["kind"], hit["commit"], hit["subject"], hit["line"]))
        self.assertIn("ZSV-42", hit["message"])
        self.assertIn("def run():", hit["context"])
        self.assertEqual(([], []), self.match("b"*40, "unrelated.md", "@@ -1 +1 @@\n-def run():\n+tick\n", blame=blame))

    def test_incomplete_remote_blame_cannot_claim_no_matches(self):
        for blame in ([], [None], [{"lines": ["run()"]}], [{"lines": ["run()"], "commit": None}]):
            hits, warnings = self.match("b"*40, "api.py", "@@ -1 +1 @@\n-run()\n+skip()\n", blame=blame)
            self.assertEqual([], hits)
            self.assertTrue(warnings)


class MovedCodeTest(unittest.TestCase):
    def test_extracting_helper_keeps_new_destination_visible_in_the_review(self):
        sha = "c" * 40
        before = ["class Disk {", "    void update() {", "        vol.setEncrypted(true);", "    }", "}"]
        patch = ("@@ -1,0 +2,3 @@\n+    void persist() {\n+        vol.setEncrypted(true);\n+    }\n"
                 "@@ -3 +6 @@\n-        vol.setEncrypted(true);\n+        persist();\n")
        change = dict(old_path="Disk.java", new_path="Disk.java", diff=patch,
                      blame=[dict(commit=dict(id=sha, author_email="me@org", message="LUKS"), lines=before)])
        hits, warnings = match.match_changes(Path("."), sha, [change], {"me@org"})
        self.assertEqual([], warnings)
        hit, = hits
        self.assertIn("+    void persist()", hit.get("relocated_diff", ""))
        self.assertIn("+        vol.setEncrypted(true);", hit["relocated_diff"])

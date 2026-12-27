import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cbok.codeguard import analysis
from cbok.codeguard import watch

PROJECT = "team/runtime"
ME = dict(id=1, username="me", email="me@test")
BASE, HEAD, PREVIOUS = "b" * 40, "a" * 40, "f" * 40
REVIEW = dict(verdict="review", reason="重试可能被跳过", evidence="+wait()", hit=1,
              history="retry", impact="changed", checks=["watch timeout"])


def mr(iid, author=2, head=HEAD):
    return dict(iid=iid, author=dict(id=author, username="peer" if author != 1 else "me"),
                title="fix resize", state="opened", target_branch="main", sha=head,
                description="Resolves: TEST-12", updated_at="2026-01-02T00:00:00Z",
                web_url=f"https://git.test/{PROJECT}/-/merge_requests/{iid}")


def detail(row):
    return dict(row, diff_refs=dict(base_sha=BASE, head_sha=row["sha"]), changes_count="1",
                changes=[dict(old_path="a.py", new_path="a.py", a_mode="100644",
                              diff="@@ -1 +1 @@\n-retry()\n+wait()\n")])


class GitLab:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
        self.details = {row["iid"]: detail(row) for row in rows}
        self.blame = [dict(lines=["retry()"], commit=dict(id=PREVIOUS, message="retry\nResolves: TEST-11",
                                                        author_email="me@test"))]

    def get(self, path, service="gitlab"):
        self.calls.append(path)
        if service == "jira":
            return {"fields": {"summary": "storage retry"}}
        if path == "/user":
            return ME
        if "/blame?" in path:
            return self.blame
        if "/merge_requests?" in path:
            if "state=opened" not in path:
                raise AssertionError(path)
            start = (int(path.rsplit("page=", 1)[1]) - 1) * 100
            return self.rows[start:start+100]
        if path.endswith("/changes?access_raw_diffs=true"):
            return self.details[int(path.split("/")[-2])]
        raise AssertionError(path)


class ScanTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.client = GitLab([mr(1, author=1), mr(2)])

    def scan(self, state=None, **kw):
        return watch.scan(self.client, root=self.root, projects=[PROJECT], previous=state or {}, **kw)

    def test_pages_are_complete_and_own_mrs_need_no_detail_request(self):
        self.client = GitLab([mr(i, author=1) for i in range(1, 101)] + [mr(101)])
        self.client.details = {101: detail(mr(101))}
        result = self.scan()
        self.assertEqual((101, 100), (result["total"], result["skipped"]))
        self.assertEqual([101], [item["iid"] for item in result["items"]])
        self.assertEqual([], result["warnings"])

    def test_missing_local_base_uses_remote_blame_and_caches_ai_per_version(self):
        ai = REVIEW
        result = self.scan()
        item, = result["items"]
        with mock.patch.object(analysis, "analyze", return_value=ai):
            watch.summarize(self.client, item)
        self.assertEqual(ai, item["ai"])
        self.assertEqual("storage retry", item["issues"]["TEST-11"])
        self.assertEqual(PREVIOUS, item["hits"][0]["commit"])
        self.assertEqual([item], watch.new_direct(result))
        self.assertTrue(any("/blame?ref=" + BASE in path for path in self.client.calls))
        self.client.details.clear()
        again = self.scan(result)
        self.assertFalse(watch.new_direct(again))
        self.assertEqual(ai, again["items"][0]["ai"])
        self.assertEqual([], again["warnings"])
        row = mr(2, head="c"*40)
        self.client.rows = [row]
        self.client.details[2] = detail(row)
        updated = self.scan(again)
        self.assertEqual("c"*40, watch.new_direct(updated)[0]["head"])
        self.assertNotIn("ai", updated["items"][0])

    def test_retarget_or_new_identity_invalidates_previous_matches(self):
        previous = self.scan()
        self.client.details[2]["target_branch"] = self.client.rows[1]["target_branch"] = "new"
        self.client.details[2]["diff_refs"]["base_sha"] = "d" * 40
        self.client.blame[0]["commit"]["author_email"] = "another@test"
        self.assertEqual([], self.scan(previous)["items"])
        changed = self.scan(previous, emails=["another@test"])
        self.assertEqual("d" * 40, watch.new_direct(changed)[0]["base"])
        self.assertEqual([], self.scan(changed)["items"])

    def test_ai_delivery_follows_mr_base_head_and_target_not_git_matches_or_comments(self):
        first = self.scan(ai=True)
        first["items"][0]["ai"] = REVIEW
        watch.mark_notified(first, watch.pending_reviews(first))
        self.client.rows[1]["updated_at"] = self.client.details[2]["updated_at"] = "2026-02-01"
        same = self.scan(first, ai=True)
        self.assertFalse(watch.pending_reviews(same))
        self.assertEqual(REVIEW, same["items"][0]["ai"])
        self.assertFalse(watch.pending_reviews(self.scan(first)))
        for field in ("base_sha", "target_branch"):
            with self.subTest(field=field):
                self.client = GitLab([mr(2)])
                if field == "base_sha":
                    self.client.details[2]["diff_refs"][field] = "e" * 40
                else:
                    self.client.rows[0][field] = self.client.details[2][field] = "release"
                changed = self.scan(same, ai=True)
                changed["items"][0]["ai"] = REVIEW
                self.assertEqual(changed["items"], watch.pending_reviews(changed))

    def test_incomplete_or_racing_diff_is_not_cached_as_clean(self):
        for field, value in [("overflow", True), ("changes_count", "2"), ("diff_refs", {}),
                             ("diff_refs", dict(base_sha=BASE, head_sha="c"*40))]:
            with self.subTest(field=field):
                self.client.details[2] = {**detail(mr(2)), field: value}
                result = self.scan()
                self.assertTrue(result["warnings"])
                self.client.details[2] = detail(mr(2))
                self.assertTrue(self.scan(result)["items"])

    def test_ai_failure_keeps_evidence_and_closed_mrs_leave_report(self):
        result = self.scan()
        with mock.patch.object(analysis, "analyze", side_effect=RuntimeError("模型超时")):
            watch.summarize(self.client, result["items"][0])
        self.assertEqual("模型超时", result["items"][0]["ai_error"])
        self.assertEqual(PREVIOUS, result["items"][0]["hits"][0]["commit"])
        self.client.rows.clear()
        self.assertEqual([], self.scan(result)["items"])

    def test_explicit_replay_does_not_poll_open_mrs_or_send_notifications(self):
        self.client.details[2]["state"] = "merged"
        data = self.scan(replay=[(PROJECT, 2)])
        self.assertEqual("replay", data["mode"])
        self.assertEqual(1, len(data["items"]))
        self.assertFalse(data["items"][0]["is_new"])
        self.assertFalse(watch.new_direct(data))
        self.assertFalse(any("/merge_requests?" in path for path in self.client.calls))
        watch.save(self.root, data)
        self.assertTrue((self.root / "replay.html").exists())
        self.assertFalse((self.root / "live.json").exists())
        self.assertEqual(data, json.loads((self.root / "replay.json").read_text()))

    def test_related_is_visible_but_not_a_desktop_alert(self):
        self.client.blame[0]["lines"] = ["def run():", "    retry()"]
        self.client.details[2]["changes"][0]["diff"] = "@@ -1,0 +2 @@\n+    if done: return\n"
        data = self.scan()
        self.assertEqual("related", data["items"][0]["hits"][0]["kind"])
        self.assertEqual([], watch.new_direct(data))

    def test_failure_of_one_project_keeps_other_project_results(self):
        original = self.client.get
        def unavailable(path, service="gitlab"):
            if "second" in path:
                raise RuntimeError("HTTP 503")
            return original(path, service)
        self.client.get = unavailable
        data = watch.scan(self.client, root=self.root, projects=[PROJECT, "team/second"], previous={})
        self.assertEqual(1, len(data["items"]))
        self.assertIn("HTTP 503", " ".join(data["warnings"]))

    def test_partial_blame_keeps_known_direct_and_retries_the_rest(self):
        self.client.details[2]["changes_count"] = "2"
        self.client.details[2]["changes"].append(dict(old_path="other.py", new_path="other.py",
                                                       diff="@@ -1 +1 @@\n-retry()\n+wait()\n"))
        original = self.client.get
        def partial(path, service="gitlab"):
            if "/other.py/blame" in path:
                raise RuntimeError("HTTP 503")
            return original(path, service)
        self.client.get = partial
        snapshot = self.scan()
        self.assertEqual(1, len(watch.new_direct(snapshot)))
        self.assertIn("HTTP 503", " ".join(snapshot["warnings"]))
        self.client.get = original
        recovered = self.scan(snapshot)
        self.assertFalse(recovered["warnings"])
        self.assertEqual(2, len(recovered["items"][0]["hits"]))
        self.assertFalse(watch.new_direct(recovered))

    def test_first_direct_match_after_incomplete_scan_is_new(self):
        self.client.blame[0]["lines"] = ["def run():", "    retry()"]
        change = self.client.details[2]["changes"][0]
        change["diff"] = "@@ -1,0 +2 @@\n+    if done: return\n"
        self.client.details[2]["changes_count"] = "2"
        self.client.details[2]["changes"].append(dict(old_path="other", new_path="other", diff="", collapsed=True))
        partial = self.scan()
        self.assertFalse(watch.new_direct(partial))
        self.client.details[2]["changes"][-1].update(diff="@@ -2 +2 @@\n-    retry()\n+    wait()\n", collapsed=False)
        self.assertEqual(1, len(watch.new_direct(self.scan(partial))))

    def test_incomplete_scan_cannot_clear_mr_and_recovery_rechecks_unchanged_evidence(self):
        row = self.client.details[2]
        row["changes_count"] = "2"
        row["changes"].append(dict(old_path="other", new_path="other", diff="", collapsed=True))
        partial = self.scan(ai=True)
        item, = partial["items"]
        clear = dict(REVIEW, verdict="clear", reason="变更不影响原逻辑")
        with mock.patch.object(analysis, "analyze", return_value=clear):
            watch.summarize(self.client, item)
        self.assertEqual("uncertain", item["ai"]["verdict"])
        self.assertIn("不完整", item["ai"]["reason"])
        self.assertTrue(item["incomplete"])
        self.assertFalse(watch.pending_reviews(partial))
        with mock.patch.object(analysis, "analyze", return_value=REVIEW):
            watch.summarize(self.client, item)
        self.assertEqual([item], watch.pending_reviews(partial))
        row["changes"][-1].update(diff="@@ -1,0 +2 @@\n+extra\n", collapsed=False)
        recovered = self.scan(partial, ai=True)
        complete, = recovered["items"]
        self.assertFalse(complete.get("incomplete"))
        self.assertEqual(item["hits"], complete["hits"])
        self.assertNotIn("ai", complete)

    def test_outage_does_not_repeat_previous_direct_alert(self):
        snapshot = self.scan()
        original = self.client.get
        def offline(path, service="gitlab"):
            if "/merge_requests?" in path:
                raise RuntimeError("HTTP 503")
            return original(path, service)
        self.client.get = offline
        failed = self.scan(snapshot)
        self.assertTrue(failed["warnings"])
        self.client.get = original
        self.assertFalse(watch.new_direct(self.scan(failed)))

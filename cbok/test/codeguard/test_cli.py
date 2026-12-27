import contextlib
import fcntl
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from django import apps
from django import db

from cbok import utils
from cbok.codeguard import watch
from cbok.test.codeguard import database
from cbok.test.codeguard import test_watch as fixtures


class AppTest(unittest.TestCase):
    def test_django_registration_and_catalog_do_not_need_a_checkout(self):
        self.enterContext(database.isolated())
        self.assertTrue(apps.apps.is_installed("cbok.codeguard"))
        self.assertIn("codeguard", utils.applications())
        from cbok.cmd import base, codeguard
        with mock.patch.object(utils, "locate_project_path", side_effect=AssertionError):
            groups = utils.discover_command_groups({"codeguard": codeguard.CodeGuardCommands}, base.BaseCommand)
        names = {name for _, _, commands in groups for name, _ in commands}
        self.assertEqual({"scan", "watch", "replay", "report", "feedback"}, names)


class CliTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(database.isolated())
        from cbok.cmd import codeguard
        from cbok.codeguard import analysis, service, source

        self.service = service
        self.cmd = codeguard.CodeGuardCommands()
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp) / "workspace with spaces"
        self.root.mkdir()
        self.out = self.root / "docs/cache/codeguard"
        self.locate = self.enterContext(mock.patch.object(utils, "locate_project_path", return_value=str(self.root)))
        self.client = fixtures.GitLab([fixtures.mr(1, author=1), fixtures.mr(2)])
        self.zdev = self.enterContext(mock.patch.object(source, "Zdev", return_value=self.client))
        self.notify = self.enterContext(mock.patch.object(service, "notify"))
        self.analyze = self.enterContext(mock.patch.object(analysis, "analyze", return_value=fixtures.REVIEW))
        self.browser = self.enterContext(mock.patch.object(service.webbrowser, "open", return_value=True))
        self.enterContext(mock.patch.object(service.sys, "platform", "darwin"))
        self.stdout = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def state(self, mode="live"):
        return json.loads((self.out / (mode + ".json")).read_text())

    def test_scan_uses_configured_workspace_and_reuses_previous_assessment(self):
        self.assertEqual(0, self.cmd.scan(project=[fixtures.PROJECT], open_report=True))
        self.locate.assert_called_once_with("zs", "zstack-workspace")
        self.zdev.assert_called_once_with(self.root)
        self.assertEqual(1, self.state()["skipped"])
        self.assertTrue(self.state()["ai_mode"])
        self.browser.assert_called_once_with((self.out / "live.html").as_uri())
        self.assertEqual(0, (self.out / "live.json").stat().st_mode & 0o077)
        self.notify.assert_not_called()
        (self.out / "live.json").unlink()
        for _ in range(2):
            self.assertEqual(0, self.cmd.scan(project=[fixtures.PROJECT], notify=True))
        self.notify.assert_called_once()
        self.analyze.assert_called_once()
        self.assertEqual([2], [a["iid"] for a in self.notify.call_args.args[0]])

    def test_git_only_does_not_suppress_initial_ai_check(self):
        self.assertEqual(0, self.cmd.scan(project=[fixtures.PROJECT], git_only=True))
        self.analyze.assert_not_called()
        self.assertEqual(0, self.cmd.scan(project=[fixtures.PROJECT], notify=True))
        self.notify.assert_called_once()
        self.assertEqual(fixtures.REVIEW, self.state()["items"][0]["ai"])

    def test_legacy_json_summary_without_verdict_is_reanalyzed_on_first_scan(self):
        previous = watch.scan(self.client, root=self.root, projects=[fixtures.PROJECT], previous={})
        previous["items"][0]["ai"] = dict(history="old", impact="old", checks=["old"])
        self.out.mkdir(parents=True)
        (self.out / "live.json").write_text(json.dumps(previous))
        self.client.details.clear()
        self.assertEqual(0, self.cmd.scan(project=[fixtures.PROJECT], notify=True))
        self.notify.assert_called_once()
        self.assertEqual(fixtures.REVIEW, self.state()["items"][0]["ai"])

    def test_only_ai_confirmed_changes_prompt_me_even_for_related(self):
        client = fixtures.GitLab([fixtures.mr(i) for i in range(2, 6)])
        self.zdev.return_value = client
        client.blame[0]["lines"] = ["def run():", "    retry()"]
        for row in client.details.values():
            row["changes"][0]["diff"] = "@@ -2 +2 @@\n-    retry()\n+    wait()\n"
        client.details[2]["changes"][0]["diff"] = "@@ -1,0 +2 @@\n+    if done: return\n"

        def review(item):
            self.notify.assert_not_called()
            if item["iid"] == 5:
                raise RuntimeError("模型超时")
            return dict(fixtures.REVIEW, verdict={2: "review", 3: "clear", 4: "uncertain"}[item["iid"]])

        self.analyze.side_effect = review
        self.assertEqual(1, self.cmd.scan(project=[fixtures.PROJECT], notify=True))
        self.notify.assert_called_once()
        self.assertEqual([2], [i["iid"] for i in self.notify.call_args.args[0]])
        self.assertIn(fixtures.mr(2)["web_url"], self.stdout.getvalue())
        for iid in (3, 4, 5):
            self.assertNotIn(fixtures.mr(iid)["web_url"], self.stdout.getvalue())
        self.assertIn("模型超时", self.state()["items"][-1]["ai_error"])

    def test_watch_handles_outage_and_only_opens_first_successful_report(self):
        original = self.client.get
        calls = []
        def get(path, service="gitlab"):
            if path == "/user":
                calls.append(path)
                if len(calls) == 1:
                    raise RuntimeError("HTTP 503")
            return original(path, service)
        self.client.get = get
        with mock.patch.object(self.service.time, "sleep", side_effect=[None, None, KeyboardInterrupt]) as sleep:
            self.assertEqual(0, self.cmd.watch(project=[fixtures.PROJECT], open_report=True))
        self.assertEqual([mock.call(600)] * 3, sleep.call_args_list)
        self.assertIn("503", self.stderr.getvalue())
        self.browser.assert_called_once()
        self.notify.assert_called_once()
        self.analyze.assert_called_once()

    def test_failed_notification_retries_without_reanalyzing_and_new_head_notifies_again(self):
        self.notify.side_effect = [OSError("拒绝访问"), None, None]
        for status in (1, 0, 0):
            self.assertEqual(status, self.cmd.scan(project=[fixtures.PROJECT], notify=True))
        self.assertEqual(2, self.notify.call_count)
        self.analyze.assert_called_once()
        self.zdev.return_value = fixtures.GitLab([fixtures.mr(2, head="d" * 40)])
        self.assertEqual(0, self.cmd.scan(project=[fixtures.PROJECT], notify=True))
        self.assertEqual(3, self.notify.call_count)

    def test_retry_only_failed_assessments_after_a_temporary_codex_outage(self):
        self.zdev.return_value = fixtures.GitLab([fixtures.mr(2), fixtures.mr(3)])
        self.analyze.side_effect = [fixtures.REVIEW, RuntimeError("超时"), fixtures.REVIEW]
        for status in (1, 0, 0):
            self.assertEqual(status, self.cmd.scan(project=[fixtures.PROJECT], notify=True))
        self.assertEqual(3, self.analyze.call_count)
        self.assertEqual([[2], [3]], [[item["iid"] for item in call.args[0]] for call in self.notify.call_args_list])
        self.assertNotIn("ai_error", self.state()["items"][1])

    def test_return_to_an_already_notified_head_never_realerts(self):
        for head in (fixtures.HEAD, "d" * 40, fixtures.HEAD, fixtures.HEAD):
            self.zdev.return_value = fixtures.GitLab([fixtures.mr(2, head=head)])
            self.assertEqual(0, self.cmd.scan(project=[fixtures.PROJECT], notify=True))
        self.assertEqual(2, self.notify.call_count)
        self.assertEqual(2, self.analyze.call_count)

    def test_failed_refresh_keeps_prior_evidence_but_retries_before_alerting(self):
        from cbok.codeguard import models
        self.assertEqual(0, self.cmd.scan(project=[fixtures.PROJECT]))
        review_id = self.state()["items"][0]["review_id"]
        self.analyze.side_effect = [RuntimeError("超时"), fixtures.REVIEW]
        self.assertEqual(1, self.cmd.scan(project=[fixtures.PROJECT], refresh=True, notify=True))
        self.assertEqual(fixtures.REVIEW, models.Review.objects.get(pk=review_id).ai)
        self.assertEqual(0, self.cmd.report())
        self.assertIn("ai_error", self.state()["items"][0])
        self.assertNotIn("ai", self.state()["items"][0])
        self.notify.assert_not_called()
        self.assertEqual(0, self.cmd.scan(project=[fixtures.PROJECT], notify=True))
        self.notify.assert_called_once()
        self.assertEqual(3, self.analyze.call_count)

    def test_replay_and_offline_report_use_separate_state(self):
        self.assertEqual(0, self.cmd.replay(refs=[fixtures.PROJECT + "!2"]))
        self.assertFalse((self.out / "live.json").exists())
        self.assertEqual("replay", self.state("replay")["mode"])
        self.assertIn(fixtures.mr(2)["web_url"], self.stdout.getvalue())
        self.notify.assert_not_called()
        self.zdev.reset_mock()
        self.assertEqual(0, self.cmd.report(replay=True, open_report=True))
        self.zdev.assert_not_called()
        self.browser.assert_called_once_with((self.out / "replay.html").as_uri())

    def test_feedback_and_report_recover_from_db_without_reinvoking_codex(self):
        self.assertEqual(0, self.cmd.scan(project=[fixtures.PROJECT]))
        self.assertEqual((1, 0), (self.state()["ai_analyzed"], self.state()["ai_reused"]))
        review_id = self.state()["items"][0]["review_id"]
        self.assertEqual(0, self.cmd.feedback(review_id, "confirmed"))
        for ext in ("json", "html"):
            (self.out / f"live.{ext}").unlink()
        self.assertEqual(0, self.cmd.report())
        self.assertEqual("confirmed", self.state()["items"][0]["feedback"])
        self.assertIn("已确认问题", (self.out / "live.html").read_text())
        self.assertEqual(0, self.cmd.scan(project=[fixtures.PROJECT]))
        self.assertEqual((0, 1), (self.state()["ai_analyzed"], self.state()["ai_reused"]))
        self.assertNotIn("本轮调用 Codex", self.stdout.getvalue())
        self.analyze.assert_called_once()
        self.assertEqual(0, self.cmd.scan(project=[fixtures.PROJECT], refresh=True))
        self.assertEqual(2, self.analyze.call_count)
        self.assertEqual("confirmed", self.state()["items"][0]["feedback"])

    def test_database_outage_allows_reading_exports_but_never_sends_untracked_alerts(self):
        self.assertEqual(0, self.cmd.scan(project=[fixtures.PROJECT]))
        with mock.patch.object(self.service.storage, "load", side_effect=db.OperationalError("offline")):
            self.assertEqual(0, self.cmd.report())
            self.assertIn("本地", self.stderr.getvalue())
            with self.assertRaises(SystemExit):
                self.cmd.scan(project=[fixtures.PROJECT], notify=True)
            self.notify.assert_not_called()

    def test_invalid_inputs_fail_before_any_api_access(self):
        for method, kwargs in [(self.cmd.scan, dict(project=["a/.."])),
                               (self.cmd.scan, dict(git_only=True, notify=True)),
                               (self.cmd.watch, dict(interval=1)),
                               (self.cmd.replay, dict(refs=["foo"])),
                               (self.cmd.report, {})]:
            with self.subTest(kwargs=kwargs), self.assertRaises(SystemExit) as err:
                method(**kwargs)
            self.assertEqual(1, err.exception.code)
        self.zdev.assert_not_called()

    def test_old_listener_and_cbok_cannot_overwrite_each_others_cache(self):
        self.out.mkdir(parents=True)
        with (self.out / "live.lock").open("a") as locked:
            fcntl.flock(locked, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(SystemExit):
                self.cmd.scan()
        self.zdev.assert_not_called()
        self.assertFalse((self.out / "live.json").exists())

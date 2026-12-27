from pathlib import Path
import tempfile
import unittest
from unittest import mock

from django import db

from cbok.codeguard import watch
from cbok.test.codeguard import database
from cbok.test.codeguard import test_watch as fixtures


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.connection = self.enterContext(database.isolated())
        self.assertEqual("sqlite", self.connection.vendor)
        from cbok.codeguard import models, storage
        self.models, self.storage = models, storage
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / "live.json"
        self.client = fixtures.GitLab([fixtures.mr(2)])

    def scan(self, **options):
        return watch.scan(self.client, root=self.root, projects=[fixtures.PROJECT],
                          previous=self.storage.load(self.state), ai=True, **options)

    def seed(self):
        data = self.scan()
        data["items"][0]["ai"] = fixtures.REVIEW
        watch.mark_notified(data, data["items"])
        watch.save(self.root, data)
        return self.storage.load(self.state)

    def test_legacy_import_is_once_only_and_preserves_delivery_and_evidence(self):
        data = self.seed()
        item = data["items"][0]
        self.assertEqual(1, self.models.Notification.objects.count())
        self.assertFalse(watch.pending_reviews(data))
        self.assertEqual(fixtures.PREVIOUS, item["hits"][0]["commit"])
        self.state.write_text("stale json")
        self.assertEqual(data, self.storage.load(self.state))
        self.assertEqual(1, self.models.Scan.objects.count())
        self.assertEqual(1, self.models.Hit.objects.count())
        self.assertEqual(1, self.models.Review.objects.count())
        self.assertEqual(1, self.models.MR.objects.count())
        self.assertEqual({}, self.storage.load(self.root / "replay.json"))

    def test_checked_mrs_without_matches_keep_metadata_but_no_code_or_assessment(self):
        self.client.blame[0]["commit"]["author_email"] = "peer@test"
        for _ in range(2):
            data = self.scan()
            self.storage.begin(self.state, data)
        self.assertEqual([], data["items"])
        mr = self.models.MR.objects.get()
        self.assertEqual("peer", mr.author)
        self.assertEqual(fixtures.mr(2)["web_url"], mr.web_url)
        self.assertFalse(self.models.Hit.objects.exists())
        self.assertFalse(self.models.Review.objects.exists())

    def test_same_evidence_reused_new_version_keeps_history_and_its_own_feedback(self):
        original = self.seed()["items"][0]
        self.storage.feedback(self.root, original["review_id"], "confirmed")
        self.storage.feedback(self.root, original["review_id"], "fixed")
        data = self.scan()
        self.storage.begin(self.state, data)
        self.assertEqual(original["review_id"], data["items"][0]["review_id"])
        self.assertEqual("fixed", self.storage.load(self.state)["items"][0]["feedback"])
        self.assertEqual(1, data["ai_reused"])
        self.assertFalse(watch.pending_reviews(data))
        self.client = fixtures.GitLab([fixtures.mr(2, head="d" * 40)])
        newer = self.scan()
        record = self.storage.begin(self.state, newer)
        item = newer["items"][0]
        self.assertNotIn("feedback", item)
        self.assertNotIn("ai", item)
        item["ai"] = fixtures.REVIEW
        self.storage.result(record, item)
        fresh = self.storage.load(self.state)
        self.assertEqual(1, fresh["ai_analyzed"])
        self.assertEqual([item], watch.pending_reviews(fresh))
        self.assertEqual(2, self.models.Review.objects.count())
        self.assertEqual(2, self.models.Hit.objects.count())
        self.assertEqual(1, self.models.Feedback.objects.count())
        self.assertEqual(3, self.models.Scan.objects.count())

    def test_transaction_failure_keeps_previous_view_and_rolls_back_new_rows(self):
        original = self.seed()
        self.client = fixtures.GitLab([fixtures.mr(3)])
        new = self.scan()
        with mock.patch.object(self.models.Hit.objects, "bulk_create", side_effect=db.IntegrityError):
            with self.assertRaises(db.IntegrityError):
                self.storage.begin(self.state, new)
        self.assertEqual(original, self.storage.load(self.state))
        self.assertEqual(1, self.models.Review.objects.count())

    def test_no_cross_inbox_or_cross_user_reuse(self):
        data = self.seed()
        other = self.root / "elsewhere" / "live.json"
        self.assertEqual({}, self.storage.load(other))
        with self.assertRaises(RuntimeError):
            self.storage.feedback(other.parent, data["items"][0]["review_id"], "fixed")
        with mock.patch.dict(fixtures.ME, username="someone"):
            new = self.scan()
            self.storage.begin(self.state, new)
            self.assertNotIn("ai", new["items"][0])
            self.assertFalse(new["notified_reviews"])
            with self.assertRaises(RuntimeError):
                self.storage.feedback(self.root, data["items"][0]["review_id"], "fixed")

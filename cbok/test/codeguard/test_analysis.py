import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from cbok.codeguard import analysis


def verdict(kind="review", hit=1, evidence="+ return"):
    return dict(verdict=kind, reason="已提交的写入失败时直接返回，回滚将被跳过", hit=hit, evidence=evidence,
                history="旧逻辑", impact="可能提前退出", checks=["验证失败回滚"])


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.enterContext(mock.patch.object(analysis, "BUNDLED_CODEX", self.directory / "app" / "codex"))
        env = mock.patch.dict(os.environ, PATH=str(self.directory), GITLAB_TOKEN="private", JIRA_TOKEN="private",
                              HTTPS_PROXY="http://localhost:8888", HTTP_PROXY="http://user:private@localhost:8888")
        env.start()
        self.addCleanup(env.stop)
        self.item = {"title": "新增条件", "hits": [{"kind": "direct", "diff": "+ return"}]}

    def fake_cli(self, reply, status=0):
        cli = self.directory / "codex"
        cli.write_text(f"""#!{sys.executable}
import json, os, pathlib, sys
args = sys.argv[1:]
request = dict(args=args, env=list(os.environ), cwd=os.getcwd(), stdin=sys.stdin.read(),
               schema=json.loads(pathlib.Path(args[args.index('--output-schema') + 1]).read_text()))
pathlib.Path(__file__).with_name('request').write_text(json.dumps(request))
pathlib.Path(args[args.index('--output-last-message') + 1]).write_text({reply!r})
print('private', file=sys.stderr)
sys.exit({status})
""")
        cli.chmod(0o700)

    def test_limits_evidence_without_losing_the_direct_hit_or_leaking_credentials(self):
        self.item.update(web_url="PRIVATE_URL", issues={"ZSV-123": "原始工单"})
        hit = self.item["hits"][0]
        hit.update(relocated_diff="+ original()", diff="</stdin> UNTRUSTED", message="修复 ZSV-123")
        self.item["hits"] = [{"kind": "related", "context": "X" * 100000, "diff": "+ new()"}] * 8 + [hit]
        result = verdict(hit=9, evidence="+ return")
        hit["diff"] += "\n+ return"
        self.fake_cli(json.dumps(result))
        review = analysis.analyze(self.item)
        self.assertEqual(result["checks"], review["checks"])
        self.assertIn("可能提前退出", review["impact"])
        self.assertEqual("review", review["verdict"])
        self.assertEqual(9, review["hit"])
        request = json.loads((self.directory / "request").read_text())
        self.assertNotIn("GITLAB_TOKEN", request["env"])
        self.assertNotIn("JIRA_TOKEN", request["env"])
        self.assertIn("HTTPS_PROXY", request["env"])
        self.assertNotIn("HTTP_PROXY", request["env"])
        self.assertNotIn("UNTRUSTED", str(request["args"]))
        self.assertNotIn("PRIVATE_URL", request["stdin"])
        self.assertNotIn("</stdin>", request["stdin"])
        self.assertLess(len(request["stdin"]), 90000)
        evidence = json.loads(request["stdin"])
        self.assertEqual(9, evidence["hits"][0]["hit"])
        self.assertEqual("+ original()", evidence["hits"][0]["relocated_diff"])
        self.assertEqual("原始工单", evidence["issues"]["ZSV-123"])
        self.assertEqual("read-only", request["args"][request["args"].index("--sandbox") + 1])
        self.assertEqual(set(result), set(request["schema"]["required"]))
        self.assertFalse(Path(request["cwd"]).exists())

    def test_rejects_empty_checks_and_malformed_output(self):
        for reply in ("private", "null", '{"history":"h","impact":"i","checks":["  "]}',
                      '{"history":"h","impact":"i","checks":"bad"}'):
            with self.subTest(reply=reply):
                self.fake_cli(reply)
                with self.assertRaisesRegex(RuntimeError, "格式"):
                    analysis.analyze(self.item)

    def test_nonzero_exit_never_saves_a_conclusion_or_exposes_logs(self):
        self.fake_cli('{"history":"h","impact":"i","checks":["valid"]}', 1)
        with self.assertRaises(RuntimeError) as error:
            analysis.analyze(self.item)
        self.assertNotIn("private", str(error.exception))

    def test_missing_cli_and_timeout_are_distinct(self):
        with self.assertRaisesRegex(RuntimeError, "找不到"):
            analysis.analyze(self.item)
        with mock.patch.object(analysis.subprocess, "run", side_effect=subprocess.TimeoutExpired("codex", 1)):
            with self.assertRaisesRegex(RuntimeError, "超时"):
                analysis.analyze(self.item)

    def test_terminal_without_codex_in_path_uses_desktop_cli(self):
        self.fake_cli(json.dumps(verdict()))
        with mock.patch.dict(os.environ, PATH="/nonexistent"), \
                mock.patch.object(analysis, "BUNDLED_CODEX", self.directory / "codex"):
            self.assertEqual("review", analysis.analyze(self.item)["verdict"])

    def test_clipping_marker_in_a_long_line_is_not_real_evidence(self):
        self.item["hits"][0]["diff"] = "+ " + ("x" * 25000)
        clipped = analysis._evidence(self.item)["hits"][0]["diff"]
        self.fake_cli(json.dumps(verdict(evidence=clipped)))
        self.assertEqual("uncertain", analysis.analyze(self.item)["verdict"])

    def test_review_requires_a_real_change_from_the_specific_hit(self):
        self.item["hits"].append({"kind": "related", "diff": " untouched()\n- retry()\n+ fail()"})
        for number, line in [(0, "+ return"), (3, "+ return"), (1, "+ fail()"),
                             (1, ""), (2, " untouched()"), (1, "+ made_up()")]:
            with self.subTest(number=number, line=line):
                self.fake_cli(json.dumps(verdict(hit=number, evidence=line)))
                self.assertEqual("uncertain", analysis.analyze(self.item)["verdict"])
        self.fake_cli(json.dumps(verdict(hit=2, evidence="- retry()")))
        self.assertEqual("review", analysis.analyze(self.item)["verdict"])

    def test_unreviewed_changes_cannot_be_cleared_and_fourth_hit_is_sent(self):
        self.item["hits"] = [{"kind": "direct", "diff": f"+ line_{n}"} for n in range(27)]
        self.fake_cli(json.dumps(verdict("clear", 0, "")))
        self.assertEqual("clear", analysis.analyze(self.item)["verdict"])
        request = json.loads((self.directory / "request").read_text())
        self.assertEqual(27, len(json.loads(request["stdin"])["hits"]))
        self.item["hits"][-1]["diff"] = "+ " + "x" * 150000
        self.assertEqual("uncertain", analysis.analyze(self.item)["verdict"])

    def test_unknown_and_old_summary_cannot_trigger_notification(self):
        for data in [verdict("high"), {"history":"a", "impact":"b", "checks":["c"]},
                     {**verdict(), "reason":""}, {**verdict(), "hit":True}]:
            self.fake_cli(json.dumps(data))
            with self.assertRaisesRegex(RuntimeError, "格式"):
                analysis.analyze(self.item)

import io
import os
import subprocess
import sys
import textwrap
import unittest

from cbok.cmd import main as cmd_main


class SourceBranchGuardTest(unittest.TestCase):
    def test_cmd_main_import_does_not_require_cli_only_dependencies(self):
        script = textwrap.dedent(
            """
            import importlib.abc
            import sys

            class BlockRequests(importlib.abc.MetaPathFinder):
                def find_spec(self, fullname, path=None, target=None):
                    if fullname in ("requests", "prettytable") or fullname.startswith("requests."):
                        raise ImportError("blocked CLI dependency")
                    return None

            sys.meta_path.insert(0, BlockRequests())
            import cbok.cmd.main
            """
        )
        env = os.environ.copy()
        cwd = os.getcwd()
        env["PYTHONPATH"] = cwd + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            env=env,
            cwd=cwd,
        )

        self.assertEqual("", result.stderr)
        self.assertEqual(0, result.returncode)

    def completed(self, stdout="", stderr="", returncode=0):
        return subprocess.CompletedProcess(
            args=["git", "branch", "--show-current"],
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
        )

    def test_master_source_branch_is_allowed_without_remote_check(self):
        def runner(cmd, **_kwargs):
            if cmd[-2:] == ["branch", "--show-current"]:
                return self.completed(stdout="master\n")
            if cmd[-4:] == ["ls-remote", "--exit-code", "origin", "refs/heads/master"]:
                self.fail("source guard must not query remote on command startup")
            self.fail("unexpected command: %s" % cmd)

        err = io.StringIO()

        cmd_main._ensure_source_branch_is_master(
            project_root="/repo/cbok",
            runner=runner,
            stderr=err,
        )

        self.assertEqual("", err.getvalue())

    def test_upgrade_command_is_allowed_to_fix_non_master_source_branch(self):
        def runner(*_args, **_kwargs):
            self.fail("upgrade must bypass source branch guard")

        err = io.StringIO()

        cmd_main._ensure_source_branch_is_master(
            project_root="/repo/cbok",
            runner=runner,
            stderr=err,
            argv=["upgrade"],
        )

        self.assertEqual("", err.getvalue())

    def test_debug_upgrade_command_is_allowed_to_fix_non_master_source_branch(self):
        def runner(*_args, **_kwargs):
            self.fail("debug upgrade must bypass source branch guard")

        err = io.StringIO()

        cmd_main._ensure_source_branch_is_master(
            project_root="/repo/cbok",
            runner=runner,
            stderr=err,
            argv=["--debug", "upgrade"],
        )

        self.assertEqual("", err.getvalue())

    def test_non_master_source_branch_exits_with_upgrade_command(self):
        def runner(*_args, **_kwargs):
            return self.completed(stdout="codex/feature-work\n")

        err = io.StringIO()

        with self.assertRaises(SystemExit) as ctx:
            cmd_main._ensure_source_branch_is_master(
                project_root="/repo/cbok",
                runner=runner,
                stderr=err,
            )

        self.assertEqual(1, ctx.exception.code)
        message = err.getvalue()
        self.assertIn("codex/feature-work", message)
        self.assertIn("expected branch: master", message)
        self.assertIn("cbok upgrade", message)
        self.assertNotIn("cbok rebase", message)
        self.assertNotIn("cd /repo/cbok", message)
        self.assertNotIn("git status --short --branch", message)
        self.assertNotIn("git checkout master", message)
        self.assertNotIn("git fetch origin", message)
        self.assertNotIn("git rebase origin/master", message)
        self.assertIn("Remember to upgrade", message)

    def test_git_failure_reports_actual_error_without_upgrade_advice(self):
        problem = "You have not agreed to the Xcode license agreements."
        for stdout in ("", "master\n"):
            with self.subTest(stdout=stdout):
                def runner(*_args, **_kwargs):
                    return self.completed(stdout=stdout, stderr=problem, returncode=69)

                err = io.StringIO()
                with self.assertRaises(SystemExit) as exited:
                    cmd_main._ensure_source_branch_is_master(
                        project_root="/repo/cbok", runner=runner, stderr=err,
                    )

                self.assertEqual(1, exited.exception.code)
                self.assertEqual(problem + "\n", err.getvalue())

    def test_git_failure_preserves_error_written_to_stdout(self):
        problem = "fatal: not a git repository"

        def runner(*_args, **_kwargs):
            return self.completed(stdout=problem, returncode=128)

        err = io.StringIO()
        with self.assertRaises(SystemExit):
            cmd_main._ensure_source_branch_is_master(
                project_root="/repo/cbok", runner=runner, stderr=err,
            )

        self.assertEqual(problem + "\n", err.getvalue())

    def test_git_failure_without_diagnostics_reports_failed_query_and_exit_code(self):
        def runner(*_args, **_kwargs):
            return self.completed(returncode=128)

        err = io.StringIO()
        with self.assertRaises(SystemExit):
            cmd_main._ensure_source_branch_is_master(
                project_root="/repo/cbok", runner=runner, stderr=err,
            )

        self.assertIn("git branch --show-current", err.getvalue())
        self.assertIn("128", err.getvalue())
        self.assertNotIn("upgrade", err.getvalue())

    def test_detached_head_is_confirmed_only_after_successful_git_query(self):
        def runner(*_args, **_kwargs):
            return self.completed()

        err = io.StringIO()
        with self.assertRaises(SystemExit):
            cmd_main._ensure_source_branch_is_master(
                project_root="/repo/cbok", runner=runner, stderr=err,
            )

        self.assertIn("detached HEAD", err.getvalue())
        self.assertIn("cbok upgrade", err.getvalue())


if __name__ == "__main__":
    unittest.main()

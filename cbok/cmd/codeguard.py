"""Command-line entry points for the personal CodeGuard inbox."""

import sys

from django import db

from cbok import exception
from cbok.cmd import args, base, output
from cbok.codeguard import models, service


def _report_options(method):
    method = args.args("--out", help="Report directory (relative to zstack-workspace or absolute)")(method)
    return args.args("--open", dest="open_report", action="store_true", help="Open the HTML report")(method)


def _scan_options(method):
    method = args.args("--email", action="append", help="Additional Git author email, repeatable")(method)
    method = args.args("--refresh", action="store_true", help="Recheck diffs and rerun triage on the first scan")(method)
    return _report_options(method)


def _invoke(action, **kwargs):
    try:
        return action(**kwargs)
    except KeyboardInterrupt:
        print("已停止。")
        return 0
    except db.Error as exc:
        output.fail(f"CodeGuard 数据库操作失败（{type(exc).__name__}），请检查 CBoK 数据库和 codeguard 表迁移。")
    except (exception.CBoKException, RuntimeError, OSError, ValueError, KeyError) as exc:
        output.fail(str(exc))


class CodeGuardCommands(base.BaseCommand):
    @args.action_description("Scan open GitLab MRs and triage matches with Codex")
    @_scan_options
    @args.args("--notify", action="store_true", help="Notify on new AI review recommendations (macOS)")
    @args.args("--git-only", action="store_true", help="Skip Codex and Jira")
    @args.args("--project", action="append", metavar="GROUP/REPO", help="Repeatable, defaults to zsvirt and zsvirt-utility")
    def scan(self, project=None, email=None, out=None, refresh=False, open_report=False, git_only=False, notify=False):
        """Collect open MRs affecting my code and assess possible regressions."""
        return _invoke(service.run, projects=project, emails=email, out=out, refresh=refresh,
                       open_report=open_report, git_only=git_only, send_notifications=notify)

    @args.action_description("Poll GitLab and notify on new AI review recommendations")
    @_scan_options
    @args.args("--no-notify", action="store_true", help="Disable macOS desktop alerts")
    @args.args("--interval", type=int, default=600, metavar="SECONDS", help="Delay after each scan (default 600, minimum 60)")
    @args.args("--project", action="append", metavar="GROUP/REPO", help="Repeatable, defaults to zsvirt and zsvirt-utility")
    def watch(self, project=None, email=None, out=None, refresh=False, open_report=False, interval=600, no_notify=False):
        """Run foreground scans until interrupted, opening only the first report."""
        return _invoke(service.run, projects=project, emails=email, out=out, refresh=refresh,
                       open_report=open_report, interval=interval, send_notifications=sys.platform == "darwin" and not no_notify)

    @args.action_description("Replay specific MRs in a separate inbox without notifications")
    @_scan_options
    @args.args("--git-only", action="store_true", help="Skip Codex and Jira")
    @args.args("refs", nargs="+", metavar="GROUP/REPO!IID", help="One or more quoted GitLab MR references")
    def replay(self, refs, email=None, out=None, refresh=False, open_report=False, git_only=False):
        """Assess historical MRs without affecting the live report."""
        return _invoke(service.run, refs=refs, emails=email, out=out, refresh=refresh,
                       open_report=open_report, git_only=git_only)

    @args.action_description("Record human feedback on one CodeGuard review")
    @args.args("--out", help="Report directory for this inbox")
    @args.args("status", choices=models.Feedback.Status.values, help="Human assessment")
    @args.args("review_id", type=int, help="Review number shown in the report")
    def feedback(self, review_id, status, out=None):
        """Save a user assessment against the exact reviewed version."""
        return _invoke(service.feedback, review_id=review_id, status=status, out=out)

    @args.action_description("View the latest CodeGuard report without calling GitLab or Codex")
    @_report_options
    @args.args("--replay", action="store_true", help="Show the historical replay report")
    def report(self, out=None, replay=False, open_report=False):
        """Show the last saved report, without contacting GitLab or Codex."""
        return _invoke(service.report, out=out, replay=replay, open_report=open_report)

"""Read GitLab and Jira through the workspace's zstack-dev-mcp clients."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tomllib
from urllib import parse


def node():
    paths = [shutil.which("node"), *sorted(Path.home().glob(".nvm/versions/node/v*/bin/node"), reverse=True)]
    for path in filter(None, paths):
        version = subprocess.check_output([path, "--version"], text=True).split(".")[0]
        if int(version.lstrip("v")) >= 18:
            return path
    raise RuntimeError("需要 Node.js 18 或更新版本来运行 zdev")


class Zdev:
    def __init__(self, root):
        self.node = node()
        self.http_client = (root / "zstack-dev-mcp/dist/shared/http-client.js").resolve()
        if not self.http_client.is_file():
            raise RuntimeError("请先在工作区准备 zstack-dev-mcp 的 dist 目录")
        config = root / ".mcp.json"
        if config.is_file():
            self.env = json.loads(config.read_text())["mcpServers"]["zdev"]["env"]
        else:
            config = Path.home() / ".codex/config.toml"
            self.env = tomllib.loads(config.read_text())["mcp_servers"]["zdev"]["env"]
        self.jira_url = self.env.get("JIRA_URL", "").rstrip("/")

    def get(self, path, service="gitlab"):
        keys = ("JIRA_URL", "JIRA_USER", "JIRA_TOKEN") if service == "jira" else ("GITLAB_URL", "GITLAB_TOKEN")
        if not all(self.env.get(k) for k in keys):
            raise RuntimeError(f"zdev 未配置 {service} 访问参数")
        config = {k: self.env[k] for k in keys}
        if service == "gitlab":
            config["GITLAB_RESOLVE_IP"] = self.env.get("GITLAB_RESOLVE_IP")
        try:
            result = subprocess.run([self.node, Path(__file__).with_name("zdev.mjs")],
                                    input=json.dumps(dict(config=config, path=path, service=service,
                                                          client_url=self.http_client.as_uri())),
                                    text=True, capture_output=True, timeout=35, check=True)
            reply = json.loads(result.stdout)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{service} 请求超时") from None
        except (subprocess.CalledProcessError, ValueError):
            raise RuntimeError("zdev 客户端运行失败，请检查 Node 和 zstack-dev-mcp") from None
        if "error" in reply:
            raise RuntimeError(f"{service} {reply['error']}")
        return reply["value"]


def endpoint(project):
    return "/projects/" + parse.quote(project, safe="")


def load_mrs(client, project):
    rows = {}
    page = 1
    while True:
        result = client.get(f"{endpoint(project)}/merge_requests?state=opened&scope=all&per_page=100&page={page}")
        if not isinstance(result, list):
            raise RuntimeError("MR 列表格式异常")
        before = len(rows)
        rows.update({mr["iid"]: mr for mr in result})
        if len(result) < 100:
            return rows.values()
        if len(rows) == before:
            raise RuntimeError("GitLab 分页返回重复数据")
        page += 1


def get_changes(client, project, iid):
    mr = client.get(f"{endpoint(project)}/merge_requests/{iid}/changes?access_raw_diffs=true")
    if not isinstance(mr, dict) or mr.get("iid") != iid:
        raise RuntimeError("GitLab 返回了无效的 MR 详情")
    refs = mr.get("diff_refs") or {}
    for key in ("base_sha", "head_sha"):
        if not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", refs.get(key) or ""):
            raise RuntimeError("GitLab 尚未生成完整的 MR 版本")
    if mr.get("sha") != refs["head_sha"]:
        raise RuntimeError("MR 在更新中，版本与 diff 不一致")
    changes = mr.get("changes")
    if (not isinstance(changes, list) or not all(isinstance(c, dict) for c in changes) or mr.get("overflow") or
            str(mr.get("changes_count") or len(changes)) != str(len(changes))):
        raise RuntimeError("GitLab 返回的文件列表不完整")
    return mr


def attach_remote_blame(client, project, repo, base, changes):
    if (repo / ".git").exists():
        result = subprocess.run(["git", "-C", repo, "rev-parse", "--is-shallow-repository", "--verify", base + "^{commit}"],
                                env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
                                capture_output=True, timeout=10, text=True)
        if result.returncode == 0 and result.stdout.splitlines() == ["false", base]:
            return
    for change in changes:
        if change.get("diff") and not change.get("new_file"):
            path = parse.quote(change["old_path"], safe="")
            try:
                change["blame"] = client.get(f"{endpoint(project)}/repository/files/{path}/blame?ref={base}")
            except RuntimeError as exc:
                change["blame_error"] = str(exc)

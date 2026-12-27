"""Personal scan state. Live polling and explicit historical replays stay separate."""
from datetime import datetime
import json
import os
import re
import subprocess
import tempfile

from cbok.codeguard import analysis, match, report, source


def new_direct(data):
    return [item for item in data["items"] if data["mode"] == "live" and item["is_new"]
            and any(h["kind"] == "direct" for h in item["hits"])]


def _version(item):
    return [item[k] for k in ("base", "head", "target_branch")]


def review_items(data):
    return [item for item in data["items"] if data["ai_mode"] and not item.get("ai_error")
            and item.get("ai", {}).get("verdict") == "review"]


def pending_reviews(data):
    if data["mode"] != "live":
        return []
    return [item for item in review_items(data)
            if data["notified_reviews"].get(f"{item['project']}!{item['iid']}") != _version(item)]


def mark_notified(data, items):
    for item in items:
        data["notified_reviews"][f"{item['project']}!{item['iid']}"] = _version(item)


def save(folder, data):
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    for suffix, body in [("html", report.render(data)), ("json", json.dumps(data, ensure_ascii=False, indent=2))]:
        with tempfile.NamedTemporaryFile("w", dir=folder, encoding="utf-8", delete=False) as stream:
            stream.write(body)
        os.replace(stream.name, folder / (data["mode"] + "." + suffix))


def _issues(client, item):
    texts = [item["title"], item["description"], *(h["message"] for h in item["hits"])]
    keys = dict.fromkeys(re.findall(r"\b[A-Z][A-Z0-9_]+-\d+\b", "\n".join(texts)))
    titles = {}
    for key in list(keys)[:6]:
        try:
            titles[key] = client.get(f"/issue/{key}?fields=summary", "jira")["fields"]["summary"]
        except (RuntimeError, KeyError, TypeError, OSError):
            titles[key] = "未能读取此工单"
    return titles


def summarize(client, item):
    item["issues"] = _issues(client, item)
    try:
        result = analysis.analyze(item)
        if item.get("incomplete") and result["verdict"] == "clear":
            result = dict(result, verdict="uncertain", reason="部分文件扫描不完整，请查看扫描警告。")
        item["ai"] = result
    except RuntimeError as exc:
        item["ai_error"] = str(exc)


def _stamp(mr):
    return [mr["sha"], mr["target_branch"], mr["updated_at"]]


def _read_item(client, root, project, mr, emails):
    repo = root / project.rsplit("/", 1)[-1]
    base = mr["diff_refs"]["base_sha"]
    changes = [dict(change) for change in mr["changes"]]
    source.attach_remote_blame(client, project, repo, base, changes)
    hits, warnings = match.match_changes(repo, base, changes, emails)
    fields = {k: mr[k] for k in ("iid", "title", "web_url", "target_branch", "updated_at")}
    return dict(fields, author=mr["author"]["username"], project=project, hits=hits, incomplete=bool(warnings),
                description=mr.get("description") or "", base=base, head=mr["sha"]), warnings


def _record(data, key, item, last, refresh):
    version = _version(item)
    same_version = version == [last.get(k) for k in ("base", "head", "target_branch")]
    item["is_new"] = False
    if data["mode"] == "live":
        item["is_new"] = not same_version
        if any(hit["kind"] == "direct" for hit in item["hits"]):
            item["is_new"] = data["seen_direct"].get(key) != version
            data["seen_direct"][key] = version
    if (not refresh and same_version and item.get("incomplete", False) == last.get("incomplete", False) and
            all(item[k] == last.get(k) for k in ("hits", "title", "description"))):
        item.update({k: last[k] for k in ("ai", "ai_error", "issues") if k in last})
    if data["ai_mode"] and item.get("ai", {}).get("verdict") not in ("review", "clear", "uncertain"):
        item.pop("ai", None)
    data["items"].append(item)


def scan(client, *, root, projects, previous, replay=(), emails=(), refresh=False, ai=False):
    me = client.get("/user")
    addresses = sorted({e.lower().strip() for e in [me.get("email"), *emails] if e and e.strip()})
    if not addresses:
        raise RuntimeError("GitLab 没有返回邮箱，请使用 --email 指定 Git 作者邮箱")
    mode = "replay" if replay else "live"
    data = dict(mode=mode, ai_mode=ai, user=me["username"], emails=addresses, projects=projects, total=0,
                jira_url=getattr(client, "jira_url", ""), skipped=0, warnings=[], items=[], checked={}, catalog={})
    if any(previous.get(k) != data[k] for k in ("user", "mode", "emails")):
        previous = {}
    data["seen_direct"] = dict(previous.get("seen_direct", {}))
    data["notified_reviews"] = dict(previous.get("notified_reviews", {}))
    old = {f"{i['project']}!{i['iid']}": i for i in previous.get("items", [])}
    for project in projects:
        try:
            rows = ([dict(iid=n) for p, n in replay if p == project] if replay else source.load_mrs(client, project))
        except (RuntimeError, KeyError, TypeError) as exc:
            data["warnings"].append(f"{project} · {exc}")
            continue
        for row in rows:
            key = f"{project}!{row['iid']}"
            data["total"] += 1
            try:
                last = old.get(key, {})
                if not replay and row["author"]["id"] == me["id"]:
                    data["skipped"] += 1
                    continue
                if not replay and not refresh and previous.get("checked", {}).get(key) == _stamp(row):
                    data["checked"][key] = _stamp(row)
                    mr = row
                    item = last.copy()
                else:
                    mr = source.get_changes(client, project, row["iid"])
                    if not replay and mr["state"] != "opened":
                        data["total"] -= 1
                        continue
                    if mr["author"]["id"] == me["id"]:
                        data["skipped"] += 1
                        continue
                    item, warnings = _read_item(client, root, project, mr, addresses)
                    data["warnings"].extend(f"{key} · {msg}" for msg in warnings)
                    if not warnings:
                        data["checked"][key] = _stamp(mr)
                data["catalog"][key] = dict(title=mr["title"], web_url=mr["web_url"], author=mr["author"]["username"])
                if item.get("hits"):
                    _record(data, key, item, last, refresh)
            except (RuntimeError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
                data["checked"].pop(key, None)
                data["warnings"].append(f"{key} · {exc}")
    data["generated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    return data

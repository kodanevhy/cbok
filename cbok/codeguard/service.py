"""Run a personal CodeGuard inbox against the configured ZStack workspace."""

import json
from pathlib import Path
import re
import subprocess
import sys
import time
import webbrowser

from django import db

from cbok import exception, utils
from cbok.codeguard import source, storage, watch


DEFAULT_PROJECTS = ("zvf/zsvirt", "zvf/zsvirt-utility")


def notify(items):
    names = "、".join(f"{i['project'].split('/')[-1]} !{i['iid']}" for i in items[:3])
    message = f"AI 建议你参与评审的 MR 有 {len(items)} 个。{names}"
    script = 'on run argv\n display notification (item 1 of argv) with title "CodeGuard"\nend run'
    subprocess.run(["osascript", "-e", script, message], check=True, timeout=10)


def _scope(projects, refs):
    replay = []
    for ref in refs:
        project, _, iid = ref.rpartition("!")
        if not re.fullmatch(r"[1-9][0-9]*", iid):
            raise exception.InvalidParam(message="回放格式为 'zvf/zsvirt-utility!165'")
        replay.append((project, int(iid)))
    projects = list(dict.fromkeys([p for p, _ in replay] or projects or DEFAULT_PROJECTS))
    if any(not re.fullmatch(r"(?:[\w-][\w.-]*/)+[\w-][\w.-]*", p) for p in projects):
        raise exception.InvalidParam(message="项目名格式为 group/repo")
    return projects, list(dict.fromkeys(replay))


def _workspace():
    return Path(utils.locate_project_path("zs", "zstack-workspace")).absolute()


def _folder(out, root=None):
    folder = Path(out or "docs/cache/codeguard").expanduser()
    if folder.is_absolute():
        return folder
    return (root or _workspace()) / folder


def _summary(data, path):
    print(f"{data['generated_at']} · 共 {data['total']} 个 MR，跳过本人 {data['skipped']} 个，"
          f"Git 命中 {len(data['items'])} 个")
    if data.get("ai_mode"):
        if "ai_analyzed" in data:
            print(f"本轮调用 Codex {data['ai_analyzed']} 次，复用 {data['ai_reused']} 条评审")
        reviews = len(watch.review_items(data))
        clear = sum(1 for item in data["items"] if item.get("ai", {}).get("verdict") == "clear")
        print(f"AI 建议参与评审 {reviews} 个，待确认 {len(data['items']) - reviews - clear} 个，未发现问题 {clear} 个")
    print(f"报告 {path}", flush=True)
    for warning in data["warnings"]:
        print(warning, file=sys.stderr)
    for item in data["items"]:
        if data.get("ai_mode") and item.get("ai_error"):
            print(f"{item['project']} !{item['iid']} · {item['ai_error']}，可用 --refresh 重试", file=sys.stderr)


def _open(path):
    if not webbrowser.open(path.as_uri()):
        raise RuntimeError(f"无法启动浏览器，请手动打开 {path}")


def report(*, out=None, replay=False, open_report=False):
    state = _folder(out) / ("replay.json" if replay else "live.json")
    path = state.with_suffix(".html")
    try:
        data = storage.load(state)
    except db.Error:
        if not state.is_file() or not path.is_file():
            raise
        print("数据库不可用，正在读取本地导出，内容可能过期。", file=sys.stderr)
        data = json.loads(state.read_text(encoding="utf-8"))
    else:
        if data:
            watch.save(state.parent, data)
    if not data:
        command = "replay" if replay else "scan"
        raise FileNotFoundError(f"未找到报告，请先运行 cbok codeguard {command}")
    _summary(data, path)
    if open_report:
        _open(path)
    return 0


def feedback(review_id, status, out=None):
    state = storage.feedback(_folder(out), review_id, status)
    print(f"已保存评审 #{review_id} 的反馈 · {status}")
    return report(out=state.parent, replay=state.stem == "replay")


def _scan(client, root, state, projects, replay, emails, refresh, ai, send_notifications):
    db.close_old_connections()
    previous = storage.load(state)
    print("正在扫描 " + "、".join(projects), flush=True)
    data = watch.scan(client, root=root, projects=projects, previous=previous,
                      replay=replay, emails=emails, refresh=refresh, ai=ai)
    scan = storage.begin(state, data, refresh=refresh and ai)
    watch.save(state.parent, data)
    failed = bool(data["warnings"])
    if ai:
        for item in data["items"]:
            if not item.get("ai"):
                print(f"Codex 正在分析 {item['project']} !{item['iid']}", flush=True)
                item.pop("ai_error", None)
                watch.summarize(client, item)
                storage.result(scan, item)
                data["ai_analyzed"] = scan.ai_analyzed
                watch.save(state.parent, data)
            if item.get("ai_error"):
                failed = True
        alerts = watch.pending_reviews(data) if send_notifications else watch.review_items(data)
    else:
        alerts = watch.new_direct(data)
    _summary(data, state.with_suffix(".html"))
    for item in alerts:
        print(f"  {item['project']} !{item['iid']}  {item['web_url']}")
    if send_notifications and alerts:
        try:
            notify(alerts)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"系统提醒未送达，下次监听时重试。{exc}", file=sys.stderr)
            failed = True
        else:
            storage.delivered(alerts)
            watch.mark_notified(data, alerts)
            watch.save(state.parent, data)
    return int(failed)


def run(*, projects=None, refs=(), emails=None, out=None, refresh=False, open_report=False,
        git_only=False, send_notifications=False, interval=None):
    import fcntl

    if interval is not None and interval < 60:
        raise exception.InvalidParam(message="持续轮询至少间隔 60 秒")
    if send_notifications and (git_only or refs or sys.platform != "darwin"):
        raise exception.InvalidParam(message="系统提醒仅适用于 macOS 上启用 AI 的实时扫描")
    projects, replay = _scope(projects, refs)
    root = _workspace()
    if not root.is_dir():
        raise FileNotFoundError(f"未找到 ZStack 工作区 {root}")
    folder = _folder(out, root)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    state = folder / ("replay.json" if replay else "live.json")
    with state.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(f"{folder} 已有扫描进程，请查看现有报告或选择其他 --out 目录") from None
        client = source.Zdev(root)
        while True:
            try:
                status = _scan(client, root, state, projects, replay, emails or (), refresh,
                               not git_only, send_notifications)
                refresh = False
                if open_report:
                    open_report = False
                    _open(state.with_suffix(".html"))
                if interval is None:
                    return status
            except db.Error as exc:
                if interval is None:
                    raise
                print(f"本轮数据库操作失败（{type(exc).__name__}），下轮重试。", file=sys.stderr)
            except (RuntimeError, OSError, ValueError, KeyError) as exc:
                if interval is None:
                    raise
                print(f"本轮扫描失败，已有报告可能过期。{exc}", file=sys.stderr)
            print(f"{interval} 秒后再次扫描。按 Ctrl+C 停止。", flush=True)
            time.sleep(interval)

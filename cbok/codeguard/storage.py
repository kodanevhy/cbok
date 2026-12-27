"""Persist CodeGuard history and rebuild the current inbox from the CBoK database."""

from datetime import datetime
import hashlib
import json

from django.db import transaction
from django.utils import timezone

from cbok.codeguard import models


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _inbox(state):
    return _digest(str(state.parent.resolve() / state.name))


def _mr_key(item):
    return f"{item['project']}!{item['iid']}"


def _assessment(item):
    ai = item.get("ai")
    if not ai or ai.get("verdict") not in ("clear", "review", "uncertain"):
        ai = None
    return dict(ai=ai, verdict=ai["verdict"] if ai else "", error=item.get("ai_error", ""), issues=item.get("issues"))


def _restore(item, review):
    item["review_id"] = review.pk
    if review.error:
        item["ai_error"] = review.error
    elif review.ai:
        item["ai"] = review.ai
    if review.issues is not None:
        item["issues"] = review.issues
    if hasattr(review, "feedback"):
        item["feedback"] = review.feedback.status


def _notifications(owner, items):
    versions = {_mr_key(i): [i["base"], i["head"], i["target_branch"]] for i in items}
    rows = models.Notification.objects.filter(mr__owner=owner).select_related("mr").order_by("-id")
    delivered = {}
    for row in rows:
        key = f"{row.mr.project}!{row.mr.iid}"
        version = [row.base, row.head, row.target_branch]
        if key not in delivered or versions.get(key) == version:
            delivered[key] = version
    return delivered


def load(state):
    scan = models.Scan.objects.filter(inbox=_inbox(state)).order_by("-pk").first()
    if scan is None:
        if not state.is_file():
            return {}
        data = json.loads(state.read_text(encoding="utf-8"))
        if state.stem != data.get("mode"):
            raise ValueError(f"旧报告类型不匹配，请检查 {state}")
        begin(state, data, imported=True)
        return data

    data = scan.snapshot
    if not scan.imported and data.get("ai_mode"):
        data.update(ai_analyzed=scan.ai_analyzed, ai_reused=scan.ai_reused)
    ids = [item["review_id"] for item in data["items"]]
    reviews = (models.Review.objects.filter(mr__owner=scan.owner)
               .select_related("mr", "feedback").prefetch_related("hits").in_bulk(ids))
    for item in data["items"]:
        review = reviews[item["review_id"]]
        mr = review.mr
        item.update(project=mr.project, iid=mr.iid, author=mr.author, web_url=mr.web_url,
                    base=review.base, head=review.head, target_branch=review.target_branch,
                    title=review.title, description=review.description, incomplete=review.incomplete,
                    hits=[dict(hit.evidence, kind=hit.kind, path=hit.path, line=hit.line, commit=hit.commit)
                          for hit in review.hits.all()])
        _restore(item, review)
    data["notified_reviews"] = _notifications(scan.owner, data["items"])
    return data


def _mrs(owner, data):
    catalog = data.pop("catalog", {})
    catalog.update({_mr_key(item): item for item in data["items"]})
    keys = set(data["checked"]) | catalog.keys()
    if data.get("notified_reviews"):
        keys.update(data["notified_reviews"])
    query = models.MR.objects.filter(owner=owner, iid__in={int(k.rsplit("!", 1)[1]) for k in keys})
    rows = {f"{row.project}!{row.iid}": row for row in query}
    new = []
    for key in keys - rows.keys():
        project, iid = key.rsplit("!", 1)
        new.append(models.MR(owner=owner, project=project, iid=int(iid)))
    if new:
        models.MR.objects.bulk_create(new)
        rows = {f"{row.project}!{row.iid}": row for row in query.all()}
    changed = []
    for key, item in catalog.items():
        mr = rows[key]
        if (mr.title, mr.author, mr.web_url) != (item["title"], item["author"], item["web_url"]):
            mr.title, mr.author, mr.web_url = item["title"], item["author"], item["web_url"]
            changed.append(mr)
    if changed:
        models.MR.objects.bulk_update(changed, ["title", "author", "web_url"])
    return rows


def _review(mr, item, refresh):
    version = {key: item[key] for key in ("base", "head", "target_branch", "title", "description")}
    version["incomplete"] = item.get("incomplete", False)
    fingerprint = _digest([version, item["hits"]])
    review, created = models.Review.objects.select_related("feedback").get_or_create(
        mr=mr, fingerprint=fingerprint, defaults={**version, **_assessment(item)})
    if created:
        hits = []
        for hit in item["hits"]:
            evidence = hit.copy()
            fields = {key: evidence.pop(key) for key in ("path", "line", "kind", "commit")}
            hits.append(models.Hit(review=review, evidence=evidence, **fields))
        models.Hit.objects.bulk_create(hits)
    for key in ("feedback", "ai", "ai_error", "issues"):
        item.pop(key, None)
    item["review_id"] = review.pk
    if not refresh:
        _restore(item, review)
    elif hasattr(review, "feedback"):
        item["feedback"] = review.feedback.status


@transaction.atomic
def begin(state, data, *, imported=False, refresh=False):
    inbox = _inbox(state)
    owner = _digest([inbox, data["user"], data["emails"]])
    rows = _mrs(owner, data)
    if imported:
        for key, (base, head, target) in data.get("notified_reviews", {}).items():
            models.Notification.objects.get_or_create(mr=rows[key], base=base, head=head, target_branch=target)
    data["notified_reviews"] = _notifications(owner, data["items"])
    for item in data["items"]:
        _review(rows[_mr_key(item)], item, refresh)
    if data.get("ai_mode") and not imported:
        data.update(ai_analyzed=0, ai_reused=sum(1 for item in data["items"] if item.get("ai")))
    snapshot = {k: v for k, v in data.items() if k not in ("items", "notified_reviews", "ai_analyzed", "ai_reused")}
    snapshot["items"] = [{k: item[k] for k in ("review_id", "is_new", "updated_at")} for item in data["items"]]
    # Keep only one resumable snapshot. Earlier scans retain their counters.
    models.Scan.objects.filter(inbox=inbox, snapshot__isnull=False).update(snapshot=None)
    return models.Scan.objects.create(
        inbox=inbox, owner=owner, username=data["user"], mode=data["mode"],
        scanned_at=datetime.fromisoformat(data["generated_at"]), imported=imported,
        total=data["total"], skipped=data["skipped"], matched=len(data["items"]),
        snapshot=snapshot, ai_reused=data.get("ai_reused", 0))


@transaction.atomic
def result(scan, item):
    values = {"error": item["ai_error"]} if item.get("ai_error") else _assessment(item)
    models.Review.objects.filter(pk=item["review_id"], mr__owner=scan.owner).update(**values)
    scan.ai_analyzed += 1
    scan.save(update_fields=["ai_analyzed"])


@transaction.atomic
def delivered(items):
    for item in items:
        review = models.Review.objects.get(pk=item["review_id"])
        models.Notification.objects.get_or_create(
            mr_id=review.mr_id, base=review.base, head=review.head, target_branch=review.target_branch,
            defaults={"delivered_at": timezone.now()})


@transaction.atomic
def feedback(folder, review_id, status):
    if status not in models.Feedback.Status.values:
        raise ValueError("无效反馈，请选择 confirmed、false-positive 或 fixed")
    for mode in ("live", "replay"):
        state = folder / (mode + ".json")
        scan = models.Scan.objects.filter(inbox=_inbox(state)).order_by("-pk").first()
        if scan is None:
            continue
        review = models.Review.objects.filter(pk=review_id, mr__owner=scan.owner).exclude(verdict="").first()
        if review:
            models.Feedback.objects.update_or_create(review=review, defaults={"status": status})
            return state
    raise RuntimeError("当前收件箱中没有对应的 AI 评审，请核对评审编号和 --out")

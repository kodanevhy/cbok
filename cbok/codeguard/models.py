"""CodeGuard records in the configured CBoK database."""

from django.db import models


class Scan(models.Model):
    inbox = models.CharField(max_length=64, db_index=True)
    owner = models.CharField(max_length=64)
    username = models.CharField(max_length=255)
    mode = models.CharField(max_length=10)
    scanned_at = models.DateTimeField()
    imported = models.BooleanField(default=False)
    total = models.PositiveIntegerField()
    skipped = models.PositiveIntegerField()
    matched = models.PositiveIntegerField()
    ai_analyzed = models.PositiveIntegerField(default=0)
    ai_reused = models.PositiveIntegerField(default=0)
    snapshot = models.JSONField(null=True)


class MR(models.Model):
    owner = models.CharField(max_length=64, db_index=True)
    project = models.CharField(max_length=512)
    iid = models.PositiveBigIntegerField()
    title = models.TextField(blank=True)
    author = models.CharField(max_length=255, blank=True)
    web_url = models.TextField(blank=True)

    class Meta:
        unique_together = ("owner", "project", "iid")


class Review(models.Model):
    mr = models.ForeignKey(MR, on_delete=models.CASCADE)
    fingerprint = models.CharField(max_length=64)
    base = models.CharField(max_length=64)
    head = models.CharField(max_length=64)
    target_branch = models.TextField()
    title = models.TextField()
    description = models.TextField()
    incomplete = models.BooleanField()
    created_at = models.DateTimeField(auto_now_add=True)
    verdict = models.CharField(max_length=16, blank=True, db_index=True)
    ai = models.JSONField(null=True)
    issues = models.JSONField(null=True)
    error = models.TextField(blank=True)

    class Meta:
        unique_together = ("mr", "fingerprint")


class Hit(models.Model):
    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name="hits")
    path = models.TextField()
    line = models.PositiveIntegerField()
    kind = models.CharField(max_length=16)
    commit = models.CharField(max_length=64)
    evidence = models.JSONField()

    class Meta:
        ordering = ["id"]


class Notification(models.Model):
    mr = models.ForeignKey(MR, on_delete=models.CASCADE)
    base = models.CharField(max_length=64)
    head = models.CharField(max_length=64)
    target_branch = models.CharField(max_length=255)
    delivered_at = models.DateTimeField(null=True)

    class Meta:
        unique_together = ("mr", "base", "head", "target_branch")


class Feedback(models.Model):
    class Status(models.TextChoices):
        CONFIRMED = "confirmed", "已确认问题"
        FALSE_POSITIVE = "false-positive", "误报"
        FIXED = "fixed", "已修复"

    review = models.OneToOneField(Review, on_delete=models.CASCADE)
    status = models.CharField(max_length=16, choices=Status.choices)
    updated_at = models.DateTimeField(auto_now=True)

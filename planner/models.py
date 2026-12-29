import uuid
from django.conf import settings
from django.db import models, transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone
from pgvector.django import VectorField
from .embeddings import embed_model

class Course(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    name = models.CharField(max_length=120)
    color = models.CharField(max_length=7, default="#3769d6")
    semester = models.CharField(max_length=20, blank=True)
    code = models.CharField(max_length=30, blank=True)
    note = models.TextField(blank=True)
    archived_at = models.DateTimeField(null=True, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "semester", "name"], name="unique_user_semester_course")]
    def __str__(self): return f"{self.name}（{self.semester}）" if self.semester else self.name

class TaskQuerySet(models.QuerySet):
    def current(self):
        """Without archived tasks, and without finished or paused tasks of archived courses."""
        return self.filter(archived_at=None).exclude(models.Q(course__archived_at__isnull=False) & (models.Q(completed=True) | models.Q(paused=True)))

class Task(models.Model):
    TYPES = [("assignment", "作業"), ("report", "報告"), ("exam", "考試"), ("study", "複習"), ("other", "其他")]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="tasks")
    kind = models.CharField(max_length=20, choices=TYPES, default="assignment")
    title = models.CharField(max_length=200)
    instructions = models.TextField(blank=True)
    deadline = models.DateTimeField(null=True, blank=True)  # empty: not confirmed yet, so not scheduled
    importance = models.PositiveSmallIntegerField(default=2, choices=[(1,"低"),(2,"中"),(3,"高")])
    completed = models.BooleanField(default=False)
    paused = models.BooleanField(default=False)
    archived_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    objects = TaskQuerySet.as_manager()
    class Meta:
        ordering = ["completed", models.F("deadline").asc(nulls_last=True), "id"]
    def __str__(self): return self.title

class CurrentStepManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(archived_at=None)

class Step(models.Model):
    STATUSES = [("todo", "未開始"), ("doing", "進行中"), ("paused", "暫停"), ("done", "已完成")]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="steps")
    title = models.CharField(max_length=200)
    detail = models.TextField(blank=True)
    result_check = models.TextField(blank=True)
    minutes = models.PositiveIntegerField(default=60)
    order = models.PositiveIntegerField(default=1)
    original_minutes = models.PositiveIntegerField(null=True, blank=True)  # own estimate, when a suggested time was applied
    remaining_minutes = models.PositiveIntegerField(null=True, blank=True)  # empty: nothing logged yet, use minutes
    status = models.CharField(max_length=10, choices=STATUSES, default="todo")
    splittable = models.BooleanField(default=True)
    archived_at = models.DateTimeField(null=True, blank=True)  # removed by the student, kept for its progress records
    objects = CurrentStepManager()  # also used by task.steps and depends_on
    everything = models.Manager()
    depends_on = models.ManyToManyField("self", symmetrical=False, blank=True, related_name="next_steps")
    class Meta:
        ordering = ["order", "id"]
    def __str__(self): return self.title
    @property
    def left(self):
        """Minutes of work still to do."""
        if self.status == "done":
            return 0
        return self.minutes if self.remaining_minutes is None else self.remaining_minutes

class StudyLog(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    step = models.ForeignKey(Step, on_delete=models.CASCADE, related_name="logs")
    minutes = models.PositiveIntegerField()
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["-created_at", "-id"]

class StudyTimer(models.Model):
    """The one study session a user is timing. Removed once it is recorded or discarded."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    step = models.ForeignKey(Step, on_delete=models.CASCADE)
    item = models.ForeignKey("ScheduleItem", on_delete=models.SET_NULL, null=True, blank=True)
    seconds = models.PositiveIntegerField(default=0)  # before the last pause
    running_since = models.DateTimeField(null=True, blank=True)  # empty while paused
    def elapsed(self, now=None):
        now = now or timezone.now()
        return self.seconds + (max(0, int((now - self.running_since).total_seconds())) if self.running_since else 0)
    @property
    def minutes(self):
        return min(1440, max(1, round(self.elapsed() / 60)))

class AvailabilityRule(models.Model):
    """Weekly study time. Rules with dates replace the ordinary ones for that whole period."""
    WEEKDAYS = [(0, "星期一"), (1, "星期二"), (2, "星期三"), (3, "星期四"), (4, "星期五"), (5, "星期六"), (6, "星期日")]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    weekday = models.PositiveSmallIntegerField(choices=WEEKDAYS)
    start = models.TimeField()
    end = models.TimeField()
    start_date = models.DateField(null=True, blank=True)
    until = models.DateField(null=True, blank=True)
    class Meta:
        ordering = ["weekday", "start"]

class BusyBlock(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    title = models.CharField(max_length=120)
    start = models.DateTimeField()
    end = models.DateTimeField()
    class Meta:
        ordering = ["start"]

class RecurringBusyBlock(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    title = models.CharField(max_length=120)
    weekday = models.PositiveSmallIntegerField(choices=AvailabilityRule.WEEKDAYS)
    start = models.TimeField()
    end = models.TimeField()
    start_date = models.DateField(default=timezone.localdate)
    until = models.DateField(null=True, blank=True)
    class Meta:
        ordering = ["weekday", "start"]

class RecurringBusyException(models.Model):
    """One date of a weekly busy period that is cancelled (no times) or moved to other times."""
    rule = models.ForeignKey(RecurringBusyBlock, on_delete=models.CASCADE, related_name="exceptions")
    date = models.DateField()
    start = models.TimeField(null=True, blank=True)
    end = models.TimeField(null=True, blank=True)
    class Meta:
        ordering = ["date"]
        constraints = [models.UniqueConstraint(fields=["rule", "date"], name="unique_rule_exception_date")]

class ExtraAvailability(models.Model):
    """Study time on one date only, on top of the weekly rules."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    start = models.DateTimeField()
    end = models.DateTimeField()
    class Meta:
        ordering = ["start"]

class DailyOverride(models.Model):
    """How much longer the user can study on one date, counted from set_at."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    date = models.DateField()
    available_minutes = models.PositiveIntegerField()
    set_at = models.DateTimeField()
    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "date"], name="unique_user_override_date")]

class PlannerPreference(models.Model):
    BUFFERS = [(0, "不標示"), (12, "期限前半天"), (24, "期限前一天")]
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    buffer_hours = models.PositiveSmallIntegerField(choices=BUFFERS, default=24)
    SESSIONS = [(60, "1 小時"), (90, "1 小時 30 分"), (120, "2 小時"), (0, "不限制")]
    session_minutes = models.PositiveSmallIntegerField(choices=SESSIONS, default=90)
    DAILY = [(60, "1 小時"), (120, "2 小時"), (180, "3 小時"), (240, "4 小時"), (300, "5 小時"), (360, "6 小時"), (0, "不限制")]
    daily_minutes = models.PositiveSmallIntegerField(choices=DAILY, default=180)

class PlanVersion(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)
    active = models.BooleanField(default=False)
    SOURCES = [("auto", "自動排程"), ("manual", "手動調整")]
    source = models.CharField(max_length=10, choices=SOURCES, default="auto")

class ScheduleItem(models.Model):
    plan = models.ForeignKey(PlanVersion, on_delete=models.CASCADE, related_name="items")
    step = models.ForeignKey(Step, on_delete=models.CASCADE)
    start = models.DateTimeField()
    end = models.DateTimeField()
    locked = models.BooleanField(default=False)
    log = models.ForeignKey(StudyLog, on_delete=models.SET_NULL, null=True, blank=True, related_name="items")  # set once progress is recorded
    class Meta:
        ordering = ["start"]

def notice_path(instance, filename):
    return f"notices/{uuid.uuid4().hex}.jpg"

class NoticeImport(models.Model):
    """A notice waiting for the student. Afterwards only the picture is kept with its task, if the student wants it."""
    STATUSES = [("pending", "等待辨識"), ("ready", "等待確認"), ("failed", "辨識失敗")]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    task = models.ForeignKey(Task, on_delete=models.CASCADE, null=True, blank=True, related_name="notices")
    image = models.FileField(upload_to=notice_path, blank=True)  # empty when the student pasted text
    text = models.TextField(blank=True)
    fields = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default="pending")
    error = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["-created_at"]

@receiver(post_delete, sender=NoticeImport)
def delete_notice_file(sender, instance, **kwargs):
    if instance.image:
        transaction.on_commit(lambda: instance.image.storage.delete(instance.image.name))

class AIDraftLog(models.Model):
    """How one AI step draft went. Holds numbers only, never task or step wording."""
    OUTCOMES = [("ok", "成功"), ("connection", "無法連線"), ("format", "格式錯誤")]
    model = models.CharField(max_length=80)
    prompt_version = models.CharField(max_length=20)
    seconds = models.FloatField()
    outcome = models.CharField(max_length=12, choices=OUTCOMES)
    steps = models.PositiveSmallIntegerField(default=0)
    saved = models.BooleanField(default=False)
    kept = models.PositiveSmallIntegerField(default=0)
    edited = models.PositiveSmallIntegerField(default=0)
    deleted = models.PositiveSmallIntegerField(default=0)
    added = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["-created_at"]

def document_path(instance, filename):
    return f"documents/{uuid.uuid4().hex}.pdf"

class Document(models.Model):
    """A lecture PDF of one course."""
    STATUSES = [("pending", "等待處理"), ("ready", "可使用"), ("failed", "處理失敗")]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="documents")
    title = models.CharField(max_length=150)
    file = models.FileField(upload_to=document_path)
    sha256 = models.CharField(max_length=64)
    page_count = models.PositiveSmallIntegerField(default=0)
    empty_pages = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=10, choices=STATUSES, default="pending")
    error = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["title", "id"]
        constraints = [models.UniqueConstraint(fields=["course", "sha256"], name="unique_course_document")]
    def __str__(self): return self.title
    @property
    def is_current(self):
        """False after switching the embedding model: vectors of two models cannot be compared."""
        return self.chunks.filter(embedding_model=embed_model()).exists()

@receiver(post_delete, sender=Document)
def delete_document_file(sender, instance, **kwargs):
    transaction.on_commit(lambda: instance.file.storage.delete(instance.file.name))

class DocumentChunk(models.Model):
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="chunks")
    page = models.PositiveSmallIntegerField()
    text = models.TextField()
    embedding = VectorField()  # no fixed size, so the embedding model can be changed
    embedding_model = models.CharField(max_length=80)
    class Meta:
        ordering = ["page", "id"]

class StepSource(models.Model):
    """A web page or lecture passage the student kept for a step. The excerpt stays when the lecture is deleted."""
    step = models.ForeignKey(Step, on_delete=models.CASCADE, related_name="sources")
    document = models.ForeignKey(Document, on_delete=models.SET_NULL, null=True)
    title = models.CharField(max_length=150)
    url = models.URLField(max_length=1000, blank=True)  # empty for a lecture
    page = models.PositiveSmallIntegerField(null=True, blank=True)  # empty for a web page
    excerpt = models.TextField(blank=True)
    summary = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["created_at", "id"]

class StepQuiz(models.Model):
    """Self-check questions written from web pages. Only the latest set of a step is kept."""
    step = models.ForeignKey(Step, on_delete=models.CASCADE, related_name="quizzes")
    topic = models.CharField(max_length=200)
    questions = models.JSONField()  # [{question, options, answer, explanation, title, url}]; older sets from lectures have document and page
    answers = models.JSONField(null=True, blank=True)  # chosen option of each question; empty until submitted
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ["-created_at", "-id"]
    @property
    def score(self):
        return None if self.answers is None else sum(given == question["answer"] for given, question in zip(self.answers, self.questions))

class RecoveryCode(models.Model):
    """Lets a student who forgot the password set a new one. Only a hash is kept; see recovery.py."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    digest = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now=True)

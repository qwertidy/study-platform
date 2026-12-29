from datetime import datetime
from pathlib import Path
from django import forms
from django.db.models import Q
from django.utils import timezone
from .models import Course, Task, Step, AvailabilityRule, BusyBlock, Document, PlannerPreference, RecurringBusyBlock, RecurringBusyException, ScheduleItem, StudyLog
from .time_sentence import KINDS
from .timetable import MAX_FILE_BYTES, TimetableError, read_timetable
from .timetable_image import read_picture
from .uploads import check_pdf, clean_image

def date_time_widget():
    return forms.SplitDateTimeWidget(
        date_format="%Y-%m-%d", time_format="%H:%M",
        date_attrs={"type": "date"}, time_attrs={"type": "time"},
    )

class CourseForm(forms.ModelForm):
    class Meta:
        model = Course
        fields = ["name", "code", "semester", "color", "note"]
        labels = {"name": "課程名稱", "code": "課程代碼", "note": "備註", "semester": "學期", "color": "代表顏色"}
        help_texts = {"code": "可不填。", "semester": "可不填。不同學期可以有同名的課程。"}
        widgets = {"semester": forms.TextInput(attrs={"placeholder": "例如：115-1"}), "color": forms.TextInput(attrs={"type": "color"}), "note": forms.Textarea(attrs={"rows": 3, "placeholder": "例如：老師信箱、評分方式、教室"})}
    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
    def clean(self):
        data = super().clean()
        if data.get("name") and Course.objects.filter(user=self.user, name=data["name"], semester=data.get("semester", "")).exclude(pk=self.instance.pk).exists():
            self.add_error("name", "這個學期已經有同名的課程，請換一個名稱或學期")
        return data

class TaskForm(forms.ModelForm):
    deadline = forms.SplitDateTimeField(widget=date_time_widget(), label="截止日期與時間", required=False, help_text="還不確定時可以留空，之後再補；補上前不會排入週曆。")
    class Meta:
        model = Task
        fields = ["course", "kind", "title", "instructions", "deadline", "importance", "completed"]
        labels = {"course": "課程", "kind": "類型", "title": "名稱", "instructions": "要求", "importance": "重要程度", "completed": "這項課業已完成"}
        widgets = {"instructions": forms.Textarea(attrs={"rows": 6, "placeholder": "貼上公告內容，例如繳交格式、評分方式"})}
    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["course"].queryset = Course.objects.filter(user=user).filter(Q(archived_at=None) | Q(pk=self.instance.course_id))

class SeveralFilesInput(forms.FileInput):
    allow_multiple_selected = True

class PicturesField(forms.FileField):
    """One or more pictures, cleaned to JPEG bytes. One bad file rejects the whole upload."""
    MAX_FILES = 5
    widget = SeveralFilesInput
    def clean(self, data, initial=None):
        files = [super(PicturesField, self).clean(file, initial) for file in data or [None]]
        if len(files) > self.MAX_FILES:
            raise forms.ValidationError(f"一次最多 {self.MAX_FILES} 張")
        cleaned, errors = [], []
        for file in files:
            try:
                cleaned.append(clean_image(file))
            except forms.ValidationError as exc:
                errors.append(f"{file.name}：{exc.messages[0]}" if len(files) > 1 else exc.messages[0])
        if errors:
            raise forms.ValidationError(errors)
        return cleaned

class NoticeForm(forms.Form):
    image = PicturesField(label="公告圖片", help_text="JPG、PNG 或 WebP，每張 10 MB 以內，一次最多 5 張，會逐張確認。圖片只在這台電腦上辨識，建立課業時可選擇保留或刪除。", widget=SeveralFilesInput(attrs={"accept": "image/jpeg,image/png,image/webp"}))

class NoticeTextForm(forms.Form):
    text = forms.CharField(label="公告文字或一句話", max_length=3000, widget=forms.Textarea(attrs={"rows": 4, "placeholder": "例如：下週五晚上九點前交英文報告"}))

class NoticeTaskForm(TaskForm):
    """Task form for a recognised notice: allows a new course and asks for the deadline to be checked."""
    new_course = forms.CharField(max_length=120, required=False, label="或建立新課程")
    checked = forms.BooleanField(label="我已對照公告，確認日期與時間正確", required=False)
    keep_image = forms.BooleanField(label="把公告圖片留在課業中，之後可以查看或刪除", required=False, initial=True)
    class Meta(TaskForm.Meta):
        fields = ["course", "kind", "title", "instructions", "deadline", "importance"]
    field_order = ["course", "new_course", "kind", "title", "deadline", "checked", "instructions", "importance", "keep_image"]
    def __init__(self, *args, has_image=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not has_image:
            del self.fields["keep_image"]
        self.fields["course"].required = False
        self.fields["course"].empty_label = "選擇已有的課程"
        self.fields["kind"].choices = [("", "請選擇"), *Task.TYPES]
    def clean(self):
        data = super().clean()
        if data.get("deadline") and not data.get("checked"):
            self.add_error("checked", "請對照公告確認期限後勾選")
        data["new_course"] = (data.get("new_course") or "").strip()
        if data.get("course") and data["new_course"]:
            self.add_error("new_course", "請只選一種：選擇已有的課程，或建立新課程")
        elif not data.get("course") and not data["new_course"] and "course" not in self.errors:
            self.add_error("course", "請選擇課程，或在下方輸入新課程名稱")
        return data

class StepForm(forms.ModelForm):
    raw_minutes = forms.IntegerField(required=False, widget=forms.HiddenInput)
    whole = forms.BooleanField(required=False, label="必須一次做完，不可拆分（例如模擬考）")
    field_order = ["title", "detail", "result_check", "minutes", "whole"]
    class Meta:
        model = Step
        fields = ["title", "detail", "result_check", "minutes", "remaining_minutes", "order", "status", "depends_on"]
        labels = {"title": "步驟名稱", "detail": "要做的內容", "result_check": "完成時可檢查的成果", "minutes": "預估分鐘", "remaining_minutes": "剩餘分鐘", "order": "顯示順序", "status": "狀態", "depends_on": "必須先完成的步驟"}
        help_texts = {"remaining_minutes": "登記進度後會自動更新。留白代表還沒開始，沿用預估分鐘。"}
        widgets = {"depends_on": forms.CheckboxSelectMultiple, "detail": forms.Textarea(attrs={"rows": 3}), "result_check": forms.Textarea(attrs={"rows": 2, "placeholder": "例如：列出輸入、輸出與測試案例"})}
    def __init__(self, *args, task, **kwargs):
        super().__init__(*args, **kwargs)
        self.task = task
        self.fields["depends_on"].queryset = task.steps.exclude(pk=self.instance.pk)
        self.fields["depends_on"].required = False
        self.initial["whole"] = not self.instance.splittable
    def clean_minutes(self):
        minutes = self.cleaned_data["minutes"]
        if minutes < 1 or minutes > 1440:
            raise forms.ValidationError("請輸入 1 到 1440 分鐘")
        return minutes
    def clean(self):
        data = super().clean()
        self.instance.splittable = not data.get("whole")
        if data.get("remaining_minutes") == 0 and data.get("status") != "done":
            self.add_error("remaining_minutes", "步驟尚未完成時，剩餘分鐘至少為 1")
        if (data.get("remaining_minutes") or 0) > 1440:
            self.add_error("remaining_minutes", "請輸入 1440 以下的分鐘數")
        if not self.instance.pk or "depends_on" not in data:
            return data
        target = self.instance.pk
        def reaches(step, seen):
            if step.pk == target: return True
            if step.pk in seen: return False
            seen.add(step.pk)
            return any(reaches(dep, seen) for dep in step.depends_on.all())
        if any(reaches(dep, set()) for dep in data["depends_on"]):
            self.add_error("depends_on", "前置條件會形成循環，請調整")
        return data


class StepDraftForm(forms.Form):
    raw_minutes = forms.IntegerField(required=False, widget=forms.HiddenInput)
    title = forms.CharField(max_length=200, label="步驟名稱")
    detail = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}), label="要做的內容")
    result_check = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}), label="完成時可檢查的成果")
    minutes = forms.IntegerField(min_value=1, max_value=1440, label="預估分鐘")
    depends_on = forms.TypedMultipleChoiceField(required=False, coerce=int, choices=[(n, f"第 {n} 步") for n in range(1, 13)], widget=forms.CheckboxSelectMultiple, label="必須先完成的步驟")

def optional_date(label, help_text=""):
    return forms.DateField(label=label, required=False, help_text=help_text, widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))

class AvailabilityBase(forms.Form):
    start = forms.TimeField(label="開始時間", widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}))
    end = forms.TimeField(label="結束時間", widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}))
    start_date = optional_date("從哪天開始（可不填）")
    until = optional_date("到哪天為止（可不填）", "例如寒假使用另一組時間。填寫後，這段期間只使用期間內的時段，平常的時段會暫停，結束後自動恢復。")
    def clean(self):
        data = super().clean()
        if data.get("start") and data.get("end") and data["end"] <= data["start"]:
            self.add_error("end", "結束時間必須晚於開始時間")
        first, last = data.get("start_date"), data.get("until")
        if bool(first) != bool(last) and not {"start_date", "until"} & set(self.errors):
            self.add_error("start_date" if last else "until", "請同時填寫開始和結束日期，或兩個都留空")
        elif first and last and last < first:
            self.add_error("until", "結束日期不能早於開始日期")
        return data

class AvailabilityForm(AvailabilityBase):
    weekday = forms.TypedChoiceField(choices=AvailabilityRule.WEEKDAYS, coerce=int, label="每週星期幾")
    field_order = ["weekday"]

class AvailabilityAddForm(AvailabilityBase):
    """New study time, for several weekdays at once."""
    weekdays = forms.TypedMultipleChoiceField(choices=AvailabilityRule.WEEKDAYS, coerce=int, widget=forms.CheckboxSelectMultiple, label="每週星期幾", error_messages={"required": "請至少選一天"})
    field_order = ["weekdays"]

class ExportForm(forms.Form):
    study = forms.BooleanField(label="讀書安排（還沒開始的時段）", required=False, initial=True)
    deadlines = forms.BooleanField(label="課業截止時間（未完成的課業）", required=False, initial=True)
    def clean(self):
        data = super().clean()
        if not data.get("study") and not data.get("deadlines"):
            raise forms.ValidationError("請至少選一項")
        return data

class BusyBlockForm(forms.ModelForm):
    start = forms.SplitDateTimeField(widget=date_time_widget(), label="開始日期與時間")
    end = forms.SplitDateTimeField(widget=date_time_widget(), label="結束日期與時間")
    class Meta:
        model = BusyBlock
        fields = ["title", "start", "end"]
        labels = {"title": "行程名稱"}
    def clean(self):
        data = super().clean()
        if data.get("start") and data.get("end") and data["end"] <= data["start"]:
            self.add_error("end", "結束時間必須晚於開始時間")
        return data

class RecurringBusyForm(forms.ModelForm):
    class Meta:
        model = RecurringBusyBlock
        fields = ["title", "weekday", "start", "end", "start_date", "until"]
        labels = {"title": "行程名稱", "weekday": "每週星期幾", "start": "開始時間", "end": "結束時間", "start_date": "從哪天開始", "until": "到哪天為止"}
        help_texts = {"until": "留白代表持續重複，例如學期結束日可填在這裡。"}
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "例如：打工"}),
            "start": forms.TimeInput(format="%H:%M", attrs={"type": "time"}), "end": forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
            "start_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}), "until": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        }
    def clean(self):
        data = super().clean()
        if data.get("start") and data.get("end") and data["end"] <= data["start"]:
            self.add_error("end", "結束時間必須晚於開始時間")
        if data.get("start_date") and data.get("until") and data["until"] < data["start_date"]:
            self.add_error("until", "結束日期不能早於開始日期")
        return data

class RecurringExceptionForm(forms.ModelForm):
    cancelled = forms.BooleanField(required=False, label="這一天取消")
    field_order = ["date", "cancelled", "start", "end"]
    class Meta:
        model = RecurringBusyException
        fields = ["date", "start", "end"]
        labels = {"date": "要調整的日期", "start": "改為開始時間", "end": "改為結束時間"}
        help_texts = {"end": "取消時不必填寫時間。"}
        widgets = {"date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}), "start": forms.TimeInput(format="%H:%M", attrs={"type": "time"}), "end": forms.TimeInput(format="%H:%M", attrs={"type": "time"})}
    def __init__(self, *args, rule, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.rule = rule
    def clean(self):
        data = super().clean()
        rule, date = self.instance.rule, data.get("date")
        if date:
            if date.weekday() != rule.weekday or date < rule.start_date or (rule.until and date > rule.until):
                self.add_error("date", f"「{rule.title}」這一天沒有行程，請選{rule.get_weekday_display()}")
            elif rule.exceptions.filter(date=date).exists():
                self.add_error("date", "這一天已經調整過，請先移除原本的調整")
        if data.get("cancelled"):
            data["start"] = data["end"] = None
        elif not data.get("start") or not data.get("end"):
            self.add_error("start", "請填寫新的開始與結束時間，或勾選取消")
        elif data["end"] <= data["start"]:
            self.add_error("end", "結束時間必須晚於開始時間")
        return data

class ExtraTimeForm(forms.Form):
    date = forms.DateField(label="日期", widget=forms.DateInput(attrs={"type": "date"}))
    start = forms.TimeField(label="開始時間", widget=forms.TimeInput(attrs={"type": "time"}))
    end = forms.TimeField(label="結束時間", widget=forms.TimeInput(attrs={"type": "time"}))
    def clean(self):
        data = super().clean()
        if all(data.get(name) for name in ("date", "start", "end")):
            data["start_at"], data["end_at"] = (timezone.make_aware(datetime.combine(data["date"], data[name])) for name in ("start", "end"))
            if data["end_at"] <= data["start_at"]:
                self.add_error("end", "結束時間必須晚於開始時間")
            elif data["end_at"] <= timezone.now():
                self.add_error("date", "這段時間已經過去")
        return data

class TimeSentenceForm(forms.Form):
    text = forms.CharField(label="用一句話調整時間", max_length=300, widget=forms.TextInput(attrs={"placeholder": "例如：週三晚上六點到十點要打工，週六下午兩點到五點可以多讀書", "autocomplete": "off"}))

class TimeChangeForm(forms.Form):
    """One change read from a sentence. Which fields count depends on the kind."""
    kind = forms.ChoiceField(choices=KINDS, label="類型")
    title = forms.CharField(max_length=120, required=False, label="行程名稱")
    rule = forms.ModelChoiceField(queryset=RecurringBusyBlock.objects.none(), required=False, label="要取消的固定行程", empty_label="請選擇")
    date = forms.DateField(required=False, label="日期", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    weekday = forms.TypedChoiceField(choices=[("", "請選擇"), *AvailabilityRule.WEEKDAYS], coerce=int, empty_value=None, required=False, label="每週星期幾")
    start = forms.TimeField(required=False, label="開始時間", widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}))
    end = forms.TimeField(required=False, label="結束時間", widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}))
    USES = {"busy": ["title", "date", "start", "end"], "extra": ["date", "start", "end"], "weekly_busy": ["title", "weekday", "start", "end"], "weekly_study": ["weekday", "start", "end"], "cancel": ["rule", "date"]}
    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["rule"].queryset = RecurringBusyBlock.objects.filter(user=user).exclude(until__lt=timezone.localdate())
        self.fields["rule"].label_from_instance = lambda rule: f"{rule.title}（{rule.get_weekday_display()} {rule.start:%H:%M}–{rule.end:%H:%M}）"
    def clean(self):
        data = super().clean()
        if data.get("DELETE") or not data.get("kind"):
            return data
        used = self.USES[data["kind"]]
        for name in list(self.errors):  # a field that this kind does not show cannot be corrected
            if name in self.fields and name not in [*used, "kind"]:
                del self._errors[name]
        for name in used:
            if name not in self.errors and data.get(name) in (None, ""):
                self.add_error(name, "請填寫這一欄" if name not in ("rule", "weekday") else "請選擇")
        if self.errors:
            return data
        if data["kind"] == "cancel":
            check = RecurringExceptionForm({"date": data["date"], "cancelled": "on"}, rule=data["rule"])
            if not check.is_valid():
                self.add_error("date", [message for messages in check.errors.values() for message in messages])
            elif data["date"] < timezone.localdate():
                self.add_error("date", "這一天已經過去")
        elif data["end"] <= data["start"]:
            self.add_error("end", "結束時間必須晚於開始時間")
        elif data["kind"] in ("busy", "extra"):
            data["start_at"], data["end_at"] = (timezone.make_aware(datetime.combine(data["date"], data[name])) for name in ("start", "end"))
            if data["end_at"] <= timezone.now():
                self.add_error("date", "這段時間已經過去")
        return data

class ScheduleItemForm(forms.ModelForm):
    start = forms.SplitDateTimeField(widget=date_time_widget(), label="開始日期與時間")
    class Meta:
        model = ScheduleItem
        fields = ["start", "locked"]
        labels = {"locked": "鎖定此安排（重新排程時保留）"}

class ScheduleAddForm(forms.Form):
    step = forms.ModelChoiceField(queryset=Step.objects.none(), label="課業步驟")
    start = forms.SplitDateTimeField(widget=date_time_widget(), label="開始日期與時間")
    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["step"].queryset = Step.objects.filter(user=user, task__completed=False, task__paused=False, task__archived_at=None, task__deadline__isnull=False).exclude(status__in=["done", "paused"]).select_related("task")
        self.fields["step"].label_from_instance = lambda step: f"{step.task.title}：{step.title}"

class StudyLogForm(forms.ModelForm):
    finished = forms.BooleanField(required=False, label="這個步驟已全部完成")
    remaining = forms.IntegerField(required=False, min_value=0, max_value=1440, label="還需要幾分鐘")
    field_order = ["minutes", "finished", "remaining", "note"]
    class Meta:
        model = StudyLog
        fields = ["minutes", "note"]
        labels = {"minutes": "這次讀了幾分鐘", "note": "備註（可不填）"}
        widgets = {"note": forms.TextInput(attrs={"placeholder": "例如：卡在刪除節點，下次從這裡開始"})}
    def clean_minutes(self):
        minutes = self.cleaned_data["minutes"]
        if not 1 <= minutes <= 1440:
            raise forms.ValidationError("請輸入 1 到 1440 分鐘")
        return minutes
    def clean(self):
        data = super().clean()
        if data.get("finished"):
            data["remaining"] = 0
        elif not data.get("remaining") and "remaining" not in self.errors:
            self.add_error("remaining", "請估計還需要幾分鐘；如果做完了，請勾選已全部完成")
        return data

class PreferenceForm(forms.ModelForm):
    class Meta:
        model = PlannerPreference
        fields = ["session_minutes", "daily_minutes", "buffer_hours"]
        labels = {"daily_minutes": "每天最多安排多久", "session_minutes": "同一步驟最多連續讀多久", "buffer_hours": "標示緊接期限的安排"}
        help_texts = {"daily_minutes": "空檔不足時會逐步放寬，優先把工作排完，並在預覽說明。", "session_minutes": "達到上限後，會換其他步驟或休息 30 分鐘。空檔不足時，會優先把工作排完。", "buffer_hours": "工作排在期限前這段時間內時，預覽會標示「緊接期限」。"}

class TodayForm(forms.Form):
    CHOICES = [("0", "今天不讀"), ("30", "只剩 30 分鐘"), ("60", "只剩 1 小時"), ("90", "只剩 1 小時 30 分"), ("120", "只剩 2 小時"), ("180", "只剩 3 小時"), ("clear", "恢復原本的可用時間")]
    minutes = forms.ChoiceField(choices=CHOICES, label="今天還能讀多久")

class DocumentForm(forms.ModelForm):
    class Meta:
        model = Document
        fields = ["file", "title"]
        labels = {"file": "講義檔案", "title": "名稱"}
        help_texts = {"file": "PDF，30 MB、200 頁以內。檔案只存放在這台電腦。", "title": "留空時使用檔名。"}
        widgets = {"file": forms.FileInput(attrs={"accept": "application/pdf,.pdf"})}
    def __init__(self, *args, course, **kwargs):
        super().__init__(*args, **kwargs)
        self.course = course
        self.fields["title"].required = False
    def clean_file(self):
        upload = self.cleaned_data["file"]
        self.instance.sha256 = check_pdf(upload)
        same = Document.objects.filter(course=self.course, sha256=self.instance.sha256).first()
        if same:
            raise forms.ValidationError(f"這門課已經有相同的檔案：「{same.title}」")
        return upload
    def clean(self):
        data = super().clean()
        if data.get("file") and not data.get("title"):
            data["title"] = Path(data["file"].name).stem[:150] or "講義"
        return data

class WebSourceForm(forms.Form):
    """A page the student found, for example with Google. The site is never opened by this server."""
    url = forms.URLField(label="網址", max_length=1000, assume_scheme="https", widget=forms.URLInput(attrs={"placeholder": "https://"}))
    title = forms.CharField(label="名稱", max_length=150)
    def clean_url(self):
        url = self.cleaned_data["url"]
        if not url.startswith(("https://", "http://")):
            raise forms.ValidationError("請貼上 http 或 https 開頭的網址")
        return url

class TimetableForm(forms.Form):
    file = forms.FileField(label="課表檔案", help_text="學校系統下載的 Word 課表（.docx，5 MB 以內），或課表截圖（JPG、PNG、WebP，10 MB 以內）。圖片需包含星期標題列和左側節次欄。系統只讀取課程、教室和時間，不會保存檔案、姓名或學號。", widget=forms.FileInput(attrs={"accept": ".docx,image/jpeg,image/png,image/webp"}))
    def clean_file(self):
        upload = self.cleaned_data["file"]
        picture = upload.read(8).startswith((b"\xff\xd8", b"\x89PNG", b"RIFF"))
        upload.seek(0)
        if not picture and upload.size > MAX_FILE_BYTES:
            raise forms.ValidationError("檔案超過 5 MB")
        try:
            if picture:
                return read_picture(clean_image(upload))
            return read_timetable(upload.read())
        except TimetableError as exc:
            raise forms.ValidationError(str(exc)) from exc

class PeriodForm(forms.Form):
    start = forms.TimeField(label="開始", widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}))
    end = forms.TimeField(label="結束", widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}))
    def clean(self):
        data = super().clean()
        if data.get("start") and data.get("end") and data["end"] <= data["start"]:
            self.add_error("end", "結束時間必須晚於開始時間")
        return data

class TimetableDatesForm(forms.Form):
    semester = forms.CharField(label="學期", max_length=20, required=False)
    start_date = forms.DateField(label="從哪天開始", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    until = forms.DateField(label="學期結束日", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}), help_text="課表沒有這個日期，請依學校行事曆填寫。之後不再避開這些上課時間。")
    def clean(self):
        data = super().clean()
        if data.get("start_date") and data.get("until") and data["until"] < data["start_date"]:
            self.add_error("until", "結束日期不能早於開始日期")
        return data

class TimetableRowForm(forms.Form):
    include = forms.BooleanField(required=False, label="匯入")
    course = forms.CharField(max_length=100, label="課程")
    room = forms.CharField(max_length=15, required=False, label="教室")
    weekday = forms.TypedChoiceField(choices=AvailabilityRule.WEEKDAYS, coerce=int, label="星期")
    start = forms.TimeField(label="開始時間", widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}))
    end = forms.TimeField(label="結束時間", widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}))
    def clean(self):
        data = super().clean()
        if not data.get("include"):
            self._errors.clear()  # a row that is left out does not have to be complete
        elif data.get("start") and data.get("end") and data["end"] <= data["start"]:
            self.add_error("end", "結束時間必須晚於開始時間")
        return data

TimetableRows = forms.formset_factory(TimetableRowForm, extra=0, max_num=60, absolute_max=60)

class RestoreForm(forms.Form):
    file = forms.FileField(label="備份檔", help_text="本網站匯出的 .json 檔，5 MB 以內。", widget=forms.FileInput(attrs={"accept": ".json,application/json"}))
    def clean_file(self):
        if self.cleaned_data["file"].size > 5 * 1024 * 1024:
            raise forms.ValidationError("檔案超過 5 MB")
        return self.cleaned_data["file"]

class RecoveryCodeForm(forms.Form):
    password = forms.CharField(label="輸入目前的密碼", strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))
    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
    def clean_password(self):
        if not self.user.check_password(self.cleaned_data["password"]):
            raise forms.ValidationError("密碼不正確")
        return self.cleaned_data["password"]

class DeleteAccountForm(RecoveryCodeForm):
    password = forms.CharField(label="輸入密碼確認", strip=False, widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))

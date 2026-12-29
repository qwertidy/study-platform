"""Compare ways to read notices on labelled screenshots: manage.py evaluate_notices FOLDER

FOLDER holds the pictures and the right answers, in labels.csv (make an empty one with
--make-labels and fill it in with Excel) or labels.json. Leave date or time empty when the
notice itself does not settle it; filling one in then counts as wrong. The text of the
picture is optional and only used for the character error rate. --report writes a table.

Routes: A the local model looks at the picture, B the same with --larger-model,
C text recognition and then the local model (used by the website), D text recognition
and fixed rules only. Dates in C and D always come from the rules.
"""
import re
import statistics
import time
from datetime import date
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from planner.labels import LabelError, edit_distance, make_labels as new_labels, read_labels
from planner.local_ai import DraftError, ask_model, model_name, unload_model
from planner.memory_use import PeakMemory
from planner.notices import LABEL_SCHEMA, OcrError, normalise, read_image, suggest_fields

ROUTES = {"A": "較小的模型直接看圖", "B": "較大的模型直接看圖", "C": "OCR 後由模型整理", "D": "OCR 後由固定規則整理"}
NAMES = ["course", "title", "kind", "date", "time"]
SCHEMA = {
    "type": "object",
    "properties": {**LABEL_SCHEMA["properties"], "date": {"type": "string"}, "time": {"type": "string"}},
    "required": NAMES,
}
PROMPT = (
    "這是一張課程公告的圖片。找出課程名稱 course、作業或考試名稱 title（都逐字抄寫，找不到就填 \"\"）、"
    "類型 kind（assignment 作業、report 報告或專題、exam 考試或測驗、study 複習、other 其他），"
    "以及繳交期限或考試開始的日期 date（YYYY-MM-DD，民國年請換成西元年）與時間 time（HH:MM，24 小時制）。"
    "公告沒有寫年份、日期和星期不一致、有兩個以上的期限，或沒有寫日期或時間時，該欄填 \"\"，不要猜測。只回傳指定 JSON。"
)


def same(a, b):
    return "".join(normalise(a).split()).lower() == "".join(normalise(b).split()).lower()


def from_picture(data, model):
    """(fields, whether the answer had the right format)"""
    try:
        answer = ask_model(PROMPT, SCHEMA, image=data, model=model)
    except DraftError as exc:
        if exc.reason == "connection":
            raise CommandError(str(exc)) from exc
        return dict.fromkeys(NAMES, ""), False
    fields = {name: str(answer.get(name) or "") if isinstance(answer, dict) else "" for name in NAMES}
    good = True
    for name, pattern in (("date", r"(\d{4}-\d\d-\d\d)?"), ("time", r"(\d\d:\d\d)?")):
        if not re.fullmatch(pattern, fields[name]):  # a website could not use it, so it counts as left blank
            fields[name], good = "", False
    return fields, good


def percentile(seconds):
    return seconds[max(0, -(-95 * len(seconds) // 100) - 1)]


def megabytes(value):
    return "無法測量" if value is None else f"{value:,.0f} MB"


def character_errors(labels, texts):
    """Wrong characters per right character, over the pictures whose text was written down."""
    pairs = [("".join(normalise(label["text"]).split()), "".join(normalise(text).split())) for label, text in zip(labels, texts) if label.get("text")]
    total = sum(len(right) for right, _ in pairs)
    return sum(edit_distance(right, read) for right, read in pairs) / total if total else None


def as_markdown(rows, count, error_rate, larger_model):
    share = lambda value, of=count: f"{value}/{of}（{value / of:.0%}）" if of else "無"
    lines = [
        ("期限（日期和時間）全對", lambda r: share(r["right"]["deadline"])), ("日期正確", lambda r: share(r["right"]["date"])), ("時間正確", lambda r: share(r["right"]["time"])),
        ("課程正確", lambda r: share(r["right"]["course"])), ("名稱正確", lambda r: share(r["right"]["title"])), ("類型正確", lambda r: share(r["right"]["kind"])),
        ("沒寫清楚時正確留空", lambda r: share(r["kept_blank"], r["blank"])), ("填入錯誤的日期或時間", lambda r: share(r["filled_wrong"])), ("第一次就回傳正確格式", lambda r: share(r["format"])),
        ("每張平均秒數", lambda r: f"{r['average']:.1f}"), ("每張中位數秒數", lambda r: f"{r['median']:.1f}"), ("95% 的圖片在幾秒內完成", lambda r: f"{r['p95']:.1f}"),
        ("載入模型與第一次回答的秒數", lambda r: "不使用模型" if r["first"] is None else f"{r['first']:.1f}"), ("整台電腦的記憶體峰值", lambda r: megabytes(r["ram"])), ("顯示記憶體峰值", lambda r: megabytes(r["vram"])),
    ]
    table = ["| 項目 | " + " | ".join(f"{r['route']}：{ROUTES[r['route']]}" for r in rows) + " |", "|---|" + "---|" * len(rows)]
    table += [f"| {name} | " + " | ".join(value(r) for r in rows) + " |" for name, value in lines]
    notes = [f"- 測試圖片：{count} 張", f"- 較小的模型：{model_name()}" + (f"；較大的模型：{larger_model}" if larger_model else ""), "- OCR 錯字率：" + ("沒有標註原文，未計算" if error_rate is None else f"{error_rate:.1%}"), "- 記憶體是整台電腦的用量，包含當時開著的其他程式；C 與 D 的時間包含 OCR。"]
    return "# 公告辨識方式比較\n\n" + "\n".join(notes) + "\n\n" + "\n".join(table) + "\n"


class Command(BaseCommand):
    help = "Compare recognised notice fields with labels"

    def add_arguments(self, parser):
        parser.add_argument("folder", type=Path)
        parser.add_argument("--today", type=date.fromisoformat, help="date to use when a year is missing")
        parser.add_argument("--routes", default="ACD", help="any of A, B, C and D")
        parser.add_argument("--larger-model", default="", help="model for route B, for example gemma4:e4b")
        parser.add_argument("--make-labels", action="store_true", help="only write an empty labels.csv for the pictures")
        parser.add_argument("--report", type=Path, help="also write the results as a Markdown table")

    def handle(self, *args, folder, today, routes, larger_model, make_labels, report, **options):
        try:
            if make_labels:
                self.stdout.write(f"已建立 {folder / 'labels.csv'}，共 {new_labels(folder)} 張圖片")
                return
            labels = read_labels(folder)
        except LabelError as exc:
            raise CommandError(str(exc)) from exc
        if not routes or set(routes) - set(ROUTES):
            raise CommandError("--routes takes A, B, C and D")
        if "B" in routes and not larger_model:
            raise CommandError("Route B needs --larger-model")
        pictures = [(folder / label["file"]).read_bytes() for label in labels]
        texts, reading, ocr_peak, rows = [], [], None, []
        for model in {model_name(), larger_model} - {""}:
            unload_model(model)
        if set(routes) & set("CD"):
            with PeakMemory() as ocr_peak:
                for data in pictures:
                    started = time.monotonic()
                    try:
                        texts.append(read_image(data))
                    except OcrError as exc:
                        if isinstance(exc.__cause__, OSError):  # not running
                            raise CommandError(str(exc)) from exc
                        texts.append("")
                    reading.append(time.monotonic() - started)
        for route in routes:
            model = larger_model if route == "B" else model_name()
            first, results = None, []
            with PeakMemory() as peak:
                if route != "D":  # the first answer includes loading the model, so it is timed apart
                    started = time.monotonic()
                    try:
                        ask_model("只回傳 JSON。", LABEL_SCHEMA, model=model)
                    except DraftError as exc:
                        if exc.reason == "connection":
                            raise CommandError(f"{model}：{exc}") from exc
                    first = time.monotonic() - started
                    self.stdout.write(f"\n(first answer of {model}: {first:.1f} s)")
                for index, data in enumerate(pictures):
                    started, extra = time.monotonic(), 0
                    if route in "AB":
                        fields, good = from_picture(data, model)
                    else:
                        fields = suggest_fields(texts[index], [], today, use_model=route == "C")
                        good, extra = route == "D" or fields.get("by") == "model", reading[index]
                    results.append((fields, good, time.monotonic() - started + extra))
            if route != "D":  # so that the next route is measured without this model
                unload_model(model)
            row = self.show(route, labels, results)
            peaks = [peak, ocr_peak] if route in "CD" else [peak]
            row["first"] = first
            for name in ("ram", "vram"):
                values = [getattr(item, name) for item in peaks if getattr(item, name) is not None]
                row[name] = max(values) if values else None
            self.stdout.write(f"peak memory of the whole computer: {megabytes(row['ram'])}, graphics card: {megabytes(row['vram'])}")
            rows.append(row)
        error_rate = character_errors(labels, texts)
        if error_rate is not None:
            self.stdout.write(f"\ncharacter error rate of text recognition: {error_rate:.1%}")
        if report:
            report.write_text(as_markdown(rows, len(labels), error_rate, larger_model), encoding="utf-8")
            self.stdout.write(f"report: {report}")

    def show(self, route, labels, results):
        self.stdout.write(f"\n== Route {route}")
        right = dict.fromkeys([*NAMES, "deadline"], 0)
        filled_wrong = blank = kept_blank = 0
        for label, (fields, _, _) in zip(labels, results):
            ok = {name: same(fields[name], label[name]) for name in NAMES}
            ok["deadline"] = ok["date"] and ok["time"]
            for name in right:
                right[name] += ok[name]
            filled_wrong += any(fields[name] and not ok[name] for name in ("date", "time"))
            for name in ("date", "time"):
                if not label[name]:
                    blank += 1
                    kept_blank += not fields[name]
            wrong = [f"{name}: {fields[name]!r}, expected {label[name]!r}" for name in NAMES if not ok[name]]
            if wrong:
                self.stdout.write(f"{label['file']}: " + "; ".join(wrong))
        for name, count in right.items():
            self.stdout.write(f"{name}: {count}/{len(labels)}")
        self.stdout.write(f"left blank as it should be: {kept_blank}/{blank}")
        self.stdout.write(f"wrong date or time filled in: {filled_wrong}/{len(labels)}")
        self.stdout.write(f"right format at once: {sum(good for _, good, _ in results)}/{len(results)}")
        seconds = sorted(result[2] for result in results)
        self.stdout.write(f"seconds: average {statistics.mean(seconds):.1f}, median {statistics.median(seconds):.1f}, 95th percentile {percentile(seconds):.1f}")
        return {"route": route, "right": right, "blank": blank, "kept_blank": kept_blank, "filled_wrong": filled_wrong, "format": sum(good for _, good, _ in results), "average": statistics.mean(seconds), "median": statistics.median(seconds), "p95": percentile(seconds)}

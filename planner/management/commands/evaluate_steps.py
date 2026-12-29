"""Let people rate the AI steps: manage.py evaluate_steps FILE.csv, then the same with --summary.

Writes the steps for ten fictional tasks of different kinds. Each rater fills in a copy.
"""
import csv
import statistics
import time
from datetime import timedelta
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from planner.local_ai import DraftError, generate_step_draft
from planner.models import Course, Task

TASKS = [
    ("程式設計", "作業三：鏈結串列", "assignment", "用 C 語言實作單向鏈結串列的新增、刪除與反轉，附上測試輸出截圖與一頁說明。"),
    ("微積分", "期中考", "exam", "範圍為第一章到第四章：極限、連續、微分與應用。可帶一張 A4 筆記。"),
    ("英文寫作", "意見短文", "assignment", "寫一篇 500 字的意見文，主題為遠距學習，至少引用兩個來源並附參考書目。"),
    ("資料庫系統", "期末專題", "report", "三人一組，設計並實作一個小型資料庫應用，繳交 ER 圖、程式碼與十頁報告。"),
    ("普通物理實驗", "實驗報告：單擺", "report", "整理單擺週期的量測數據，計算重力加速度與誤差，並討論誤差來源。"),
    ("統計學", "習題 5.1 至 5.4", "assignment", "完成信賴區間習題共 12 題，需寫出計算過程。"),
    ("歷史與文化", "口頭報告", "report", "選一座台灣古蹟，準備八分鐘口頭報告與投影片，需說明歷史背景與保存現況。"),
    ("計算機網路", "小考複習", "study", "複習 TCP 三向交握、流量控制與壅塞控制。"),
    ("經濟學", "閱讀心得", "assignment", "閱讀課本第六章與指定文章，寫 800 字心得，比較兩者對價格管制的看法。"),
    ("專題製作", "進度簡報", "other", "向指導老師報告目前進度、遇到的問題與下個月計畫，簡報十分鐘。"),
]
HEAD = ["課業", "課業要求", "AI 產生的步驟", "產生秒數", "可執行（1-5）", "完整（1-5）", "意見"]


class Command(BaseCommand):
    help = "Write AI steps of ten tasks for people to rate, or summarise the ratings"

    def add_arguments(self, parser):
        parser.add_argument("files", type=Path, nargs="+")
        parser.add_argument("--summary", action="store_true", help="average the filled-in files")

    def handle(self, *args, files, summary, **options):
        if summary:
            return self.summarise(files)
        if len(files) != 1 or files[0].exists():
            raise CommandError("請指定一個還不存在的 .csv 檔")
        rows = []
        for course, title, kind, text in TASKS:
            started = time.monotonic()
            try:
                steps = generate_step_draft(Task(course=Course(name=course), title=title, kind=kind, instructions=text, deadline=timezone.now() + timedelta(days=10)))
                shown = "\n".join(f"{n}. {s['title']}（{s['minutes']} 分鐘）{s['detail']}" for n, s in enumerate(steps, 1))
            except DraftError as exc:
                if exc.reason == "connection":
                    raise CommandError(str(exc)) from exc
                shown = f"（產生失敗：{exc}）"
            rows.append([f"{course}：{title}", text, shown, f"{time.monotonic() - started:.1f}", "", "", ""])
        with files[0].open("x", encoding="utf-8-sig", newline="") as file:
            csv.writer(file).writerows([HEAD, *rows])
        self.stdout.write(f"已建立 {files[0]}，請每位組員各填一份副本")

    def summarise(self, files):
        scores, tasks = {HEAD[4]: [], HEAD[5]: []}, {}
        for path in files:
            try:
                raw = path.read_bytes()
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    text = raw.decode("cp950", errors="replace")
                for row in csv.DictReader(text.splitlines(keepends=True)):
                    for name in scores:
                        if value := (row[name] or "").strip():
                            if value not in {"1", "2", "3", "4", "5"}:
                                raise CommandError(f"{path.name}「{row[HEAD[0]]}」的分數請填 1 到 5")
                            scores[name].append(int(value))
                            tasks.setdefault(row[HEAD[0]], []).append(int(value))
            except (OSError, KeyError) as exc:
                raise CommandError(f"無法讀取 {path}") from exc
        if not tasks:
            raise CommandError("還沒有填寫任何分數")
        for name, values in scores.items():
            self.stdout.write(f"{name}：平均 {statistics.mean(values):.2f}，共 {len(values)} 個評分" if values else f"{name}：沒有評分")
        for name, values in sorted(tasks.items(), key=lambda item: statistics.mean(item[1])):
            self.stdout.write(f"  {name}：{statistics.mean(values):.2f}")

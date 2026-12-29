"""The answers a person wrote down for a folder of notices: labels.csv (made for Excel) or labels.json."""
import csv
import io
import json
import re
from datetime import date

COLUMNS = {"圖片": "file", "課程": "course", "名稱": "title", "類型": "kind", "日期": "date", "時間": "time", "圖片中的文字（可不填）": "text"}
KINDS = {"作業": "assignment", "報告": "report", "專題": "report", "考試": "exam", "測驗": "exam", "複習": "study", "其他": "other"}
PICTURES = {".jpg", ".jpeg", ".png"}


class LabelError(Exception):
    pass


def make_labels(folder):
    """Write labels.csv with one empty row per picture. Returns the number of pictures."""
    target = folder / "labels.csv"
    if target.exists():
        raise LabelError("labels.csv 已經存在，沒有變更")
    names = sorted(path.name for path in folder.iterdir() if path.suffix.lower() in PICTURES)
    if not names:
        raise LabelError("資料夾裡沒有 JPG 或 PNG 圖片")
    with target.open("w", encoding="utf-8-sig", newline="") as file:  # the mark lets Excel read Chinese
        writer = csv.writer(file)
        writer.writerow(COLUMNS)
        writer.writerows([name] + [""] * (len(COLUMNS) - 1) for name in names)
    return len(names)


def read_labels(folder):
    if (folder / "labels.csv").exists():
        raw = (folder / "labels.csv").read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp950", errors="replace")  # Excel in Taiwan may save this way
        rows = [{COLUMNS.get((key or "").strip(), key): value for key, value in row.items()} for row in csv.DictReader(io.StringIO(text))]
        rows = [row for row in rows if any(isinstance(value, str) and value.strip() for value in row.values())]
    elif (folder / "labels.json").exists():
        rows = json.loads((folder / "labels.json").read_text(encoding="utf-8"))
    else:
        raise LabelError("找不到 labels.csv，請先加上 --make-labels 建立")
    problems, labels = [], []
    for number, row in enumerate(rows, 2):
        try:
            labels.append(tidy(folder, row))
        except LabelError as exc:
            problems.append(f"第 {number} 列：{exc}")
    if problems or not labels:
        raise LabelError("\n".join(problems) or "標註檔沒有資料")
    return labels


def tidy(folder, row):
    """One label in the form the comparison uses. Excel may have rewritten dates and times."""
    label = {name: str(row.get(name) or "").strip() for name in COLUMNS.values()}
    if not label["file"] or not (folder / label["file"]).is_file():
        raise LabelError(f"找不到圖片「{label['file']}」")
    label["kind"] = KINDS.get(label["kind"], label["kind"])
    if label["kind"] not in KINDS.values():
        raise LabelError("類型請填作業、報告、考試、複習或其他")
    if label["date"]:
        found = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", label["date"])
        try:
            label["date"] = date(*map(int, found.groups())).isoformat()
        except (AttributeError, ValueError):
            raise LabelError("日期請寫成 2027/1/8，公告沒寫清楚就留空") from None
    if label["time"]:
        found = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)(:00)?", label["time"])
        if not found:
            raise LabelError("時間請用 24 小時制，例如 23:59，公告沒寫就留空")
        label["time"] = f"{int(found[1]):02}:{found[2]}"
    return label


def edit_distance(a, b):
    """How many characters to add, remove or replace to turn a into b."""
    row = list(range(len(b) + 1))
    for i, left in enumerate(a, 1):
        previous, row[0] = row[0], i
        for j, right in enumerate(b, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (left != right))
    return row[-1]

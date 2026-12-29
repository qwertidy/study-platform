"""Read a weekly class timetable from the text and positions found in a picture.

Every line has "text", "box" and "cell" (the table cell around it, or None), both as
[left, top, right, bottom]. Weekdays come from the header row, periods from the first
columns. A timetable without clock times leaves start and end empty for the student.
"""
import re
from datetime import time
from .notices import TRADITIONAL, OcrError, read_lines
from .timetable import CLOCK, WIDE, TimetableError, classes_in, find_semester, merge_entries

WEEKDAY = re.compile(r"(?:星期|週|周|禮拜)?([一二三四五六日天])|(mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?", re.I)
ENGLISH = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
PERIOD = re.compile(r"第?\s*(\d{1,2}|[A-HN]|[一二三四五六七八九十]{1,3})\s*[節节]?")
BARE_ROOM = re.compile(r"[A-Za-z]{1,3}-?\d{2,4}[A-Za-z]?")


def middle(box, axis):
    return (box[axis] + box[axis + 2]) / 2


def weekday_of(text):
    found = WEEKDAY.fullmatch(text.replace(" ", ""))
    if not found:
        return None
    return min("一二三四五六日天".index(found[1]), 6) if found[1] else ENGLISH.index(found[2].lower())


def find_header(lines):
    """(first column centre, column width, bottom) from the weekday names in one row, or None."""
    named = [(weekday_of(line["text"]), line["box"]) for line in lines]
    named = [(day, box) for day, box in named if day is not None]
    best = {}
    for _, start in named:
        row = {}
        for day, box in named:
            if abs(middle(box, 1) - middle(start, 1)) < max(box[3] - box[1], start[3] - start[1]):
                row.setdefault(day, box)
        best = max(best, row, key=len)
    days = sorted(best)
    if len(days) < 3:  # a short name such as 一 can be missed; the others still give its place
        return None
    width = (middle(best[days[-1]], 0) - middle(best[days[0]], 0)) / (days[-1] - days[0])
    first = middle(best[days[0]], 0) - days[0] * width
    if width <= 0 or any(abs(middle(box, 0) - first - day * width) > width / 3 for day, box in best.items()):
        return None
    return first, width, max(box[3] for box in best.values())


def find_periods(lines):
    """The rows of the timetable, top to bottom, from the lines left of Monday."""
    marks = []
    for line in lines:
        clocks = [time(int(hour), int(minute)) for hour, minute in CLOCK.findall(line["text"])]
        label = PERIOD.fullmatch(CLOCK.sub("", line["text"]).strip(" -–—~～至到|"))
        if clocks or label:
            marks.append({"clocks": clocks, "label": label[1] if label else "", "box": line["box"], "cell": line["cell"]})
    marks.sort(key=lambda mark: middle(mark["box"], 1))
    rows = []
    for mark in marks:
        last = rows[-1] if rows else None
        y = middle(mark["box"], 1)
        if last and last["cell"] and mark["cell"]:
            same = last["cell"][1] <= y <= last["cell"][3]
        else:  # without lines, a period goes on until it has two clock times
            same = bool(last) and (len(last["clocks"]) < 2 and bool(mark["clocks"]) or y - last["ys"][-1] < (mark["box"][3] - mark["box"][1]) / 2)
        if same:
            last["clocks"] += mark["clocks"]
            last["label"] = last["label"] or mark["label"]
            last["ys"].append(y)
        else:
            rows.append({"clocks": list(mark["clocks"]), "label": mark["label"], "cell": mark["cell"], "ys": [y]})
    periods = []
    for number, row in enumerate(rows, 1):
        clocks = sorted(row["clocks"])
        known = len(clocks) == 2 and clocks[0] < clocks[1]
        periods.append({"label": row["label"] or str(number), "start": clocks[0] if known else None, "end": clocks[1] if known else None, "y": sum(row["ys"]) / len(row["ys"])})
    return periods


def close_lines(column):
    """Lines of one day without a table, split where the gap is larger than within one class."""
    parts = []
    for line in sorted(column, key=lambda line: line["box"][1]):
        height = line["box"][3] - line["box"][1]
        if parts and line["box"][1] - parts[-1][-1]["box"][3] < height * 0.8:
            parts[-1].append(line)
        else:
            parts.append([line])
    return parts


def nearest_periods(periods, y):
    """The period at this height, or both neighbours when the text stands between two."""
    gap = min((b["y"] - a["y"] for a, b in zip(periods, periods[1:])), default=60)
    return [n for n, period in enumerate(periods) if abs(period["y"] - y) < gap * 0.7]


def read_positions(lines):
    """{"semester", "periods": [{label, start, end}], "classes": [{course, room, weekday, period}], "guessed"}

    guessed tells that the picture has no table lines, so the length of a class is uncertain.
    """
    lines = [{**line, "text": line["text"].translate(WIDE).translate(TRADITIONAL).strip()} for line in lines]
    header = find_header(lines)
    if not header:
        raise TimetableError("圖片中找不到星期欄位。請上傳包含「星期一」到「星期五」標題列的完整課表")
    first, width, bottom = header
    body = [line for line in lines if middle(line["box"], 1) > bottom]
    periods = find_periods([line for line in body if middle(line["box"], 0) < first - width / 2])
    if not periods:
        raise TimetableError("圖片中找不到節次或時間。請上傳包含左側節次欄的完整課表")
    groups = []  # {"weekday", "rows", "lines"}: the text of one class
    loose = {}
    for line in body:
        weekday = round((middle(line["box"], 0) - first) / width)
        if not 0 <= weekday <= 6 or middle(line["box"], 0) < first - width / 2:
            continue
        cell = line["cell"]
        if not cell:
            loose.setdefault(weekday, []).append(line)
        elif cell[2] - cell[0] <= width * 1.6:  # a wider cell is a remark across several days
            rows = [n for n, period in enumerate(periods) if cell[1] <= period["y"] <= cell[3]]
            known = next((g for g in groups if g["weekday"] == weekday and g["rows"] == rows), None)
            if known:
                known["lines"].append(line)
            elif rows:
                groups.append({"weekday": weekday, "rows": rows, "lines": [line]})
    guessed = 0
    for weekday, column in loose.items():
        for lines_together in close_lines(column):
            rows = nearest_periods(periods, (lines_together[0]["box"][1] + lines_together[-1]["box"][3]) / 2)
            if rows:
                guessed += 1
                groups.append({"weekday": weekday, "rows": rows, "lines": lines_together})
    classes = []
    for group in groups:
        ordered = sorted(group["lines"], key=lambda line: middle(line["box"], 1))
        wording = [f"({line['text']})" if BARE_ROOM.fullmatch(line["text"]) else line["text"] for line in ordered]
        for course, room in classes_in(wording):
            if len(re.findall(r"\w", course)) > 1:
                classes += [{"course": course, "room": room, "weekday": group["weekday"], "period": row} for row in group["rows"]]
    if not classes:
        raise TimetableError("課表裡沒有讀到課程")
    return {"semester": find_semester("".join(line["text"] for line in lines)), "periods": [{key: period[key] for key in ("label", "start", "end")} for period in periods], "classes": classes, "guessed": guessed > len(groups) / 2}


def read_picture(data):
    try:
        lines = read_lines(data)
    except OcrError as exc:
        raise TimetableError("無法使用圖片辨識服務，或圖片中沒有文字。請改用 Word 課表，或手動新增固定行程") from exc
    if any("box" not in line or "cell" not in line for line in lines):
        raise TimetableError("圖片辨識服務是舊版，請重新啟動後再試")
    return read_positions(lines)


def used_periods(found):
    return sorted({item["period"] for item in found["classes"]})


def to_entries(found):
    """Rows for the confirmation page; every used period must have its times by now."""
    return merge_entries([{
        "course": item["course"], "room": item["room"], "weekday": item["weekday"],
        "start": found["periods"][item["period"]]["start"], "end": found["periods"][item["period"]]["end"],
    } for item in found["classes"]])

"""Read a weekly class timetable from a Word file.

Made for the table that the school system exports: one column per weekday, one row per
period, with the clock times in the first column. Nothing is stored here, and text
outside the table cells of a weekday (such as the student's name) is never returned.
"""
import io
import re
import zipfile
from datetime import time
from xml.etree import ElementTree

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_XML_BYTES = 10 * 1024 * 1024
MAX_BREAK = 20  # minutes between two periods that still count as one class
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
WIDE = str.maketrans({chr(code): chr(code - 0xFEE0) for code in [*range(0xFF10, 0xFF1A), *range(0xFF21, 0xFF3B), *range(0xFF41, 0xFF5B)]})
CLOCK = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:：]([0-5]\d)(?!\d)")
CODE = re.compile(r"^\d{4}(?=\D)\s*")
ROOM = re.compile(r"[(（]([A-Za-z]{1,3}\d{2,4}[A-Za-z0-9-]*)[)）]")


class TimetableError(Exception):
    pass


def read_document(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive, archive.open("word/document.xml") as file:
            xml = file.read(MAX_XML_BYTES + 1)
        if len(xml) > MAX_XML_BYTES:
            raise TimetableError("檔案內容太大，無法讀取")
        text = xml.decode("utf-8-sig")
        if "<!DOCTYPE" in text or "<!ENTITY" in text:  # never present in a real Word file
            raise TimetableError("無法讀取這個檔案，請重新下載課表")
        return ElementTree.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", text))
    except TimetableError:
        raise
    except Exception as exc:  # damaged archives raise many types
        raise TimetableError("這不是可讀取的 Word 檔，請上傳 .docx；舊的 .doc 請先另存為 .docx") from exc


def cell_lines(cell):
    lines = []
    for paragraph in cell.iter(W + "p"):
        text = "".join("\n" if node.tag == W + "br" else node.text or "" for node in paragraph.iter() if node.tag in (W + "t", W + "br"))
        lines += [line.translate(WIDE).strip() for line in text.split("\n")]
    return [line for line in lines if line]


def table_rows(table):
    """Rows as lists of cells, with merged cells repeated so that columns line up."""
    previous = []
    for row in table.findall(W + "tr"):
        cells = []
        for cell in row.findall(W + "tc"):
            span, merge = cell.find(f"{W}tcPr/{W}gridSpan"), cell.find(f"{W}tcPr/{W}vMerge")
            width = span.get(W + "val", "1") if span is not None else "1"
            lines = cell_lines(cell)
            if merge is not None and merge.get(W + "val") != "restart" and len(cells) < len(previous):
                lines = previous[len(cells)]
            cells += [lines] * (min(int(width), 50) if width.isdigit() else 1)
        previous = cells
        yield cells


def weekday_columns(cells):
    columns = {}
    for index, lines in enumerate(cells):
        found = re.fullmatch(r"(?:星期|週|周|禮拜)([一二三四五六日天])", "".join(lines).replace(" ", ""))
        if found:
            columns[index] = "一二三四五六日天".index(found[1]) if found[1] != "天" else 6
    return columns if len(set(columns.values())) >= 5 else {}


def classes_in(lines):
    """[(course, room)] of one cell. Course lines start with a four-digit course number."""
    found, room = [], ""
    for line in lines:
        place = ROOM.search(line)
        if CODE.match(line):
            found.append((CODE.sub("", line)[:100], room))
        elif place:
            room = place[1]
    if not found:
        names = [line for line in lines if not ROOM.search(line) and not line.endswith("老師")]
        found = [(names[0][:100], room)] if names else []
    return [(course, place) for course, place in found if course]


def minutes(value):
    return value.hour * 60 + value.minute


def read_timetable(data):
    """{"semester": "115-1", "entries": [{course, room, weekday, start, end}]}"""
    root = read_document(data)
    entries, has_table = [], False
    for table in root.iter(W + "tbl"):
        columns = {}
        for cells in table_rows(table):
            columns = weekday_columns(cells) or columns
            clocks = [time(int(hour), int(minute)) for hour, minute in CLOCK.findall(" ".join(cells[0]))] if columns and cells else []
            if len(clocks) != 2 or clocks[1] <= clocks[0]:
                continue
            has_table = True
            for index, weekday in columns.items():
                for course, room in classes_in(cells[index]) if index < len(cells) else []:
                    entries.append({"course": course, "room": room, "weekday": weekday, "start": clocks[0], "end": clocks[1]})
    if not has_table:
        raise TimetableError("找不到課表。請上傳有「星期一」到「星期五」欄位，而且每節標有時間的 Word 課表")
    if not entries:
        raise TimetableError("課表裡沒有課程")
    return {"semester": find_semester("".join(node.text or "" for node in root.iter(W + "t"))), "entries": merge_entries(entries)}


def find_semester(text):
    found = re.search(r"(\d{2,3})\s*學年度?\s*第?\s*([12一二])\s*學期", text)
    return f"{found[1]}-{found[2].translate(str.maketrans('一二', '12'))}" if found else ""


def merge_entries(entries):
    """Join periods of one class that follow each other."""
    merged = []
    for entry in sorted(entries, key=lambda e: (e["weekday"], e["course"], e["room"], e["start"])):
        last = merged[-1] if merged else None
        if last and all(last[key] == entry[key] for key in ("weekday", "course", "room")) and minutes(entry["start"]) - minutes(last["end"]) <= MAX_BREAK:
            last["end"] = max(last["end"], entry["end"])
        else:
            merged.append(entry)
    return sorted(merged, key=lambda e: (e["weekday"], e["start"]))

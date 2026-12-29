"""Draw fictional class timetables with labels: python tools/make_sample_timetables.py FOLDER"""
import json
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONTS = Path("C:/Windows/Fonts")
TIMES = [("08:10", "09:00"), ("09:10", "10:00"), ("10:10", "11:00"), ("11:10", "12:00"), ("13:10", "14:00"), ("14:10", "15:00"), ("15:10", "16:00")]
# course, room, weekday, first row, number of rows
FIRST = [("資料結構", "E203", 0, 1, 2), ("線性代數", "E101", 1, 0, 2), ("英文", "L305", 2, 2, 2), ("作業系統", "E204", 3, 4, 3), ("體育", "", 4, 4, 2)]
SECOND = [("統計學", "M201", 0, 0, 3), ("會計學", "M105", 1, 4, 2), ("日文", "L102", 2, 0, 2), ("行銷管理", "M301", 2, 4, 3), ("經濟學", "M202", 4, 1, 2)]
# classes, header words, labels in the first column, merged cells, effect, font
STYLES = [
    (FIRST, "星期{}", "both", False, "", "msjh.ttc"), (FIRST, "{}", "both", True, "", "msjh.ttc"),
    (SECOND, "週{}", "time", True, "color", "msjhbd.ttc"), (SECOND, "星期{}", "number", False, "", "kaiu.ttf"),
    (FIRST, "星期{}", "both", True, "dark", "msjh.ttc"), (SECOND, "星期{}", "both", False, "tilt", "mingliu.ttc"),
    (FIRST, "週{}", "number", True, "blur", "msjh.ttc"), (SECOND, "星期{}", "both", True, "noline", "msjh.ttc"),
]


def draw(classes, header, labels, merged, effect, font):
    ink, paper, line = ("#e5e7eb", "#1f2937", "#6b7280") if effect == "dark" else ("black", "white", "#555555")
    wide, tall, left, top = 210, 92, 170, 60
    image = Image.new("RGB", (left + wide * 5 + 40, top + tall * 7 + 40), paper)
    pen, face, small = ImageDraw.Draw(image), ImageFont.truetype(str(FONTS / font), 24), ImageFont.truetype(str(FONTS / font), 19)

    def cell(x, y, w, h, texts, fill=None):
        pen.rectangle([x, y, x + w, y + h], outline=None if effect == "noline" else line, width=2, fill=fill)
        for n, text in enumerate(texts):
            pen.text((x + w / 2, y + h / 2 + (n - (len(texts) - 1) / 2) * 30), text, font=face if n == 0 else small, fill=ink, anchor="mm")

    for day in range(5):
        cell(left + wide * day, 10, wide, 50, [header.format("一二三四五"[day])])
    taken = set()
    for row, (start, end) in enumerate(TIMES):
        cell(10, top + tall * row, left - 10, tall, {"both": [f"第{row + 1}節", f"{start}-{end}"], "time": [start, end], "number": [str(row + 1)]}[labels])
    for name, room, day, first, count in classes:
        texts = [name] + ([room] if room else [])
        fill = "#cfe8dc" if effect == "color" else None
        for row in range(first, first + count):
            taken.add((day, row))
            if not merged:
                cell(left + wide * day, top + tall * row, wide, tall, texts, fill)
        if merged:
            cell(left + wide * day, top + tall * first, wide, tall * count, texts, fill)
    for day in range(5):
        for row in range(7):
            if (day, row) not in taken:
                cell(left + wide * day, top + tall * row, wide, tall, [])
    if effect == "tilt":
        image = image.rotate(1.2, fillcolor=paper, expand=True, resample=Image.BICUBIC)
    if effect == "blur":
        image = image.resize((image.width * 2 // 3, image.height * 2 // 3)).filter(ImageFilter.GaussianBlur(0.7))
    return image


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True, exist_ok=True)
    answers = []
    for index, style in enumerate(STYLES):
        name = f"timetable{index + 1}.jpg"
        draw(*style).save(folder / name, quality=88)
        answers.append({"file": name, "classes": [[course, room, day, row] for course, room, day, first, count in style[0] for row in range(first, first + count)], "times": style[2] != "number"})
    (folder / "labels.json").write_text(json.dumps(answers, ensure_ascii=False, indent=1), encoding="utf-8")

"""Draw 24 fictional course notices with labels: python tools/make_sample_notices.py FOLDER

Needs Pillow and the Windows Chinese fonts. These pictures are cleaner than real
screenshots, so also measure real ones before quoting an accuracy figure.
"""
import json
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONTS = ["msjh.ttc", "msjhbd.ttc", "kaiu.ttf", "mingliu.ttc"]
# lines, course, title, kind, date, time, effect
NOTICES = [
    (["課程：資料結構", "資料結構期中考公告", "考試日期：2027年1月12日（二）上午9:10", "範圍：第1章至第5章，不含4.3節", "地點：工程館 E203"], "資料結構", "資料結構期中考公告", "exam", "2027-01-12", "09:10", ""),
    (["課程：程式設計", "程式設計作業三", "繳交期限：2027/01/08 23:59", "以 Python 完成成績統計程式，附測試案例。", "上傳 zip 檔至 Moodle。"], "程式設計", "程式設計作業三", "assignment", "2027-01-08", "23:59", "dark"),
    (["課程：英文", "英文期末口頭報告", "報告日期：2027-01-14 13:10", "每組4人，報告8分鐘。"], "英文", "英文期末口頭報告", "report", "2027-01-14", "13:10", "small"),
    (["課程：微積分", "微積分第三次小考", "時間：1月6日（三）下午2:10", "範圍：6.1 至 6.4 節習題"], "微積分", "微積分第三次小考", "exam", "2027-01-06", "14:10", ""),
    (["課程：通識教育", "通識課程心得報告", "截止時間：2027年1月5日晚上10點前", "800至1000字，遲交一天扣10分。"], "通識教育", "通識課程心得報告", "report", "2027-01-05", "22:00", "tilt"),
    (["課程：作業系統", "作業系統期末專題", "公告日期：2026/12/20", "繳交期限：2027/01/18 17:00", "比較 FCFS、SJF 與 RR。"], "作業系統", "作業系統期末專題", "report", "2027-01-18", "17:00", "dark"),
    (["科目：線性代數", "作業五：特徵值", "請於 116/1/11 12:00 前繳交紙本", "習題 5.2 第 1 至 12 題"], "線性代數", "作業五：特徵值", "assignment", "2027-01-11", "12:00", ""),
    (["課程：統計學", "期末考通知", "考試時間：2027/1/13（三）10:10-12:00", "可攜帶計算機"], "統計學", "期末考通知", "exam", "2027-01-13", "10:10", "blur"),
    (["課程：資料庫", "資料庫作業二", "截止日期：1月9日 23:59", "完成 ER 圖與正規化"], "資料庫", "資料庫作業二", "assignment", "", "23:59", ""),
    (["課程：網路概論", "實驗報告三", "截止日期：2027/1/7", "使用 Wireshark 擷取封包"], "網路概論", "實驗報告三", "report", "2027-01-07", "", "small"),
    (["課程：會計學", "會計學隨堂小考", "時間另行公告", "範圍：第3章"], "會計學", "會計學隨堂小考", "exam", "", "", ""),
    (["課程：行銷管理", "行銷企劃書繳交", "初稿截止：2027/1/6 17:00", "完稿截止：2027/1/20 17:00"], "行銷管理", "行銷企劃書繳交", "report", "", "", ""),
    (["Course: Data Mining", "Homework 4", "Due: 2027/01/15 11:59 PM", "Submit a PDF on Moodle."], "Data Mining", "Homework 4", "assignment", "2027-01-15", "23:59", ""),
    (["課程：日文", "日文期末測驗", "日期：2027年1月15日（五）", "時間：下午3點半", "地點：語言中心"], "日文", "日文期末測驗", "exam", "2027-01-15", "15:30", "tilt"),
    (["課程：軟體工程", "專題期末展示", "2027.01.19 14:00", "每組展示15分鐘"], "軟體工程", "專題期末展示", "report", "2027-01-19", "14:00", "blur"),
    (["課程：經濟學", "經濟學作業四", "繳交期限", "2027/01/10 24:00", "以手寫掃描檔上傳"], "經濟學", "經濟學作業四", "assignment", "2027-01-11", "00:00", ""),
    (["課程：普通物理", "普通物理期中考", "考試日期：2027/1/12（三）09:00", "範圍：第1至第6章"], "普通物理", "普通物理期中考", "exam", "", "09:00", ""),
    (["課程：機率論", "機率論習題六", "開放繳交：2026/12/28 08:00", "截止：2027/01/04 08:00"], "機率論", "機率論習題六", "assignment", "2027-01-04", "08:00", "dark"),
    (["課程：中國文學史", "期末心得報告", "請於二〇二七年一月十日前寄至助教信箱"], "中國文學史", "期末心得報告", "report", "", "", ""),
    (["課程：計算機組織", "作業二 組合語言", "期限：2027/1/16 中午12點", "檔名：學號_HW2.asm"], "計算機組織", "作業二 組合語言", "assignment", "2027-01-16", "12:00", "small"),
    (["課程：心理學", "心理學期末考", "考試日期：2027年1月14日（四）早上8點10分", "補考日期：2027年1月21日"], "心理學", "心理學期末考", "exam", "2027-01-14", "08:10", ""),
    (["課程：體育", "體育課心得", "繳交期限：115年12月31日 23:59", "300字以上"], "體育", "體育課心得", "report", "2026-12-31", "23:59", "blur"),
    (["課程：影像處理", "影像處理作業一", "Deadline 2027-01-09 18:00", "實作直方圖等化"], "影像處理", "影像處理作業一", "assignment", "2027-01-09", "18:00", "dark"),
    (["課程：離散數學", "離散數學小考（二）", "1/7（四）11:10 於原教室", "範圍：圖論"], "離散數學", "離散數學小考（二）", "exam", "2027-01-07", "11:10", "tilt"),
]


def draw(lines, effect, font):
    dark = effect == "dark"
    image = Image.new("RGB", (1000, 70 + 66 * len(lines)), "#1f2937" if dark else "white")
    pen = ImageDraw.Draw(image)
    for row, line in enumerate(lines):
        pen.text((40, 34 + row * 66), line, font=ImageFont.truetype("C:/Windows/Fonts/" + font, 34 if row == 1 else 27), fill="white" if dark else "#222")
    if effect == "tilt":
        image = image.rotate(2, expand=True, fillcolor="white")
    if effect == "blur":
        image = image.filter(ImageFilter.GaussianBlur(0.9))
    if effect in ("small", "tilt"):
        image = image.resize((image.width * 2 // 3, image.height * 2 // 3))
    return image


def main(folder):
    folder.mkdir(parents=True, exist_ok=True)
    labels = []
    for index, (lines, course, title, kind, date, clock, effect) in enumerate(NOTICES):
        name = f"notice{index + 1:02}.jpg"
        draw(lines, effect, FONTS[index % 4]).save(folder / name, quality=65)
        labels.append({"file": name, "course": course, "title": title, "kind": kind, "date": date, "time": clock})
    (folder / "labels.json").write_text(json.dumps(labels, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))

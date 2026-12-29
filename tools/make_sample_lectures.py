"""Make fictional lecture PDFs with questions: python tools/make_sample_lectures.py FOLDER

Uses Microsoft Edge to print the pages. The questions avoid the wording of the pages, but
both were written together, so also measure real lectures before quoting a figure.
"""
import html
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

LECTURES = {
    "樹狀結構": [
        ("第四章 樹狀結構", "資料結構課程講義。本章介紹階層式資料的表示方法與操作。"),
        ("基本名詞", "節點之間以邊相連。最上方的節點稱為根，沒有子節點的稱為葉。節點的分支度是其子節點數量。樹的高度是從根到最遠葉節點的層數。"),
        ("二元樹", "每個節點最多有兩個子節點，並區分左右。高度為 h 的二元樹最多有 2^h - 1 個節點。完整二元樹的節點由上而下、由左而右依序填滿。"),
        ("以陣列儲存", "完整二元樹適合放在陣列中。若節點索引為 i（從 1 開始），左子為 2i，右子為 2i+1，父節點為 i/2 取整數。歪斜的樹會浪費許多空間。"),
        ("以鏈結儲存", "每個節點包含資料欄位以及指向左右子樹的兩個指標。插入與刪除不需搬移其他元素，但每個節點要多花指標的記憶體。"),
        ("前序走訪", "依照 D、L、R 的順序：先處理目前節點，再處理左子樹，最後處理右子樹。常用來複製整棵樹。"),
        ("中序走訪", "依照 L、D、R 的順序。對二元搜尋樹執行時，輸出的鍵值會由小到大排列。"),
        ("後序走訪", "依照 L、R、D 的順序。子節點都處理完才輪到父節點，因此適合釋放記憶體或計算資料夾大小。"),
        ("層序走訪", "使用佇列，一層一層由左至右拜訪。每取出一個節點，就把它的子節點放到佇列尾端。"),
        ("二元搜尋樹", "左子樹的鍵值都小於根，右子樹的鍵值都大於根。平均搜尋時間為 O(log n)，若依序插入已排列的資料，會退化為 O(n)。"),
        ("BST 的刪除", "分三種情況。葉節點直接移除；只有一個子節點時由該子節點遞補；有兩個子節點時，以右子樹的最小值取代，再移除那個最小節點。"),
        ("AVL 樹", "任一節點左右子樹的高度差不超過 1。插入後若失衡，依 LL、RR、LR、RL 四種型態旋轉調整。"),
        ("堆積", "最大堆積的父節點不小於子節點。加入元素時放到最後並往上調整；取出最大值後，將最後一個元素移到根並往下調整。可用來實作優先佇列。"),
        ("本章習題", "習題 4-1 至 4-8。請於課堂前完成，並準備上台說明。"),
    ],
    "排序與搜尋": [
        ("第六章 排序與搜尋", "本章比較常見演算法的執行時間、額外空間與穩定性。"),
        ("穩定性", "若兩筆資料的鍵值相等，處理後仍維持原本的先後次序，稱為穩定。多欄位依序處理時特別重要。"),
        ("氣泡排序", "反覆比較相鄰的兩個元素，次序錯誤就交換。每一回合會將最大的元素移到末端。最差時間 O(n^2)。"),
        ("插入排序", "如同整理手上的撲克牌，將新的一張放到左側適當位置。資料幾乎有序時接近 O(n)，適合少量資料。"),
        ("選擇排序", "每回合從未處理的部分找出最小者，放到前端。交換次數最多 n-1 次，但比較次數固定為 O(n^2)。"),
        ("合併排序", "採分治法，將序列對半切開，各自處理後再合併。時間固定為 O(n log n)，需要 O(n) 的額外空間，具穩定性。"),
        ("快速排序", "選定基準值，將較小者放左邊、較大者放右邊，再遞迴處理兩側。平均 O(n log n)；基準值每次都選到極端值時為 O(n^2)。"),
        ("基準值的選擇", "取首、中、尾三者的中位數，或隨機挑選，可降低遇到最差情況的機率。"),
        ("基數排序", "不比較大小，從個位數開始逐位分配到 0 至 9 的桶子，再依序收集。適合位數固定的整數。"),
        ("循序搜尋", "從第一筆開始逐一比對，資料不必事先整理。平均需比對 n/2 次。"),
        ("二分搜尋", "資料必須先排列好。每次與中間元素比較，排除一半範圍，因此只需 O(log n) 次。實作時注意 low 與 high 的更新，避免無窮迴圈。"),
        ("演算法比較表", "合併：O(n log n)，穩定。快速：平均 O(n log n)，不穩定。插入：O(n^2)，穩定。選擇：O(n^2)，不穩定。"),
    ],
    "雜湊與圖形": [
        ("第八章 雜湊與圖形", "本章說明以鍵值直接計算位置的方法，以及描述物件之間關係的結構。"),
        ("雜湊函數", "將鍵值轉換為表格位址。良好的函數應計算快速且分布平均。常見做法有除法取餘數、平方取中與折疊。"),
        ("碰撞", "不同鍵值得到相同位址的現象。表格越滿越容易發生，無法完全避免。"),
        ("鏈結法", "每個位址維護一條串列，得到相同位址的資料都掛在該串列上。刪除容易，但需要額外指標。"),
        ("開放定址", "位址被占用時，依規則尋找下一個空位。線性探測每次往後一格，容易形成群聚；平方探測可減輕此問題。"),
        ("負載因子", "資料筆數除以表格大小。超過 0.75 時通常將表格放大並重新計算所有位址。"),
        ("圖的定義", "由頂點集合與邊集合組成。邊可有方向，也可附上權重，例如城市之間的距離。"),
        ("相鄰矩陣", "以 n×n 的二維陣列記錄任兩頂點是否相連。查詢只需 O(1)，但邊很少時浪費空間。"),
        ("相鄰串列", "每個頂點以串列記錄鄰居，空間為 O(V+E)，適合稀疏圖。"),
        ("深度優先搜尋", "沿著一條路走到底，無路可走才退回上一個岔路。以遞迴或堆疊實作，可用於偵測迴圈。"),
        ("廣度優先搜尋", "由起點向外逐圈擴展，以佇列實作。在沒有權重的圖中，可得到邊數最少的路徑。"),
        ("Dijkstra 演算法", "每次選出目前距離最小且未確定的頂點，更新其鄰居的距離。邊的權重不可為負。"),
        ("最小生成樹", "以總成本最低的邊連接所有頂點且不形成迴圈。Kruskal 由小到大挑選邊，Prim 則從一個頂點逐步擴張。"),
        ("拓撲排序", "針對沒有循環的有向圖，反覆取出入度為 0 的頂點。常用於安排有先修條件的課程順序。"),
    ],
}
# question, lecture ("" when no page answers it), accepted pages
QUESTIONS = [
    ("怎麼把整棵樹由小到大印出來", "樹狀結構", [7]),
    ("移除有左右小孩的節點要怎麼處理", "樹狀結構", [11]),
    ("插入資料後樹變得不平衡，練習四種調整方式", "樹狀結構", [12]),
    ("用一維陣列放樹時，怎麼算出父節點的位置", "樹狀結構", [4]),
    ("一次印一層的走訪程式", "樹狀結構", [9]),
    ("實作總是先處理最重要工作的佇列", "樹狀結構", [13]),
    ("為什麼 quicksort 有時候會很慢，如何改善", "排序與搜尋", [7, 8]),
    ("相同分數的學生排完後順序不能改變", "排序與搜尋", [2]),
    ("完成 binary search 並檢查會不會停不下來", "排序與搜尋", [11]),
    ("需要額外記憶體但速度固定的排序方法", "排序與搜尋", [6]),
    ("兩筆資料算出同一個格子時怎麼辦", "雜湊與圖形", [3, 4, 5]),
    ("什麼時候要擴大 hash table", "雜湊與圖形", [6]),
    ("找出轉乘次數最少的捷運路線", "雜湊與圖形", [11]),
    ("規劃修課順序，先修課要排在前面", "雜湊與圖形", [14]),
    ("用最少的電纜把所有校舍連起來", "雜湊與圖形", [13]),
    ("複習資料庫第三正規化", "", []),
    ("準備英文口頭報告的開場白", "", []),
    ("計算供需曲線的均衡價格", "", []),
    ("TCP 三向交握的流程", "", []),
    ("整理唐詩格律", "", []),
    ("行程排班 Round Robin 的時間片段", "", []),
]
STYLE = "@page{size:11in 6.2in;margin:0}body{margin:0;font-family:'Microsoft JhengHei'}section{height:6.1in;padding:.6in;box-sizing:border-box;break-after:page}h1{font-size:34pt}p{font-size:22pt;line-height:1.6}"


def main(folder):
    folder.mkdir(parents=True, exist_ok=True)
    edge = next(path for path in (Path(os.environ[name], "Microsoft/Edge/Application/msedge.exe") for name in ("ProgramFiles(x86)", "ProgramFiles")) if path.exists())
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        for name, pages in LECTURES.items():
            body = "".join(f"<section><h1>{html.escape(title)}</h1><p>{html.escape(text)}</p></section>" for title, text in pages)
            source = Path(work, f"{name}.html")
            source.write_text(f"<!doctype html><meta charset=utf-8><style>{STYLE}</style>{body}", encoding="utf-8")
            target = (folder / f"{name}.pdf").resolve()
            target.unlink(missing_ok=True)
            subprocess.run([edge, "--headless", "--disable-gpu", f"--user-data-dir={work}/profile", "--no-pdf-header-footer", f"--print-to-pdf={target}", source.as_uri()], check=True, capture_output=True, timeout=60)
            # Edge may return before the file is complete.
            deadline = time.monotonic() + 30
            while not (target.exists() and b"%%EOF" in target.read_bytes()[-32:]):
                if time.monotonic() > deadline:
                    raise SystemExit(f"Edge did not create {target}")
                time.sleep(0.2)
    questions = [{"question": question, "file": f"{name}.pdf" if name else "", "pages": pages} for question, name, pages in QUESTIONS]
    (folder / "questions.json").write_text(json.dumps(questions, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))

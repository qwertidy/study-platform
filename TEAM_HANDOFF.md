# 隊友交接說明

## 這份專案目前能做什麼

帳號註冊與登入、課程和課業管理、手動建立步驟及前置條件、設定每週可用時間、每週固定與單次忙碌行程、預覽並接受 14 天排程、查看兩週週曆、手動排入 30 分鐘、改期、鎖定與移除安排。

本地 AI 步驟草案、公告圖片辨識與進度重排已完成；教材檢索已完成；網站的 Docker 部署與公開仍在後續階段。期中報告的模型候選是 Gemma 4 E2B；接模型前會與組員確認。

## 收到原始碼 ZIP 後，在 Windows 啟動

也可以直接取得最新版本：

```powershell
git clone https://github.com/qwertidy/study-platform.git
cd study-platform
```

GitHub 儲存庫若設為私人，需要先由擁有者邀請才能下載。若使用 ZIP，請依下列步驟解壓後啟動。

1. 將 ZIP **解壓縮到一個資料夾**，建議放在空間較足的 D 槽。不要直接在壓縮檔預覽視窗內執行。
2. 安裝 Python 3.12，開 PowerShell 執行 `python --version` 確認能找到 Python。
3. 在 PowerShell 切到解壓後含有 `manage.py` 的資料夾，依序執行：

```powershell
python -m venv .venv
New-Item -ItemType Directory -Force .tmp | Out-Null
$env:TEMP = (Resolve-Path .tmp).Path
$env:TMP = $env:TEMP
.\.venv\Scripts\python.exe -m pip install --no-cache-dir -r requirements.txt
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py test planner
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8001 --insecure
```

4. 保持 PowerShell 視窗開著，在**同一台電腦**瀏覽 `http://127.0.0.1:8001/`，按「建立帳號」，再建立自己的課程和任務。日後可以雙擊 `啟動網站.cmd` 啟動。

`requirements.txt` 只安裝 Python 套件；每位組員都要在自己的電腦執行安裝與資料庫遷移。可用 `compose.yaml` 啟動 PostgreSQL（見 README），沒有 Docker 時預設 SQLite，各電腦的帳號與課業資料各自保存在 `db.sqlite3`，不會同步。跨電腦共用資料須等公開部署與共用資料庫完成。

## 用 Git bundle 保留版本歷史

若收到的是 `.bundle` 檔，可在想放專案的上層資料夾執行：

```powershell
git clone .\study-platform.bundle study-platform
cd study-platform
```

接著照上面的 Python 指令安裝。Git bundle 是當前版本的離線交接方式；後續如果使用 GitHub，再由組員建立私人儲存庫並設定遠端。不要把本機資料庫或模型權重推上去。

## 不要傳的資料

`.venv/`、`runtime-python/`、`.pip-cache/`、`db.sqlite3`、`logs/`、`.env`、個人公告與教材檔案。它們可能很大，或含使用者資料及密碼。這些項目已列在 `.gitignore`。交接 ZIP 只需原始碼、資料庫遷移檔、模板、需求檔與文件。

## 快速驗收

- 註冊並登入；建立三門課與三種課業。
- 在課業中建立步驟，測試前置條件的循環會被拒絕。
- 設定晚上可讀書時間與一筆打工行程，預覽排程，確認打工時段未被安排。
- 接受排程，從週曆點選時段改期；移到忙碌行程應顯示衝突。鎖定後重排，該時段應保留。

若 `python` 指到 Windows 商店提示、`No Python at ...`，代表這台電腦還沒有可用的穩定 Python；先安裝 Python 3.12，再重新建立自己的 `.venv`。若 8001 埠已被使用，先檢查是否已有網站視窗開著；也可改用 `python manage.py runserver 127.0.0.1:8002 --insecure`，網址改為 `http://127.0.0.1:8002/`。

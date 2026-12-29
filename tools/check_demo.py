"""Say before class what is ready for the demo and what is not. Started by 展示前檢查.cmd.

This only looks: it starts, stops and changes nothing.
"""
import ctypes
import json
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from urllib import error, request

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools import demo  # noqa: E402

OK, WARN, FAIL = "正常", "注意", "未就緒"


def database():
    from config.settings import DATABASES
    settings = DATABASES["default"]
    if not settings["ENGINE"].endswith("postgresql"):
        return OK, "使用 SQLite，不需要 Docker"
    if database_answers(settings):
        return OK, "PostgreSQL 可以連線"
    if not docker_answers():
        return FAIL, "Docker 沒有開啟。請開啟 Docker Desktop，等它準備完成"
    return WARN, "資料庫還沒啟動，執行「展示用啟動.cmd」時會自動啟動"


def database_answers(settings):
    import psycopg
    try:
        with psycopg.connect(host=settings["HOST"], port=settings["PORT"], user=settings["USER"], password=settings["PASSWORD"], dbname="postgres", connect_timeout=3):
            return True
    except psycopg.Error:
        return False


def docker_answers():
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def tunnel_program():
    if demo.CLOUDFLARED.exists():
        return OK, "已安裝"
    return FAIL, "找不到 tools\\cloudflared\\cloudflared.exe，請依 README 的「在教室展示」下載"


def internet():
    try:
        with socket.create_connection(("api.trycloudflare.com", 443), timeout=5):
            return OK, "可以連到 Cloudflare"
    except OSError:
        return FAIL, "連不到 Cloudflare。請檢查網路，或改用手機熱點"


def installed_models():
    """Names of the downloaded Ollama models, or None when Ollama does not answer."""
    try:
        with request.urlopen("http://127.0.0.1:11434/api/tags", timeout=5) as response:
            return [model["name"] for model in json.load(response)["models"]]
    except (error.URLError, OSError, ValueError, KeyError):
        return None


def local_ai():
    from planner.embeddings import embed_model
    from planner.local_ai import model_name
    found = installed_models()
    if found is None:
        if shutil.which("ollama"):
            return WARN, "Ollama 沒有開啟，執行「展示用啟動.cmd」時會自動啟動"
        return WARN, "沒有安裝 Ollama，展示時不能使用 AI 草案和公告整理"
    missing = [name for name in (model_name(), embed_model()) if name not in found and f"{name}:latest" not in found]
    return (WARN, f"缺少模型 {'、'.join(missing)}，相關的 AI 功能不能使用") if missing else (OK, "模型都已下載")


def picture_reader():
    if demo.listening(8002):
        return OK, "已啟動"
    if (ROOT / ".venv-ai" / "Scripts" / "python.exe").exists():
        return WARN, "還沒啟動，執行「展示用啟動.cmd」時會自動啟動"
    return WARN, "沒有安裝，展示時要手動填寫公告內容"


def power():
    """Battery state from Windows: 0 means that the charger is not connected."""
    class Status(ctypes.Structure):
        _fields_ = [("line", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("percent", ctypes.c_ubyte), ("saver", ctypes.c_ubyte), ("life", ctypes.c_uint32), ("full", ctypes.c_uint32)]
    status = Status()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)) or status.line != 0:
        return OK, "已接上電源"
    return WARN, f"正在使用電池（{status.percent}%），展示前請接上電源"


def disk():
    free = shutil.disk_usage(ROOT).free / 1024 ** 3
    return (OK if free >= 2 else WARN), f"剩餘 {free:.0f} GB" + ("" if free >= 2 else "，空間不足可能讓資料庫停止")


def site():
    if not demo.listening(demo.PORT):
        return WARN, "還沒啟動，請執行「展示用啟動.cmd」"
    log = demo.DEMO / "tunnel.log"
    found = re.search(r"https://([a-z0-9-]+\.trycloudflare\.com)", log.read_text(encoding="utf-8", errors="replace")) if log.exists() else None
    if found and demo.reachable(found[1]):
        return OK, f"外部可以開啟 {found[0]}/"
    return FAIL, "網站程序在執行，但外部網址打不開。請關閉展示視窗後重新啟動"


CHECKS = [("對外連線程式", tunnel_program), ("網路", internet), ("資料庫", database), ("本地 AI", local_ai), ("圖片辨識", picture_reader), ("電源", power), ("磁碟空間", disk), ("展示網站", site)]


def run():
    """Print every result and return the number of problems that prevent the demo."""
    failed = 0
    for name, check in CHECKS:
        try:
            state, detail = check()
        except Exception as exc:  # one broken check must not hide the others
            state, detail = WARN, f"無法檢查（{type(exc).__name__}）"
        failed += state == FAIL
        print(f"[{state}] {name}：{detail}", flush=True)
    print(f"\n有 {failed} 項需要先處理，處理完再檢查一次。" if failed else "\n沒有會阻擋展示的問題。標示「注意」的項目請看說明。")
    return failed


if __name__ == "__main__":
    print("展示前檢查（不會啟動或變更任何程式）\n")
    sys.exit(1 if run() else 0)

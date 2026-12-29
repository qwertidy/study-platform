"""Show the site on a temporary public address with fictional data. Started by 展示用啟動.cmd.

Closing the window ends the public address. Everyday data is never used.
"""
import ctypes
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from urllib import error, request

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / ".demo"
SAMPLES = DEMO / "範例檔案"
PORT = 8010
CLOUDFLARED = ROOT / "tools" / "cloudflared" / "cloudflared.exe"
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
children = []


def close_together():
    """Put this program in a Windows job that ends every child with it, however it is closed."""
    class Limits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", ctypes.c_uint32), ("sizes", ctypes.c_size_t * 2), ("active", ctypes.c_uint32), ("affinity", ctypes.c_size_t), ("classes", ctypes.c_uint32 * 2), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = kernel.GetCurrentProcess.restype = ctypes.c_void_p
    job = ctypes.c_void_p(kernel.CreateJobObjectW(None, None))
    limits = Limits(flags=0x2000)  # KILL_ON_JOB_CLOSE
    if not (kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) and kernel.AssignProcessToJobObject(job, ctypes.c_void_p(kernel.GetCurrentProcess()))):
        raise SystemExit("無法確保關閉視窗時會一併停止對外連線，因此沒有開放網站。")


def start(command, log, **options):
    child = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=(DEMO / log).open("w", encoding="utf-8"), stderr=subprocess.STDOUT, **options)
    children.append(child)
    return child


def listening(port):
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def wait_for(check, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.5)
    return False


def password():
    """Kept between runs, so it can be noted down before class."""
    path = DEMO / "password.txt"
    if not path.exists():
        letters = "abcdefghjkmnpqrstuvwxyz23456789"
        path.write_text("-".join("".join(secrets.choice(letters) for _ in range(4)) for _ in range(3)), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


def make_samples():
    """A notice and a timetable to upload during the demo. All are fictional."""
    SAMPLES.mkdir(parents=True, exist_ok=True)
    from make_sample_notices import draw
    day = date.today() + timedelta(days=13)
    lines = ["課程：程式設計", "程式設計期末專題", f"繳交期限：{day.year}年{day.month}月{day.day}日（{'一二三四五六日'[day.weekday()]}）下午5:00", "以 Python 完成圖書借閱系統，附操作說明。", "上傳 zip 檔至教學平台。"]
    draw(lines, "", "msjh.ttc").save(SAMPLES / "公告範例.jpg", quality=85)
    from make_sample_timetables import STYLES, draw as draw_timetable
    draw_timetable(*STYLES[1]).save(SAMPLES / "課表範例.jpg", quality=88)


def prepare_database():
    from config import demo_settings
    database = demo_settings.DATABASES["default"]
    if database["ENGINE"].endswith("postgresql"):
        import psycopg
        with psycopg.connect(host=database["HOST"], port=database["PORT"], user=database["USER"], password=database["PASSWORD"], dbname="postgres", autocommit=True) as connection:
            if not connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", [database["NAME"]]).fetchone():
                connection.execute(f'CREATE DATABASE "{database["NAME"]}"')
    for command in (["migrate", "-v", "0"], ["seed_demo"]):
        subprocess.run([sys.executable, "manage.py", *command], cwd=ROOT, check=True)


def database_listening():
    from config import demo_settings
    database = demo_settings.DATABASES["default"]
    return not database["ENGINE"].endswith("postgresql") or listening(database["PORT"])


def report_database(was_up):
    """Say so when the database stopped or came back. Returns whether it is up now."""
    up = database_listening()
    if up != was_up:
        print("資料庫已恢復。" if up else "資料庫已停止，網站暫時無法使用。請確認 Docker Desktop 仍在執行，並重新啟動資料庫：docker compose up -d --wait db", flush=True)
    return up


def prepare_ai():
    """Start what is missing and load the models, so the first answer in class is not the slow one."""
    if not listening(11434) and shutil.which("ollama"):
        start(["ollama", "serve"], "ollama.log")
        wait_for(lambda: listening(11434), 30)
    reader = ROOT / ".venv-ai" / "Scripts" / "python.exe"
    if not listening(8002) and reader.exists():
        start([str(reader), "-m", "uvicorn", "ai_service.main:app", "--host", "127.0.0.1", "--port", "8002", "--log-level", "warning"], "reader.log")
        wait_for(lambda: listening(8002), 60)
    print("  圖片辨識：" + ("可使用" if listening(8002) else "未啟動，展示時改用手動輸入"))
    print("  本地 AI：第一次載入可能需要一到兩分鐘，請稍候", flush=True)
    print("  本地 AI：" + ("可使用" if load_model() and warm_up() else "未啟動或回應太慢，展示時改用手動新增步驟"))


def load_model():
    from planner.local_ai import model_name
    body = json.dumps({"model": model_name(), "keep_alive": "30m"}).encode()
    try:
        with request.urlopen(request.Request("http://127.0.0.1:11434/api/generate", data=body, headers={"Content-Type": "application/json"}), timeout=120):
            return True
    except (error.URLError, OSError):
        return False


def warm_up():
    """Ask one short question. Loading alone leaves the first real answer after a restart too slow for its time limit."""
    from planner.local_ai import DraftError, ask_model
    try:
        ask_model("把這句話分成課程與事項，只回傳 JSON：程式設計下週五交期末專題。", {"type": "object", "properties": {"course": {"type": "string"}, "item": {"type": "string"}}, "required": ["course", "item"]}, timeout=180)
        return True
    except DraftError:
        return False


def keep_loaded():
    """Ollama drops a model five minutes after its last answer; ask for it again before that happens."""
    while True:
        time.sleep(240)
        load_model()


def open_tunnel():
    tunnel = start([str(CLOUDFLARED), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{PORT}"], "tunnel.log")
    found = []

    def address():
        match = re.search(r"https://([a-z0-9-]+\.trycloudflare\.com)", (DEMO / "tunnel.log").read_text(encoding="utf-8", errors="replace"))
        found[:] = [match[1]] if match else []
        return found or tunnel.poll() is not None

    wait_for(address, 60)
    if not found:
        raise SystemExit("無法取得對外網址，請確認網路後再試一次。詳細訊息在 .demo\\tunnel.log。")
    return tunnel, found[0]


def reachable(address):
    try:
        with request.urlopen(request.Request(f"https://{address}/accounts/login/", headers={"User-Agent": "demo-check"}), timeout=10) as response:
            return response.status == 200
    except (error.URLError, OSError):
        return False


def run():
    if not CLOUDFLARED.exists():
        raise SystemExit("找不到 tools\\cloudflared\\cloudflared.exe，請依 README 的「在教室展示」下載。")
    if listening(PORT):
        raise SystemExit(f"連接埠 {PORT} 已被使用，展示網站可能已經開啟。")
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # no sleep while this window is open
    close_together()
    DEMO.mkdir(exist_ok=True)
    os.environ.update(DJANGO_SETTINGS_MODULE="config.demo_settings", DEMO_SECRET_KEY=secrets.token_urlsafe(50), DEMO_PASSWORD=password(), PYTHONUTF8="1")
    print("1/4 啟動 AI 與圖片辨識", flush=True)
    prepare_ai()
    print("2/4 重建虛構的展示資料", flush=True)
    make_samples()
    prepare_database()
    print("3/4 取得對外網址", flush=True)
    tunnel, address = open_tunnel()
    os.environ["DEMO_HOST"] = address
    serve = [sys.executable, "manage.py", "runserver", f"127.0.0.1:{PORT}", "--noreload", "--insecure"]
    site = start(serve, "site.log")
    print("4/4 確認可以從外部開啟", flush=True)
    ready = wait_for(lambda: reachable(address), 90)
    print(f"\n網址：https://{address}/\n本機網址：http://127.0.0.1:{PORT}/（只有這台電腦能開）\n帳號：demo\n密碼：{os.environ['DEMO_PASSWORD']}\n範例檔案：{SAMPLES}\n", flush=True)
    print("可以開始展示。" if ready else "這台電腦還連不到這個網址，請用手機網路開啟確認。")
    print("展示期間請保持視窗開啟；按 Ctrl+C 或關閉視窗就會停止對外開放。", flush=True)
    threading.Thread(target=keep_loaded, daemon=True).start()
    database_up = True
    while tunnel.poll() is None:
        database_up = report_database(database_up)
        if site.poll() is not None:
            print("網站意外停止，正在重新啟動。", flush=True)
            time.sleep(2)
            site = start(serve, "site-restarted.log")
        time.sleep(2)
    print("對外連線已中斷，請重新執行以取得新網址。")


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        print("\n已停止對外開放。")
    except subprocess.CalledProcessError:
        print("\n展示資料沒有準備完成，請看上方訊息。")
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()

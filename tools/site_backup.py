"""Save or bring back the whole website: every account, and the uploaded files.

python tools/site_backup.py backup [FOLDER]
python tools/site_backup.py restore FILE     only into a site without accounts and uploads

PostgreSQL runs in Docker (compose.yaml), so its own programs are used there.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORMAT = "study-platform-site"


class BackupError(Exception):
    pass


def in_database(*command, **options):
    try:
        done = subprocess.run(["docker", "compose", "exec", "-T", "db", *command], cwd=ROOT, stderr=subprocess.PIPE, **options)
    except OSError as exc:
        raise BackupError("找不到 Docker，請先安裝並開啟 Docker Desktop") from exc
    if done.returncode:
        raise BackupError("資料庫指令失敗，請確認資料庫已啟動：" + done.stderr.decode("utf-8", "replace").strip()[-500:])


def dump(settings, target):
    if settings["ENGINE"].endswith("sqlite3"):
        if not Path(settings["NAME"]).is_file():
            raise BackupError("找不到資料庫檔案")
        with closing(sqlite3.connect(settings["NAME"])) as source, closing(sqlite3.connect(target)) as copy:
            source.backup(copy)  # safe while the website is running
    else:
        with target.open("wb") as file:
            in_database("pg_dump", "-U", settings["USER"], "-Fc", settings["NAME"], stdout=file)


def load(settings, source):
    if settings["ENGINE"].endswith("sqlite3"):
        with closing(sqlite3.connect(source)) as copy, closing(sqlite3.connect(settings["NAME"])) as target:
            copy.backup(target)
    else:
        with source.open("rb") as file:
            in_database("pg_restore", "-U", settings["USER"], "-d", settings["NAME"], "--clean", "--if-exists", "--no-owner", "--single-transaction", "--exit-on-error", stdin=file, stdout=subprocess.DEVNULL)


def backup(settings, media, folder):
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"study-{datetime.now():%Y%m%d-%H%M%S}.zip"
    draft = target.with_suffix(".part")
    try:
        with tempfile.TemporaryDirectory() as work, zipfile.ZipFile(draft, "x", zipfile.ZIP_DEFLATED) as archive:
            database = Path(work, "database")
            dump(settings, database)
            archive.writestr("info.json", json.dumps({"format": FORMAT, "version": 1, "engine": settings["ENGINE"].rsplit(".", 1)[1]}))
            archive.write(database, "database")
            for path in sorted(media.rglob("*")) if media.is_dir() else []:
                if path.is_file():
                    archive.write(path, "media/" + path.relative_to(media).as_posix())
        draft.rename(target)
    finally:
        draft.unlink(missing_ok=True)
    return target


def restore(settings, media, source, accounts):
    """accounts is how many accounts the site has now."""
    if accounts:
        raise BackupError(f"目前的網站已有 {accounts} 個帳號。為避免覆蓋資料，只能還原到還沒有帳號的網站")
    if media.is_dir() and any(path.is_file() for path in media.rglob("*")):
        raise BackupError("目前的 media 資料夾已有檔案。為避免覆蓋，請先移到其他位置")
    try:
        with zipfile.ZipFile(source) as archive, tempfile.TemporaryDirectory() as work:
            info = json.loads(archive.read("info.json"))
            if info.get("format") != FORMAT or info.get("version") != 1:
                raise BackupError("這不是本網站的備份檔")
            if info["engine"] != settings["ENGINE"].rsplit(".", 1)[1]:
                raise BackupError(f"備份來自 {info['engine']}，和目前使用的資料庫不同")
            if archive.testzip():
                raise BackupError("備份檔已損壞")
            archive.extractall(work)  # drops ".." and absolute paths
            load(settings, Path(work, "database"))
            if Path(work, "media").is_dir():
                shutil.copytree(Path(work, "media"), media, dirs_exist_ok=True)
    except (OSError, zipfile.BadZipFile, KeyError, ValueError, AttributeError, sqlite3.Error) as exc:
        raise BackupError(f"備份檔無法讀取（{type(exc).__name__}）") from exc


def count_accounts():
    from django.contrib.auth import get_user_model
    from django.db import DatabaseError, connection
    try:
        names = connection.introspection.table_names()
        return get_user_model().objects.count() if "auth_user" in names else 0
    except DatabaseError as exc:
        raise BackupError("無法連接資料庫，請先啟動：docker compose up -d --wait db") from exc
    finally:
        connection.close()


def main(arguments):
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django
    django.setup()
    from django.conf import settings
    from django.core.management import call_command
    database, media = settings.DATABASES["default"], Path(settings.MEDIA_ROOT)
    try:
        if arguments[:1] == ["backup"] and len(arguments) <= 2:
            target = backup(database, media, Path(arguments[1]) if len(arguments) == 2 else ROOT / "backups")
            print(f"已備份到 {target}（{target.stat().st_size / 2**20:.1f} MB）\n檔案包含所有帳號的資料，請妥善保管。")
        elif arguments[:1] == ["restore"] and len(arguments) == 2:
            restore(database, media, Path(arguments[1]), count_accounts())
            call_command("migrate", verbosity=0)  # the backup may come from an older version
            print(f"已還原，共 {count_accounts()} 個帳號。")
        else:
            print(__doc__)
            return 2
    except BackupError as exc:
        print(exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

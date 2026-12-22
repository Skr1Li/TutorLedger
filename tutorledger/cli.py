"""Commands: serve, cron (for the systemd timer), scheduler (for Docker), sync-now."""
from __future__ import annotations

import argparse
import json
import logging
import sys

from .config import load_settings
from .db import connect, init_db


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tutorledger")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="запустити вебсервер")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    c = sub.add_parser("cron", help="автоматичне оновлення таблиць (запускає таймер щовечора)")
    c.add_argument("--any-day", action="store_true", help="не перевіряти, чи сьогодні звітний день")
    sc = sub.add_parser("scheduler", help="для Docker: постійно працює і запускає cron у звітні дні після 22:00")
    sc.add_argument("--every", type=int, default=300, help="як часто дивитися на годинник, секунд")
    d = sub.add_parser("demo", help="локальна перевірка без Google: тестові дані, http://localhost:8000")
    d.add_argument("--port", type=int, default=8000)
    d.add_argument("--reset", action="store_true", help="почати з чистих тестових даних")
    d.add_argument("--teachers", type=int, default=2, help="скільки вигаданих вчителів (разом з двома основними)")
    n = sub.add_parser("sync-now", help="оновити таблицю одного репетитора зараз")
    n.add_argument("email")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Google requests are not logged: they contain calendar addresses and are noise
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.cmd == "demo":
        return run_demo(args.port, args.reset, args.teachers)
    settings = load_settings()
    init_db(settings.db_path)

    if args.cmd == "serve":
        import uvicorn

        from .app import create_app

        # uvicorn's access log would write whole URLs, with Google's sign-in code; the app logs requests itself
        # (app.AccessLog, path without the query string). Which proxy may name the visitor's IP: FORWARDED_ALLOW_IPS
        # (docker-compose.yml); without it uvicorn believes only a proxy on this very machine
        uvicorn.run(create_app(settings), host=args.host, port=args.port, proxy_headers=True, access_log=False,
                    server_header=False)
        return 0

    if args.cmd == "scheduler":
        return run_scheduler(settings, args.every)

    from . import jobs

    conn = connect(settings.db_path)
    try:
        if args.cmd == "cron":
            results = jobs.run_scheduled(conn, settings, ignore_day=args.any_day)
            for r in results:
                logging.info("%s: %s", r["email"], "ok" if r["ok"] else "з помилками")
            if not results:
                logging.info("Сьогодні не звітний день або ще немає 22:00 — нічого не роблю")
            return 0 if all(r["ok"] for r in results) else 1
        if args.cmd == "sync-now":
            user = conn.execute("SELECT id FROM users WHERE email=?", (args.email.lower(),)).fetchone()
            if not user:
                print("Немає такого користувача", file=sys.stderr)
                return 2
            res = jobs.update_sheet(conn, settings, user["id"], trigger="manual")
            print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
            return 0 if res["ok"] else 1
    finally:
        conn.close()
    return 0


def run_scheduler(settings, every: int) -> int:
    """Replaces the systemd timer (Docker has none). The date of the last run is kept in the data folder,
    so after a container restart on the same evening the sheets are not updated twice."""
    import signal
    import threading

    from . import jobs

    from .db import keep_wal

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    keeper = keep_wal(settings.db_path)   # see db.keep_wal: no checkpoint + WAL delete after every job
    marker = settings.data_dir / "last-auto-run"
    logging.info("Планувальник: копія бази щоночі о 00:00; таблиці — 15 числа і в останній день місяця після 22:00")
    while not stop.is_set():
        now = jobs.kyiv_now()
        if jobs.backup_due(settings, now):
            try:
                logging.info("Резервна копія бази: %s", jobs.backup_db(settings, now.date()).name)
            except Exception:
                logging.exception("Резервна копія не вдалася, спробую ще раз за %s с", every)
        last = marker.read_text().strip() if marker.exists() else None
        if jobs.auto_run_due(now, last):
            conn = connect(settings.db_path)
            try:
                results = jobs.run_scheduled(conn, settings, now)
            except Exception:
                logging.exception("Автоматичне оновлення не вдалося, спробую ще раз за %s с", every)
            else:
                marker.write_text(now.date().isoformat())
                for r in results:
                    logging.info("%s: %s", r["email"], "ok" if r["ok"] else "з помилками")
                if not results:
                    logging.info("Немає вчителів з прив'язаною таблицею")
            finally:
                conn.close()
        stop.wait(every)
    keeper.close()
    return 0


def run_demo(port: int, reset: bool, teachers: int = 2) -> int:
    import secrets
    from pathlib import Path

    import uvicorn

    import os

    from . import demo
    from .app import create_app
    from .config import Settings, _night_off
    from .jobs import kyiv_now

    data_dir = Path("data-demo")
    data_dir.mkdir(exist_ok=True)
    if reset:
        for f in data_dir.glob("tutorledger.sqlite3*"):
            f.unlink()
    # a persistent demo key, so encrypted payout details stay readable after a restart
    key_file = data_dir / "secret"
    if not key_file.exists():
        key_file.write_text(secrets.token_urlsafe(32))
    settings = Settings(base_url=f"http://localhost:{port}", google_client_id="", google_client_secret="",
                        secret_key=key_file.read_text().strip(), data_dir=data_dir, demo=True,
                        night_off=_night_off(os.environ.get("NIGHT_OFF", "")))   # to preview the night banner
    init_db(settings.db_path)
    conn = connect(settings.db_path)
    try:
        demo.seed(conn, kyiv_now().date(), settings.secret_key, teachers)
    finally:
        conn.close()
    print(f"\n  Демо: відкрийте http://localhost:{port}  (Ctrl+C — зупинити)\n")
    uvicorn.run(create_app(settings), host="127.0.0.1", port=port, access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())

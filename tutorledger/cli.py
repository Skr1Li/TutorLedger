"""Команди: serve, cron (для таймера systemd), sync-now."""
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
    n = sub.add_parser("sync-now", help="оновити таблицю одного репетитора зараз")
    n.add_argument("email")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = load_settings()
    init_db(settings.db_path)

    if args.cmd == "serve":
        import uvicorn

        from .app import create_app

        uvicorn.run(create_app(settings), host=args.host, port=args.port, proxy_headers=True,
                    forwarded_allow_ips="127.0.0.1", access_log=False)
        return 0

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


if __name__ == "__main__":
    sys.exit(main())

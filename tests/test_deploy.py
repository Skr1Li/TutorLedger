"""The way from the internet to the journal in Docker: docker-compose.yml, Tailscale's serve config, `tutorledger serve`.

These have to agree with each other, and a mismatch shows up only on the server, as 502 on every page. Nothing here
starts a container.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi.testclient import TestClient

from tutorledger import cli
from tutorledger.config import Settings

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = re.sub(r"(?m)(^|\s+)#.*$", "", (ROOT / "docker-compose.yml").read_text(encoding="utf-8"))   # no comments


def service(name: str) -> str:
    """One service's settings from docker-compose.yml (there is no YAML parser among the dependencies)."""
    return re.search(rf"(?ms)^  {name}:\n(.*?)(?=^ {{0,2}}\S|\Z)", COMPOSE).group(1)


def proxy_target() -> str:
    """Where Tailscale sends the visitors, read the way its container reads it: the mounted folder + TS_SERVE_CONFIG."""
    # The folder, not the file: git replaces a changed file, and a container with the file itself mounted keeps the old one
    folder = re.search(r"- \./(\S+):/config:ro", service("tailscale")).group(1)
    name = re.search(r"TS_SERVE_CONFIG: /config/(\S+)", service("tailscale")).group(1)
    (site,) = json.loads((ROOT / folder / name).read_text(encoding="utf-8"))["Web"].values()
    return site["Handlers"]["/"]["Proxy"]


def test_no_container_lives_in_tailscales_network():
    # The app did until 2026-12-22 (network_mode: service:tailscale). A restart of tailscale gave it a new network and
    # left the app in the old, dead one: the journal answered 502 until somebody recreated the app.
    assert "network_mode" not in COMPOSE


def test_tailscale_sends_visitors_to_the_address_the_app_listens_on():
    target = urlsplit(proxy_target())
    command = json.loads(re.search(r"command: (\[.*\])", service("app")).group(1))
    assert command[:2] == ["tutorledger", "serve"]
    assert target.hostname == "app"                             # by name: the address changes when the app is recreated
    assert command[command.index("--port") + 1] == str(target.port)
    assert command[command.index("--host") + 1] == "0.0.0.0"    # 127.0.0.1 would be heard only inside the app itself
    # the update script waits for the journal at the very address Tailscale uses
    assert f"{proxy_target()}/healthz" in (ROOT / "deploy/update.sh").read_text(encoding="utf-8")


def test_visitor_address_is_taken_only_from_tailscale(tmp_path, monkeypatch, caplog):
    settings = Settings(base_url="https://journal.example.com", google_client_id="x", google_client_secret="y",
                        secret_key="test-secret", data_dir=tmp_path)
    started = {}
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", re.search(r"FORWARDED_ALLOW_IPS: (\S+)", service("app")).group(1))
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: started.update(options, app=app))
    assert cli.main(["serve"]) == 0
    server = uvicorn.Config(**started, log_config=None)
    server.load()

    caplog.set_level(logging.INFO, logger="tutorledger.access")
    headers = {"X-Forwarded-For": "203.0.113.7", "X-Forwarded-Proto": "https"}
    for sender in ("172.20.0.5", "198.51.100.9"):               # tailscale's container, then a stranger
        TestClient(server.loaded_app, client=(sender, 40000)).get("/login", headers=headers)
    seen = [r.getMessage().split()[0] for r in caplog.records if r.name == "tutorledger.access"]
    assert seen == ["203.0.113.7", "198.51.100.9"]

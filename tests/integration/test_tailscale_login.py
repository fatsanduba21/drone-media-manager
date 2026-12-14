"""Password-free access is scoped to the Mac's own Tailscale devices."""

import re
from pathlib import Path
from unittest.mock import patch

import test_phase_2d_auth
from fastapi.testclient import TestClient
from pydantic import SecretStr

from drone_media_manager.api.app import create_app
from drone_media_manager.auth.tailscale import owner_devices
from drone_media_manager.config import ServerSettings
from drone_media_manager.db.models.auth import AssetSelection, User, UserSession

auth_app = test_phase_2d_auth.auth_app
MAC = "100.90.0.1"
PC = "100.90.0.2"


def test_owner_only():
    status = {
        "BackendState": "Running",
        "Self": {"UserID": 1, "TailscaleIPs": [MAC]},
        "Peer": {
            "pc": {"UserID": 1, "TailscaleIPs": [PC]},
            "other": {"UserID": 2, "TailscaleIPs": ["100.90.0.3"]},
            "tag": {"UserID": 1, "Tags": ["tag:test"], "TailscaleIPs": ["100.90.0.4"]},
            "expired": {"UserID": 1, "Expired": True, "TailscaleIPs": ["100.90.0.5"]},
        },
    }
    assert owner_devices(status) == ({MAC}, {MAC, PC})


def test_passwordless_gallery(auth_app, tmp_path: Path):
    _, sessions = auth_app
    settings = ServerSettings(
        database_path=tmp_path / "auth.sqlite3",
        omv_root=tmp_path / "omv",
        worker_bootstrap_token=SecretStr("x" * 32),
        tailscale_auto_login=True,
    )
    app = create_app(settings, sessions)
    url = f"https://{MAC}:8000"
    with (
        patch(
            "drone_media_manager.auth.tailscale.read_devices",
            return_value=({MAC}, {MAC, PC}),
        ),
        TestClient(app, base_url=url, client=(PC, 50000)) as client,
    ):
        gallery = client.get("/login")
        assert gallery.url.path == "/gallery" and gallery.status_code == 200
        assert "Sair" not in gallery.text and not client.cookies
        assert client.get("/api/editorial/trips").status_code == 200
        page = client.get("/editorial/")
        csrf = re.search(r'name="dmm-csrf-token" content="([^"]+)"', page.text)[1]
        path = f"/api/catalog/assets/{test_phase_2d_auth.ASSET}/selection"
        payload = {"selected": True}
        assert client.put(path, json=payload).status_code == 403
        headers = {"X-CSRF-Token": csrf, "Origin": url}
        assert client.put(path, json=payload, headers=headers).status_code == 200
        with sessions() as session:
            assert (
                session.query(AssetSelection).one().user_id
                == session.query(User).one().id
            )
            assert session.query(UserSession).count() == 0
            session.add(User(username="second", password_hash="unused"))
            session.commit()
        assert client.get("/gallery").status_code == 503
        settings.tailscale_profile = "editor"
        assert client.get("/gallery").status_code == 200
        for address, base in [
            ("100.90.0.3", url),
            ("192.168.0.1", url),
            (PC, "https://192.168.1.1"),
        ]:
            stranger = TestClient(app, base_url=base, client=(address, 50000))
            assert (
                stranger.get("/gallery", headers={"X-Forwarded-For": PC}).status_code
                == 403
            )
            assert stranger.get("/api/editorial/trips").status_code == 403
        assert client.get(f"http://{MAC}/gallery").status_code == 426
    with patch(
        "drone_media_manager.auth.tailscale.read_devices", side_effect=OSError()
    ):
        failed = TestClient(
            create_app(settings, sessions), base_url=url, client=(PC, 50000)
        )
        assert failed.get("/gallery").status_code == 503

"""Mac storage status, reconnection and pending trips without a live NAS."""

import hashlib
from pathlib import Path
from unittest.mock import patch

import test_editorial_auth
from fastapi.testclient import TestClient

from drone_media_manager.api.omv import OmvConnection
from drone_media_manager.db.models.auth import UserSession
from drone_media_manager.db.models.catalog import ManifestImport

BASE = "/api/editorial/workflow"
remote_editorial = test_editorial_auth.remote_editorial


def test_service_start_triggers_mount_check(remote_editorial):
    client, _, _, _ = remote_editorial
    with patch.object(OmvConnection, "reconnect") as connect, TestClient(client.app):
        connect.assert_called_once_with()


def test_storage_requires_login_and_csrf(remote_editorial, tmp_path: Path):
    client, sessions, _, _ = remote_editorial
    assert client.get(BASE + "/storage").status_code == 401
    assert client.post(BASE + "/reconnect").status_code == 401
    test_editorial_auth.login(client)
    assert client.get(BASE + "/storage").json()["connected"] is False
    assert client.post(BASE + "/reconnect").status_code == 403
    with sessions() as session:
        csrf = session.query(UserSession).one().csrf_token
    headers = {"X-CSRF-Token": csrf}
    with patch.object(OmvConnection, "reconnect") as connect:
        assert (
            client.post(
                BASE + "/reconnect", headers=headers, json={"url": "smb://other/share"}
            ).status_code
            == 409
        )
        connect.assert_not_called()
    assert not (tmp_path / "omv").exists()


def test_storage_detects_new_changed_and_partial(remote_editorial, tmp_path: Path):
    client, sessions, trip_id, _ = remote_editorial
    test_editorial_auth.login(client)
    manifest = tmp_path / "omv" / "viagem" / "MANIFESTO.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(b"{}")

    def status():
        data = client.get(BASE + "/storage").json()
        assert data["connected"]
        return data["pending"], data["trips"][0]["state"]

    assert status() == (1, "new")
    with sessions() as session:
        record = ManifestImport(
            trip_id=trip_id,
            manifest_rel_path="viagem/MANIFESTO.json",
            manifest_sha256=hashlib.sha256(b"{}").hexdigest(),
            schema_version=1,
            status="PARTIAL_AVAILABILITY",
            asset_count=1,
            error_count=1,
        )
        session.add(record)
        session.commit()
        assert status() == (1, "partial")
        record.status = "IMPORTED"
        session.commit()
    assert status() == (0, "imported")
    manifest.write_bytes(b'{"revision":2}')
    assert status() == (1, "updated")


def test_mac_open_only_configured_share():
    from pathlib import PurePosixPath

    root = PurePosixPath("/Volumes/Media SSD/drone-organizado")
    with patch("drone_media_manager.api.omv.sys.platform", "darwin"):
        omv = OmvConnection(root, "nas.example")
        assert not OmvConnection(root, "user:pass@nas.example").url
    with (
        patch.object(omv, "available", side_effect=[False, True]),
        patch.object(Path, "is_mount", return_value=False),
        patch("drone_media_manager.api.omv.subprocess.run") as start,
    ):
        omv.reconnect()
        assert omv.lock.acquire(timeout=3)
        omv.lock.release()
        start.assert_called_once_with(
            ["/usr/bin/open", "-g", "smb://nas.example/Media%20SSD"],
            check=True,
            timeout=10,
            capture_output=True,
        )
    with (
        patch.object(omv, "available", return_value=True),
        patch("drone_media_manager.api.omv.subprocess.run") as start,
    ):
        omv.reconnect()
        assert omv.lock.acquire(timeout=3)
        omv.lock.release()
        start.assert_not_called()

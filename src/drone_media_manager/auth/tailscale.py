"""Direct HTTPS access for devices belonging to the Mac's Tailscale user."""

import ipaddress
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any


def _addresses(node: dict[str, Any]) -> set[str]:
    return {str(ipaddress.ip_address(address)) for address in node["TailscaleIPs"]}


def owner_devices(status: dict[str, Any]) -> tuple[set[str], set[str]]:
    if status["BackendState"] != "Running":
        raise ValueError("Tailscale offline")
    local = status["Self"]
    uid = local["UserID"]
    if not uid or local.get("Tags") or local.get("Expired"):
        raise ValueError("Tailscale user unavailable")
    addresses = _addresses(local)
    allowed = addresses.copy()
    for peer in (status.get("Peer") or {}).values():
        if peer.get("UserID") == uid and not any(
            peer.get(field) for field in ("Tags", "Expired", "AltSharerUserID")
        ):
            allowed.update(_addresses(peer))
    return addresses, allowed


def read_devices() -> tuple[set[str], set[str]]:
    for executable in (
        "/usr/local/bin/tailscale",
        "/opt/homebrew/bin/tailscale",
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    ):
        if Path(executable).is_file():
            result = subprocess.run(
                [executable, "status", "--json"],
                env={**os.environ, "TAILSCALE_BE_CLI": "1"},
                capture_output=True,
                timeout=5,
                check=True,
            )
            return owner_devices(json.loads(result.stdout))
    raise FileNotFoundError("Tailscale CLI")


class DeviceAccess:
    """Use socket addresses only. Never accept a forwarded identity."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.expires = 0.0
        self.devices: tuple[set[str], set[str]] | None = None

    def allows(self, client: str, server: str) -> bool:
        try:
            source = str(ipaddress.ip_address(client))
            destination = str(ipaddress.ip_address(server))
        except ValueError:
            return False
        with self.lock:
            if time.monotonic() >= self.expires:
                try:
                    self.devices = read_devices()
                except (
                    ValueError,
                    KeyError,
                    TypeError,
                    AttributeError,
                    OSError,
                    subprocess.SubprocessError,
                ):
                    self.devices = None
                self.expires = time.monotonic() + (15 if self.devices else 3)
            if self.devices is None:
                raise RuntimeError("Tailscale indisponível")
            local, allowed = self.devices
            return destination in local and source in allowed

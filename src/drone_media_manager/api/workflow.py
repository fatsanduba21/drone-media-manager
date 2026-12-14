"""One foreground operation per server, with progress across page reloads."""

import logging
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from threading import Lock, Thread
from typing import Any, Literal, Protocol

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from drone_media_manager.api.auth import require_browser_identity, require_csrf
from drone_media_manager.api.omv import OmvConnection, pending_manifests
from drone_media_manager.catalog.importer import (
    import_manifest,
    preview_manifest,
    resolve_omv_path,
)
from drone_media_manager.config import ServerSettings
from drone_media_manager.db.models.ingest import Trip
from drone_media_manager.derivatives.service import generate_derivatives
from drone_media_manager.progress import Progress

Report = dict[str, Any]


class OperationHistory(Protocol):
    def begin(self, context: Report) -> int: ...
    def finish(self, run_id: int, status: str, result: Report) -> None: ...


class Operation:
    def __init__(self, history: OperationHistory | None = None) -> None:
        self.history = history
        self.lock = Lock()
        self.state: Report = {"status": "idle"}

    def snapshot(self) -> Report:
        with self.lock:
            return self.state.copy()

    def stage(self, label: str, total: int | None, *, unit: str = "item") -> None:
        with self.lock:
            self.state.update(label=label, total=total, done=0, note="", unit=unit)

    def advance(self, amount: int = 1) -> None:
        with self.lock:
            self.state["done"] += amount

    def note(self, text: str) -> None:
        with self.lock:
            self.state["note"] = text

    def close(self) -> None:
        pass

    def start(self, context: Report, work: Callable[[Progress], Report]) -> Report:
        with self.lock:
            if self.state["status"] == "running":
                raise HTTPException(
                    409, detail={"code": "Já há uma operação em andamento."}
                )
            run_id = self.history.begin(context) if self.history else None
            self.state = {
                "status": "running",
                "context": context,
                "done": 0,
                "run_id": run_id,
            }
            Thread(target=self._run, args=(work,), daemon=False).start()
            return self.state.copy()

    def _run(self, work: Callable[[Progress], Report]) -> None:
        try:
            result = work(self)
            failed = (
                result.get("errors")
                or result.get("failed")
                or result.get("status") in {"ERROR", "CONFLICT", "PARTIAL_AVAILABILITY"}
            )
        except (ValueError, OSError) as exc:
            result = {"errors": [str(exc)]}
            failed = True
        except Exception:
            logging.getLogger(__name__).exception("Workflow failed")
            result = {"errors": ["Falha inesperada. Consulte o registro do servidor."]}
            failed = True
        with self.lock:
            status = "error" if failed else "complete"
            if self.history:
                try:
                    self.history.finish(self.state["run_id"], status, result)
                except Exception:
                    logging.getLogger(__name__).exception(
                        "Failed to save workflow report"
                    )
                    self.state["warning"] = (
                        "Não foi possível salvar o relatório. Confira o resultado antes de repetir a operação."
                    )
            self.state.update(status=status, result=result)


class CatalogAction(BaseModel, extra="forbid"):
    action: Literal["preview", "import", "generate"]
    trip: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=60)


def workflow_router(
    settings: ServerSettings, sessions: Callable[[], Session], omv: OmvConnection
) -> APIRouter:
    router = APIRouter(prefix="/api/editorial/workflow")
    operation = Operation()
    root: Path = omv.root

    @router.post("/reconnect", status_code=202)
    def reconnect(request: Request) -> Report:
        require_csrf(request, request.headers.get("x-csrf-token"))
        if not omv.url:
            raise HTTPException(
                409, detail={"code": "Configure DMM_OMV_SMB_HOST no Mac."}
            )
        omv.reconnect()
        return {"connecting": omv.lock.locked()}

    @router.get("/storage")
    def storage(request: Request) -> Report:
        require_browser_identity(request)
        connected = omv.available()
        trips = []
        message = omv.message if not connected else ""
        if connected:
            try:
                with sessions() as session:
                    trips = pending_manifests(root, session)
            except OSError:
                message = "Falha ao ler os manifestos. Confira as permissões e atualize a lista."
        elif not omv.url:
            message = "Confira a montagem e configure DMM_OMV_SMB_HOST no Mac."
        return {
            "connected": connected,
            "connecting": omv.lock.locked() and not connected,
            "configured": bool(omv.url),
            "message": message,
            "trips": trips,
            "pending": sum(row["state"] != "imported" for row in trips),
        }

    @router.get("/manifests")
    def manifests(request: Request) -> list[str]:
        require_browser_identity(request)
        try:
            return sorted(
                p.name
                for p in root.iterdir()
                if not p.is_symlink()
                and (p / "MANIFESTO.json").is_file()
                and not (p / "MANIFESTO.json").is_symlink()
            )
        except OSError as exc:
            raise HTTPException(
                503, detail={"code": "Verifique a montagem do OMV no Mac."}
            ) from exc

    @router.get("")
    def status(request: Request) -> Report:
        require_browser_identity(request)
        return operation.snapshot()

    @router.post("", status_code=202)
    def start(request: Request, task: CatalogAction) -> Report:
        require_csrf(request, request.headers.get("x-csrf-token"))

        def run(progress: Progress) -> Report:
            if not omv.available():
                raise ValueError("OMV desconectado. Reconecte antes de continuar.")
            with sessions() as session:
                if task.action == "generate":
                    if not session.scalar(
                        select(Trip.id).where(Trip.slug == task.trip)
                    ):
                        raise ValueError("Importe a viagem antes de gerar as prévias.")
                    return asdict(
                        generate_derivatives(
                            session, settings, trip_slug=task.trip, progress=progress
                        )
                    )
                path = resolve_omv_path(root, f"{task.trip}/MANIFESTO.json")
                if path.parent.name != task.trip or path.name != "MANIFESTO.json":
                    raise ValueError("Caminho do manifesto inválido.")
                command = (
                    preview_manifest if task.action == "preview" else import_manifest
                )
                report = asdict(command(session, root, path, progress=progress))
                report["trip_id"] = session.scalar(
                    select(Trip.id).where(Trip.slug == task.trip)
                )
                return report

        return operation.start(task.model_dump(), run)

    return router

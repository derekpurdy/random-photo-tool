from __future__ import annotations

import asyncio
import logging
import os
import threading
from contextlib import asynccontextmanager
from datetime import datetime, time, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Awaitable, Callable

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.database import Database
from app.image_files import (
    ScannedFileChangedError,
    make_preview,
    resolve_scanned_image,
    verify_scanned_image,
)
from app.scanner import (
    SIMILARITY_MINIMUM,
    DuplicateGroup,
    ScannedFile,
    SimilarGroup,
    scan_directory,
)

logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_PHOTO_ROOT = Path("/media/photos")
CONTAINER_LOCAL_PHOTO_ROOT = Path("/data/photos")
SIMILAR_PAGE_SIZE = 10


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _live_file_payload(file: ScannedFile) -> dict[str, Any]:
    return {
        "path": file.path,
        "modified_at": file.modified_at,
        "image_format": file.image_format,
        "width": file.width,
        "height": file.height,
        "size_bytes": file.size_bytes,
        "capture_date": file.capture_date,
        "keywords": list(file.keywords),
        "latitude": file.latitude,
        "longitude": file.longitude,
    }


def _environment_flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_daily_scan_time(value: str) -> time:
    try:
        parsed = datetime.strptime(value, "%H:%M").time()
    except ValueError as error:
        raise ValueError(
            "AUTO_SCAN_TIME must use 24-hour HH:MM format."
        ) from error
    if parsed.strftime("%H:%M") != value:
        raise ValueError("AUTO_SCAN_TIME must use 24-hour HH:MM format.")
    return parsed


class DailyScanSchedule(str, Enum):
    DAILY = "@daily"
    WEEKLY = "@weekly"


def _parse_daily_scan_schedule(value: str) -> DailyScanSchedule:
    try:
        return DailyScanSchedule(value.strip().lower())
    except ValueError as error:
        raise ValueError(
            "AUTO_SCAN_SCHEDULE must be @daily or @weekly."
        ) from error


class ScanAlreadyRunningError(Exception):
    pass


async def _run_daily_scans(
    scan_manager: ScanManager,
    daily_scan_time: time,
    daily_scan_schedule: DailyScanSchedule,
    *,
    now: Callable[[], datetime] = datetime.now,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    while True:
        current_time = now()
        next_scan = datetime.combine(current_time.date(), daily_scan_time)
        if daily_scan_schedule is DailyScanSchedule.WEEKLY:
            days_until_sunday = (6 - current_time.weekday()) % 7
            next_scan += timedelta(days=days_until_sunday)
            if next_scan <= current_time:
                next_scan += timedelta(days=7)
        elif next_scan <= current_time:
            next_scan += timedelta(days=1)
        await sleep(max(0, next_scan.timestamp() - current_time.timestamp()))

        while True:
            try:
                scan_manager.start_scan()
            except ScanAlreadyRunningError:
                logger.info("Daily scan is waiting for the current scan to finish.")
                await sleep(1)
            else:
                logger.info("Started scheduled daily scan.")
                break


def _log_daily_scan_failure(task: asyncio.Task[None]) -> None:
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error(
            "Daily scan scheduler stopped unexpectedly.",
            exc_info=(type(error), error, error.__traceback__),
        )


class ScanManager:
    def __init__(self, photo_root: Path, database: Database) -> None:
        self.photo_root = photo_root
        self.database = database
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._results_lock = threading.Lock()
        self._live_scan_id: int | None = None
        self._live_duplicate_groups: tuple[DuplicateGroup, ...] = ()
        self._live_similar_groups: tuple[SimilarGroup, ...] = ()

    def start_scan(self) -> dict[str, Any]:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise ScanAlreadyRunningError

            scan = self.database.create_scan(_now())
            with self._results_lock:
                self._live_scan_id = scan["id"]
                self._live_duplicate_groups = ()
                self._live_similar_groups = ()
            thread = threading.Thread(
                target=self._run_scan,
                args=(scan["id"],),
                name=f"photo-scan-{scan['id']}",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return scan

    def live_results(
        self,
        scan_id: int,
    ) -> tuple[tuple[DuplicateGroup, ...], tuple[SimilarGroup, ...]] | None:
        with self._results_lock:
            if self._live_scan_id != scan_id:
                return None
            return self._live_duplicate_groups, self._live_similar_groups

    def live_file(self, scan_id: int, relative_path: str) -> ScannedFile | None:
        with self._results_lock:
            if self._live_scan_id != scan_id:
                return None
            files = (
                file
                for group in (
                    *self._live_duplicate_groups,
                    *self._live_similar_groups,
                )
                for file in group.files
            )
            return next(
                (file for file in files if file.path == relative_path),
                None,
            )

    def _update_live_results(
        self,
        scan_id: int,
        duplicate_groups: tuple[DuplicateGroup, ...],
        similar_groups: tuple[SimilarGroup, ...],
    ) -> None:
        with self._results_lock:
            if self._live_scan_id == scan_id:
                self._live_duplicate_groups = duplicate_groups
                self._live_similar_groups = similar_groups

    def _clear_live_results(self, scan_id: int) -> None:
        with self._results_lock:
            if self._live_scan_id == scan_id:
                self._live_scan_id = None
                self._live_duplicate_groups = ()
                self._live_similar_groups = ()

    def run_when_idle(self, action: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise ScanAlreadyRunningError
            return action()

    def _run_scan(self, scan_id: int) -> None:
        try:
            previous_files = self.database.file_catalog(self.photo_root)
            result = scan_directory(
                self.photo_root,
                progress=lambda phase, scanned, hashed, reused, candidates: (
                    self.database.update_progress(
                        scan_id, phase, scanned, hashed, reused, candidates
                    )
                ),
                previous_files=previous_files,
                partial_results=lambda duplicate_groups, similar_groups: (
                    self._update_live_results(
                        scan_id,
                        duplicate_groups,
                        similar_groups,
                    )
                ),
            )
            del previous_files
            self.database.complete_scan(scan_id, result, _now())
            self._clear_live_results(scan_id)
            logger.info(
                "Scan %s completed: %d files, %d hashes, %d cached hashes, "
                "%d duplicate groups, %d similar pairs, %d issues",
                scan_id,
                result.files_scanned,
                result.files_hashed,
                result.files_reused,
                len(result.duplicate_groups),
                len(result.similar_groups),
                len(result.issues),
            )
        except Exception as error:
            logger.exception("Scan %s failed", scan_id)
            self.database.fail_scan(scan_id, _now(), str(error))
            self._clear_live_results(scan_id)


def create_app(
    photo_root: Path | None = None,
    database_path: Path | None = None,
    scan_on_startup: bool | None = None,
) -> FastAPI:
    configured_photo_root = (
        photo_root
        if photo_root is not None
        else Path(os.getenv("PHOTO_ROOT", str(DEFAULT_PHOTO_ROOT)))
    )
    use_container_local_photo_root = (
        configured_photo_root == DEFAULT_PHOTO_ROOT
        and not configured_photo_root.exists()
    )
    if use_container_local_photo_root:
        configured_photo_root = CONTAINER_LOCAL_PHOTO_ROOT

    configured_database_path = database_path or Path(
        os.getenv("DATABASE_PATH", "/config/random-photo-tool.sqlite3")
    )
    startup_scan = (
        scan_on_startup
        if scan_on_startup is not None
        else _environment_flag("SCAN_ON_STARTUP", True)
    )
    auto_scan_enabled = _environment_flag("AUTO_SCAN_ENABLED", False)
    daily_scan_time = _parse_daily_scan_time(
        os.getenv("AUTO_SCAN_TIME", "02:00")
    )
    daily_scan_schedule = _parse_daily_scan_schedule(
        os.getenv("AUTO_SCAN_SCHEDULE", "@daily")
    )

    database = Database(configured_database_path)
    scan_manager = ScanManager(configured_photo_root, database)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        daily_scan_task: asyncio.Task[None] | None = None
        database.initialize()
        if use_container_local_photo_root:
            logger.warning(
                "Photo directory %s is not mounted; using container-local "
                "directory %s",
                DEFAULT_PHOTO_ROOT,
                configured_photo_root,
            )
            configured_photo_root.mkdir(parents=True, exist_ok=True)
        if configured_photo_root.is_dir():
            photo_root_metadata = configured_photo_root.stat()
            if database.update_photo_root_identity(
                str(configured_photo_root.resolve()),
                photo_root_metadata.st_dev,
                photo_root_metadata.st_ino,
            ):
                logger.warning(
                    "Photo root identity changed; cleared saved scans for %s",
                    configured_photo_root,
                )
        database.mark_running_scans_interrupted(_now())
        if startup_scan:
            scan_manager.start_scan()
        if auto_scan_enabled:
            daily_scan_task = asyncio.create_task(
                _run_daily_scans(
                    scan_manager,
                    daily_scan_time,
                    daily_scan_schedule,
                ),
                name="daily-photo-scan",
            )
            daily_scan_task.add_done_callback(_log_daily_scan_failure)
        try:
            yield
        finally:
            if daily_scan_task is not None:
                daily_scan_task.cancel()
                try:
                    await daily_scan_task
                except asyncio.CancelledError:
                    pass

    app = FastAPI(title="Random Photo Tool", lifespan=lifespan)
    app.state.database = database
    app.state.scan_manager = scan_manager
    app.mount(
        "/static",
        StaticFiles(directory=BASE_DIR / "static"),
        name="static",
    )
    templates = Jinja2Templates(directory=BASE_DIR / "templates")

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={},
        )

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/scans/latest")
    async def latest_scan(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return {"scan": database.latest_scan()}

    @app.post("/api/scans", status_code=status.HTTP_202_ACCEPTED)
    async def start_scan() -> dict[str, Any]:
        try:
            scan = scan_manager.start_scan()
        except ScanAlreadyRunningError as error:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A scan is already running.",
            ) from error
        return {"scan": scan}

    @app.get("/api/scans/{scan_id}/duplicates")
    async def duplicate_groups(scan_id: int) -> dict[str, Any]:
        scan = database.latest_scan()
        if scan is None or scan["id"] != scan_id or scan["status"] != "completed":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Scan not found.",
            )
        return {
            "scan_id": scan_id,
            "groups": database.duplicate_groups(scan_id),
        }

    @app.get("/api/scans/{scan_id}/live")
    async def live_results(scan_id: int) -> dict[str, Any]:
        scan = database.latest_scan()
        if scan is None or scan["id"] != scan_id or scan["status"] != "running":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Running scan not found.",
            )
        snapshot = scan_manager.live_results(scan_id)
        duplicate_groups, similar_groups = snapshot or ((), ())
        return {
            "scan_id": scan_id,
            "groups": [
                {
                    "size_bytes": group.size_bytes,
                    "sha256": group.sha256,
                    "files": [_live_file_payload(file) for file in group.files],
                }
                for group in duplicate_groups
            ],
            "similar_groups": [
                {
                    "similarity": group.similarity,
                    "files": [_live_file_payload(file) for file in group.files],
                }
                for group in similar_groups
            ],
        }

    @app.get("/api/scans/{scan_id}/live/files/preview")
    async def live_image_preview(
        scan_id: int,
        path: str = Query(...),
    ) -> Response:
        scan = database.latest_scan()
        if scan is None or scan["id"] != scan_id or scan["status"] != "running":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Running scan not found.",
            )
        file = scan_manager.live_file(scan_id, path)
        if file is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Image is not part of the current live matches.",
            )
        try:
            image_path = resolve_scanned_image(configured_photo_root, file.path)
            verify_scanned_image(
                image_path,
                {
                    "device": file.device,
                    "inode": file.inode,
                    "size_bytes": file.size_bytes,
                    "modified_ns": file.modified_ns,
                    "changed_ns": file.changed_ns,
                },
                verify_hash=False,
            )
            preview = make_preview(image_path)
        except ScannedFileChangedError as error:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(error),
            ) from error
        except OSError as error:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Could not create image preview: {error.strerror or error}",
            ) from error
        return Response(
            content=preview,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/scans/{scan_id}/similar")
    def similar_groups(
        scan_id: int,
        minimum_similarity: float = Query(
            default=SIMILARITY_MINIMUM,
            ge=SIMILARITY_MINIMUM,
            le=100,
        ),
        page: int = Query(default=1, ge=1, le=2_147_483_647),
    ) -> dict[str, Any]:
        scan = database.latest_scan()
        if scan is None or scan["id"] != scan_id or scan["status"] != "completed":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Scan not found.",
            )
        groups, total_groups = database.similar_groups(
            scan_id,
            minimum_similarity,
            limit=SIMILAR_PAGE_SIZE,
            offset=(page - 1) * SIMILAR_PAGE_SIZE,
        )
        return {
            "scan_id": scan_id,
            "minimum_similarity": minimum_similarity,
            "page": page,
            "page_size": SIMILAR_PAGE_SIZE,
            "total_groups": total_groups,
            "total_pages": (total_groups + SIMILAR_PAGE_SIZE - 1)
            // SIMILAR_PAGE_SIZE,
            "groups": groups,
        }

    @app.get("/api/scans/{scan_id}/issues")
    async def scan_issues(scan_id: int) -> dict[str, Any]:
        scan = database.latest_scan()
        if scan is None or scan["id"] != scan_id or scan["status"] != "completed":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Scan not found.",
            )
        return {"scan_id": scan_id, "issues": database.scan_issues(scan_id)}

    @app.get("/api/scans/{scan_id}/files/{file_id}/preview")
    async def image_preview(scan_id: int, file_id: int) -> Response:
        scan = database.latest_scan()
        if scan is None or scan["id"] != scan_id or scan["status"] != "completed":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Scan not found.",
            )
        file_record = database.duplicate_file(scan_id, file_id)
        if file_record is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Duplicate image not found.",
            )
        try:
            path = resolve_scanned_image(configured_photo_root, file_record["path"])
            verify_scanned_image(path, file_record, verify_hash=False)
            preview = make_preview(path)
        except ScannedFileChangedError as error:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(error),
            ) from error
        except OSError as error:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Could not create image preview: {error.strerror or error}",
            ) from error
        return Response(
            content=preview,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, max-age=3600"},
        )

    @app.delete("/api/scans/{scan_id}/files/{file_id}")
    async def delete_duplicate_image(
        scan_id: int,
        file_id: int,
    ) -> dict[str, Any]:
        def delete_file() -> dict[str, Any]:
            scan = database.latest_scan()
            if (
                scan is None
                or scan["id"] != scan_id
                or scan["status"] != "completed"
            ):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Scan not found. Run a new scan before deleting files.",
                )
            file_record = database.duplicate_file(scan_id, file_id)
            if file_record is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="This image is no longer part of a duplicate group.",
                )
            try:
                path = resolve_scanned_image(
                    configured_photo_root,
                    file_record["path"],
                )
                verify_scanned_image(path, file_record)
                path.unlink()
            except ScannedFileChangedError as error:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=str(error),
                ) from error
            except PermissionError as error:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Permission denied while deleting the image: {error}",
                ) from error
            except OSError as error:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Could not delete the image: {error.strerror or error}",
                ) from error

            if not database.mark_duplicate_file_deleted(
                scan_id,
                file_id,
                _now(),
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="The duplicate result changed. Run a new scan.",
                )
            return {
                "deleted": True,
                "path": file_record["path"],
                "scan": database.latest_scan(),
            }

        try:
            return scan_manager.run_when_idle(delete_file)
        except ScanAlreadyRunningError as error:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Wait for the current scan to finish before deleting an image.",
            ) from error

    return app


app = create_app()

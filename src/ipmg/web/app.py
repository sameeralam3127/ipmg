"""FastAPI application powering the IPMG dashboard.

Everything is served locally: the REST API under /api/v1, a WebSocket for
live scan progress, and the bundled frontend (no CDN assets, fully offline).
The API contract (models, errors, versioning) is described in docs/API.md.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import secrets
import tempfile
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Security,
    UploadFile,
    WebSocket,
)
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.websockets import WebSocketDisconnect

from ipmg import __version__
from ipmg.core.diff import DiffOptions
from ipmg.core.engine import HostResult, ScanConfig
from ipmg.core.portscan import decode_ports
from ipmg.core.status import HostStatus
from ipmg.core.wake import WakeError, send_magic_packet
from ipmg.exceptions import FileIOError, HistoryError, ReportError
from ipmg.infrastructure.database import DEFAULT_DB_PATH, Database
from ipmg.infrastructure.file_io import (
    SUPPORTED_INPUT_SUFFIXES,
    load_targets,
    parse_manual_targets,
    render_report,
)
from ipmg.reporting.availability_report import (
    AVAILABILITY_FORMATS,
    AVAILABILITY_MEDIA_TYPES,
    render_availability,
)
from ipmg.reporting.diff_report import DIFF_FORMATS, render_diff
from ipmg.reporting.frames import ReportTable, report_columns, results_table
from ipmg.services.availability_service import MAX_DAYS, AvailabilityService
from ipmg.services.history_service import HistoryService
from ipmg.web.manager import DEFAULT_MAX_SCANS, OVERFLOW, ScanLimitError, ScanManager
from ipmg.web.scheduler import (
    TICK_S,
    ScheduleBusyError,
    Scheduler,
    first_run,
    format_time,
    schedule_source,
)
from ipmg.web.schemas import (
    HOST_STATUSES,
    Asset,
    ErrorResponse,
    HostChangeRow,
    HostHealth,
    HostHistoryRow,
    HostResultRow,
    HostSnmpRow,
    HostSummary,
    HttpCheckRow,
    MaintenanceRequest,
    MaintenanceRow,
    ScanCancelled,
    ScanCreated,
    ScanDiffModel,
    ScanRequest,
    ScanSummary,
    Schedule,
    SchedulePatch,
    ScheduleRequest,
    SlaRequest,
    SlaRow,
    SnmpDeviceRow,
    Stats,
    UploadResult,
    ValidationIssue,
    WakeRequest,
    WakeSent,
    websocket_event_schemas,
)

STATIC_DIR = Path(__file__).parent / "static"

#: Uploaded target files are small by nature; cap them so a single request
#: cannot exhaust memory on the machine running the dashboard.
MAX_UPLOAD_BYTES = 5 * 1024 * 1024

REPORT_MEDIA_TYPES = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv",
    "json": "application/json",
    "md": "text/markdown",
}

DIFF_MEDIA_TYPES = {fmt: REPORT_MEDIA_TYPES[fmt] for fmt in DIFF_FORMATS}

#: Hostnames that count as "this machine" when checking WebSocket origins.
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

#: The dashboard keeps its token in localStorage, so a page that framed it
#: could click Delete or Start scan as the user (clickjacking). The frontend
#: is bundled, with no inline scripts or CDN assets, so 'self' covers it; the
#: CSP is also a second layer behind textContent rendering of values that
#: come from the network, such as PTR hostnames.
_SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
_CSP = (
    "default-src 'self'; connect-src 'self'{websocket}; img-src 'self' data:; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
#: /docs (Swagger UI) and /redoc load their scripts, styles, and fonts from a
#: CDN and start with an inline script, so they get a policy of their own.
_DOCS_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data: https://fastapi.tiangolo.com https://cdn.jsdelivr.net; "
    "worker-src 'self' blob:; connect-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
_DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc"})
#: What a Host header may look like before it is repeated in a policy.
_HOST_HEADER = re.compile(r"[A-Za-z0-9.\-]+(:\d{1,5})?|\[[0-9A-Fa-f:.]+\](:\d{1,5})?")


def _content_security_policy(path: str, host: str) -> str:
    if path in _DOCS_PATHS:
        return _DOCS_CSP
    # CSP3 lets 'self' cover ws:// and wss:// to the same host, but older
    # browsers need the WebSocket origin spelled out.
    websocket = f" ws://{host} wss://{host}" if _HOST_HEADER.fullmatch(host) else ""
    return _CSP.format(websocket=websocket)


AUTH_ERROR = (
    "Missing or invalid access token. Open IPMG Web with the link that "
    "'ipmg web' printed when it started."
)


#: WebSocket subprotocol the server answers with. Browsers cannot set headers
#: on a WebSocket, so the client offers ``ipmg`` plus ``ipmg.token.<token>``.
WS_SUBPROTOCOL = "ipmg"
_WS_AUTH_PREFIX = "ipmg.token."


#: Declares the Bearer scheme in /openapi.json (and the Authorize button in
#: /docs). It never rejects a request itself; :func:`_require_token` does.
_BEARER_SCHEME = HTTPBearer(
    auto_error=False, description="The access token from the link 'ipmg web' prints"
)


def _bearer_token(headers: Mapping[str, str]) -> str | None:
    """The token from an ``Authorization: Bearer`` header.

    Tokens are never read from the URL: query strings end up in access logs,
    proxy logs, and browser history.
    """
    scheme, _, credentials = headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and credentials.strip():
        return credentials.strip()
    return None


def _websocket_token(websocket: WebSocket) -> str | None:
    """A Bearer header (non-browser clients) or the ``ipmg.token.`` subprotocol."""
    token = _bearer_token(websocket.headers)
    if token is not None:
        return token
    for protocol in websocket.scope.get("subprotocols", []):
        if protocol.startswith(_WS_AUTH_PREFIX):
            return protocol[len(_WS_AUTH_PREFIX) :]
    return None


def _token_valid(supplied: str | None, expected: str) -> bool:
    return supplied is not None and secrets.compare_digest(
        supplied.encode("utf-8"), expected.encode("utf-8")
    )


def _require_token(expected: str) -> Callable[[Request], None]:
    """FastAPI dependency that rejects API requests without the access token.

    Every API route requires it, on loopback too: it stops other users on the
    machine, web pages attempting CSRF, and DNS-rebinding attacks from driving
    the scanner, and makes a non-loopback --host safe to use.
    """

    def check(
        request: Request,
        _credentials: HTTPAuthorizationCredentials | None = Security(_BEARER_SCHEME),
    ) -> None:
        if not _token_valid(_bearer_token(request.headers), expected):
            raise HTTPException(
                status_code=401, detail=AUTH_ERROR, headers={"WWW-Authenticate": "Bearer"}
            )

    return check


API_DESCRIPTION = """\
The HTTP API behind the IPMG dashboard. See docs/API.md for a guide.

* **Authentication:** every request needs `Authorization: Bearer <token>`, using
  the token from the link `ipmg web` prints when it starts.
* **Errors:** every 4xx/5xx response has an `ErrorResponse` body.
* **Versioning:** `/api/v1` only changes additively; breaking changes go to `/api/v2`.
* **Live events:** `GET /api/v1/ws` (WebSocket) sends `WebSocketEvent` messages;
  their schemas are under `components.schemas`.
"""

#: Error responses shared by every API route.
_COMMON_ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "Missing or invalid access token"},
    422: {"model": ErrorResponse, "description": "Request failed validation"},
}


_ERROR_DESCRIPTIONS = {
    400: "Invalid request",
    404: "Scan not found",
    409: "Scan is not running",
    413: "Upload too large",
    429: "Too many scans running (--max-scans)",
}


def _errors(*codes: int, **described: str) -> dict[int | str, dict[str, Any]]:
    """OpenAPI error responses; ``e409="..."`` overrides one code's description."""
    descriptions = {**_ERROR_DESCRIPTIONS}
    descriptions.update({int(key[1:]): text for key, text in described.items()})
    return {code: {"model": ErrorResponse, "description": descriptions[code]} for code in codes}


#: Deleting a scan while its worker is still writing would race those writes.
DELETE_RUNNING_ERROR = "Scan is still running. Cancel it first, then delete it."


def _file_response(
    media_types: Mapping[str, str], description: str
) -> dict[int | str, dict[str, Any]]:
    """OpenAPI entry for a 200 response that is a file download."""
    binary = {"schema": {"type": "string", "format": "binary"}}
    return {200: {"description": description, "content": {m: binary for m in media_types.values()}}}


def _parse_scan_targets(request: ScanRequest) -> list[str]:
    try:
        if request.ips:
            return parse_manual_targets("\n".join(request.ips))
        if request.targets:
            return parse_manual_targets(request.targets)
        raise FileIOError("Provide 'targets' text or an 'ips' list.")
    except FileIOError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _results_table(scan: dict[str, Any], rows: list[dict[str, Any]]) -> ReportTable:
    results = [
        HostResult(
            ip=row["ip"],
            status=HostStatus(row["status"]),
            latency=row["latency"],
            hostname=row["hostname"] or "",
            open_ports=decode_ports(row.get("open_ports") or ""),
            method=row.get("method") or "",
            mac=row.get("mac") or "",
            vendor=row.get("vendor") or "",
        )
        for row in rows
    ]
    # The same columns the scan's own report had, from the settings it ran with.
    columns = report_columns(scan.get("config") or {})
    return results_table(results, scan["started_at"], scan["duration_s"], columns)


def _render_report(table: ReportTable, fmt: str) -> bytes:
    # The CLI's own writers, so a download matches the file a scan saves.
    return render_report(table, fmt)


def _parse_upload(filename: str, payload: bytes) -> list[str]:
    suffix = Path(filename).suffix.lower()

    if suffix not in SUPPORTED_INPUT_SUFFIXES:
        raise FileIOError(
            f"Unsupported file type '{suffix or '<none>'}'. Supported: "
            f"{', '.join(sorted(SUPPORTED_INPUT_SUFFIXES))}."
        )

    # Every supported type, JSON included, goes through the CLI loader, so an
    # upload and an --input file are parsed by exactly the same code.
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as handle:
        handle.write(payload)
        temp_path = handle.name
    try:
        return load_targets(temp_path)
    finally:
        Path(temp_path).unlink(missing_ok=True)


def _register_overview_routes(api: APIRouter, database: Database) -> None:
    @api.get("/stats", response_model=Stats, summary="Dashboard overview")
    def stats() -> dict[str, Any]:
        return database.overview()

    @api.get("/assets", response_model=list[Asset], summary="Every host ever scanned")
    def assets() -> list[dict[str, Any]]:
        return database.inventory()

    @api.get("/scans", response_model=list[ScanSummary], summary="Recent scans, newest first")
    def list_scans(
        limit: int = Query(50, description="Maximum scans to return (clamped to 1-500)"),
    ) -> list[dict[str, Any]]:
        return database.list_scans(limit=max(1, min(limit, 500)))


def _register_scan_routes(api: APIRouter, database: Database, manager: ScanManager) -> None:
    @api.post(
        "/scans",
        status_code=201,
        response_model=ScanCreated,
        responses=_errors(400, 429),
        summary="Start a scan",
    )
    def create_scan(request: ScanRequest) -> dict[str, Any]:
        ips = _parse_scan_targets(request)
        config = ScanConfig(**request.scan_settings()).clamped()
        try:
            scan_id = manager.start_scan(ips, config, source=request.source)
        except ScanLimitError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        return {"id": scan_id, "total": len(ips)}

    @api.get(
        "/scans/{scan_id}", response_model=ScanSummary, responses=_errors(404), summary="One scan"
    )
    def get_scan(scan_id: int) -> dict[str, Any]:
        scan = database.get_scan(scan_id)
        if scan is None:
            raise HTTPException(status_code=404, detail="Scan not found")
        return scan

    @api.get(
        "/scans/{scan_id}/results",
        response_model=list[HostResultRow],
        responses=_errors(404),
        summary="Per-host results of a scan",
    )
    def get_results(
        scan_id: int,
        status: str | None = Query(None, description=f"Only hosts in this status: {HOST_STATUSES}"),
        search: str | None = Query(None, description="Substring of the IP or hostname"),
    ) -> list[dict[str, Any]]:
        if database.get_scan(scan_id) is None:
            raise HTTPException(status_code=404, detail="Scan not found")
        return database.get_results(scan_id, status=status, search=search)


def _register_check_routes(api: APIRouter, database: Database) -> None:
    """What a scan checked beyond reachability: HTTP services and SNMP devices."""

    @api.get(
        "/scans/{scan_id}/http",
        response_model=list[HttpCheckRow],
        responses=_errors(404),
        summary="HTTP checks a scan made (ipmg --http-check)",
    )
    def get_http_checks(scan_id: int) -> list[dict[str, Any]]:
        if database.get_scan(scan_id) is None:
            raise HTTPException(status_code=404, detail="Scan not found")
        return database.get_http_checks(scan_id)

    @api.get(
        "/scans/{scan_id}/snmp",
        response_model=list[SnmpDeviceRow],
        responses=_errors(404),
        summary="Devices a scan polled over SNMP (ipmg --snmp), with their interfaces",
    )
    def get_snmp_devices(scan_id: int) -> list[dict[str, Any]]:
        if database.get_scan(scan_id) is None:
            raise HTTPException(status_code=404, detail="Scan not found")
        return database.get_snmp_devices(scan_id)


def _host_address(ip: str) -> str:
    """The canonical form of a path's IP address, or a 400 for anything else."""
    try:
        if "%" in ip:  # a zone id names an interface on one machine, not a host
            raise ValueError(ip)
        return str(ipaddress.ip_address(ip))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Not an IP address: {ip}") from exc


def _register_host_routes(api: APIRouter, database: Database, history: HistoryService) -> None:
    """Everything the history records about one address."""
    limit_query = Query(100, description="Maximum rows to return (clamped to 1-1000)")

    @api.get(
        "/hosts/{ip}",
        response_model=HostSummary,
        responses=_errors(400, 404),
        summary="One host, as the whole history records it",
    )
    def get_host(ip: str) -> dict[str, Any]:
        summary = database.host_summary(_host_address(ip))
        if summary is None:
            raise HTTPException(status_code=404, detail="No scan has recorded this address")
        return summary

    @api.get(
        "/hosts/{ip}/results",
        response_model=list[HostHistoryRow],
        responses=_errors(400),
        summary="A host's result in every scan that recorded it, newest first",
    )
    def get_host_results(ip: str, limit: int = limit_query) -> list[dict[str, Any]]:
        return database.host_results(_host_address(ip), limit=max(1, min(limit, 1000)))

    @api.get(
        "/hosts/{ip}/changes",
        response_model=list[HostChangeRow],
        responses=_errors(400),
        summary="What changed for a host between consecutive scans of the same source",
    )
    def get_host_changes(
        ip: str,
        limit: int = Query(25, description="Scans to compare (clamped to 1-100)"),
    ) -> list[dict[str, Any]]:
        return history.host_changes(_host_address(ip), limit=max(1, min(limit, 100)))

    @api.get(
        "/hosts/{ip}/snmp",
        response_model=list[HostSnmpRow],
        responses=_errors(400),
        summary="A host's SNMP polls (ipmg --snmp), newest first",
    )
    def get_host_snmp(ip: str, limit: int = limit_query) -> list[dict[str, Any]]:
        return database.host_snmp(_host_address(ip), limit=max(1, min(limit, 1000)))


def _register_health_routes(api: APIRouter, availability: AvailabilityService) -> None:
    """Long-term health of a host: availability, latency percentiles, outages, report."""
    days_query = Query(30, description=f"Days to look back (clamped to 1-{MAX_DAYS})")
    source_query = Query(None, description="Only checks made by scans of this source")

    def _health(ip: str, days: int, source: str | None) -> dict[str, Any]:
        health = availability.health(_host_address(ip), days=days, source=source)
        if health is None:
            raise HTTPException(status_code=404, detail="No scan has recorded this address")
        return health

    @api.get(
        "/hosts/{ip}/health",
        response_model=HostHealth,
        responses=_errors(400, 404),
        summary="A host's availability, latency percentiles, outages, and SLA",
    )
    def get_host_health(
        ip: str, days: int = days_query, source: str | None = source_query
    ) -> dict[str, Any]:
        return _health(ip, days, source)

    @api.get(
        "/hosts/{ip}/availability/report",
        response_class=Response,
        responses={
            **_file_response(AVAILABILITY_MEDIA_TYPES, "The availability report as a download"),
            **_errors(400, 404),
        },
        summary="Download a host's availability report",
    )
    def host_availability_report(
        ip: str,
        fmt: str = Query("md", description="One of: " + ", ".join(AVAILABILITY_FORMATS)),
        days: int = days_query,
        source: str | None = source_query,
    ) -> Response:
        if fmt not in AVAILABILITY_MEDIA_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported format: {fmt}. Supported: {', '.join(AVAILABILITY_FORMATS)}.",
            )
        health = _health(ip, days, source)
        name = health["ip"].replace(":", "-")
        return Response(
            content=render_availability(health, fmt).encode("utf-8"),
            media_type=AVAILABILITY_MEDIA_TYPES[fmt],
            headers={
                "Content-Disposition": (
                    f'attachment; filename="ipmg_availability_{name}_{health["window"]["days"]}d.{fmt}"'
                )
            },
        )


def _register_sla_routes(
    api: APIRouter, database: Database, availability: AvailabilityService
) -> None:
    @api.get(
        "/hosts/{ip}/sla",
        response_model=SlaRow,
        responses=_errors(400, 404),
        summary="A host's SLA target",
    )
    def get_host_sla(ip: str) -> dict[str, Any]:
        sla = database.get_sla(_host_address(ip))
        if sla is None:
            raise HTTPException(status_code=404, detail="This host has no SLA target")
        return sla

    @api.put(
        "/hosts/{ip}/sla",
        response_model=SlaRow,
        responses=_errors(400),
        summary="Set a host's SLA target",
    )
    def put_host_sla(ip: str, request: SlaRequest) -> dict[str, Any]:
        try:
            return availability.set_sla(
                _host_address(ip), request.availability_target, request.latency_p95_ms
            )
        except HistoryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @api.delete(
        "/hosts/{ip}/sla",
        status_code=204,
        response_class=Response,
        responses=_errors(400, 404),
        summary="Remove a host's SLA target",
    )
    def delete_host_sla(ip: str) -> Response:
        if not database.delete_sla(_host_address(ip)):
            raise HTTPException(status_code=404, detail="This host has no SLA target")
        return Response(status_code=204)


def _register_maintenance_routes(
    api: APIRouter, database: Database, availability: AvailabilityService
) -> None:
    @api.get(
        "/maintenance",
        response_model=list[MaintenanceRow],
        responses=_errors(400),
        summary="Maintenance windows, soonest first",
    )
    def list_maintenance(
        ip: str | None = Query(
            None, description="Only windows that apply to this host: its own and every-host ones"
        ),
    ) -> list[dict[str, Any]]:
        return database.list_maintenance(ip=_host_address(ip) if ip is not None else None)

    @api.post(
        "/maintenance",
        status_code=201,
        response_model=MaintenanceRow,
        responses=_errors(400),
        summary="Plan a maintenance window",
    )
    def create_maintenance(request: MaintenanceRequest) -> dict[str, Any]:
        ip = _host_address(request.ip) if request.ip is not None else None
        try:
            return availability.add_maintenance(
                ip, request.starts_at, request.ends_at, request.reason
            )
        except HistoryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @api.delete(
        "/maintenance/{window_id}",
        status_code=204,
        response_class=Response,
        responses=_errors(404),
        summary="Delete a maintenance window",
    )
    def delete_maintenance(window_id: int) -> Response:
        if not database.delete_maintenance(window_id):
            raise HTTPException(status_code=404, detail="Maintenance window not found")
        return Response(status_code=204)


def _register_scan_control_routes(api: APIRouter, database: Database, manager: ScanManager) -> None:
    @api.post(
        "/scans/{scan_id}/cancel",
        response_model=ScanCancelled,
        responses=_errors(409),
        summary="Stop a running scan",
    )
    def cancel_scan(scan_id: int) -> dict[str, Any]:
        if not manager.cancel(scan_id):
            raise HTTPException(status_code=409, detail="Scan is not running")
        return {"id": scan_id, "cancelling": True}

    @api.delete(
        "/scans/{scan_id}",
        status_code=204,
        response_class=Response,
        responses=_errors(404, 409, e409="Scan is still running"),
        summary="Delete a scan and its results",
    )
    def delete_scan(scan_id: int) -> Response:
        if manager.is_running(scan_id):
            raise HTTPException(status_code=409, detail=DELETE_RUNNING_ERROR)
        if not database.delete_scan(scan_id):
            raise HTTPException(status_code=404, detail="Scan not found")
        return Response(status_code=204)


def _register_report_routes(api: APIRouter, database: Database) -> None:
    @api.get(
        "/scans/{scan_id}/report",
        response_class=Response,
        responses={
            **_file_response(REPORT_MEDIA_TYPES, "The report as a file download"),
            **_errors(400, 404),
        },
        summary="Download a scan report",
    )
    def download_report(
        scan_id: int,
        fmt: str = Query("csv", description="One of: " + ", ".join(REPORT_MEDIA_TYPES)),
    ) -> Response:
        if fmt not in REPORT_MEDIA_TYPES:
            raise HTTPException(status_code=400, detail=f"Unsupported format: {fmt}")

        scan = database.get_scan(scan_id)
        if scan is None:
            raise HTTPException(status_code=404, detail="Scan not found")

        table = _results_table(scan, database.get_results(scan_id))
        content = _render_report(table, fmt)

        timestamp = str(scan["started_at"]).replace(" ", "_").replace(":", "")
        filename = f"ipmg_scan_{scan_id}_{timestamp}.{fmt}"
        return Response(
            content=content,
            media_type=REPORT_MEDIA_TYPES[fmt],
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )


async def _read_upload(file: UploadFile) -> bytes:
    """Read an upload, refusing anything above :data:`MAX_UPLOAD_BYTES`."""
    chunks: list[bytes] = []
    size = 0
    while True:
        chunk = await file.read(64 * 1024)
        if not chunk:
            break
        size += len(chunk)
        if size > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"File is larger than the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _register_diff_routes(api: APIRouter, history: HistoryService) -> None:
    def _diff(
        scan_id: int,
        baseline: int | None,
        latency_threshold: float,
        latency_pct: float,
    ):
        options = DiffOptions(
            latency_abs_ms=max(latency_threshold, 0.0),
            latency_pct=max(latency_pct, 0.0),
        )
        try:
            if baseline is None:
                return history.compare_with_previous(scan_id, options=options)
            return history.compare(baseline, scan_id, options=options)
        except HistoryError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    baseline_query = Query(
        None, description="Scan to compare against; defaults to the previous comparable scan"
    )
    threshold_query = Query(5.0, description="Minimum latency change to report, in ms")
    pct_query = Query(25.0, description="Minimum latency change to report, in percent")

    @api.get(
        "/scans/{scan_id}/diff",
        response_model=ScanDiffModel,
        responses=_errors(404),
        summary="Compare a scan with a baseline",
    )
    def scan_diff(
        scan_id: int,
        baseline: int | None = baseline_query,
        latency_threshold: float = threshold_query,
        latency_pct: float = pct_query,
    ) -> dict[str, Any]:
        return _diff(scan_id, baseline, latency_threshold, latency_pct).to_dict()

    @api.get(
        "/scans/{scan_id}/diff/report",
        response_class=Response,
        responses={
            **_file_response(DIFF_MEDIA_TYPES, "The change report as a file download"),
            **_errors(400, 404),
        },
        summary="Download a change report",
    )
    def scan_diff_report(
        scan_id: int,
        fmt: str = Query("md", description="One of: " + ", ".join(DIFF_FORMATS)),
        baseline: int | None = baseline_query,
        latency_threshold: float = threshold_query,
        latency_pct: float = pct_query,
    ) -> Response:
        if fmt not in DIFF_MEDIA_TYPES:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported format: {fmt}. Supported: {', '.join(DIFF_FORMATS)}.",
            )

        diff = _diff(scan_id, baseline, latency_threshold, latency_pct)
        try:
            content = render_diff(diff, fmt)
        except ReportError as exc:  # pragma: no cover - guarded by the check above
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        baseline_id = diff.baseline.id if diff.baseline.id is not None else "baseline"
        filename = f"ipmg_changes_{baseline_id}_to_{scan_id}.{fmt}"
        return Response(
            content=content.encode("utf-8"),
            media_type=DIFF_MEDIA_TYPES[fmt],
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )


def _schedule_response(schedule: dict[str, Any]) -> dict[str, Any]:
    return {**schedule, "source": schedule_source(schedule["name"])}


def _require_schedule(database: Database, schedule_id: int) -> dict[str, Any]:
    schedule = database.get_schedule(schedule_id)
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    return schedule


def _create_schedule(database: Database, request: ScheduleRequest) -> int:
    """Check a new schedule and store it, or raise the HTTP error that says why not."""
    name = request.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Give the schedule a name.")
    if (request.interval_minutes is None) == (not request.cron):
        raise HTTPException(
            status_code=400, detail="Give either interval_minutes or cron, and not both."
        )
    if any(other["name"].lower() == name.lower() for other in database.list_schedules()):
        raise HTTPException(status_code=409, detail=f"A schedule named {name!r} already exists.")
    try:
        parse_manual_targets(request.targets)
        first = first_run(request.interval_minutes, request.cron, datetime.now())
    except FileIOError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid cron expression: {exc}") from exc

    return database.create_schedule(
        name=name,
        targets=request.targets,
        config=asdict(ScanConfig(**request.scan_settings()).clamped()),
        interval_minutes=request.interval_minutes,
        cron=" ".join(request.cron.split()) if request.cron else None,
        next_run_at=None if request.paused else format_time(first),
        paused=request.paused,
    )


def _run_schedule_now(scheduler: Scheduler, schedule_id: int) -> dict[str, Any]:
    try:
        return scheduler.run_now(schedule_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Schedule not found") from None
    except ScheduleBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ScanLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except FileIOError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _register_schedule_routes(api: APIRouter, database: Database) -> None:
    @api.get("/schedules", response_model=list[Schedule], summary="Every scheduled scan")
    def list_schedules() -> list[dict[str, Any]]:
        return [_schedule_response(schedule) for schedule in database.list_schedules()]

    @api.post(
        "/schedules",
        status_code=201,
        response_model=Schedule,
        responses=_errors(400, 409, e409="A schedule with that name exists"),
        summary="Create a scheduled scan",
    )
    def create_schedule(request: ScheduleRequest) -> dict[str, Any]:
        schedule_id = _create_schedule(database, request)
        return _schedule_response(_require_schedule(database, schedule_id))

    @api.get(
        "/schedules/{schedule_id}",
        response_model=Schedule,
        responses=_errors(404, e404="Schedule not found"),
        summary="One scheduled scan",
    )
    def get_schedule(schedule_id: int) -> dict[str, Any]:
        return _schedule_response(_require_schedule(database, schedule_id))


def _register_schedule_control_routes(
    api: APIRouter, database: Database, scheduler: Scheduler
) -> None:
    @api.patch(
        "/schedules/{schedule_id}",
        response_model=Schedule,
        responses=_errors(404, e404="Schedule not found"),
        summary="Pause or resume a scheduled scan",
    )
    def update_schedule(schedule_id: int, patch: SchedulePatch) -> dict[str, Any]:
        schedule = _require_schedule(database, schedule_id)
        if patch.paused is not None and patch.paused != schedule["paused"]:
            upcoming = None
            if not patch.paused:
                when = first_run(schedule["interval_minutes"], schedule["cron"], datetime.now())
                upcoming = format_time(when)
            database.set_schedule_paused(schedule_id, patch.paused, upcoming)
        return _schedule_response(_require_schedule(database, schedule_id))

    @api.delete(
        "/schedules/{schedule_id}",
        status_code=204,
        response_class=Response,
        responses=_errors(404, e404="Schedule not found"),
        summary="Delete a scheduled scan (its scans stay in the history)",
    )
    def delete_schedule(schedule_id: int) -> Response:
        if not database.delete_schedule(schedule_id):
            raise HTTPException(status_code=404, detail="Schedule not found")
        return Response(status_code=204)

    @api.post(
        "/schedules/{schedule_id}/run",
        status_code=201,
        response_model=ScanCreated,
        responses=_errors(
            400, 404, 409, 429, e404="Schedule not found", e409="Its previous run is still going"
        ),
        summary="Run a scheduled scan now",
    )
    def run_schedule(schedule_id: int) -> dict[str, Any]:
        return _run_schedule_now(scheduler, schedule_id)


def _register_wake_route(api: APIRouter) -> None:
    @api.post(
        "/wake",
        response_model=WakeSent,
        responses=_errors(400),
        summary="Send a Wake-on-LAN magic packet",
    )
    def wake(request: WakeRequest) -> dict[str, Any]:
        try:
            mac = send_magic_packet(request.mac, broadcast=request.broadcast, port=request.port)
        except WakeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"mac": mac, "broadcast": request.broadcast, "port": request.port}


def _register_upload_route(api: APIRouter) -> None:
    @api.post(
        "/upload",
        response_model=UploadResult,
        responses=_errors(400, 413),
        summary="Parse targets from a file",
    )
    async def upload_targets(file: UploadFile) -> dict[str, Any]:
        payload = await _read_upload(file)
        try:
            targets = _parse_upload(file.filename or "", payload)
        except FileIOError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            # Corrupt uploads raise parser-specific errors (BadZipFile,
            # ParserError, ...); every one of them is a client error, not a 500.
            raise HTTPException(status_code=400, detail=f"Could not parse file: {exc}") from exc

        return {"filename": file.filename, "count": len(targets), "targets": targets}


def _origin_allowed(websocket: WebSocket) -> bool:
    """Reject cross-site WebSocket connections.

    Browsers do not apply the same-origin policy to WebSockets, so without
    this check any web page could connect to the local dashboard and read
    live scan results. Non-browser clients (no Origin header) are allowed.
    """
    origin = websocket.headers.get("origin")
    if origin is None:
        return True
    try:
        origin_host = urlsplit(origin).hostname
    except ValueError:
        return False
    server_host = websocket.url.hostname
    if origin_host == server_host:
        return True
    return origin_host in _LOOPBACK_HOSTS and server_host in _LOOPBACK_HOSTS


def _register_websocket(app: FastAPI, manager: ScanManager, token: str) -> None:
    @app.websocket("/api/v1/ws")
    async def websocket_events(websocket: WebSocket) -> None:
        if not _origin_allowed(websocket) or not _token_valid(_websocket_token(websocket), token):
            await websocket.close(code=1008)
            return

        offered = websocket.scope.get("subprotocols", [])
        await websocket.accept(subprotocol=WS_SUBPROTOCOL if WS_SUBPROTOCOL in offered else None)
        queue = manager.subscribe()

        async def forward_events() -> None:
            while True:
                event = await queue.get()
                if event is OVERFLOW:
                    # 1013 "try again later": the client fell too far behind.
                    await websocket.close(code=1013)
                    return
                await websocket.send_json(event)

        forward_task = asyncio.create_task(forward_events())
        try:
            # Detect client disconnects promptly; the dashboard never sends
            # messages, so this loop only ends when the socket closes.
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            forward_task.cancel()
            manager.unsubscribe(queue)


def _install_security_headers(app: FastAPI) -> None:
    """Send the security headers on every HTTP response: API, pages, and assets."""

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in _SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        response.headers.setdefault(
            "Content-Security-Policy",
            _content_security_policy(request.url.path, request.headers.get("host", "")),
        )
        return response


def _register_error_handlers(app: FastAPI) -> None:
    """Give every error the one :class:`ErrorResponse` shape."""

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, exc: StarletteHTTPException) -> Response:
        body = ErrorResponse(detail=str(exc.detail))
        return JSONResponse(
            body.model_dump(exclude_none=True),
            status_code=exc.status_code,
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError) -> Response:
        issues = [
            ValidationIssue(
                loc=list(error.get("loc", ())),
                msg=error.get("msg", ""),
                type=error.get("type", ""),
            )
            for error in exc.errors()
        ]
        summary = "Invalid request"
        if issues:
            where = ".".join(str(part) for part in issues[0].loc)
            summary = f"Invalid request: {where}: {issues[0].msg}"
        body = ErrorResponse(detail=summary, errors=issues)
        return JSONResponse(body.model_dump(), status_code=422)


def _install_openapi(app: FastAPI) -> None:
    """Add the WebSocket event schemas, which FastAPI cannot infer, to ``/openapi.json``."""

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            schema = get_openapi(
                title=app.title,
                version=app.version,
                description=app.description,
                routes=app.routes,
            )
            components = schema.setdefault("components", {}).setdefault("schemas", {})
            components.update(websocket_event_schemas("#/components/schemas/{model}"))
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]


def _register_metrics_route(app: FastAPI, database: Database, token: str, max_sources: int) -> None:
    # Outside /api/v1 because /metrics is where Prometheus looks, but behind
    # the same token: a scrape config sends it as a Bearer credential.
    # Imported here: the renderer is only needed when --metrics turns it on.
    from ipmg.reporting.metrics import CONTENT_TYPE as METRICS_CONTENT_TYPE, render_metrics

    @app.get(
        "/metrics",
        dependencies=[Depends(_require_token(token))],
        include_in_schema=False,
    )
    def metrics() -> Response:
        return Response(render_metrics(database, max_sources), media_type=METRICS_CONTENT_TYPE)


def create_app(
    db: Database | None = None,
    token: str | None = None,
    metrics_sources: int | None = None,
    max_scans: int = DEFAULT_MAX_SCANS,
    schedule_tick_s: float = TICK_S,
) -> FastAPI:
    """Build the app. ``token`` guards every API route; a random one is made if omitted.

    ``metrics_sources`` turns on ``/metrics`` for that many of the most
    recently scanned sources; left as None, the endpoint does not exist.
    ``max_scans`` caps how many scans run at once; one more is refused with 429.
    """
    database = db if db is not None else Database(DEFAULT_DB_PATH)
    token = token or secrets.token_urlsafe(32)
    manager = ScanManager(database, max_scans=max_scans)
    history = HistoryService(database)
    availability = AvailabilityService(database)
    scheduler = Scheduler(database, manager, tick_s=schedule_tick_s)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        manager.attach_loop(asyncio.get_running_loop())
        manager.recover()
        scheduler.start()
        yield
        # Off the event loop: waiting for the threads blocks.
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, scheduler.stop)
        await loop.run_in_executor(None, manager.shutdown)

    app = FastAPI(
        title="IPMG Web", version=__version__, description=API_DESCRIPTION, lifespan=lifespan
    )
    app.state.db = database
    app.state.manager = manager
    app.state.history = history
    app.state.scheduler = scheduler
    app.state.token = token

    api = APIRouter(
        prefix="/api/v1",
        dependencies=[Depends(_require_token(token))],
        responses=_COMMON_ERRORS,
    )
    _register_overview_routes(api, database)
    _register_scan_routes(api, database, manager)
    _register_check_routes(api, database)
    _register_host_routes(api, database, history)
    _register_health_routes(api, availability)
    _register_sla_routes(api, database, availability)
    _register_maintenance_routes(api, database, availability)
    _register_scan_control_routes(api, database, manager)
    _register_schedule_routes(api, database)
    _register_schedule_control_routes(api, database, scheduler)
    _register_report_routes(api, database)
    _register_diff_routes(api, history)
    _register_upload_route(api)
    _register_wake_route(api)
    app.include_router(api)

    _register_websocket(app, manager, token)
    if metrics_sources is not None:
        _register_metrics_route(app, database, token, metrics_sources)
    _register_error_handlers(app)
    _install_security_headers(app)
    _install_openapi(app)

    if STATIC_DIR.is_dir():
        app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")

    return app

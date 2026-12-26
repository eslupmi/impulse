import asyncio
import json
from datetime import UTC, datetime
from hashlib import sha256
from urllib.parse import urlsplit

from fastapi import (
    APIRouter,
    FastAPI,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates

from app.api.models import (
    FREEZE_OPTIONS,
    AlertFreezeRequest,
    AssignmentRequest,
    FreezeRequest,
)
from app.api.router import create_api_router
from app.config.config import get_config, reload_config
from app.edition import EDITION
from app.im.chain.ui_chains_store import InvalidShiftSteps, ui_chains_store
from app.logging import logger
from app.maintenance.store import get_maintenance_store
from app.metrics import generate_metrics_response
from app.middleware import (
    STANDBY_MODE_MESSAGE,
    is_standby_mode,
    service_unavailable_response,
)
from app.resources import resource_directory
from app.ui.static import UIStaticFiles, VersionedStaticFiles
from app.ui.table_config import get_all_ui_config
from app.ui.websocket import incident_ws
from messenger_api import InteractionRequest

_MSG_INCIDENT_NOT_FOUND = "Incident not found"
_MSG_INCIDENT_FROZEN = "Incident is frozen"
_MSG_ALERT_NOT_FOUND = "Alert not found"
_MSG_ALERT_NOT_FROZEN = "Alert is not frozen"
_MSG_UNIQ_ID_REQUIRED = "uniq_id is required"
_MSG_AUTHENTICATION_REQUIRED = "Authentication required"
_MSG_ID_REQUIRED = "id is required"


def _websocket_origin_allowed(websocket: WebSocket) -> bool:
    origin = websocket.headers.get("origin")
    if origin is None:
        return True

    try:
        origin_url = urlsplit(origin)
    except ValueError:
        return False

    default_port = {"http": ":80", "https": ":443"}.get(origin_url.scheme)
    if default_port is None or origin_url.hostname is None:
        return False

    host = websocket.headers.get("x-forwarded-host") or websocket.headers.get("host", "")
    return origin_url.netloc.lower().removesuffix(default_port) == host.strip().lower().removesuffix(default_port)


async def _maintenance_save_side_effects(app, existing, saved, deleted):
    if is_standby_mode(app.state):
        return
    await app.state.maintenance_manager.apply_save_side_effects(existing, saved, deleted)

async def _send_saved_event(websocket, event, success, detail=None, data=None):
    message = {"event": event, "success": success}
    if detail is not None:
        message["detail"] = detail
    if data is not None:
        message["data"] = data
    await websocket.send_text(json.dumps(message))


def create_router(http_prefix: str, fastapi_app: FastAPI | None = None, auth_manager=None) -> APIRouter:
    router = APIRouter(prefix=http_prefix)

    @router.get("/livez")
    def get_live(request: Request):
        return Response(
            status_code=200,
            content="OK",
            media_type="text/plain"
        )

    @router.get("/readyz")
    def get_ready(request: Request):
        if not hasattr(request.app, 'state'):
            return service_unavailable_response("Service Unavailable - Initializing")

        if is_standby_mode(request.app.state):
            return service_unavailable_response(STANDBY_MODE_MESSAGE)

        if not hasattr(request.app.state, 'queue') or not hasattr(request.app.state, 'queue_manager'):
            return service_unavailable_response("Service Unavailable - Initializing")

        return Response(
            status_code=200,
            content="OK",
            media_type="text/plain"
        )

    @router.get("/metrics")
    async def get_metrics(request: Request):
        queue = request.app.state.queue
        return await generate_metrics_response(queue)

    static_version = None
    if fastapi_app:
        static_directory = resource_directory("static")
        edition_static = resource_directory(f"{EDITION}/static")
        if not (edition_static / "js/chain_conditions.js").is_file():
            raise RuntimeError(f"Missing static assets for the {EDITION} edition")
        static_files = VersionedStaticFiles(directory=static_directory)
        edition_files = VersionedStaticFiles(directory=edition_static)
        static_version = sha256((static_files.version + edition_files.version).encode()).hexdigest()
        static_base = f"{http_prefix}/static/{static_version}"
        fastapi_app.mount(f"{static_base}/edition", edition_files, name="versioned_edition_static")
        fastapi_app.mount(static_base, static_files, name="versioned_static")
        fastapi_app.mount(f"{http_prefix}/static/edition", UIStaticFiles(directory=edition_static), name="edition-static")
        fastapi_app.mount(f"{http_prefix}/static", UIStaticFiles(directory=static_directory), name="static")
        ui_templates = Jinja2Templates(directory=static_directory)

        @router.get("/", response_class=HTMLResponse, responses={405: {"description": "UI is disabled"}})
        async def get_index(request: Request):
            if not get_config().ui_config:
                raise HTTPException(status_code=405, headers={"Allow": "POST"})
            return ui_templates.TemplateResponse("index.html", {
                "request": request,
                "static_base": static_base,
                "static_version": static_version,
            }, headers={"Cache-Control": "no-cache"})

    @router.get("/queue")
    async def get_queue(request: Request):
        return await request.app.state.queue.serialize()

    @router.post("/")
    async def post_alert(request: Request):
        try:
            alert_state = await request.json()
            logger.debug("Alert received", extra={'payload': alert_state})
            await request.app.state.queue.put_first(datetime.now(UTC), 'alert', None, None, alert_state)
            return alert_state
        except Exception as e:  # noqa: BLE001
            logger.error("Alert processing error", extra={'error': str(e)})
            raise HTTPException(status_code=400, detail=str(e))

    @router.post("/app", responses={400: {"description": "Invalid payload"}})
    @router.put("/app", responses={400: {"description": "Invalid payload"}})
    async def handle_app_buttons(request: Request):
        try:
            payload = InteractionRequest(request.method, tuple(request.headers.items()),
                                         tuple(request.query_params.multi_items()), await request.body())

            return await request.app.state.messenger.buttons_handler(
                payload,
                request.app.state.incidents,
                request.app.state.queue,
            )
        except (json.JSONDecodeError, KeyError) as e:
            logger.error("App buttons error", extra={'error': str(e)})
            raise HTTPException(status_code=400, detail=str(e))

    @router.get("/incidents")
    async def get_incidents(request: Request):
        return request.app.state.incidents.serialize()

    @router.get("/ui_config")
    async def get_ui_config():
        return get_all_ui_config()

    def _get_assignable_users(messenger):
        return messenger.users.get_assignable_users()

    def _get_acting_user(request: Request):
        if not auth_manager:
            return {}
        session_id = request.cookies.get(auth_manager.session_cookie_name)
        auth_result = auth_manager.get_current_user(session_id=session_id)
        if not auth_result["authenticated"]:
            raise HTTPException(status_code=401, detail=_MSG_AUTHENTICATION_REQUIRED)
        return auth_result["user"]

    def _get_acting_user_from_websocket(websocket: WebSocket):
        if not auth_manager:
            return None
        session_id = websocket.cookies.get(auth_manager.session_cookie_name)
        auth_result = auth_manager.get_current_user(session_id=session_id)
        if not auth_result["authenticated"]:
            return None
        return auth_result["user"]

    @router.get("/chains_config", responses={
        401: {"description": _MSG_AUTHENTICATION_REQUIRED},
    })
    async def get_chains_config(request: Request):
        config = get_config()
        app = config.app
        runtime_messenger = request.app.state.messenger
        configured_messenger = config.messenger
        runtime_chains = runtime_messenger.chains
        configured_chains = configured_messenger.chains
        ui_chains = [n for n, c in configured_chains.items() if isinstance(c, dict) and c.get("type") == "ui"]
        assignable_users = _get_assignable_users(runtime_messenger)
        acting_user = _get_acting_user(request)
        return {
            "users": [user["config_name"] for user in assignable_users if user.get("config_name")],
            "user_groups": list(runtime_messenger.user_groups.keys()),
            "groups": list(runtime_messenger.groups.keys()),
            "chains": list(runtime_chains.keys()),
            "webhooks": list(app.webhooks.keys()),
            "week_start": app.general.week_start,
            "timezone": app.general.timezone,
            "messenger_type": runtime_messenger.type,
            "user_timezone": acting_user.get("timezone"),
            "ui_chains": ui_chains,
        }

    @router.get("/assignment_users")
    async def get_assignment_users(request: Request):
        return request.app.state.messenger.users.serialize()

    def _log_ui_action(action_name, incident, acting_user, **extra):
        log_extra = {"uniq_id": incident.uniq_id, "acting_user_id": acting_user.get("id") or "unknown"}
        log_extra.update(extra)
        logger.info(f"UI {action_name}", extra=log_extra)

    def _get_incident(request: Request, uniq_id):
        incident = request.app.state.incidents.get_by_uniq_id(uniq_id)
        if incident is None:
            raise HTTPException(status_code=404, detail=_MSG_INCIDENT_NOT_FOUND)
        return incident

    async def _unassign(request, uniq_id, acting_user):
        incident = _get_incident(request, uniq_id)
        if incident.is_frozen:
            raise HTTPException(status_code=409, detail=_MSG_INCIDENT_FROZEN)
        _log_ui_action("unassignment", incident, acting_user)
        unassigned = await request.app.state.messenger.handle_ui_unassign(incident, ui_user=acting_user)
        return {"success": unassigned}

    async def _assign(request, uniq_id, user_id, acting_user):
        if user_id == "":
            return await _unassign(request, uniq_id, acting_user)

        incident = _get_incident(request, uniq_id)
        if incident.is_frozen:
            raise HTTPException(status_code=409, detail=_MSG_INCIDENT_FROZEN)
        messenger = request.app.state.messenger
        queue = request.app.state.queue

        _log_ui_action("assignment", incident, acting_user, target_user_id=user_id)
        assigned = await messenger.handle_ui_assignment(incident, user_id, queue, ui_user=acting_user)
        if not assigned and str(incident.assigned_user_id) != str(user_id):
            raise HTTPException(status_code=502, detail="Could not resolve the assignment user")
        return {"success": assigned}

    @router.post("/assign", responses={
        400: {"description": "Missing uniq_id or user_id"},
        401: {"description": _MSG_AUTHENTICATION_REQUIRED},
        404: {"description": _MSG_INCIDENT_NOT_FOUND},
        409: {"description": _MSG_INCIDENT_FROZEN},
        502: {"description": "Could not resolve the assignment user"},
    })
    async def post_assign(request: Request):
        acting_user = _get_acting_user(request)

        body = await request.json()
        uniq_id = body.get("uniq_id")
        user_id = body.get("user_id")
        if not uniq_id:
            raise HTTPException(status_code=400, detail="uniq_id is required")
        if user_id is None:
            raise HTTPException(status_code=400, detail="user_id is required")

        return await _assign(request, uniq_id, user_id, acting_user)

    @router.post("/api/incidents/{uniq_id}/assign", responses={
        401: {"description": _MSG_AUTHENTICATION_REQUIRED},
        404: {"description": _MSG_INCIDENT_NOT_FOUND},
        409: {"description": _MSG_INCIDENT_FROZEN},
        502: {"description": "Could not resolve the assignment user"},
    })
    async def assign_incident(request: Request, uniq_id: str, body: AssignmentRequest):
        return await _assign(request, uniq_id, body.user_id, _get_acting_user(request))

    @router.post("/api/incidents/{uniq_id}/unassign", responses={
        401: {"description": _MSG_AUTHENTICATION_REQUIRED},
        404: {"description": _MSG_INCIDENT_NOT_FOUND},
        409: {"description": _MSG_INCIDENT_FROZEN},
    })
    async def unassign_incident(request: Request, uniq_id: str):
        return await _unassign(request, uniq_id, _get_acting_user(request))

    async def _create_task(request, uniq_id, acting_user):
        incident = _get_incident(request, uniq_id)
        if incident.is_frozen:
            raise HTTPException(status_code=409, detail=_MSG_INCIDENT_FROZEN)
        if incident.task_link or incident.task_creation_in_progress:
            raise HTTPException(status_code=409, detail="Task already exists or creation in progress")

        _log_ui_action("task", incident, acting_user)
        result = await request.app.state.messenger.handle_task_button(
            incident, request.app.state.queue, acting_user.get("id")
        )
        if not result.get("success"):
            raise HTTPException(status_code=502, detail=result.get("message") or "Could not create the task")
        return {"success": True, "result": result}

    @router.post("/task", responses={
        400: {"description": _MSG_UNIQ_ID_REQUIRED},
        401: {"description": _MSG_AUTHENTICATION_REQUIRED},
        404: {"description": _MSG_INCIDENT_NOT_FOUND},
        409: {"description": "Task already exists, creation in progress or incident is frozen"},
        502: {"description": "Could not create the task"},
    })
    async def post_task(request: Request):
        acting_user = _get_acting_user(request)

        body = await request.json()
        uniq_id = body.get("uniq_id")
        if not uniq_id:
            raise HTTPException(status_code=400, detail=_MSG_UNIQ_ID_REQUIRED)
        return await _create_task(request, uniq_id, acting_user)

    @router.post("/api/incidents/{uniq_id}/task", responses={
        401: {"description": _MSG_AUTHENTICATION_REQUIRED},
        404: {"description": _MSG_INCIDENT_NOT_FOUND},
        409: {"description": "Task already exists, creation in progress or incident is frozen"},
        502: {"description": "Could not create the task"},
    })
    async def create_incident_task(request: Request, uniq_id: str):
        return await _create_task(request, uniq_id, _get_acting_user(request))

    async def _freeze(request, uniq_id, freeze_option, acting_user):
        incident = _get_incident(request, uniq_id)
        if incident.is_frozen:
            raise HTTPException(status_code=409, detail="Incident is already frozen")

        _log_ui_action("freeze", incident, acting_user, freeze_option=freeze_option)
        frozen = await request.app.state.messenger.handle_ui_freeze(
            incident, freeze_option, str(acting_user.get("id", "")), request.app.state.queue,
            user_timezone=acting_user.get("timezone"), ui_user=acting_user,
        )
        if not frozen:
            raise HTTPException(status_code=502, detail="Could not freeze the incident")
        return {"success": True}

    @router.post("/freeze", responses={
        400: {"description": "Missing uniq_id or freeze_option"},
        401: {"description": _MSG_AUTHENTICATION_REQUIRED},
        404: {"description": _MSG_INCIDENT_NOT_FOUND},
        409: {"description": "Incident already frozen"},
        502: {"description": "Could not freeze the incident"},
    })
    async def post_freeze(request: Request):
        acting_user = _get_acting_user(request)

        body = await request.json()
        uniq_id = body.get("uniq_id")
        freeze_option = body.get("freeze_option")
        if not uniq_id or not freeze_option:
            raise HTTPException(status_code=400, detail="uniq_id and freeze_option are required")

        if freeze_option not in FREEZE_OPTIONS:
            raise HTTPException(status_code=400, detail=f"freeze_option must be one of {FREEZE_OPTIONS}")

        return await _freeze(request, uniq_id, freeze_option, acting_user)

    @router.post("/api/incidents/{uniq_id}/freeze", responses={
        401: {"description": _MSG_AUTHENTICATION_REQUIRED},
        404: {"description": _MSG_INCIDENT_NOT_FOUND},
        409: {"description": "Incident already frozen"},
        502: {"description": "Could not freeze the incident"},
    })
    async def freeze_incident(request: Request, uniq_id: str, body: FreezeRequest):
        return await _freeze(request, uniq_id, body.until, _get_acting_user(request))

    async def _unfreeze(request, uniq_id, acting_user):
        incident = _get_incident(request, uniq_id)
        if not incident.can_manual_unfreeze():
            raise HTTPException(status_code=409, detail="Cannot unfreeze: not a manual freeze")

        _log_ui_action("unfreeze", incident, acting_user)
        await request.app.state.messenger.handle_ui_unfreeze(incident, request.app.state.queue, acting_user.get("id"))
        return {"success": True}

    @router.post("/unfreeze", responses={
        400: {"description": _MSG_UNIQ_ID_REQUIRED},
        401: {"description": _MSG_AUTHENTICATION_REQUIRED},
        404: {"description": _MSG_INCIDENT_NOT_FOUND},
        409: {"description": "Incident not manually frozen"},
    })
    async def post_unfreeze(request: Request):
        acting_user = _get_acting_user(request)

        body = await request.json()
        uniq_id = body.get("uniq_id")
        if not uniq_id:
            raise HTTPException(status_code=400, detail=_MSG_UNIQ_ID_REQUIRED)
        return await _unfreeze(request, uniq_id, acting_user)

    @router.post("/api/incidents/{uniq_id}/unfreeze", responses={
        401: {"description": _MSG_AUTHENTICATION_REQUIRED},
        404: {"description": _MSG_INCIDENT_NOT_FOUND},
        409: {"description": "Incident not manually frozen"},
    })
    async def unfreeze_incident(request: Request, uniq_id: str):
        return await _unfreeze(request, uniq_id, _get_acting_user(request))

    def _get_alert_freeze_handler(request: Request):
        return request.app.state.queue_manager.alert_freeze_handler

    async def _freeze_alert(request, uniq_id, fingerprint, freeze_option, acting_user):
        incident = _get_incident(request, uniq_id)
        if incident.get_alert(fingerprint) is None:
            raise HTTPException(status_code=404, detail=_MSG_ALERT_NOT_FOUND)
        if incident.status not in incident.ALERT_FREEZE_STATUSES:
            raise HTTPException(status_code=409, detail="Cannot freeze an alert of a closed incident")
        if incident.get_frozen_alert(fingerprint) is not None:
            raise HTTPException(status_code=409, detail="Alert is already frozen")

        _log_ui_action("alert freeze", incident, acting_user, fingerprint=fingerprint, freeze_option=freeze_option)
        until = request.app.state.messenger.resolve_freeze_time(freeze_option, acting_user.get("timezone"))
        frozen_by = acting_user.get("full_name") or acting_user.get("username") or ""
        await _get_alert_freeze_handler(request).freeze(incident, fingerprint, until, frozen_by)
        return {"success": True}

    async def _unfreeze_alert(request, uniq_id, fingerprint, acting_user):
        incident = _get_incident(request, uniq_id)
        if incident.get_frozen_alert(fingerprint) is None:
            raise HTTPException(status_code=409, detail=_MSG_ALERT_NOT_FROZEN)

        _log_ui_action("alert unfreeze", incident, acting_user, fingerprint=fingerprint)
        await _get_alert_freeze_handler(request).unfreeze(incident, fingerprint)
        return {"success": True}

    @router.post("/api/incidents/{uniq_id}/alerts/{fingerprint}/freeze", responses={
        401: {"description": _MSG_AUTHENTICATION_REQUIRED},
        404: {"description": "Incident or alert not found"},
        409: {"description": "Alert already frozen or incident closed"},
    })
    async def freeze_incident_alert(request: Request, uniq_id: str, fingerprint: str, body: AlertFreezeRequest):
        return await _freeze_alert(
            request, uniq_id, fingerprint, body.until or body.freeze_option, _get_acting_user(request),
        )

    @router.post("/api/incidents/{uniq_id}/alerts/{fingerprint}/unfreeze", responses={
        401: {"description": _MSG_AUTHENTICATION_REQUIRED},
        404: {"description": _MSG_INCIDENT_NOT_FOUND},
        409: {"description": _MSG_ALERT_NOT_FROZEN},
    })
    async def unfreeze_incident_alert(request: Request, uniq_id: str, fingerprint: str):
        return await _unfreeze_alert(request, uniq_id, fingerprint, _get_acting_user(request))

    @router.post("/release", responses={
        400: {"description": _MSG_UNIQ_ID_REQUIRED},
        401: {"description": _MSG_AUTHENTICATION_REQUIRED},
        404: {"description": _MSG_INCIDENT_NOT_FOUND},
        409: {"description": "Incident not eligible for release"},
    })
    async def post_release(request: Request):
        acting_user = _get_acting_user(request)

        body = await request.json()
        uniq_id = body.get("uniq_id")
        if not uniq_id:
            raise HTTPException(status_code=400, detail=_MSG_UNIQ_ID_REQUIRED)

        incident = request.app.state.incidents.get_by_uniq_id(uniq_id)
        if incident is None:
            raise HTTPException(status_code=404, detail=_MSG_INCIDENT_NOT_FOUND)

        if incident.status != "resolved" or not incident.assigned_user_id:
            raise HTTPException(status_code=409, detail="Incident must be resolved and assigned to release")

        _log_ui_action("release", incident, acting_user)

        messenger = request.app.state.messenger
        await messenger.handle_ui_release(incident, ui_user=acting_user)
        return {"success": True}

    @router.post("/-/reload")
    async def post_reload(request: Request):
        if is_standby_mode(request.app.state):
            raise HTTPException(status_code=503, detail=STANDBY_MODE_MESSAGE)
        
        try:
            from app.lifespan import _cleanup_application_objects, create_main_objects
            
            logger.info("Reloading configuration via API")
            success = reload_config()
            if success:
                await _cleanup_application_objects(request.app, reload=True)
                await create_main_objects(request.app, reload=True)
                logger.info("Configuration reloaded via API")
                return Response(
                    status_code=200,
                    content="OK",
                    media_type="text/plain"
                )
            else:
                raise HTTPException(status_code=400, detail="Configuration reload failed")
        except Exception as e:  # noqa: BLE001
            logger.error("Configuration reload error via API", extra={'error': str(e)})
            raise HTTPException(status_code=500, detail=str(e))

    @router.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket):
        if is_standby_mode(websocket.app.state):
            await websocket.close(code=1008, reason=STANDBY_MODE_MESSAGE)
            return
        if not _websocket_origin_allowed(websocket):
            await websocket.close(code=1008, reason="Origin does not match request host")
            return
        
        await incident_ws.connect(websocket)
        tasks = getattr(websocket.app.state, 'runtime_tasks', None)
        task = asyncio.current_task()
        if tasks is not None:
            tasks.add(task)
        try:
            if is_standby_mode(websocket.app.state):
                await websocket.close(code=1008, reason=STANDBY_MODE_MESSAGE)
                return
            if static_version is not None and get_config().ui_config:
                await websocket.send_text(json.dumps({"event": "static_version", "data": static_version}))
            active_maintenance = websocket.app.state.maintenance_manager.active_windows_payload()
            await websocket.send_text(json.dumps({"event": "active_maintenance", "data": active_maintenance}))
            while True:
                data = await websocket.receive_text()
                if is_standby_mode(websocket.app.state):
                    await websocket.close(code=1008, reason=STANDBY_MODE_MESSAGE)
                    return

                try:
                    message = json.loads(data)
                    event_type = message.get("event")

                    if event_type == "request_data":
                        show_full_table = message.get("show_full_table", False)
                        await incident_ws.handle_request_data(websocket, websocket.app.state.incidents, show_full_table)
                    elif event_type == "ping":
                        await incident_ws.handle_ping(websocket)
                    elif event_type == "request_ui_chains":
                        if auth_manager and _get_acting_user_from_websocket(websocket) is None:
                            await websocket.send_text(json.dumps({
                                "event": "ui_chains_error",
                                "detail": _MSG_AUTHENTICATION_REQUIRED,
                            }))
                        else:
                            chain_name = message.get("chain_name", "")
                            ui_chains_store.prune_expired_shifts(chain_name)
                            shifts = ui_chains_store.load_shifts(chain_name)
                            await websocket.send_text(json.dumps({"event": "ui_chains_data", "data": shifts}))
                    elif event_type == "save_ui_chains":
                        if auth_manager and _get_acting_user_from_websocket(websocket) is None:
                            await _send_saved_event(websocket, "ui_chains_saved", False, _MSG_AUTHENTICATION_REQUIRED)
                        else:
                            chain_name = message.get("chain_name", "")
                            payload = message.get("data")
                            if not isinstance(payload, dict):
                                await _send_saved_event(websocket, "ui_chains_saved", False, "shift must be an object")
                            elif not payload.get("id"):
                                await _send_saved_event(websocket, "ui_chains_saved", False, _MSG_ID_REQUIRED)
                            else:
                                try:
                                    success, saved = ui_chains_store.upsert_shift(
                                        chain_name, payload, raise_on_invalid=True
                                    )
                                except InvalidShiftSteps as exc:
                                    await _send_saved_event(websocket, "ui_chains_saved", False, str(exc))
                                else:
                                    await _send_saved_event(
                                        websocket, "ui_chains_saved", success, data=saved if success else None
                                    )
                    elif event_type == "delete_ui_chain":
                        if auth_manager and _get_acting_user_from_websocket(websocket) is None:
                            await _send_saved_event(websocket, "ui_chains_saved", False, _MSG_AUTHENTICATION_REQUIRED)
                        else:
                            chain_name = message.get("chain_name", "")
                            shift_id = message.get("id")
                            if not shift_id:
                                await _send_saved_event(websocket, "ui_chains_saved", False, _MSG_ID_REQUIRED)
                            else:
                                success, saved = ui_chains_store.delete_shift(chain_name, str(shift_id))
                                if success:
                                    await _send_saved_event(websocket, "ui_chains_saved", True, data=saved)
                                else:
                                    await _send_saved_event(websocket, "ui_chains_saved", False)
                    elif event_type == "request_maintenance":
                        if auth_manager and _get_acting_user_from_websocket(websocket) is None:
                            await websocket.send_text(json.dumps({
                                "event": "maintenance_error",
                                "detail": _MSG_AUTHENTICATION_REQUIRED,
                            }))
                        else:
                            store = get_maintenance_store()
                            store.prune_expired_windows()
                            windows = store.load_windows()
                            await websocket.send_text(json.dumps({"event": "maintenance_data", "data": windows}))
                    elif event_type == "save_maintenance":
                        if auth_manager and _get_acting_user_from_websocket(websocket) is None:
                            await _send_saved_event(websocket, "maintenance_saved", False, _MSG_AUTHENTICATION_REQUIRED)
                        else:
                            payload = message.get("data")
                            store = get_maintenance_store()
                            assignable_user_ids = {
                                str(user["user_id"])
                                for user in _get_assignable_users(websocket.app.state.messenger)
                            }
                            try:
                                success, existing_before, saved = store.upsert_window(
                                    payload,
                                    assignable_user_ids,
                                )
                            except HTTPException as exc:
                                await _send_saved_event(websocket, "maintenance_saved", False, exc.detail)
                            else:
                                await _send_saved_event(websocket, "maintenance_saved", success)
                                if success and not is_standby_mode(websocket.app.state):
                                    _maintenance_save_task = asyncio.create_task(
                                        _maintenance_save_side_effects(
                                            websocket.app, existing_before, saved, []
                                        )
                                    )
                                    if tasks is not None:
                                        tasks.add(_maintenance_save_task)
                                        _maintenance_save_task.add_done_callback(tasks.discard)
                    elif event_type == "delete_maintenance":
                        if auth_manager and _get_acting_user_from_websocket(websocket) is None:
                            await _send_saved_event(websocket, "maintenance_saved", False, _MSG_AUTHENTICATION_REQUIRED)
                        else:
                            window_id = message.get("id")
                            if not window_id:
                                await _send_saved_event(websocket, "maintenance_saved", False, _MSG_ID_REQUIRED)
                            else:
                                store = get_maintenance_store()
                                success, existing_before, saved, deleted = store.delete_window(str(window_id))
                                await _send_saved_event(websocket, "maintenance_saved", success)
                                if success and deleted and not is_standby_mode(websocket.app.state):
                                    _maintenance_save_task = asyncio.create_task(
                                        _maintenance_save_side_effects(
                                            websocket.app, existing_before, saved, [deleted]
                                        )
                                    )
                                    if tasks is not None:
                                        tasks.add(_maintenance_save_task)
                                        _maintenance_save_task.add_done_callback(tasks.discard)

                except json.JSONDecodeError:
                    logger.warning("Invalid WebSocket JSON", extra={'data': data})
                except WebSocketDisconnect:
                    raise
                except (KeyError, TypeError, ValueError, OSError, RuntimeError) as e:
                    logger.error("WebSocket message error", extra={'error': str(e)})

        except WebSocketDisconnect:
            pass
        except Exception as e:  # noqa: BLE001
            logger.error("WebSocket error", extra={'error': str(e)})
        finally:
            incident_ws.disconnect(websocket)
            if tasks is not None:
                tasks.discard(task)

    router.include_router(create_api_router())

    return router

from __future__ import annotations

import asyncio
import json
from typing import Optional

from fastapi import Depends, FastAPI, Header, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from . import attribution as A
from . import connectors as C
from . import forecast as F
from . import impact as I
from . import notify as NOTIFY
from . import ops as OPS
from . import reporting as REPORTING
from . import sensors as SENSORS
from . import sim
from . import world as W
from .core import (DEFAULT_PASSWORD, INGEST_API_KEY, ApiError, authenticate, create_user, decode_token, get_user_by_username,
                    init_db, issue_token, public_user, q, require_role)

app = FastAPI(title="VayuCommand NCR API", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError):
    return JSONResponse(status_code=exc.status, content={"error": exc.message, "code": exc.code})


def current_user(authorization: Optional[str] = Header(None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise ApiError(401, "Missing bearer token", "no_auth")
    payload = decode_token(authorization.removeprefix("Bearer ").strip())
    u = get_user_by_username(payload["sub"])
    if not u or not u["active"]:
        raise ApiError(401, "User not found or inactive", "no_auth")
    return u


def optional_user(authorization: Optional[str] = Header(None)) -> Optional[dict]:
    if not authorization:
        return None
    try:
        return current_user(authorization)
    except ApiError:
        return None


# Who may use what (enforced here, not only hidden in the UI)
STAFF = ("admin", "officer", "inspector")   # anyone who works in the control room or field
MGMT = ("admin", "officer")                 # decision makers
# citizen: own air forecast + own complaints only

# ------------------------------------------------------------------ startup / seed
DEMO_USERS = [
    ("admin", "System Administrator", "admin"),
    ("officer_priya", "Priya Sharma (Zonal Officer)", "officer"),
    ("inspector_ravi", "Ravi Kumar (Field Inspector)", "inspector"),
    ("inspector_sana", "Sana Khan (Field Inspector)", "inspector"),
    ("citizen_amit", "Amit Verma (Resident)", "citizen"),
]


@app.on_event("startup")
def on_startup():
    init_db()
    for username, full_name, role in DEMO_USERS:
        if not get_user_by_username(username):
            create_user(username, full_name, role, password=DEFAULT_PASSWORD)
    try:
        F.train_all(force=False)
    except Exception as e:
        print("WARNING: forecast model training failed at startup:", e)


# ------------------------------------------------------------------ auth
class LoginBody(BaseModel):
    username: str
    password: str


@app.post("/api/auth/login")
def login(body: LoginBody):
    u = authenticate(body.username, body.password)
    return dict(token=issue_token(u), user=public_user(u))


@app.get("/api/auth/me")
def me(user=Depends(current_user)):
    return public_user(user)


@app.get("/api/auth/demo-accounts")
def demo_accounts():
    return [dict(username=u, full_name=n, role=r, password="vayu@demo") for u, n, r in DEMO_USERS]


# ------------------------------------------------------------------ meta / world
@app.get("/api/meta")
def meta():
    return dict(mode=W.get_mode(), clock_h=W.get_clock(), thresholds=W.thresholds(), zones=list(sim.ZONE_META.values()),
                spike_zone=sim.SPIKE_ZONE, pilot_name="MCD Shahdara South Zone, East Delhi (illustrative pilot area)",
                feeds_down=W.feeds_down(), sim_effect_scale=W.sim_effect_scale(), now_iso=sim.clock_to_iso(W.get_clock()))


class ClockBody(BaseModel):
    set_hours: Optional[float] = None
    advance_hours: Optional[float] = None


@app.post("/api/world/clock")
def set_clock(body: ClockBody, user=Depends(current_user)):
    require_role(user, "admin", "officer")
    if body.set_hours is not None:
        return dict(clock_h=W.set_clock(body.set_hours))
    return dict(clock_h=W.advance_clock(body.advance_hours or 1.0))


@app.post("/api/world/reset")
def reset_world(user=Depends(current_user)):
    require_role(user, "admin")
    W.reset_world()
    W.set_clock(0)
    q("DELETE FROM plans"); q("DELETE FROM tasks"); q("DELETE FROM reports"); q("DELETE FROM report_events")
    q("DELETE FROM notifications"); q("DELETE FROM kv WHERE k='frozen_forecast_t0'")
    from .core import ex
    ex("DELETE FROM plans"); ex("DELETE FROM tasks"); ex("DELETE FROM reports"); ex("DELETE FROM report_events")
    ex("DELETE FROM notifications"); ex("DELETE FROM kv WHERE k='frozen_forecast_t0'")
    F.train_all.cache_clear() if hasattr(F.train_all, "cache_clear") else None
    F._bundle.cache_clear()
    return dict(status="reset")


class ModeBody(BaseModel):
    mode: str


@app.post("/api/world/mode")
def set_mode(body: ModeBody, user=Depends(current_user)):
    require_role(user, "admin")
    return dict(mode=W.set_mode(body.mode))


class ThresholdsBody(BaseModel):
    moderate: Optional[float] = None
    elevated: Optional[float] = None
    high: Optional[float] = None
    severe: Optional[float] = None
    warn_prob: Optional[float] = None


@app.post("/api/world/thresholds")
def set_thresholds(body: ThresholdsBody, user=Depends(current_user)):
    require_role(user, "admin", "officer")
    return W.set_thresholds({k: v for k, v in body.dict().items() if v is not None})


class FeedsBody(BaseModel):
    feeds_down: list[str]


@app.post("/api/world/feeds")
def set_feeds(body: FeedsBody, user=Depends(current_user)):
    require_role(user, "admin")
    return dict(feeds_down=W.set_feeds_down(body.feeds_down))


class EffectScaleBody(BaseModel):
    scale: float


@app.post("/api/world/effect-scale")
def set_effect_scale(body: EffectScaleBody, user=Depends(current_user)):
    require_role(user, "admin")
    return dict(sim_effect_scale=W.set_sim_effect_scale(body.scale))


# ------------------------------------------------------------------ dashboard / zones
@app.get("/api/dashboard/overview")
def dashboard_overview(user=Depends(current_user)):
    snaps = W.all_zone_snapshots()
    th = W.thresholds()
    risk_counts = {}
    for s in snaps:
        risk_counts[s["risk"]] = risk_counts.get(s["risk"], 0) + 1
    tasks = q("SELECT status FROM tasks")
    pending = sum(1 for t in tasks if t["status"] not in ("verified", "rejected"))
    completed = sum(1 for t in tasks if t["status"] == "verified")
    reports = q("SELECT status FROM reports")
    health = SENSORS.network_health_summary()
    fc_metrics = F.metrics()
    avg_mae = round(sum(m["mae"] for m in fc_metrics["metrics"].values()) / len(fc_metrics["metrics"]), 2)
    return dict(clock_h=W.get_clock(), mode=W.get_mode(), zones=snaps, risk_counts=risk_counts,
                high_risk_zones=[s["zone_id"] for s in snaps if s["risk"] in ("high", "severe")],
                pending_tasks=pending, completed_tasks=completed, total_tasks=len(tasks),
                citizen_reports=dict(total=len(reports),
                                     by_status={st: sum(1 for r in reports if r["status"] == st)
                                                for st in ("reported", "verified", "assigned", "resolved")}),
                sensor_health=health, forecast_confidence=dict(avg_mae=avg_mae, note=fc_metrics["note"]),
                data_freshness=dict(world_clock=sim.clock_to_iso(W.get_clock()), mode=W.get_mode()))


@app.get("/api/zones")
def zones():
    return W.all_zone_snapshots()


@app.get("/api/zones/geojson")
def zones_geojson():
    feats = []
    snaps = {s["zone_id"]: s for s in W.all_zone_snapshots()}
    for zid, meta in sim.ZONE_META.items():
        _, ring = sim.hex_polygon(*meta["hex"])
        feats.append(dict(type="Feature", geometry=dict(type="Polygon", coordinates=[ring]),
                          properties={**meta, **snaps[zid], "zone_id": zid}))
    return dict(type="FeatureCollection", features=feats,
                note="Illustrative hex grid near the pilot area - NOT official MCD ward boundaries.")


@app.get("/api/zones/{zone_id}")
def zone_detail(zone_id: str, clock: Optional[float] = None):
    if zone_id not in sim.ZONE_META:
        raise ApiError(404, "Unknown zone")
    snap = W.zone_snapshot(zone_id, clock)
    fc = F.forecast_now(clock)[zone_id]
    hh = F.hourly(fc, W.thresholds())
    attr = A.analyse(zone_id, clock)
    tasks = OPS.list_tasks(zone=zone_id)
    return dict(**snap, forecast=hh, attribution=attr, tasks=tasks)


# ------------------------------------------------------------------ forecasting
@app.get("/api/forecast")
def forecast_all(clock: Optional[float] = None):
    fc = F.forecast_now(clock)
    th = W.thresholds()
    return {z: F.hourly(hz, th) for z, hz in fc.items()}


@app.get("/api/forecast/{zone_id}")
def forecast_zone(zone_id: str, clock: Optional[float] = None):
    if zone_id not in sim.ZONE_META:
        raise ApiError(404, "Unknown zone")
    fc = F.forecast_now(clock)[zone_id]
    return F.hourly(fc, W.thresholds())


@app.get("/api/forecast-metrics")
def forecast_metrics():
    return F.metrics()


# ------------------------------------------------------------------ attribution
@app.get("/api/attribution/{zone_id}")
def attribution(zone_id: str, clock: Optional[float] = None, user=Depends(current_user)):
    require_role(user, *STAFF)
    if zone_id not in sim.ZONE_META:
        raise ApiError(404, "Unknown zone")
    return A.analyse(zone_id, clock)


# ------------------------------------------------------------------ plans & tasks
class PlanBody(BaseModel):
    zone_id: str


@app.post("/api/plans")
def create_plan(body: PlanBody, user=Depends(current_user)):
    require_role(user, "admin", "officer")
    if body.zone_id not in sim.ZONE_META:
        raise ApiError(404, "Unknown zone")
    return OPS.generate_plan(body.zone_id, user)


@app.get("/api/plans")
def plans(zone_id: Optional[str] = None, user=Depends(current_user)):
    require_role(user, *STAFF)
    return OPS.list_plans(zone_id)


@app.get("/api/plans/{plan_id}")
def plan_detail(plan_id: int, user=Depends(current_user)):
    require_role(user, *STAFF)
    return OPS.get_plan(plan_id)


@app.post("/api/plans/{plan_id}/approve")
def approve_plan(plan_id: int, user=Depends(current_user)):
    require_role(user, "admin", "officer")
    return OPS.approve_plan(plan_id, user)


class RejectBody(BaseModel):
    reason: str = ""


@app.post("/api/plans/{plan_id}/reject")
def reject_plan(plan_id: int, body: RejectBody, user=Depends(current_user)):
    require_role(user, "admin", "officer")
    return OPS.reject_plan(plan_id, user, body.reason)


@app.get("/api/tasks")
def tasks(zone_id: Optional[str] = None, assignee: Optional[str] = None, status: Optional[str] = None,
          user=Depends(current_user)):
    require_role(user, *STAFF)
    return OPS.list_tasks(zone_id, assignee, status)


@app.get("/api/tasks/analytics")
def task_analytics(user=Depends(current_user)):
    require_role(user, *MGMT)
    return OPS.performance_analytics()


class AssignBody(BaseModel):
    assignee: str


@app.post("/api/tasks/{task_id}/assign")
def assign_task(task_id: int, body: AssignBody, user=Depends(current_user)):
    require_role(user, "admin", "officer")
    return OPS.assign_task(task_id, body.assignee, user)


@app.post("/api/tasks/{task_id}/accept")
def accept_task(task_id: int, user=Depends(current_user)):
    require_role(user, *STAFF)
    return OPS.accept_task(task_id, user)


@app.post("/api/tasks/{task_id}/start")
def start_task(task_id: int, user=Depends(current_user)):
    require_role(user, *STAFF)
    return OPS.start_task(task_id, user)


class SubmitBody(BaseModel):
    before_photo: Optional[str] = None
    after_photo: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    note: str = ""


@app.post("/api/tasks/{task_id}/submit")
def submit_task(task_id: int, body: SubmitBody, user=Depends(current_user)):
    require_role(user, "admin", "inspector")
    return OPS.submit_task(task_id, user, body.before_photo, body.after_photo, body.lat, body.lon, body.note)


class VerifyBody(BaseModel):
    approve: bool
    reason: str = ""


@app.post("/api/tasks/{task_id}/verify")
def verify_task(task_id: int, body: VerifyBody, user=Depends(current_user)):
    require_role(user, *MGMT)
    return OPS.verify_task(task_id, user, body.approve, body.reason)


@app.get("/api/media/{filename}")
def media(filename: str):
    return FileResponse(OPS.task_photo_path(filename))


# ------------------------------------------------------------------ sensors
@app.get("/api/sensors")
def sensors(clock: Optional[float] = None, user=Depends(current_user)):
    require_role(user, *STAFF)
    return SENSORS.network_status(clock)


@app.get("/api/sensors/health")
def sensors_health(clock: Optional[float] = None, user=Depends(current_user)):
    require_role(user, *MGMT)
    return SENSORS.network_health_summary(clock)


class IngestBody(BaseModel):
    node_id: str
    zone_id: str
    pm25: float
    pm10: Optional[float] = None
    lat: Optional[float] = None
    lon: Optional[float] = None


@app.post("/api/ingest/reading")
def ingest_reading(body: IngestBody, x_api_key: Optional[str] = Header(None)):
    if x_api_key != INGEST_API_KEY:
        raise ApiError(401, "Invalid ingest API key")
    return SENSORS.ingest_reading(body.node_id, body.zone_id, body.pm25, body.pm10, body.lat, body.lon)


# ------------------------------------------------------------------ citizen reporting
class ReportBody(BaseModel):
    kind: str
    description: str
    lat: float
    lon: float
    photo_data_url: Optional[str] = None
    contact: Optional[str] = None


@app.post("/api/reports")
def submit_report(body: ReportBody, user=Depends(optional_user)):
    return REPORTING.submit(user, body.kind, body.description, body.lat, body.lon, body.photo_data_url, body.contact)


@app.get("/api/reports")
def list_reports(mine: bool = False, user=Depends(current_user)):
    return REPORTING.list_reports(user, mine_only=mine)


@app.get("/api/reports/{code}")
def get_report(code: str, user=Depends(optional_user)):
    return REPORTING.public_view(code) if (not user or user["role"] == "citizen") else REPORTING.get(code)


class ReportActionBody(BaseModel):
    note: str = ""
    task_id: Optional[int] = None


@app.post("/api/reports/{code}/verify")
def verify_report(code: str, body: ReportActionBody, user=Depends(current_user)):
    return REPORTING.verify(code, user, body.note)


@app.post("/api/reports/{code}/assign")
def assign_report(code: str, body: ReportActionBody, user=Depends(current_user)):
    return REPORTING.assign(code, user, body.task_id, body.note)


@app.post("/api/reports/{code}/resolve")
def resolve_report(code: str, body: ReportActionBody, user=Depends(current_user)):
    return REPORTING.resolve(code, user, body.note)


# ------------------------------------------------------------------ notifications
@app.get("/api/notifications")
def notifications(user=Depends(current_user)):
    require_role(user, *STAFF)
    return NOTIFY.list_notifications()


@app.get("/api/notify/providers")
def notify_providers(user=Depends(current_user)):
    require_role(user, *MGMT)
    return NOTIFY.provider_status()


class SendAlertBody(BaseModel):
    zone_id: str
    channels: list[str] = ["web", "sms_hi", "whatsapp"]


@app.post("/api/notify/alert")
def send_alert(body: SendAlertBody, user=Depends(current_user)):
    require_role(user, "admin", "officer")
    fc = F.forecast_now()[body.zone_id]
    hh = F.hourly(fc, W.thresholds())
    return NOTIFY.send_alert(body.zone_id, hh["risk_peak"], hh["peak"], hh["peak_hour"], tuple(body.channels))


@app.get("/api/notify/stream")
async def notify_stream():
    qq = NOTIFY.subscribe()

    async def gen():
        try:
            while True:
                try:
                    event = await asyncio.get_event_loop().run_in_executor(None, qq.get, True, 15)
                    yield f"data: {json.dumps(event)}\n\n"
                except Exception:
                    yield ": keepalive\n\n"
        finally:
            NOTIFY.unsubscribe(qq)

    return StreamingResponse(gen(), media_type="text/event-stream")


# ------------------------------------------------------------------ connectors / impact / audit
@app.get("/api/connectors")
def connectors(user=Depends(current_user)):
    require_role(user, *MGMT)
    return C.run_all()


@app.get("/api/impact/{zone_id}")
def impact(zone_id: str, user=Depends(current_user)):
    require_role(user, *MGMT)
    if zone_id not in sim.ZONE_META:
        raise ApiError(404, "Unknown zone")
    return I.analyse(zone_id)


@app.get("/api/audit")
def audit_log(limit: int = 200, user=Depends(current_user)):
    require_role(user, "admin", "officer")
    return q("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))


# ------------------------------------------------------------------ 36-hour demo scenario
@app.get("/api/demo/state")
def demo_state(user=Depends(current_user)):
    require_role(user, *STAFF)
    zone = sim.SPIKE_ZONE
    clock = W.get_clock()
    fc = F.forecast_now()[zone]
    hh = F.hourly(fc, W.thresholds())
    attr = A.analyse(zone)
    plans = OPS.list_plans(zone)
    active_plan = plans[0] if plans else None
    tasks = OPS.list_tasks(zone=zone)
    impact_data = I.analyse(zone) if active_plan else None
    return dict(zone=zone, zone_name=sim.ZONE_META[zone]["name"], clock_h=clock, snapshot=W.zone_snapshot(zone),
                forecast=hh, attribution=attr, plan=active_plan, tasks=tasks, impact=impact_data,
                step=_demo_step(active_plan, tasks))


def _demo_step(plan, tasks) -> str:
    if not plan:
        return "detection"
    if plan["status"] == "draft":
        return "decision"
    verified_all = tasks and all(t["status"] in ("verified",) for t in tasks if t["category"] not in ("review",))
    if any(t["status"] in ("assigned", "accepted", "in_progress") for t in tasks):
        return "field_execution"
    if any(t["status"] == "submitted" for t in tasks):
        return "supervisor_verification"
    if verified_all:
        return "impact_monitoring"
    return "field_execution"


@app.post("/api/demo/reset")
def demo_reset(user=Depends(current_user)):
    require_role(user, "admin")
    return reset_world(user)


class AutoRunBody(BaseModel):
    speed: str = "fast"  # placeholder for future pacing control


@app.post("/api/demo/auto-run")
def demo_auto_run(user=Depends(current_user)):
    """Runs the full 36-hour signature demo end-to-end with simulated officer/inspector/supervisor actions,
    useful for a one-click showcase. Each step is also individually triggerable via the regular endpoints."""
    require_role(user, "admin", "officer")
    zone = sim.SPIKE_ZONE
    officer = get_user_by_username("officer_priya")
    inspector = get_user_by_username("inspector_ravi")
    W.set_clock(0)
    plan = OPS.generate_plan(zone, officer)
    OPS.approve_plan(plan["id"], officer)
    plan = OPS.get_plan(plan["id"])
    W.advance_clock(1)
    field_tasks = [t for t in plan["tasks"] if t["category"] in OPS.FIELD_CATEGORIES]
    TINY_PNG = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
                "+A8AAQUBAScY42YAAAAASUVORK5CYII=")
    for t in field_tasks:
        OPS.assign_task(t["id"], inspector["username"], officer)
        OPS.accept_task(t["id"], inspector)
        OPS.start_task(t["id"], inspector)
        clat, clon = OPS.zone_centre(zone)
        OPS.submit_task(t["id"], inspector, TINY_PNG, TINY_PNG, clat, clon, "Completed per SOP (auto-demo).")
    W.advance_clock(3)
    for t in field_tasks:
        OPS.verify_task(t["id"], officer, True, "Evidence checked, on site photos consistent with zone.")
    W.advance_clock(20)
    impact_data = I.analyse(zone)
    return dict(plan=OPS.get_plan(plan["id"]), impact=impact_data, clock_h=W.get_clock())


# ------------------------------------------------------------------ tested core (merged from vayucommand-ncr-core)
import json as _json
from pathlib import Path as _P
from .vayu_core.services import sop as _sop
from .vayu_core.attribution import rules as _rules


@app.get("/api/core/metrics")
def core_metrics(user=Depends(current_user)):
    require_role(user, *MGMT)
    p = _P(__file__).resolve().parent.parent / "ml" / "models" / "metrics.json"
    return _json.loads(p.read_text()) if p.exists() else dict(error="metrics.json not found")


@app.get("/api/core/sop")
def core_sop(user=Depends(current_user)):
    require_role(user, *STAFF)
    return dict(plan=[dict(offset_h=o, title=t, owner=r, priority=pr, conditional=c) for o, t, r, pr, c in _sop.PLAN], fairness=_sop.FAIRNESS,
                note="Reference SOP and fairness rule from the tested core; ops.py generates the live plan.")


@app.get("/")
def index():
    return FileResponse(_P(__file__).resolve().parent.parent.parent / "frontend" / "index.html")

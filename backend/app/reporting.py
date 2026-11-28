"""Citizen reporting: Reported -> Verified -> Assigned -> Resolved."""
from __future__ import annotations

import secrets

from . import notify, ops, sim, world as W
from .core import ApiError, audit, ex, now_iso, q, q1

KINDS = ("garbage_burning", "construction_dust", "road_dust", "other")
FLOW = {"reported": "verified", "verified": "assigned", "assigned": "resolved"}


def zone_for(lat, lon):
    best = None
    for zid, m in sim.ZONE_META.items():
        (clat, clon), _ = sim.hex_polygon(*m["hex"])
        d = ops.hav(lat, lon, clat, clon)
        if best is None or d < best[0]:
            best = (d, zid)
    return best[1] if best and best[0] < 4000 else None


def submit(user: dict | None, kind, description, lat, lon, photo_data_url, contact):
    if kind not in KINDS:
        raise ApiError(422, f"kind must be one of {KINDS}")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ApiError(422, "Invalid coordinates")
    if len((description or "").strip()) < 5:
        raise ApiError(422, "Please add a short description (min 5 characters)")
    if len(description) > 1000:
        raise ApiError(422, "Description too long (max 1000)")
    photo = None
    if photo_data_url:
        photo, _ = ops._save_image(photo_data_url)
    code = "VC-" + secrets.token_hex(3).upper()
    rid = ex("INSERT INTO reports(code,kind,description,lat,lon,zone_id,photo,status,reporter_id,reporter_contact,created_clock,"
             "created_real,is_demo) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (code, kind, description.strip(), lat, lon, zone_for(lat, lon), photo, "reported", user["id"] if user else None,
              contact, W.get_clock(), now_iso(), 1 if W.get_mode() == "demo" else 0))
    ex("INSERT INTO report_events(report_id,ts_real,clock_h,actor,status,note) VALUES(?,?,?,?,?,?)",
       (rid, now_iso(), W.get_clock(), user["username"] if user else "anonymous", "reported", "Submitted by resident"))
    audit(user["username"] if user else "anonymous", user["role"] if user else "citizen", "report.submit", "report", code,
          dict(kind=kind), W.get_clock())
    r = get(code)
    notify.report_status_notice(r, "reported")
    return r


def get(code: str) -> dict:
    r = q1("SELECT * FROM reports WHERE code=?", (code,))
    if not r:
        raise ApiError(404, "Report not found")
    r["events"] = q("SELECT ts_real,clock_h,actor,status,note FROM report_events WHERE report_id=? ORDER BY id", (r["id"],))
    r["photo_url"] = f"/api/media/{r['photo']}" if r["photo"] else None
    return r


def public_view(code: str) -> dict:
    r = get(code)
    return dict(code=r["code"], kind=r["kind"], status=r["status"], created_clock=r["created_clock"], zone_id=r["zone_id"],
                events=[dict(ts_real=e["ts_real"], status=e["status"], note=e["note"]) for e in r["events"]],
                resolution_note=r["resolution_note"])


def list_reports(user: dict, mine_only=False):
    if user["role"] == "citizen" or mine_only:
        rows = q("SELECT * FROM reports WHERE reporter_id=? ORDER BY id DESC", (user["id"],))
    else:
        rows = q("SELECT * FROM reports ORDER BY id DESC")
    for r in rows:
        r["photo_url"] = f"/api/media/{r['photo']}" if r["photo"] else None
    return rows


def _advance(code: str, actor: dict, to_status: str, note: str = ""):
    r = q1("SELECT * FROM reports WHERE code=?", (code,))
    if not r:
        raise ApiError(404, "Report not found")
    expected = FLOW.get(r["status"])
    if expected != to_status:
        raise ApiError(409, f"Cannot move report from '{r['status']}' to '{to_status}'", "bad_transition")
    ex("UPDATE reports SET status=? WHERE id=?", (to_status, r["id"]))
    ex("INSERT INTO report_events(report_id,ts_real,clock_h,actor,status,note) VALUES(?,?,?,?,?,?)",
       (r["id"], now_iso(), W.get_clock(), actor["username"], to_status, note))
    audit(actor["username"], actor["role"], f"report.{to_status}", "report", code, dict(note=note), W.get_clock())
    out = get(code)
    notify.report_status_notice(out, to_status)
    return out


def verify(code: str, actor: dict, note: str = ""):
    from .core import require_role
    require_role(actor, "officer", "admin", "inspector")
    return _advance(code, actor, "verified", note)


def assign(code: str, actor: dict, task_id: int | None = None, note: str = ""):
    from .core import require_role
    require_role(actor, "officer", "admin")
    if task_id:
        ex("UPDATE reports SET linked_task_id=? WHERE code=?", (task_id, code))
    return _advance(code, actor, "assigned", note)


def resolve(code: str, actor: dict, note: str = ""):
    from .core import require_role
    require_role(actor, "officer", "admin", "inspector")
    r = q1("SELECT * FROM reports WHERE code=?", (code,))
    if r and r["status"] == "assigned":
        ex("UPDATE reports SET resolution_note=? WHERE id=?", (note, r["id"]))
    return _advance(code, actor, "resolved", note)

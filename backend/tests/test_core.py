import sys, pathlib, math
from datetime import datetime, timedelta
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import numpy as np
from app.vayu_core.forecasting import pipeline as P
from app.vayu_core.attribution.rules import evaluate
from app.vayu_core.services import sop

_cache = {}
def _trained():
    if "m" not in _cache:
        df = P.make_demo_data(days=540)
        _cache["df"] = df
        _cache["m"], _cache["r"] = P.train_and_evaluate(df, out_dir=pathlib.Path(__file__).resolve().parents[1] / "ml" / "models")
    return _cache

def test_threshold_classification():
    assert P.classify(199.9) == "Elevated" and P.classify(200) == "High" and P.classify(215) == "High"
    assert P.classify(10) == "Low" and P.classify(float("nan")) == "Unknown"
    assert P.classify(150, {"High": 140}) == "High"

def test_chronological_split_no_leakage():
    for h in P.HORIZONS:
        tr_end, te_start = P.chrono_split(1000, h)
        assert tr_end + h == te_start

def test_metrics_reported_and_finite():
    r = _trained()["r"]
    assert r["data_source"] == "DEMO_SYNTHETIC"
    for h in P.HORIZONS:
        for k in ("model", "baseline_persistence", "baseline_24h_mean"):
            assert all(math.isfinite(v) for v in r["horizons"][h][k].values())

def test_forecast_label_and_missing_inputs():
    t = _trained(); df = t["df"].copy()
    df.iloc[-30:, df.columns.get_loc("wind_speed")] = np.nan
    f = P.forecast_latest(t["m"], df)
    assert "wind_speed" in f["missing_inputs"] and len(f["forecasts"]) == 3
    assert all("DEMO_SYNTHETIC" in x["label"] and x["kind"] == "predicted" for x in f["forecasts"])

def test_clean_handles_gaps_and_outliers():
    df = P.make_demo_data(days=30); df.iloc[100:103, 0] = np.nan; df.iloc[200, 0] = 99999
    d, b = P.clean(df)
    assert d["pm25"].iloc[100:103].notna().all() and d["pm25"].max() < 99999

T = datetime(2026, 11, 26, 18, 0)
def S(**k):
    base = dict(time=T, ward="Demo Ward A", congestion_index=0.3, avg_speed_kmph=30, station_pm25_rise_pct=0,
                active_permits=0, humidity=70, rain_mm=0, wind_speed=1, pm25_surge_pct=0, verified_complaints=0,
                fire_signal=False, upwind_pm25_rise_pct=0, wind_dir=180)
    base.update(k); return base
def names(s): return [i["source"] for i in evaluate(s)["indicators"]]

def test_traffic_rule():
    assert names(S(congestion_index=.8, avg_speed_kmph=10, station_pm25_rise_pct=25)) == ["Local Traffic Congestion"]
    assert names(S(congestion_index=.8, avg_speed_kmph=10)) == []
def test_dust_rule():
    assert "Road & Construction Dust" in names(S(active_permits=2, humidity=30, wind_speed=5))
    assert names(S(active_permits=2, humidity=30, wind_speed=5, rain_mm=3)) == []
def test_burning_rule_time_window():
    n = S(time=datetime(2026, 11, 26, 23, 0), pm25_surge_pct=40, verified_complaints=1)
    assert names(n) == ["Possible Open Waste Burning"]
    assert evaluate(n)["indicators"][0]["confidence"] == "Medium"
    assert names(S(time=datetime(2026, 11, 26, 14, 0), pm25_surge_pct=40, verified_complaints=1)) == []
    assert names(S(time=datetime(2026, 11, 26, 23, 0), pm25_surge_pct=40)) == []
def test_regional_rule():
    assert names(S(upwind_pm25_rise_pct=30, wind_dir=300, wind_speed=4)) == ["Regional Pollution Inflow"]
    assert names(S(upwind_pm25_rise_pct=30, wind_dir=150, wind_speed=4)) == []
def test_missing_signal_not_evaluated_and_disclaimer():
    s = S(); s["fire_signal"] = None
    r = evaluate(s); assert any(x["rule"] == "burning" for x in r["not_evaluated"])
    i = evaluate(S(congestion_index=.8, avg_speed_kmph=10, station_pm25_rise_pct=25))["indicators"][0]
    assert i["verification_status"] == "Unverified" and "correlation" in i["disclaimer"]

def test_sop_plan_timeline():
    spike = datetime(2026, 11, 27, 12, 0); tasks = sop.build_plan(spike)
    assert tasks[0].deadline - spike == timedelta(hours=-24)
    assert len({t.task_id for t in tasks}) == len(tasks)
    assert {t.deadline for t in tasks if "Inspect" in t.title} == {spike - timedelta(hours=18)}
    assert next(t for t in tasks if "Anti-smog" in t.title).conditional
def test_task_workflow_and_rejection():
    t = sop.build_plan(T)[1]
    t.move("Assigned", "officer"); t.move("In Progress", "inspector")
    try: t.move("Evidence Submitted", "inspector"); assert False
    except ValueError: pass
    t.evidence = dict(gps=(28.67, 77.29), timestamp=T, before_photo="b.jpg", after_photo="a.jpg")
    t.move("Evidence Submitted", "inspector")
    try: t.move("Assigned", "supervisor"); assert False
    except ValueError: pass
    t.move("Assigned", "supervisor", "photo unclear"); assert t.status == "Assigned"
    try: t.move("Completed", "x"); assert False
    except ValueError: pass
def test_full_task_path_to_completed():
    t = sop.build_plan(T)[0]; t.evidence = dict(gps=1, timestamp=T, before_photo="b", after_photo="a")
    for s in sop.STATES[1:]: t.move(s, "u")
    assert t.status == "Completed"
def test_on_time_rate():
    ts = sop.build_plan(T)[:2]
    assert sop.on_time_rate(ts, {ts[0].task_id: ts[0].deadline - timedelta(hours=1), ts[1].task_id: ts[1].deadline + timedelta(hours=1)}) == 0.5
    assert sop.on_time_rate(ts, {}) is None

def test_complaint_workflow_duplicates_spam():
    b = sop.ComplaintBook(max_per_hour=2)
    a = b.submit("u1", "waste_burning", 28.67, 77.29, "smoke", T)
    d = b.submit("u2", "waste_burning", 28.6705, 77.2905, "smoke too", T + timedelta(hours=1))
    assert d["duplicate_of"] == a["id"] and b.items[0]["duplicates"] == 1 and len(b.items) == 1
    b.submit("u3", "road_dust", 28.7, 77.3, "x", T); b.submit("u3", "road_dust", 28.8, 77.4, "x", T)
    assert b.submit("u3", "road_dust", 28.9, 77.5, "x", T)["reason"] == "rate_limited"
    b.advance(a["id"], "Verified"); b.advance(a["id"], "Assigned", department="MCD Sanitation")
    try: b.advance(a["id"], "Resolved"); assert False
    except ValueError: pass
    assert b.advance(a["id"], "Resolved", resolution="Inspected, fire extinguished")["status"] == "Resolved"

def test_sensor_status():
    assert sop.sensor_status(5, 120, 80, True) == {"connectivity": "Online", "flags": []}
    s = sop.sensor_status(90, -5, 10, False)
    assert s["connectivity"] == "Offline" and {"abnormal reading", "low battery", "calibration overdue"} <= set(s["flags"])

if __name__ == "__main__":
    fails = 0
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            try: f(); print("PASS", n)
            except Exception as e: fails += 1; print("FAIL", n, repr(e))
    sys.exit(1 if fails else 0)

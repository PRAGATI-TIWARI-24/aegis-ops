import csv
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from backend.app.db import DB_BACKEND, PolicyDecisionLog, SessionLocal, SimulationRunLog, init_db
from backend.app.guard_engine import AegisGuardEngine, TelemetryPoint

PROM_URL = os.getenv("AEGIS_PROM_URL", "http://localhost:9090")
PAYMENT_URL = os.getenv("AEGIS_PAYMENT_URL", "http://localhost:8001")
DEFAULT_CSV = Path("ml/data/raw/aegisops_custom/aegisops_finops_dataset.csv")

app = FastAPI(title="AegisOps Control Plane & FinOps Guard API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

live_engine = AegisGuardEngine()


@app.on_event("startup")
def on_startup():
    init_db()


def _load_csv_points(csv_path: Path) -> list[TelemetryPoint]:
    if not csv_path.exists():
        raise HTTPException(status_code=404, detail=f"CSV not found: {csv_path}")

    points = []
    with open(csv_path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            points.append(
                TelemetryPoint(
                    timestamp_utc=row["timestamp_utc"],
                    elapsed_sec=float(row["elapsed_sec"]),
                    scenario=row["scenario"],
                    cpu_util_pct=float(row["cpu_util_pct"]),
                    mem_percent=float(row["mem_percent"]),
                    mem_mb=float(row["mem_mb"]),
                    rps_pay=float(row["rps_pay"]),
                    p95_latency_ms=float(row["p95_latency_ms"]),
                    fault_memory_leak=int(row["fault_memory_leak"]),
                    fault_cpu_spike=int(row["fault_cpu_spike"]),
                    fault_active=int(row["fault_active"]),
                )
            )
    if not points:
        raise HTTPException(status_code=400, detail="CSV has no telemetry rows.")
    return points


async def _prom_query(client: httpx.AsyncClient, promql: str) -> float:
    try:
        r = await client.get(f"{PROM_URL}/api/v1/query", params={"query": promql}, timeout=3.0)
        data = r.json()
        res = data.get("data", {}).get("result", [])
        if not res:
            return 0.0
        val = float(res[0]["value"][1])
        return val if math.isfinite(val) else 0.0
    except Exception:
        return 0.0


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "aegisops-control-plane",
        "db_backend": DB_BACKEND,
        "prometheus_url": PROM_URL,
        "forecaster_backend": live_engine.forecaster.backend_label,
        "forecaster_ready": live_engine.forecaster.ready,
    }


@app.post("/api/simulate/csv")
def simulate_from_csv(csv_path: str = Query(default=str(DEFAULT_CSV))):
    path = Path(csv_path)
    points = _load_csv_points(path)
    sim_engine = AegisGuardEngine()
    report = sim_engine.run_simulation(points, step_seconds=5.0)

    db = SessionLocal()
    try:
        run_log = SimulationRunLog(
            csv_source=str(path),
            total_steps=report["total_steps"],
            savings_vs_naive_ml_pct=report["aegisops_savings"]["vs_naive_ml_pct"],
            savings_vs_naive_ml_inr=report["aegisops_savings"]["vs_naive_ml_monthly_inr"],
            summary_json=json.dumps(report["summary"]),
        )
        db.add(run_log)
        db.commit()
    finally:
        db.close()

    return report


@app.post("/api/sandbox/fault/{fault_type}")
async def proxy_sandbox_fault(fault_type: str):
    routes = {
        "memory-leak": "/fault/memory-leak?mb_per_sec=15&max_mb=380",
        "cpu-spike": "/fault/cpu-spike?duration_sec=45&workers=2",
        "reset": "/fault/reset",
    }
    if fault_type not in routes:
        raise HTTPException(status_code=400, detail="Invalid fault type")

    async with httpx.AsyncClient() as client:
        try:
            resp = await client.post(f"{PAYMENT_URL}{routes[fault_type]}", timeout=5.0)
            return resp.json()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Sandbox unreachable: {exc}") from exc


@app.get("/api/live/evaluate")
async def evaluate_live(auto_heal: bool = Query(default=False)):
    async with httpx.AsyncClient() as client:
        cpu_raw = await _prom_query(client, "payment_process_cpu_percent")
        mem_mb = await _prom_query(client, "payment_process_memory_mb")
        mem_pct = await _prom_query(client, "payment_process_memory_percent")
        rps_pay = await _prom_query(client, 'sum(rate(payment_requests_total{endpoint="/pay"}[20s]))')
        p95_ms = await _prom_query(
            client,
            'histogram_quantile(0.95, sum(rate(payment_request_latency_seconds_bucket{endpoint="/pay"}[30s])) by (le)) * 1000',
        )
        leak_f = int((await _prom_query(client, 'payment_fault_active{fault_type="memory_leak"}')) >= 0.5)
        cpu_f = int((await _prom_query(client, 'payment_fault_active{fault_type="cpu_spike"}')) >= 0.5)

        pt = TelemetryPoint(
            timestamp_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            elapsed_sec=0.0,
            scenario="live",
            cpu_util_pct=round(min(cpu_raw / 1.5, 100.0), 2),
            mem_percent=round(mem_pct, 2),
            mem_mb=round(mem_mb, 2),
            rps_pay=round(rps_pay, 2),
            p95_latency_ms=round(p95_ms, 2),
            fault_memory_leak=leak_f,
            fault_cpu_spike=cpu_f,
            fault_active=int(leak_f or cpu_f),
        )
        step_result = live_engine.evaluate_step(pt, step_seconds=5.0)

        auto_healed = False
        if auto_heal and step_result["policies"]["aegisops_guard"]["action"] == "BLOCK_SCALE_AND_HEAL":
            try:
                resp = await client.post(f"{PAYMENT_URL}/fault/reset", timeout=3.0)
                auto_healed = resp.status_code == 200
            except Exception:
                auto_healed = False

    db = SessionLocal()
    try:
        db.add(
            PolicyDecisionLog(
                scenario="live",
                cpu_util_pct=pt.cpu_util_pct,
                mem_percent=pt.mem_percent,
                rps_pay=pt.rps_pay,
                p95_latency_ms=pt.p95_latency_ms,
                is_anomaly=step_result["guard"]["is_anomaly"],
                anomaly_score=step_result["guard"]["anomaly_score"],
                root_cause=step_result["guard"]["root_cause"],
                hpa_replicas=step_result["policies"]["reactive_hpa"]["replicas"],
                naive_ml_replicas=step_result["policies"]["naive_ml"]["replicas"],
                aegisops_replicas=step_result["policies"]["aegisops_guard"]["replicas"],
                aegisops_action=step_result["policies"]["aegisops_guard"]["action"],
                auto_healed=auto_healed,
            )
        )
        db.commit()
    finally:
        db.close()

    step_result["auto_healed"] = auto_healed
    return step_result


@app.get("/api/decisions/recent")
def recent_decisions(limit: int = Query(default=25, ge=1, le=200)):
    db = SessionLocal()
    try:
        rows = (
            db.query(PolicyDecisionLog)
            .order_by(PolicyDecisionLog.id.desc())
            .limit(limit)
            .all()
        )
        return [
            {
                "id": r.id,
                "created_at": r.created_at.isoformat(),
                "cpu_util_pct": r.cpu_util_pct,
                "mem_percent": r.mem_percent,
                "rps_pay": r.rps_pay,
                "p95_latency_ms": r.p95_latency_ms,
                "is_anomaly": r.is_anomaly,
                "anomaly_score": r.anomaly_score,
                "root_cause": r.root_cause,
                "hpa_replicas": r.hpa_replicas,
                "naive_ml_replicas": r.naive_ml_replicas,
                "aegisops_replicas": r.aegisops_replicas,
                "aegisops_action": r.aegisops_action,
                "auto_healed": r.auto_healed,
            }
            for r in rows
        ]
    finally:
        db.close()
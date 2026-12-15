import csv
import json
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
from backend.app.guard_engine import AegisGuardEngine, TelemetryPoint

CSV_PATH = Path("ml/data/raw/aegisops_custom/aegisops_finops_dataset.csv")
OUT_JSON = Path("docs/evaluation_results/finops_3way_report.json")


def main() -> None:
    if not CSV_PATH.exists():
        print(f"[ERROR] Dataset not found: {CSV_PATH}")
        print("Pehle `python sandbox/record_all.py` run karke full surge + bill_shock_demo record karo.")
        sys.exit(1)

    points = []
    with open(CSV_PATH, encoding="utf-8") as f:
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

    fault_rows = sum(p.fault_active for p in points)
    if fault_rows == 0:
        print("[WARN] CSV mein 0 fault rows hain — full Bill-Shock proof ke liye `python sandbox/record_all.py` run karna zaroori hai!\n")

    engine = AegisGuardEngine()
    report = engine.run_simulation(points, step_seconds=5.0)

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    print(f"=== AegisOps 3-Way FinOps Evaluation ({report['total_steps']} steps | {fault_rows} fault steps) ===\n")
    print(f"{'Policy':18s} | {'Avg Rep':7s} | {'Peak':4s} | {'FalseScale':10s} | {'SLA Breach':10s} | {'Monthly ($)':11s} | {'Monthly (INR)':13s}")
    print("-" * 92)
    for key, label in [
        ("reactive_hpa", "Reactive HPA"),
        ("naive_ml", "Naive ML"),
        ("aegisops_guard", "AegisOps Guard"),
    ]:
        s = report["summary"][key]
        fin = s["finops"]
        print(
            f"{label:18s} | {s['avg_replicas']:7.2f} | {s['peak_replicas']:4d} | "
            f"{s['false_scale_steps_during_faults']:10d} | {s['sla_breach_steps']:10d} | "
            f"${fin['projected_monthly_usd']:10.2f} | Rs {fin['projected_monthly_inr']:10.2f}"
        )

    sav = report["aegisops_savings"]
    print("\n=== AegisOps Guard Net Savings ===")
    print(f"  vs. Naive ML     : {sav['vs_naive_ml_pct']:+.2f}%  (Rs {sav['vs_naive_ml_monthly_inr']:,.2f} / month saved)")
    print(f"  vs. Reactive HPA : {sav['vs_reactive_hpa_pct']:+.2f}%  (Rs {sav['vs_reactive_hpa_monthly_inr']:,.2f} / month saved)")
    print(f"\n[SAVED] Full timeline + FinOps report -> {OUT_JSON}")


if __name__ == "__main__":
    main()
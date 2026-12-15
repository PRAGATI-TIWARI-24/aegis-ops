import argparse
import csv
import os
import subprocess
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

HOST = "http://localhost:8001"
OUTPUT_CSV = Path("ml/data/raw/aegisops_custom/aegisops_finops_dataset.csv")


def reset_faults() -> None:
    req = urllib.request.Request(f"{HOST}/fault/reset", method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        print(f"[ORCHESTRATOR] POST /fault/reset -> {resp.status}")


def run_phase(
    scenario: str,
    duration_sec: int,
    locust_args: list[str],
    append: bool,
    fast_mode: bool,
) -> None:
    mode_tag = "FAST" if fast_mode else "FULL"
    print(f"\n{'='*60}\n[ORCHESTRATOR] Phase ({mode_tag}): {scenario} ({duration_sec}s)\n{'='*60}")
    reset_faults()

    collector_cmd = [
        sys.executable,
        "sandbox/collect_telemetry.py",
        "--scenario",
        scenario,
        "--duration",
        str(duration_sec),
        "--output",
        str(OUTPUT_CSV),
    ]
    if append:
        collector_cmd.append("--append")

    locust_cmd = [
        sys.executable,
        "-m",
        "locust",
        "-f",
        "sandbox/load-generator/locustfile.py",
        "--host",
        HOST,
        "--headless",
        "--only-summary",
        *locust_args,
    ]
    locust_env = {
        **os.environ,
        "AEGIS_SCENARIO": scenario,
        "AEGIS_FAST_MODE": "1" if fast_mode else "0",
    }

    collector_proc = subprocess.Popen(collector_cmd)
    time.sleep(2)
    locust_proc = subprocess.Popen(locust_cmd, env=locust_env)

    try:
        locust_proc.wait()
        collector_proc.wait()
    except KeyboardInterrupt:
        print("\n[ORCHESTRATOR] Interrupted — stopping Locust & Collector cleanly...")
        locust_proc.terminate()
        collector_proc.terminate()
        locust_proc.wait(timeout=5)
        collector_proc.wait(timeout=5)
        reset_faults()
        sys.exit(1)

    reset_faults()


def print_dataset_report() -> None:
    stats = defaultdict(
        lambda: {
            "rows": 0,
            "leak": 0,
            "cpu_fault": 0,
            "sla": 0,
            "max_rps": 0.0,
            "max_mem": 0.0,
            "max_cpu": 0.0,
            "max_p95": 0.0,
        }
    )
    with open(OUTPUT_CSV, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            s = stats[row["scenario"]]
            s["rows"] += 1
            s["leak"] += int(row["fault_memory_leak"])
            s["cpu_fault"] += int(row["fault_cpu_spike"])
            s["sla"] += int(row["sla_breach"])
            s["max_rps"] = max(s["max_rps"], float(row["rps_pay"]))
            s["max_mem"] = max(s["max_mem"], float(row["mem_mb"]))
            s["max_cpu"] = max(s["max_cpu"], float(row["cpu_util_pct"]))
            s["max_p95"] = max(s["max_p95"], float(row["p95_latency_ms"]))

    print("\n=== Final Custom AegisOps Dataset Verification ===")
    for name, s in stats.items():
        print(
            f"  {name:16s} | rows={s['rows']:3d} | mem_leak_rows={s['leak']:2d} | "
            f"cpu_spike_rows={s['cpu_fault']:2d} | sla_breach={s['sla']:2d} | "
            f"max_rps={s['max_rps']:5.1f} | max_mem={s['max_mem']:5.1f}MB | "
            f"max_cpu={s['max_cpu']:5.1f}% | max_p95={s['max_p95']:5.1f}ms"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Record surge + bill_shock_demo dataset")
    parser.add_argument("--full", action="store_true", help="Run full 10-minute schedule instead of 3.5-minute fast mode")
    args = parser.parse_args()
    fast = not args.full

    if fast:
        run_phase("surge", duration_sec=85, locust_args=[], append=False, fast_mode=True)
        print("\n[ORCHESTRATOR] Cooling down for 15s...")
        time.sleep(15)
        run_phase(
            "bill_shock_demo",
            duration_sec=112,
            locust_args=["-u", "15", "-r", "5", "-t", "110s"],
            append=True,
            fast_mode=True,
        )
    else:
        run_phase("surge", duration_sec=340, locust_args=[], append=False, fast_mode=False)
        print("\n[ORCHESTRATOR] Cooling down for 20s...")
        time.sleep(20)
        run_phase(
            "bill_shock_demo",
            duration_sec=250,
            locust_args=["-u", "15", "-r", "5", "-t", "4m"],
            append=True,
            fast_mode=False,
        )

    print_dataset_report()
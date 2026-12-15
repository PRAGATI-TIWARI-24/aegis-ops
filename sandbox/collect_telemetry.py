import argparse
import csv
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


PROMQL_QUERIES = {
    "cpu_percent": "payment_process_cpu_percent",
    "mem_mb": "payment_process_memory_mb",
    "mem_percent": "payment_process_memory_percent",
    "leaked_mem_mb": "payment_leaked_memory_mb",
    "rps_pay": 'sum(rate(payment_requests_total{endpoint="/pay"}[20s]))',
    "rps_total": "sum(rate(payment_requests_total[20s]))",
    "p50_latency_ms": (
        'histogram_quantile(0.50, '
        'sum(rate(payment_request_latency_seconds_bucket{endpoint="/pay"}[30s])) by (le)) * 1000'
    ),
    "p95_latency_ms": (
        'histogram_quantile(0.95, '
        'sum(rate(payment_request_latency_seconds_bucket{endpoint="/pay"}[30s])) by (le)) * 1000'
    ),
    "fault_memory_leak": 'payment_fault_active{fault_type="memory_leak"}',
    "fault_cpu_spike": 'payment_fault_active{fault_type="cpu_spike"}',
}

CSV_HEADERS = [
    "timestamp_utc",
    "elapsed_sec",
    "scenario",
    "cpu_percent",
    "cpu_util_pct",
    "mem_mb",
    "mem_percent",
    "leaked_mem_mb",
    "rps_pay",
    "rps_total",
    "p50_latency_ms",
    "p95_latency_ms",
    "sla_breach",
    "fault_memory_leak",
    "fault_cpu_spike",
    "fault_active",
]


def query_prometheus(prom_url: str, promql: str, timeout: float = 3.0) -> float:
    """Executes an instant PromQL query and returns a finite float (0.0 on empty/NaN)."""
    params = urllib.parse.urlencode({"query": promql})
    url = f"{prom_url.rstrip('/')}/api/v1/query?{params}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return 0.0

    if payload.get("status") != "success":
        return 0.0

    results = payload.get("data", {}).get("result", [])
    if not results:
        return 0.0

    try:
        val = float(results[0]["value"][1])
    except (KeyError, IndexError, TypeError, ValueError):
        return 0.0

    return val if math.isfinite(val) else 0.0


def verify_prometheus(prom_url: str) -> None:
    """Checks that Prometheus is reachable and scraping payment-service."""
    url = f"{prom_url.rstrip('/')}/api/v1/query?query=up%7Bjob%3D%22payment-service%22%7D"
    try:
        with urllib.request.urlopen(url, timeout=3.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(
            f"Prometheus reachable nahi hai ({prom_url}). "
            "Check karo ki `docker compose -f sandbox/docker-compose.yml up -d` chal raha hai."
        ) from exc

    results = payload.get("data", {}).get("result", [])
    if not results or results[0]["value"][1] != "1":
        raise RuntimeError(
            "Prometheus chal raha hai, par `payment-service` target UP nahi hai. "
            "http://localhost:9090/targets verify karo."
        )


def collect(args) -> None:
    verify_prometheus(args.prom_url)

    out_path: Path = args.output or Path(f"ml/data/raw/aegisops_custom/{args.scenario}_telemetry.csv")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    mode = "a" if args.append else "w"
    write_header = (not args.append) or (not out_path.exists()) or (out_path.stat().st_size == 0)

    print(f"[INFO] Prometheus OK ({args.prom_url}) | Target: payment-service UP")
    print(f"[INFO] Scenario: '{args.scenario}' | Interval: {args.interval}s | Output: {out_path}")
    if args.duration > 0:
        print(f"[INFO] Auto-stop after {args.duration}s (Ctrl+C to stop early)\n")
    else:
        print("[INFO] Recording until Ctrl+C...\n")

    start_mono = time.monotonic()
    next_tick = start_mono
    rows_written = 0
    fault_rows = 0
    sla_breach_rows = 0

    with open(out_path, mode=mode, newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_HEADERS)
        if write_header:
            writer.writeheader()
            f.flush()

        try:
            while True:
                now_mono = time.monotonic()
                elapsed = round(now_mono - start_mono, 1)
                if args.duration > 0 and elapsed > args.duration:
                    break

                snapshot = {
                    name: query_prometheus(args.prom_url, promql)
                    for name, promql in PROMQL_QUERIES.items()
                }

                cpu_raw = round(snapshot["cpu_percent"], 2)
                cpu_util = round(min(cpu_raw / args.cpu_limit_cores, 100.0), 2)
                mem_mb = round(snapshot["mem_mb"], 2)
                mem_pct = round(snapshot["mem_percent"], 2)
                leaked_mb = round(snapshot["leaked_mem_mb"], 2)
                rps_pay = round(snapshot["rps_pay"], 2)
                rps_total = round(snapshot["rps_total"], 2)
                p50_ms = round(snapshot["p50_latency_ms"], 2)
                p95_ms = round(snapshot["p95_latency_ms"], 2)

                leak_flag = 1 if snapshot["fault_memory_leak"] >= 0.5 else 0
                cpu_flag = 1 if snapshot["fault_cpu_spike"] >= 0.5 else 0
                fault_any = 1 if (leak_flag or cpu_flag) else 0
                sla_breach = 1 if p95_ms > args.sla_ms else 0

                row = {
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "elapsed_sec": elapsed,
                    "scenario": args.scenario,
                    "cpu_percent": cpu_raw,
                    "cpu_util_pct": cpu_util,
                    "mem_mb": mem_mb,
                    "mem_percent": mem_pct,
                    "leaked_mem_mb": leaked_mb,
                    "rps_pay": rps_pay,
                    "rps_total": rps_total,
                    "p50_latency_ms": p50_ms,
                    "p95_latency_ms": p95_ms,
                    "sla_breach": sla_breach,
                    "fault_memory_leak": leak_flag,
                    "fault_cpu_spike": cpu_flag,
                    "fault_active": fault_any,
                }

                writer.writerow(row)
                f.flush()

                rows_written += 1
                fault_rows += fault_any
                sla_breach_rows += sla_breach

                badges = []
                if leak_flag:
                    badges.append("MEM_LEAK")
                if cpu_flag:
                    badges.append("CPU_SPIKE")
                state_label = "+".join(badges) if badges else "CLEAN"

                print(
                    f"[{elapsed:5.0f}s] CPU: {cpu_util:5.1f}% (raw {cpu_raw:5.1f}%) | "
                    f"MEM: {mem_pct:5.1f}% ({mem_mb:5.1f} MB) | "
                    f"RPS: {rps_pay:5.1f} | P95: {p95_ms:6.1f} ms | {state_label}"
                )

                next_tick += args.interval
                sleep_for = next_tick - time.monotonic()
                if sleep_for > 0:
                    time.sleep(sleep_for)

        except KeyboardInterrupt:
            print("\n[INFO] Stopped by user.")

    print("\n=== Collection Summary ===")
    print(f"  Saved CSV       : {out_path}")
    print(f"  Rows Recorded   : {rows_written}")
    print(f"  Fault Rows      : {fault_rows}")
    print(f"  SLA Breach Rows : {sla_breach_rows} (threshold: {args.sla_ms} ms)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Collect 5s Prometheus telemetry into custom AegisOps FinOps CSV")
    parser.add_argument("--prom-url", type=str, default="http://localhost:9090")
    parser.add_argument(
        "--scenario",
        type=str,
        default="bill_shock_demo",
        help="Tag written into the scenario column (e.g. surge, bill_shock_demo, manual)",
    )
    parser.add_argument("--interval", type=float, default=5.0, help="Scrape polling interval in seconds")
    parser.add_argument("--duration", type=int, default=0, help="Total recording duration in seconds (0 = until Ctrl+C)")
    parser.add_argument("--cpu-limit-cores", type=float, default=1.5, help="Docker container CPU limit for 0-100% scaling")
    parser.add_argument("--sla-ms", type=float, default=200.0, help="P95 latency SLA threshold in milliseconds")
    parser.add_argument("--output", type=Path, default=None, help="Custom output CSV path")
    parser.add_argument("--append", action="store_true", help="Append to existing CSV instead of overwriting")
    args = parser.parse_args()

    collect(args)
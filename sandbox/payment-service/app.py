import asyncio
import gc
import math
import os
import random
import threading
import time
import uuid
from contextlib import asynccontextmanager

import psutil
from fastapi import FastAPI, Query, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from pydantic import BaseModel

# --- Prometheus Metrics ---
REQUEST_COUNT = Counter(
    "payment_requests_total",
    "Total payment service HTTP requests",
    ["endpoint", "status"],
)
REQUEST_LATENCY = Histogram(
    "payment_request_latency_seconds",
    "Request latency in seconds",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)
PROCESS_CPU_PCT = Gauge(
    "payment_process_cpu_percent",
    "Process CPU utilization percentage (psutil)",
)
PROCESS_MEM_MB = Gauge(
    "payment_process_memory_mb",
    "Process resident memory (RSS) in MB",
)
PROCESS_MEM_PCT = Gauge(
    "payment_process_memory_percent",
    "Process memory utilization against configured container limit",
)
LEAKED_MEM_MB = Gauge(
    "payment_leaked_memory_mb",
    "Artificially leaked memory currently retained in MB",
)
FAULT_ACTIVE = Gauge(
    "payment_fault_active",
    "Ground-truth indicator (1=active, 0=inactive) for injected faults",
    ["fault_type"],
)

MEM_LIMIT_MB = float(os.getenv("CONTAINER_MEM_LIMIT_MB", "768"))

# --- Shared Fault State ---
_state_lock = threading.Lock()
_leak_buffers: list[bytearray] = []
_leak_stop_event = threading.Event()
_cpu_stop_event = threading.Event()
_active_faults = {"memory_leak": False, "cpu_spike": False}


def _memory_leak_worker(mb_per_sec: int, max_mb: int) -> None:
    FAULT_ACTIVE.labels(fault_type="memory_leak").set(1)
    try:
        while not _leak_stop_event.is_set():
            with _state_lock:
                current_leaked = len(_leak_buffers)
                if current_leaked >= max_mb:
                    break
                to_add = min(mb_per_sec, max_mb - current_leaked)
                for _ in range(to_add):
                    # Allocate and touch pages so OS commits real RSS memory
                    chunk = bytearray(1024 * 1024)
                    chunk[0] = 1
                    chunk[-1] = 1
                    _leak_buffers.append(chunk)
                LEAKED_MEM_MB.set(len(_leak_buffers))
            _leak_stop_event.wait(1.0)
    finally:
        # Fault stays marked active while leaked memory remains allocated
        with _state_lock:
            is_still_leaking = len(_leak_buffers) > 0
            _active_faults["memory_leak"] = is_still_leaking
            FAULT_ACTIVE.labels(fault_type="memory_leak").set(1 if is_still_leaking else 0)


def _cpu_burn_loop(end_time: float) -> None:
    x = 1.0001
    while time.time() < end_time and not _cpu_stop_event.is_set():
        for _ in range(50_000):
            x = math.sqrt(x * 1.000001 + 0.12345)
        if x > 1e9:
            x = 1.0001


def _cpu_spike_manager(duration_sec: int, workers: int) -> None:
    FAULT_ACTIVE.labels(fault_type="cpu_spike").set(1)
    end_time = time.time() + duration_sec
    threads = [
        threading.Thread(target=_cpu_burn_loop, args=(end_time,), daemon=True)
        for _ in range(workers)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    with _state_lock:
        _active_faults["cpu_spike"] = False
        FAULT_ACTIVE.labels(fault_type="cpu_spike").set(0)


async def _telemetry_sampler() -> None:
    proc = psutil.Process(os.getpid())
    proc.cpu_percent(interval=None)  # prime CPU counter
    while True:
        cpu = proc.cpu_percent(interval=None)
        rss_mb = proc.memory_info().rss / (1024 * 1024)
        PROCESS_CPU_PCT.set(round(cpu, 2))
        PROCESS_MEM_MB.set(round(rss_mb, 2))
        PROCESS_MEM_PCT.set(round(min((rss_mb / MEM_LIMIT_MB) * 100.0, 100.0), 2))
        await asyncio.sleep(1.0)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    FAULT_ACTIVE.labels(fault_type="memory_leak").set(0)
    FAULT_ACTIVE.labels(fault_type="cpu_spike").set(0)
    LEAKED_MEM_MB.set(0)
    sampler_task = asyncio.create_task(_telemetry_sampler())
    yield
    sampler_task.cancel()


app = FastAPI(title="AegisOps Payment Service (Fault-Injectable)", lifespan=lifespan)


class PaymentRequest(BaseModel):
    amount: float = 499.0
    currency: str = "INR"
    user_id: str = "cust_001"


@app.get("/health")
def health():
    return {"status": "ok", "service": "payment-service", "active_faults": _active_faults}


@app.post("/pay")
def process_payment(req: PaymentRequest):
    start = time.perf_counter()

    # Realistic payment validation + light CPU hashing work
    work_iters = random.randint(8_000, 18_000)
    acc = 0.0
    for i in range(1, work_iters):
        acc += math.log(i)

    # Simulate realistic SLA latency degradation when memory pressure or CPU bug is active
    with _state_lock:
        leaked = len(_leak_buffers)
        cpu_bug = _active_faults["cpu_spike"]

    extra_delay = 0.0
    if leaked > 200:
        extra_delay += (leaked - 200) * 0.0008
    if cpu_bug:
        extra_delay += random.uniform(0.08, 0.25)

    time.sleep(random.uniform(0.015, 0.045) + extra_delay)

    elapsed = time.perf_counter() - start
    REQUEST_COUNT.labels(endpoint="/pay", status="200").inc()
    REQUEST_LATENCY.labels(endpoint="/pay").observe(elapsed)

    return {
        "transaction_id": f"tx_{uuid.uuid4().hex[:10]}",
        "status": "approved",
        "amount": req.amount,
        "currency": req.currency,
        "latency_ms": round(elapsed * 1000, 2),
    }


@app.post("/fault/memory-leak")
def trigger_memory_leak(
    mb_per_sec: int = Query(default=12, ge=1, le=50),
    max_mb: int = Query(default=420, ge=20, le=600),
):
    with _state_lock:
        if _active_faults["memory_leak"]:
            return {"status": "already_running", "leaked_mb": len(_leak_buffers)}
        _leak_stop_event.clear()
        _active_faults["memory_leak"] = True

    threading.Thread(
        target=_memory_leak_worker,
        args=(mb_per_sec, max_mb),
        daemon=True,
    ).start()
    return {
        "status": "memory_leak_started",
        "mb_per_sec": mb_per_sec,
        "max_mb": max_mb,
    }


@app.post("/fault/cpu-spike")
def trigger_cpu_spike(
    duration_sec: int = Query(default=60, ge=5, le=300),
    workers: int = Query(default=2, ge=1, le=4),
):
    with _state_lock:
        if _active_faults["cpu_spike"]:
            return {"status": "already_running"}
        _cpu_stop_event.clear()
        _active_faults["cpu_spike"] = True

    threading.Thread(
        target=_cpu_spike_manager,
        args=(duration_sec, workers),
        daemon=True,
    ).start()
    return {
        "status": "cpu_spike_started",
        "duration_sec": duration_sec,
        "workers": workers,
    }


@app.post("/fault/reset")
def reset_faults():
    _leak_stop_event.set()
    _cpu_stop_event.set()
    with _state_lock:
        freed_mb = len(_leak_buffers)
        _leak_buffers.clear()
        _active_faults["memory_leak"] = False
        _active_faults["cpu_spike"] = False

    gc.collect()
    LEAKED_MEM_MB.set(0)
    FAULT_ACTIVE.labels(fault_type="memory_leak").set(0)
    FAULT_ACTIVE.labels(fault_type="cpu_spike").set(0)
    return {"status": "all_faults_cleared", "freed_mb": freed_mb}


@app.get("/fault/status")
def fault_status():
    proc = psutil.Process(os.getpid())
    rss_mb = proc.memory_info().rss / (1024 * 1024)
    return {
        "active_faults": _active_faults,
        "leaked_mb": len(_leak_buffers),
        "rss_mb": round(rss_mb, 2),
        "mem_limit_mb": MEM_LIMIT_MB,
    }


@app.get("/metrics")
def metrics():
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
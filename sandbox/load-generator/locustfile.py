import os
import random
import threading
import time
import urllib.request

from locust import HttpUser, LoadTestShape, between, events, task

SCENARIO = os.getenv("AEGIS_SCENARIO", "manual").lower()
TARGET_HOST = os.getenv("AEGIS_TARGET_HOST", "http://localhost:8001")
FAST_MODE = os.getenv("AEGIS_FAST_MODE", "1") == "1"


def _post_fault(path: str) -> None:
    req = urllib.request.Request(f"{TARGET_HOST}{path}", method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            print(f"[SCENARIO] POST {path} -> {resp.status}")
    except Exception as exc:
        print(f"[SCENARIO] Fault trigger failed ({path}): {exc}")


class PaymentCustomer(HttpUser):
    wait_time = between(0.2, 0.8)

    @task(8)
    def checkout_payment(self):
        payload = {
            "amount": round(random.uniform(199.0, 4999.0), 2),
            "currency": "INR",
            "user_id": f"cust_{random.randint(1, 5000)}",
        }
        self.client.post("/pay", json=payload, name="/pay")

    @task(1)
    def check_health(self):
        self.client.get("/health", name="/health")


if SCENARIO == "surge":
    class FlashSaleSurgeShape(LoadTestShape):
        """
        Genuine traffic wave:
        FAST_MODE=1 -> 80s compact wave | FAST_MODE=0 -> 330s full wave.
        """
        stages = (
            [
                {"duration": 15, "users": 10, "spawn_rate": 10},
                {"duration": 40, "users": 50, "spawn_rate": 15},
                {"duration": 65, "users": 95, "spawn_rate": 20},
                {"duration": 80, "users": 15, "spawn_rate": 15},
            ]
            if FAST_MODE
            else [
                {"duration": 60, "users": 10, "spawn_rate": 5},
                {"duration": 120, "users": 45, "spawn_rate": 10},
                {"duration": 210, "users": 100, "spawn_rate": 15},
                {"duration": 270, "users": 30, "spawn_rate": 10},
                {"duration": 330, "users": 10, "spawn_rate": 5},
            ]
        )

        def tick(self):
            run_time = self.get_run_time()
            for stage in self.stages:
                if run_time < stage["duration"]:
                    return (stage["users"], stage["spawn_rate"])
            return None


if SCENARIO == "bill_shock_demo":
    @events.test_start.add_listener
    def _run_fault_timeline(environment, **kwargs):
        def _timeline():
            if FAST_MODE:
                print("[SCENARIO] Fast Bill-Shock Timeline (~110s: Leak + CPU Spike)")
                _post_fault("/fault/reset")
                time.sleep(15)  # 15s clean baseline

                print("[SCENARIO] Injecting Memory Leak (18 MB/s up to 400 MB)...")
                _post_fault("/fault/memory-leak?mb_per_sec=18&max_mb=400")
                time.sleep(40)

                print("[SCENARIO] Clearing Memory Leak -> Cooldown (15s)...")
                _post_fault("/fault/reset")
                time.sleep(15)

                print("[SCENARIO] Injecting CPU Spike (35s, 2 workers)...")
                _post_fault("/fault/cpu-spike?duration_sec=35&workers=2")
                time.sleep(38)

                _post_fault("/fault/reset")
                print("[SCENARIO] Fast Bill-Shock Timeline Complete.")
            else:
                print("[SCENARIO] Full Bill-Shock Timeline (240s)")
                _post_fault("/fault/reset")
                time.sleep(45)

                _post_fault("/fault/memory-leak?mb_per_sec=12&max_mb=380")
                time.sleep(75)

                _post_fault("/fault/reset")
                time.sleep(40)

                _post_fault("/fault/cpu-spike?duration_sec=60&workers=2")
                time.sleep(75)

                _post_fault("/fault/reset")
                print("[SCENARIO] Full Bill-Shock Timeline Complete.")

        threading.Thread(target=_timeline, daemon=True).start()
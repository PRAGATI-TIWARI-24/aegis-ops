import json
import math
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
import torch

from ml.models.forecaster import WorkloadBiLSTM


class PyTorchWorkloadForecaster:
    """
    Loads the trained Alibaba-2018 Residual WorkloadBiLSTM (.pt) and MinMaxScaler (.joblib)
    for live MPS/CPU proactive CPU & Memory peak forecasting inside AegisOps.
    """

    def __init__(
        self,
        weights_path: Path = Path("ml/artifacts/forecaster_bilstm.pt"),
        scaler_path: Path = Path("ml/artifacts/scaler_forecaster.joblib"),
        meta_path: Path = Path("ml/artifacts/forecaster_bilstm_meta.json"),
        device_pref: str = "auto",
    ):
        self.weights_path = weights_path
        self.scaler_path = scaler_path
        self.meta_path = meta_path
        self.device = self._resolve_device(device_pref)

        self.model: WorkloadBiLSTM | None = None
        self.target_scaler = None
        self.input_window: int = 24
        self.horizon: int = 3
        self.ready: bool = False
        self.load_error: str | None = None

        self._load_artifacts()

    @staticmethod
    def _resolve_device(device_pref: str) -> torch.device:
        if device_pref != "auto":
            return torch.device(device_pref)
        if torch.cuda.is_available():
            return torch.device("cuda")
        if torch.backends.mps.is_available():
            return torch.device("mps")
        return torch.device("cpu")

    def _load_artifacts(self) -> None:
        if not (self.weights_path.exists() and self.scaler_path.exists()):
            self.load_error = (
                f"Missing artifacts: {self.weights_path} or {self.scaler_path}"
            )
            return

        try:
            meta = {}
            if self.meta_path.exists():
                with open(self.meta_path, encoding="utf-8") as f:
                    meta = json.load(f)

            self.input_window = int(meta.get("input_window", 24))
            self.horizon = int(meta.get("horizon", 3))

            model = WorkloadBiLSTM(
                input_dim=int(meta.get("input_dim", 7)),
                target_dim=int(meta.get("target_dim", 3)),
                input_window=self.input_window,
                hidden_dim=int(meta.get("hidden_dim", 48)),
                num_layers=int(meta.get("num_layers", 1)),
                horizon=self.horizon,
                dropout=float(meta.get("dropout", 0.2)),
            )

            state = torch.load(
                self.weights_path,
                map_location=self.device,
                weights_only=True,
            )
            model.load_state_dict(state)
            model.to(self.device)
            model.eval()

            self.target_scaler = joblib.load(self.scaler_path)
            self.model = model
            self.ready = True
        except Exception as exc:
            self.load_error = str(exc)
            self.ready = False

    @property
    def backend_label(self) -> str:
        if self.ready:
            return f"pytorch_bilstm_{self.device.type}"
        return "linear_fallback"

    @staticmethod
    def _parse_hour_float(timestamp_utc: str) -> float:
        try:
            dt = datetime.fromisoformat(timestamp_utc.replace("Z", "+00:00"))
        except Exception:
            dt = datetime.now(timezone.utc)
        return dt.hour + (dt.minute / 60.0)

    def predict_peak_cpu_mem(self, history_points: list) -> tuple[float, float] | None:
        """
        Accepts recent TelemetryPoint history (1..N points), pads left to `input_window=24`,
        builds the 7-feature tensor matching Alibaba preprocessing, and returns
        (predicted_peak_cpu_pct, predicted_peak_mem_pct) over the next `horizon=3` steps.
        """
        if not self.ready or self.model is None or self.target_scaler is None or not history_points:
            return None

        # Left-pad with earliest observed sample during cold start (< 24 points)
        pts = list(history_points[-self.input_window :])
        if len(pts) < self.input_window:
            pts = [pts[0]] * (self.input_window - len(pts)) + pts

        # 1. Build 3 primary targets: [cpu_util_pct, mem_percent, proxy_disk_io_pct]
        raw_targets = np.array(
            [
                [
                    float(p.cpu_util_pct),
                    float(p.mem_percent),
                    min(100.0, max(2.0, float(p.rps_pay) * 0.15)),  # lightweight I/O proxy
                ]
                for p in pts
            ],
            dtype=np.float32,
        )

        # 2. Domain-shift alignment: keep exact window delta trajectory while anchoring
        #    the current step inside the Alibaba scaler's trained [data_min_, data_max_] range.
        data_min = self.target_scaler.data_min_.astype(np.float32)
        data_max = self.target_scaler.data_max_.astype(np.float32)
        anchor_clamped = np.clip(raw_targets[-1], data_min, data_max)
        domain_offset = anchor_clamped - raw_targets[-1]

        shifted_targets = raw_targets + domain_offset
        scaled_targets = self.target_scaler.transform(shifted_targets).astype(np.float32)
        scaled_targets = np.clip(scaled_targets, -0.25, 1.25)

        # 3. Auxiliary network-rate delta proxy from RPS changes (normalized to [-1, 1])
        rps_series = np.array([float(p.rps_pay) for p in pts], dtype=np.float32)
        rps_delta = np.diff(rps_series, prepend=rps_series[0])
        net_delta = np.clip(rps_delta / 50.0, -1.0, 1.0).reshape(-1, 1)
        aux_net = np.hstack([net_delta, net_delta * 0.85]).astype(np.float32)

        # 4. Cyclical time-of-day encoding: [sin_hour, cos_hour]
        hours = np.array([self._parse_hour_float(p.timestamp_utc) for p in pts], dtype=np.float32)
        sin_h = np.sin(2.0 * math.pi * hours / 24.0).reshape(-1, 1)
        cos_h = np.cos(2.0 * math.pi * hours / 24.0).reshape(-1, 1)

        # Final tensor shape: (1, 24, 7)
        window_7f = np.hstack([scaled_targets, aux_net, sin_h, cos_h]).astype(np.float32)
        x_tensor = torch.from_numpy(window_7f).unsqueeze(0).to(self.device)

        with torch.no_grad():
            peak_scaled = self.model.predict_peak_demand(x_tensor).cpu().numpy()  # (1, 3)

        peak_shifted = self.target_scaler.inverse_transform(peak_scaled)[0]
        peak_real = np.clip(peak_shifted - domain_offset, 0.0, 100.0)

        return round(float(peak_real[0]), 2), round(float(peak_real[1]), 2)
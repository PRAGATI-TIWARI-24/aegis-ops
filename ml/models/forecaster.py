import torch
import torch.nn as nn


class WorkloadBiLSTM(nn.Module):
    """
    Shift-Invariant Residual Bi-LSTM + Temporal Attention + Linear Skip Forecaster.
    Predicts future deltas on top of the last observed telemetry step to beat
    persistence baselines under real-world datacenter distribution shift.
    """

    def __init__(
        self,
        input_dim: int = 7,
        target_dim: int = 3,
        input_window: int = 24,
        hidden_dim: int = 48,
        num_layers: int = 1,
        horizon: int = 3,
        dropout: float = 0.2,
    ):
        super().__init__()
        self.target_dim = target_dim
        self.input_window = input_window
        self.horizon = horizon

        # 1. Shift-invariant per-channel linear shortcut (NLinear-style trend capture)
        self.linear_skip = nn.Linear(input_window, horizon)
        nn.init.zeros_(self.linear_skip.bias)
        nn.init.normal_(self.linear_skip.weight, mean=0.0, std=0.02)

        # 2. Bi-LSTM takes both raw features (operating level + time) and relative trajectory
        self.lstm = nn.LSTM(
            input_size=input_dim + target_dim,
            hidden_size=hidden_dim,
            num_layers=num_layers,
            batch_first=True,
            bidirectional=True,
            dropout=dropout if num_layers > 1 else 0.0,
        )

        self.attn = nn.Sequential(
            nn.Linear(hidden_dim * 2, hidden_dim),
            nn.Tanh(),
            nn.Linear(hidden_dim, 1),
        )

        self.head = nn.Sequential(
            nn.Linear(hidden_dim * 4, hidden_dim * 2),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(hidden_dim * 2, horizon * target_dim),
        )
        # Near-zero init on final delta layer so training starts near persistence baseline
        nn.init.zeros_(self.head[-1].bias)
        nn.init.normal_(self.head[-1].weight, mean=0.0, std=0.01)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: (B, input_window, input_dim); first target_dim cols are [cpu, mem, disk_io]
        last_obs = x[:, -1:, : self.target_dim]               # (B, 1, 3)
        rel_targets = x[:, :, : self.target_dim] - last_obs   # (B, T, 3)

        # Linear shortcut delta per target channel
        linear_delta = self.linear_skip(rel_targets.transpose(1, 2)).transpose(1, 2)  # (B, H, 3)

        # Deep nonlinear residual delta
        lstm_in = torch.cat([x, rel_targets], dim=-1)         # (B, T, input_dim + 3)
        lstm_out, _ = self.lstm(lstm_in)                      # (B, T, 2*H_dim)

        attn_weights = torch.softmax(self.attn(lstm_out), dim=1)
        context = torch.sum(lstm_out * attn_weights, dim=1)
        last_step = lstm_out[:, -1, :]

        fused = torch.cat([context, last_step], dim=-1)
        deep_delta = self.head(fused).view(-1, self.horizon, self.target_dim)

        return last_obs + linear_delta + deep_delta

    @torch.no_grad()
    def predict_peak_demand(self, x: torch.Tensor) -> torch.Tensor:
        """Returns peak predicted [cpu, mem, disk_io] across the upcoming horizon."""
        preds = self.forward(x)
        peak, _ = torch.max(preds, dim=1)
        return peak
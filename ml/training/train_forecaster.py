import argparse
import json
import sys
from pathlib import Path

import joblib
import mlflow
import numpy as np
import torch
import torch.nn as nn
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from torch.utils.data import DataLoader, Dataset
from tqdm import tqdm

sys.path.append(str(Path(__file__).resolve().parents[2]))
from ml.models.forecaster import WorkloadBiLSTM


class ForecastWindowDataset(Dataset):
    """Maps past `input_window` steps (7 feats) -> next `horizon` steps (3 targets: cpu, mem, disk_io)."""

    def __init__(self, data: np.ndarray, input_window: int = 24, horizon: int = 3, target_dim: int = 3):
        self.data = torch.tensor(data, dtype=torch.float32)
        self.input_window = input_window
        self.horizon = horizon
        self.target_dim = target_dim

    def __len__(self) -> int:
        return len(self.data) - self.input_window - self.horizon + 1

    def __getitem__(self, idx: int):
        x = self.data[idx : idx + self.input_window]
        y = self.data[idx + self.input_window : idx + self.input_window + self.horizon, : self.target_dim]
        return x, y


class AsymmetricHuberLoss(nn.Module):
    """
    Robust Huber (SmoothL1) loss for noisy cloud traces.
    Default underpredict_weight=1.0 gives unbiased point forecasts;
    values above 1.0 enable SLA-bias ablation studies.
    """

    def __init__(self, underpredict_weight: float = 1.0, beta: float = 0.08):
        super().__init__()
        self.underpredict_weight = underpredict_weight
        self.huber = nn.SmoothL1Loss(reduction="none", beta=beta)

    def forward(self, pred: torch.Tensor, target: torch.Tensor) -> torch.Tensor:
        raw_loss = self.huber(pred, target)
        if self.underpredict_weight == 1.0:
            return raw_loss.mean()
        weights = torch.where(target > pred, self.underpredict_weight, 1.0)
        return (weights * raw_loss).mean()


def get_device(device_arg: str = "auto") -> torch.device:
    if device_arg != "auto":
        return torch.device(device_arg)
    if torch.cuda.is_available():
        return torch.device("cuda")
    if torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


def compute_metrics(y_true: np.ndarray, y_pred: np.ndarray, prefix: str = "") -> dict:
    cpu_true, cpu_pred = y_true[:, :, 0].ravel(), y_pred[:, :, 0].ravel()
    mem_true, mem_pred = y_true[:, :, 1].ravel(), y_pred[:, :, 1].ravel()
    disk_true, disk_pred = y_true[:, :, 2].ravel(), y_pred[:, :, 2].ravel()

    peak_cpu_true = y_true[:, :, 0].max(axis=1)
    peak_cpu_pred = y_pred[:, :, 0].max(axis=1)

    return {
        f"{prefix}cpu_rmse": float(np.sqrt(mean_squared_error(cpu_true, cpu_pred))),
        f"{prefix}cpu_mae": float(mean_absolute_error(cpu_true, cpu_pred)),
        f"{prefix}cpu_mape_pct": float(
            np.mean(np.abs((cpu_true - cpu_pred) / np.clip(cpu_true, 1.0, None))) * 100.0
        ),
        f"{prefix}cpu_r2": float(r2_score(cpu_true, cpu_pred)),
        f"{prefix}peak_cpu_mae": float(mean_absolute_error(peak_cpu_true, peak_cpu_pred)),
        f"{prefix}mem_rmse": float(np.sqrt(mean_squared_error(mem_true, mem_pred))),
        f"{prefix}disk_rmse": float(np.sqrt(mean_squared_error(disk_true, disk_pred))),
    }


def predict_loader(model: nn.Module, loader: DataLoader, device: torch.device):
    model.eval()
    preds, trues, last_inputs = [], [], []
    with torch.no_grad():
        for x, y in loader:
            x = x.to(device)
            out = model(x)
            preds.append(out.cpu().numpy())
            trues.append(y.numpy())
            last_inputs.append(x[:, -1:, :3].cpu().numpy())
    return (
        np.concatenate(preds, axis=0),
        np.concatenate(trues, axis=0),
        np.concatenate(last_inputs, axis=0),
    )


def inverse_scale_3d(arr: np.ndarray, scaler) -> np.ndarray:
    n, h, c = arr.shape
    return scaler.inverse_transform(arr.reshape(-1, c)).reshape(n, h, c)


def train_and_evaluate(args):
    torch.manual_seed(args.seed)
    np.random.seed(args.seed)

    device = get_device(args.device)
    print(f"[INFO] Training Residual WorkloadBiLSTM on device: {device}")

    train_arr = np.load(args.processed_dir / "train.npy")
    val_arr = np.load(args.processed_dir / "val.npy")
    test_arr = np.load(args.processed_dir / "test.npy")
    scaler = joblib.load(args.artifacts_dir / "scaler_forecaster.joblib")

    train_ds = ForecastWindowDataset(train_arr, args.input_window, args.horizon)
    val_ds = ForecastWindowDataset(val_arr, args.input_window, args.horizon)
    test_ds = ForecastWindowDataset(test_arr, args.input_window, args.horizon)

    print(f"[INFO] Windows -> Train: {len(train_ds)} | Val: {len(val_ds)} | Test: {len(test_ds)}")

    train_loader = DataLoader(train_ds, batch_size=args.batch_size, shuffle=True)
    val_loader = DataLoader(val_ds, batch_size=args.batch_size, shuffle=False)
    test_loader = DataLoader(test_ds, batch_size=args.batch_size, shuffle=False)

    model = WorkloadBiLSTM(
        input_dim=train_arr.shape[1],
        target_dim=3,
        input_window=args.input_window,
        hidden_dim=args.hidden_dim,
        num_layers=args.num_layers,
        horizon=args.horizon,
        dropout=args.dropout,
    ).to(device)

    criterion = AsymmetricHuberLoss(underpredict_weight=args.underpredict_weight)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-3)
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(optimizer, mode="min", factor=0.5, patience=4)

    best_val_loss = float("inf")
    weights_path = args.artifacts_dir / "forecaster_bilstm.pt"
    args.artifacts_dir.mkdir(parents=True, exist_ok=True)

    mlflow.set_experiment("AegisOps_Forecaster_Alibaba2018")
    with mlflow.start_run(run_name=f"res_bilstm_w{args.input_window}_h{args.horizon}"):
        mlflow.log_params(
            {
                "architecture": "Residual_BiLSTM_NLinearSkip",
                "dataset": "alibaba_2018_real_300s",
                "device": device.type,
                "input_dim": int(train_arr.shape[1]),
                "input_window": args.input_window,
                "horizon": args.horizon,
                "hidden_dim": args.hidden_dim,
                "num_layers": args.num_layers,
                "dropout": args.dropout,
                "underpredict_weight": args.underpredict_weight,
                "epochs": args.epochs,
                "batch_size": args.batch_size,
                "lr": args.lr,
            }
        )

        for epoch in range(1, args.epochs + 1):
            model.train()
            train_loss = 0.0
            for x, y in tqdm(train_loader, desc=f"Epoch {epoch}/{args.epochs}", leave=False):
                x, y = x.to(device), y.to(device)
                optimizer.zero_grad()
                pred = model(x)
                loss = criterion(pred, y)
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
                optimizer.step()
                train_loss += loss.item()

            avg_train_loss = train_loss / len(train_loader)

            model.eval()
            val_loss = 0.0
            with torch.no_grad():
                for x, y in val_loader:
                    x, y = x.to(device), y.to(device)
                    val_loss += criterion(model(x), y).item()
            avg_val_loss = val_loss / len(val_loader)
            scheduler.step(avg_val_loss)

            mlflow.log_metrics({"train_loss": avg_train_loss, "val_loss": avg_val_loss}, step=epoch)
            marker = ""
            if avg_val_loss < best_val_loss:
                best_val_loss = avg_val_loss
                torch.save(model.state_dict(), weights_path)
                marker = " [BEST SAVED]"
            print(f"Epoch {epoch:02d} | Train Loss: {avg_train_loss:.6f} | Val Loss: {avg_val_loss:.6f}{marker}")

        # --- Final Evaluation on Test Set ---
        model.load_state_dict(torch.load(weights_path, map_location=device, weights_only=True))
        y_pred_scaled, y_true_scaled, last_in_scaled = predict_loader(model, test_loader, device)

        baseline_scaled = np.repeat(last_in_scaled, repeats=args.horizon, axis=1)

        y_pred_real = inverse_scale_3d(y_pred_scaled, scaler)
        y_true_real = inverse_scale_3d(y_true_scaled, scaler)
        baseline_real = inverse_scale_3d(baseline_scaled, scaler)

        model_metrics = compute_metrics(y_true_real, y_pred_real)
        base_metrics = compute_metrics(y_true_real, baseline_real, prefix="baseline_")

        rmse_gain_pct = (
            (base_metrics["baseline_cpu_rmse"] - model_metrics["cpu_rmse"])
            / base_metrics["baseline_cpu_rmse"]
            * 100.0
        )
        model_metrics["cpu_rmse_improvement_vs_baseline_pct"] = float(rmse_gain_pct)

        mlflow.log_metrics({**model_metrics, **base_metrics})

        print("\n=== AegisOps Residual Forecaster Test Results (Real Alibaba 2018 Trace) ===")
        print(f"  Bi-LSTM CPU RMSE    : {model_metrics['cpu_rmse']:.2f}%  (Baseline: {base_metrics['baseline_cpu_rmse']:.2f}%)")
        print(f"  Bi-LSTM CPU MAE     : {model_metrics['cpu_mae']:.2f}%  (Baseline: {base_metrics['baseline_cpu_mae']:.2f}%)")
        print(f"  Bi-LSTM Peak CPU MAE: {model_metrics['peak_cpu_mae']:.2f}%  (Baseline: {base_metrics['baseline_peak_cpu_mae']:.2f}%)")
        print(f"  Bi-LSTM CPU MAPE    : {model_metrics['cpu_mape_pct']:.2f}%  (Baseline: {base_metrics['baseline_cpu_mape_pct']:.2f}%)")
        print(f"  Bi-LSTM CPU R2      : {model_metrics['cpu_r2']:.4f}  (Baseline: {base_metrics['baseline_cpu_r2']:.4f})")
        print(f"  Bi-LSTM MEM RMSE    : {model_metrics['mem_rmse']:.2f}%  (Baseline: {base_metrics['baseline_mem_rmse']:.2f}%)")
        print(f"  Bi-LSTM Disk RMSE   : {model_metrics['disk_rmse']:.2f}%  (Baseline: {base_metrics['baseline_disk_rmse']:.2f}%)")
        print(f"  CPU RMSE Gain       : {rmse_gain_pct:+.2f}% vs Naive Persistence")

        meta_path = args.artifacts_dir / "forecaster_bilstm_meta.json"
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "architecture": "Residual_BiLSTM_NLinearSkip",
                    "dataset": "alibaba_2018_real_300s",
                    "step_seconds": 300,
                    "input_dim": int(train_arr.shape[1]),
                    "target_dim": 3,
                    "target_names": ["cpu_util_percent", "mem_util_percent", "disk_io_percent"],
                    "input_window": args.input_window,
                    "horizon": args.horizon,
                    "hidden_dim": args.hidden_dim,
                    "num_layers": args.num_layers,
                    "dropout": args.dropout,
                    "underpredict_weight": args.underpredict_weight,
                    "metrics": model_metrics,
                    "baseline_metrics": base_metrics,
                },
                f,
                indent=2,
            )
        print(f"\n[SAVED] Model weights -> {weights_path}")
        print(f"[SAVED] Inference meta -> {meta_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Train Residual Bi-LSTM Forecaster on Real Alibaba 2018 Trace")
    parser.add_argument("--processed-dir", type=Path, default=Path("ml/data/processed/alibaba"))
    parser.add_argument("--artifacts-dir", type=Path, default=Path("ml/artifacts"))
    parser.add_argument("--input-window", type=int, default=24, help="Past 5-min steps (24 = 2 hours)")
    parser.add_argument("--horizon", type=int, default=3, help="Future 5-min steps (3 = 15 mins)")
    parser.add_argument("--hidden-dim", type=int, default=48)
    parser.add_argument("--num-layers", type=int, default=1)
    parser.add_argument("--dropout", type=float, default=0.2)
    parser.add_argument("--underpredict-weight", type=float, default=1.0)
    parser.add_argument("--device", type=str, default="auto", choices=["auto", "cpu", "mps", "cuda"])
    parser.add_argument("--epochs", type=int, default=40)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--lr", type=float, default=1e-3)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    train_and_evaluate(args)
import argparse
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.preprocessing import MinMaxScaler


REQUIRED_COLS = [
    "cpu_util_percent",
    "mem_util_percent",
    "net_in",
    "net_out",
    "disk_io_percent",
]


def preprocess_alibaba_2018(args) -> None:
    if not args.csv_path.exists():
        raise FileNotFoundError(f"CSV file not found: {args.csv_path}")

    df = pd.read_csv(args.csv_path)
    df.columns = [c.strip().lower() for c in df.columns]

    missing = [c for c in REQUIRED_COLS if c not in df.columns]
    if missing:
        raise ValueError(f"Missing columns {missing}. Found: {list(df.columns)}")

    df = df[REQUIRED_COLS].apply(pd.to_numeric, errors="coerce").interpolate().bfill().ffill()

    # Reconstruct 5-minute (300s) timeline for diurnal cycle encoding
    timestamps = pd.date_range("2018-01-01", periods=len(df), freq=f"{args.step_seconds}s")
    hour_float = timestamps.hour + timestamps.minute / 60.0
    sin_hour = np.sin(2 * np.pi * hour_float / 24.0).to_numpy(dtype=np.float32).reshape(-1, 1)
    cos_hour = np.cos(2 * np.pi * hour_float / 24.0).to_numpy(dtype=np.float32).reshape(-1, 1)

    # Primary targets (0-100% scale): CPU, Memory, Disk I/O
    targets = df[["cpu_util_percent", "mem_util_percent", "disk_io_percent"]].to_numpy(dtype=np.float32)

    # Auxiliary network rate features (differenced to remove cumulative/slow drift)
    net_in_delta = df["net_in"].diff().fillna(0.0).to_numpy(dtype=np.float32).reshape(-1, 1)
    net_out_delta = df["net_out"].diff().fillna(0.0).to_numpy(dtype=np.float32).reshape(-1, 1)
    aux_net = np.hstack([net_in_delta, net_out_delta])

    # Strict chronological split: 70% Train / 15% Val / 15% Test
    n = len(df)
    train_end = int(n * 0.70)
    val_end = int(n * 0.85)

    # Fit scalers strictly on training split to prevent data leakage
    target_scaler = MinMaxScaler(feature_range=(0.0, 1.0))
    train_tgt = target_scaler.fit_transform(targets[:train_end]).astype(np.float32)
    val_tgt = target_scaler.transform(targets[train_end:val_end]).astype(np.float32)
    test_tgt = target_scaler.transform(targets[val_end:]).astype(np.float32)

    aux_scaler = MinMaxScaler(feature_range=(-1.0, 1.0))
    train_aux = aux_scaler.fit_transform(aux_net[:train_end]).astype(np.float32)
    val_aux = aux_scaler.transform(aux_net[train_end:val_end]).astype(np.float32)
    test_aux = aux_scaler.transform(aux_net[val_end:]).astype(np.float32)

    # 7 input features: [cpu, mem, disk_io, net_in_delta, net_out_delta, sin_hour, cos_hour]
    # First 3 columns always correspond to the 3 forecast targets
    train_feats = np.hstack([train_tgt, train_aux, sin_hour[:train_end], cos_hour[:train_end]])
    val_feats = np.hstack([val_tgt, val_aux, sin_hour[train_end:val_end], cos_hour[train_end:val_end]])
    test_feats = np.hstack([test_tgt, test_aux, sin_hour[val_end:], cos_hour[val_end:]])

    args.out_dir.mkdir(parents=True, exist_ok=True)
    args.artifacts_dir.mkdir(parents=True, exist_ok=True)

    np.save(args.out_dir / "train.npy", train_feats)
    np.save(args.out_dir / "val.npy", val_feats)
    np.save(args.out_dir / "test.npy", test_feats)
    joblib.dump(target_scaler, args.artifacts_dir / "scaler_forecaster.joblib")
    joblib.dump(aux_scaler, args.artifacts_dir / "scaler_forecaster_aux.joblib")

    print(f"[OK] Preprocessed real Alibaba 2018 trace ({n} steps @ {args.step_seconds}s interval)")
    print(f"     CPU range (train) : {targets[:train_end, 0].min():.2f}% to {targets[:train_end, 0].max():.2f}%")
    print(f"     MEM range (train) : {targets[:train_end, 1].min():.2f}% to {targets[:train_end, 1].max():.2f}%")
    print(f"     Splits -> Train: {train_feats.shape} | Val: {val_feats.shape} | Test: {test_feats.shape}")
    print(f"     Saved to -> {args.out_dir}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Preprocess real Alibaba 2018 5-min cluster trace")
    parser.add_argument(
        "--csv-path",
        type=Path,
        default=Path("ml/data/raw/alibaba/alibaba_2018_real.csv"),
    )
    parser.add_argument("--step-seconds", type=int, default=300)
    parser.add_argument("--out-dir", type=Path, default=Path("ml/data/processed/alibaba"))
    parser.add_argument("--artifacts-dir", type=Path, default=Path("ml/artifacts"))
    args = parser.parse_args()

    preprocess_alibaba_2018(args)
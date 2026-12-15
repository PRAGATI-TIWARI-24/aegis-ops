import argparse
from pathlib import Path
import joblib
import numpy as np
from sklearn.preprocessing import MinMaxScaler


def parse_interpretation_labels(label_file: Path, num_steps: int, num_feats: int) -> np.ndarray:
    """
    SMD interpretation_label format: 'start-end:col1,col2,...' (1-indexed feature columns).
    Returns binary matrix of shape (num_steps, num_feats) for HitRate@P% root-cause evaluation.
    """
    mask = np.zeros((num_steps, num_feats), dtype=np.int32)
    if not label_file.exists():
        return mask

    with open(label_file, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or ":" not in line:
                continue
            range_part, cols_part = line.split(":")
            start_idx, end_idx = map(int, range_part.split("-"))
            cols = [int(c) - 1 for c in cols_part.split(",") if c.strip()]

            start_idx = max(0, start_idx)
            end_idx = min(num_steps - 1, end_idx)
            valid_cols = [c for c in cols if 0 <= c < num_feats]
            if valid_cols and start_idx <= end_idx:
                mask[start_idx : end_idx + 1, valid_cols] = 1
    return mask


def preprocess_machine(raw_dir: Path, out_dir: Path, artifacts_dir: Path, machine: str) -> None:
    train_path = raw_dir / "train" / f"{machine}.txt"
    test_path = raw_dir / "test" / f"{machine}.txt"
    label_path = raw_dir / "test_label" / f"{machine}.txt"
    interp_path = raw_dir / "interpretation_label" / f"{machine}.txt"

    if not train_path.exists():
        raise FileNotFoundError(f"Dataset file not found: {train_path}")

    train_raw = np.loadtxt(train_path, delimiter=",", dtype=np.float32)
    test_raw = np.loadtxt(test_path, delimiter=",", dtype=np.float32)
    test_labels = np.loadtxt(label_path, delimiter=",", dtype=np.int32).reshape(-1)

    # Fit scaler strictly on training data; do NOT clip test anomalies
    scaler = MinMaxScaler(feature_range=(0.0, 1.0))
    train_scaled = scaler.fit_transform(train_raw).astype(np.float32)
    test_scaled = scaler.transform(test_raw).astype(np.float32)

    root_cause_mask = parse_interpretation_labels(
        interp_path, num_steps=test_scaled.shape[0], num_feats=test_scaled.shape[1]
    )

    machine_out = out_dir / machine
    machine_out.mkdir(parents=True, exist_ok=True)
    artifacts_dir.mkdir(parents=True, exist_ok=True)

    np.save(machine_out / "train.npy", train_scaled)
    np.save(machine_out / "test.npy", test_scaled)
    np.save(machine_out / "test_label.npy", test_labels)
    np.save(machine_out / "root_cause_mask.npy", root_cause_mask)
    joblib.dump(scaler, artifacts_dir / f"scaler_smd_{machine}.joblib")

    anomaly_ratio = 100.0 * test_labels.mean()
    print(f"[OK] Preprocessed {machine}")
    print(f"     Train shape : {train_scaled.shape}")
    print(f"     Test shape  : {test_scaled.shape} (Anomalies: {anomaly_ratio:.2f}%)")
    print(f"     Saved to    : {machine_out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Preprocess SMD dataset for AegisOps TranAD")
    parser.add_argument("--machine", type=str, default="machine-1-1", help="SMD machine ID")
    parser.add_argument("--raw-dir", type=Path, default=Path("ml/data/raw/SMD"))
    parser.add_argument("--out-dir", type=Path, default=Path("ml/data/processed/smd"))
    parser.add_argument("--artifacts-dir", type=Path, default=Path("ml/artifacts"))
    args = parser.parse_args()

    preprocess_machine(args.raw_dir, args.out_dir, args.artifacts_dir, args.machine)
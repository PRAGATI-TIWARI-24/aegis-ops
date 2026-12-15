import argparse
import json
import sys
from pathlib import Path

import mlflow
import numpy as np
import torch
import torch.nn as nn
from scipy.stats import genpareto
from sklearn.metrics import f1_score, precision_score, recall_score, roc_auc_score
from torch.utils.data import DataLoader, Dataset
from tqdm import tqdm

sys.path.append(str(Path(__file__).resolve().parents[2]))
from ml.models.tranad import TranAD


class SlidingWindowDataset(Dataset):
    """Creates aligned sliding windows of length W for each timestamp t."""

    def __init__(self, data: np.ndarray, window_size: int = 10):
        self.data = torch.tensor(data, dtype=torch.float32)
        self.window_size = window_size

    def __len__(self) -> int:
        return len(self.data)

    def __getitem__(self, idx: int):
        if idx < self.window_size - 1:
            pad_len = self.window_size - 1 - idx
            pad = self.data[0].unsqueeze(0).repeat(pad_len, 1)
            window = torch.cat([pad, self.data[: idx + 1]], dim=0)
        else:
            window = self.data[idx - self.window_size + 1 : idx + 1]
        target = window[-1:].clone()
        return window, target


def get_device(device_arg: str = "auto") -> torch.device:
    if device_arg != "auto":
        return torch.device(device_arg)
    if torch.cuda.is_available():
        return torch.device("cuda")
    if torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


def point_adjust_predictions(preds: np.ndarray, labels: np.ndarray) -> np.ndarray:
    adjusted = preds.copy()
    anomaly_state = False
    for i in range(len(labels)):
        if labels[i] == 1 and adjusted[i] == 1 and not anomaly_state:
            anomaly_state = True
            for j in range(i, -1, -1):
                if labels[j] == 0:
                    break
                adjusted[j] = 1
            for j in range(i, len(labels)):
                if labels[j] == 0:
                    break
                adjusted[j] = 1
        elif labels[i] == 0:
            anomaly_state = False
        if anomaly_state:
            adjusted[i] = 1
    return adjusted


def compute_hit_rate(per_feat_scores: np.ndarray, root_cause_mask: np.ndarray, p: float = 1.0) -> float:
    hits = []
    for t in range(len(root_cause_mask)):
        gt_dims = np.where(root_cause_mask[t] == 1)[0]
        if len(gt_dims) == 0:
            continue
        k = max(1, int(np.ceil(p * len(gt_dims))))
        top_k_dims = np.argsort(per_feat_scores[t])[::-1][:k]
        overlap = len(set(gt_dims).intersection(set(top_k_dims)))
        hits.append(overlap / len(gt_dims))
    return float(np.mean(hits)) if hits else 0.0


def evaluate_scores(model: TranAD, loader: DataLoader, device: torch.device) -> np.ndarray:
    model.eval()
    all_scores = []
    with torch.no_grad():
        for window, target in loader:
            window, target = window.to(device), target.to(device)
            per_feat_score, _ = model.anomaly_score(window, target)
            all_scores.append(per_feat_score.cpu().numpy())
    return np.concatenate(all_scores, axis=0)


def normalize_feature_errors(ref_scores: np.ndarray, test_scores: np.ndarray, scale_floor: float = 0.02):
    """Per-feature normalization for root-cause attribution (safe scale floor prevents noise explosion)."""
    median = np.median(ref_scores, axis=0)
    q75 = np.percentile(ref_scores, 75, axis=0)
    q25 = np.percentile(ref_scores, 25, axis=0)
    std = np.std(ref_scores, axis=0)
    scale = np.maximum(np.maximum(q75 - q25, std), scale_floor)

    ref_norm = np.maximum((ref_scores - median) / scale, 0.0)
    test_norm = np.maximum((test_scores - median) / scale, 0.0)
    return ref_norm, test_norm, median, scale


def aggregate_topk_scores(scores: np.ndarray, top_k: int = 5) -> np.ndarray:
    """Mean of top-K highest per-feature errors so localized faults are not diluted."""
    k = min(top_k, scores.shape[1])
    return np.sort(scores, axis=1)[:, -k:].mean(axis=1)


def _fit_gpd_threshold(peaks: np.ndarray, n_total: int, init_t: float, risk: float) -> float:
    if len(peaks) < 10:
        return init_t * 1.25
    shape, _, scale = genpareto.fit(peaks, floc=0.0)
    shape = float(np.clip(shape, -0.35, 0.35))
    ratio = (risk * n_total) / max(len(peaks), 1)
    if ratio >= 1.0:
        z_q = init_t
    elif abs(shape) < 1e-6:
        z_q = init_t - scale * float(np.log(ratio))
    else:
        z_q = init_t + (scale / shape) * (float(np.power(ratio, -shape)) - 1.0)
    if not np.isfinite(z_q) or z_q < init_t:
        return float(init_t + np.percentile(peaks, 99.0))
    return float(z_q)


def spot_predict(
    init_scores: np.ndarray,
    test_scores: np.ndarray,
    init_percentile: float = 99.5,
    risk: float = 1e-4,
    level_mult: float = 1.15,
    refit_every: int = 25,
) -> tuple[np.ndarray, float, float]:
    """
    Unsupervised Streaming POT (SPOT — Siffer et al. / TranAD Paper 1).
    Initializes GPD tail on normal training scores and dynamically adapts to normal
    test regime drift while excluding flagged anomalies from tail updates.
    """
    init_t = float(np.percentile(init_scores, init_percentile))
    peaks = list(init_scores[init_scores > init_t] - init_t)
    n_normal = len(init_scores)

    init_zq = _fit_gpd_threshold(np.asarray(peaks, dtype=np.float64), n_normal, init_t, risk)
    z_q = init_zq

    preds = np.zeros(len(test_scores), dtype=np.int32)
    new_peaks = 0

    for i, s in enumerate(test_scores):
        if s > z_q * level_mult:
            preds[i] = 1
        else:
            n_normal += 1
            if s > init_t:
                peaks.append(float(s - init_t))
                new_peaks += 1
                if new_peaks >= refit_every:
                    peaks = peaks[-2000:]
                    z_q = _fit_gpd_threshold(np.asarray(peaks, dtype=np.float64), n_normal, init_t, risk)
                    new_peaks = 0

    return preds, float(init_zq * level_mult), float(z_q * level_mult)


def best_oracle_pa_f1(scores: np.ndarray, labels: np.ndarray) -> tuple[float, float]:
    best_f1, best_th = 0.0, 0.0
    for q in np.linspace(80.0, 99.8, 120):
        th = float(np.percentile(scores, q))
        pa = point_adjust_predictions((scores > th).astype(np.int32), labels)
        f1 = float(f1_score(labels, pa, zero_division=0))
        if f1 > best_f1:
            best_f1, best_th = f1, th
    return best_f1, best_th


def train_and_evaluate(args):
    torch.manual_seed(args.seed)
    np.random.seed(args.seed)

    device = get_device(args.device)
    effective_dropout = 0.0 if device.type == "mps" else args.dropout
    print(f"[INFO] Running TranAD + Online SPOT on device: {device} (dropout={effective_dropout})")

    data_dir = args.processed_dir / args.machine
    train_data = np.load(data_dir / "train.npy")
    test_data = np.load(data_dir / "test.npy")
    test_labels = np.load(data_dir / "test_label.npy")
    root_cause_mask = np.load(data_dir / "root_cause_mask.npy")

    num_feats = train_data.shape[1]
    train_ds = SlidingWindowDataset(train_data, window_size=args.window_size)
    test_ds = SlidingWindowDataset(test_data, window_size=args.window_size)

    train_loader = DataLoader(train_ds, batch_size=args.batch_size, shuffle=True)
    train_eval_loader = DataLoader(train_ds, batch_size=args.batch_size, shuffle=False)
    test_loader = DataLoader(test_ds, batch_size=args.batch_size, shuffle=False)

    model = TranAD(
        num_feats=num_feats,
        window_size=args.window_size,
        d_model=args.d_model,
        nhead=args.nhead,
        dropout=effective_dropout,
    ).to(device)

    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-5)
    scheduler = torch.optim.lr_scheduler.StepLR(optimizer, step_size=5, gamma=0.9)
    mse = nn.MSELoss(reduction="mean")

    mlflow.set_experiment("AegisOps_TranAD_SMD")
    with mlflow.start_run(run_name=f"tranad_spot_{args.machine}"):
        mlflow.log_params(
            {
                "machine": args.machine,
                "device": device.type,
                "num_feats": num_feats,
                "window_size": args.window_size,
                "d_model": args.d_model,
                "nhead": args.nhead,
                "dropout": effective_dropout,
                "epochs": args.epochs,
                "lr": args.lr,
                "top_k": args.top_k,
                "pot_init_percentile": args.pot_init_percentile,
                "pot_risk": args.pot_risk,
                "level_mult": args.level_mult,
            }
        )

        for epoch in range(1, args.epochs + 1):
            model.train()
            epoch_loss, epoch_l1, epoch_l2 = 0.0, 0.0, 0.0
            n = float(epoch)

            for window, target in tqdm(train_loader, desc=f"Epoch {epoch}/{args.epochs}", leave=False):
                window, target = window.to(device), target.to(device)
                o1, o2_p2 = model(window, target)

                l1 = mse(o1, target)
                l2 = mse(o2_p2, target)
                loss = (1.0 / n) * l1 + (1.0 - 1.0 / n) * l2

                optimizer.zero_grad()
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
                optimizer.step()

                epoch_loss += loss.item()
                epoch_l1 += l1.item()
                epoch_l2 += l2.item()

            scheduler.step()
            avg_loss = epoch_loss / len(train_loader)
            avg_l1 = epoch_l1 / len(train_loader)
            avg_l2 = epoch_l2 / len(train_loader)
            mlflow.log_metrics({"loss": avg_loss, "phase1_mse": avg_l1, "phase2_mse": avg_l2}, step=epoch)
            print(f"Epoch {epoch:02d} | Loss: {avg_loss:.6f} | Phase1 MSE: {avg_l1:.6f} | Phase2 MSE: {avg_l2:.6f}")

        # --- Evaluation: Raw Top-K MSE + Paper 1 Online SPOT ---
        train_feat_scores = evaluate_scores(model, train_eval_loader, device)
        test_feat_scores = evaluate_scores(model, test_loader, device)

        # Detection on clean [0,1]-scaled raw Top-K MSE (no 1e-3 division blow-up)
        train_total_scores = aggregate_topk_scores(train_feat_scores, top_k=args.top_k)
        test_total_scores = aggregate_topk_scores(test_feat_scores, top_k=args.top_k)

        # Per-feature stats saved for balanced root-cause ranking (HitRate@100%)
        _, test_norm, feat_median, feat_scale = normalize_feature_errors(
            train_feat_scores, test_feat_scores, scale_floor=args.scale_floor
        )

        raw_preds, init_th, final_th = spot_predict(
            train_total_scores,
            test_total_scores,
            init_percentile=args.pot_init_percentile,
            risk=args.pot_risk,
            level_mult=args.level_mult,
        )
        pa_preds = point_adjust_predictions(raw_preds, test_labels)

        auc = float(roc_auc_score(test_labels, test_total_scores))
        raw_prec = float(precision_score(test_labels, raw_preds, zero_division=0))
        raw_rec = float(recall_score(test_labels, raw_preds, zero_division=0))
        raw_f1 = float(f1_score(test_labels, raw_preds, zero_division=0))
        pa_prec = float(precision_score(test_labels, pa_preds, zero_division=0))
        pa_rec = float(recall_score(test_labels, pa_preds, zero_division=0))
        pa_f1 = float(f1_score(test_labels, pa_preds, zero_division=0))
        hit_100 = compute_hit_rate(test_norm, root_cause_mask, p=1.0)
        hit_150 = compute_hit_rate(test_norm, root_cause_mask, p=1.5)
        oracle_f1, oracle_th = best_oracle_pa_f1(test_total_scores, test_labels)

        metrics = {
            "spot_init_threshold": init_th,
            "spot_final_threshold": final_th,
            "roc_auc": auc,
            "raw_precision": raw_prec,
            "raw_recall": raw_rec,
            "raw_f1": raw_f1,
            "pa_precision": pa_prec,
            "pa_recall": pa_rec,
            "pa_f1": pa_f1,
            "hit_rate_100": hit_100,
            "hit_rate_150": hit_150,
            "oracle_pa_f1_ceiling": oracle_f1,
        }
        mlflow.log_metrics(metrics)

        print("\n=== AegisOps TranAD + Online SPOT Benchmark Results ===")
        for k, v in metrics.items():
            print(f"  {k:22s}: {v:.4f}")
        print(f"  (diagnostic only) oracle_threshold: {oracle_th:.4f}")

        args.artifacts_dir.mkdir(parents=True, exist_ok=True)
        weights_path = args.artifacts_dir / f"tranad_smd_{args.machine}.pt"
        stats_path = args.artifacts_dir / f"tranad_smd_{args.machine}_errstats.npz"
        meta_path = args.artifacts_dir / f"tranad_smd_{args.machine}_meta.json"

        torch.save(model.state_dict(), weights_path)
        np.savez(stats_path, median=feat_median, scale=feat_scale)
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "machine": args.machine,
                    "num_feats": num_feats,
                    "window_size": args.window_size,
                    "d_model": args.d_model,
                    "nhead": args.nhead,
                    "dropout": effective_dropout,
                    "top_k": args.top_k,
                    "scale_floor": args.scale_floor,
                    "pot_init_percentile": args.pot_init_percentile,
                    "pot_risk": args.pot_risk,
                    "level_mult": args.level_mult,
                    "metrics": metrics,
                },
                f,
                indent=2,
            )
        print(f"\n[SAVED] Model weights -> {weights_path}")
        print(f"[SAVED] Error stats   -> {stats_path}")
        print(f"[SAVED] Inference meta -> {meta_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Train TranAD + Online SPOT on SMD for AegisOps")
    parser.add_argument("--machine", type=str, default="machine-1-1")
    parser.add_argument("--processed-dir", type=Path, default=Path("ml/data/processed/smd"))
    parser.add_argument("--artifacts-dir", type=Path, default=Path("ml/artifacts"))
    parser.add_argument("--window-size", type=int, default=10)
    parser.add_argument("--d-model", type=int, default=32)
    parser.add_argument("--nhead", type=int, default=4)
    parser.add_argument("--dropout", type=float, default=0.1)
    parser.add_argument("--device", type=str, default="auto", choices=["auto", "cpu", "mps", "cuda"])
    parser.add_argument("--epochs", type=int, default=10)
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--lr", type=float, default=1e-3)
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--scale-floor", type=float, default=0.02)
    parser.add_argument("--pot-init-percentile", type=float, default=99.5)
    parser.add_argument("--pot-risk", type=float, default=1e-4)
    parser.add_argument("--level-mult", type=float, default=1.15)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    train_and_evaluate(args)
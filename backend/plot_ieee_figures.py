import json
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

REPORT_PATH = Path("docs/evaluation_results/finops_3way_report.json")
OUT_DIR = Path("docs/evaluation_results/figures")

# IEEE publication styling (clean serif typography, crisp axes, colorblind-safe palette)
plt.rcParams.update(
    {
        "font.family": "serif",
        "font.serif": ["Times New Roman", "DejaVu Serif", "Georgia"],
        "font.size": 10,
        "axes.titlesize": 11,
        "axes.titleweight": "bold",
        "axes.labelsize": 10,
        "legend.fontsize": 8.5,
        "xtick.labelsize": 9,
        "ytick.labelsize": 9,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "grid.alpha": 0.25,
        "grid.linestyle": "--",
        "figure.dpi": 300,
        "savefig.dpi": 300,
        "savefig.bbox": "tight",
    }
)

COLORS = {
    "reactive_hpa": "#D55E00",    # Vermilion / Orange-Red
    "naive_ml": "#0072B2",        # Deep Blue
    "aegisops_guard": "#009E73",  # Bluish Green
    "fault_bg": "#FDE2E1",        # Soft Red shading for active faults
    "surge_bg": "#E8F4FA",        # Soft Blue shading for genuine surge phase
    "cpu": "#334155",
    "mem": "#CC79A7",
    "rps": "#E69F00",
}


def find_contiguous_spans(mask: np.ndarray, time_axis: np.ndarray) -> list[tuple[float, float]]:
    """Returns (start_t, end_t) spans where boolean mask is True."""
    spans = []
    in_span = False
    start = 0.0
    step = float(time_axis[1] - time_axis[0]) if len(time_axis) > 1 else 5.0
    for i, val in enumerate(mask):
        if val and not in_span:
            start = float(time_axis[i])
            in_span = True
        elif not val and in_span:
            spans.append((start, float(time_axis[i - 1]) + step))
            in_span = False
    if in_span:
        spans.append((start, float(time_axis[-1]) + step))
    return spans


def save_dual(fig: plt.Figure, stem: str) -> None:
    png_path = OUT_DIR / f"{stem}.png"
    pdf_path = OUT_DIR / f"{stem}.pdf"
    fig.savefig(png_path, dpi=300, bbox_inches="tight")
    fig.savefig(pdf_path, bbox_inches="tight")
    plt.close(fig)
    print(f"[SAVED] {png_path}  &  {pdf_path}")


def plot_fig1_replica_trajectory(timeline: list[dict], t_sec: np.ndarray) -> None:
    cpu = np.array([row["metrics"]["cpu_util_pct"] for row in timeline])
    mem = np.array([row["metrics"]["mem_percent"] for row in timeline])
    rps = np.array([row["metrics"]["rps_pay"] for row in timeline])

    rep_hpa = np.array([row["policies"]["reactive_hpa"]["replicas"] for row in timeline])
    rep_naive = np.array([row["policies"]["naive_ml"]["replicas"] for row in timeline])
    rep_aegis = np.array([row["policies"]["aegisops_guard"]["replicas"] for row in timeline])
    genuine = np.array([row["guard"]["genuine_needed_replicas"] for row in timeline])

    fault_mask = np.array([row["guard"]["ground_truth_fault"] == 1 for row in timeline])
    block_mask = np.array(
        [row["policies"]["aegisops_guard"]["action"] == "BLOCK_SCALE_AND_HEAL" for row in timeline]
    )
    fault_spans = find_contiguous_spans(fault_mask, t_sec)

    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(7.2, 5.4), sharex=True, gridspec_kw={"height_ratios": [1.0, 1.15]}
    )

    # Shade ground-truth fault windows across both panels
    for idx, (s, e) in enumerate(fault_spans):
        lbl = "Injected Fault Window (Leak / CPU Bug)" if idx == 0 else None
        ax1.axvspan(s, e, color=COLORS["fault_bg"], alpha=0.85, zorder=0, label=lbl)
        ax2.axvspan(s, e, color=COLORS["fault_bg"], alpha=0.85, zorder=0)

    # Top Panel: Observed Telemetry (CPU%, Mem%, RPS on twin axis)
    l1, = ax1.plot(t_sec, cpu, color=COLORS["cpu"], lw=1.6, label="CPU Utilization (%)")
    l2, = ax1.plot(t_sec, mem, color=COLORS["mem"], lw=1.8, linestyle="--", label="Memory Utilization (%)")
    ax1.set_ylabel("Resource Util. (%)")
    ax1.set_ylim(0, max(105, float(max(cpu.max(), mem.max())) + 10))
    ax1.set_title("(a) Live Microservice Telemetry & Injected Fault Regimes", loc="left")

    ax1_r = ax1.twinx()
    ax1_r.spines["top"].set_visible(False)
    ax1_r.grid(False)
    l3, = ax1_r.plot(t_sec, rps, color=COLORS["rps"], lw=1.5, linestyle=":", label="Payment Traffic (RPS)")
    ax1_r.set_ylabel("Throughput (RPS)", color=COLORS["rps"])
    ax1_r.tick_params(axis="y", labelcolor=COLORS["rps"])

    handles1, labels1 = ax1.get_legend_handles_labels()
    handles1.append(l3)
    labels1.append("Payment Traffic (RPS)")
    ax1.legend(handles1, labels1, loc="upper left", ncol=2, frameon=True, framealpha=0.92)

    # Bottom Panel: 3-Way Replica Trajectory
    ax2.step(t_sec, rep_hpa, where="post", color=COLORS["reactive_hpa"], lw=1.8, linestyle="--", label="Reactive HPA")
    ax2.step(t_sec, rep_naive, where="post", color=COLORS["naive_ml"], lw=2.0, linestyle="-.", label="Naive ML (Bi-LSTM Only)")
    ax2.step(t_sec, rep_aegis, where="post", color=COLORS["aegisops_guard"], lw=2.3, label="AegisOps Guard (Bi-LSTM + Anomaly Guard)")
    ax2.step(t_sec, genuine, where="post", color="#64748B", lw=1.2, linestyle=":", label="Genuine Demand Floor")

    if block_mask.any():
        ax2.scatter(
            t_sec[block_mask],
            rep_aegis[block_mask],
            color="#B91C1C",
            marker="x",
            s=42,
            linewidths=1.6,
            zorder=5,
            label="BLOCK_SCALE_AND_HEAL Trigger",
        )

    ax2.set_xlabel("Experiment Timeline (seconds)")
    ax2.set_ylabel("Active Container Replicas")
    max_rep = int(max(rep_hpa.max(), rep_naive.max(), rep_aegis.max(), 4))
    ax2.set_yticks(range(0, max_rep + 2))
    ax2.set_ylim(0.5, max_rep + 1.2)
    ax2.set_title("(b) Autoscaler Replica Trajectory & Bill-Shock Prevention", loc="left")
    ax2.legend(loc="upper left", ncol=2, frameon=True, framealpha=0.92)

    fig.tight_layout()
    save_dual(fig, "fig1_replica_trajectory_memory_leak")


def plot_fig2_cumulative_cost(timeline: list[dict], t_sec: np.ndarray, usd_to_inr: float = 84.50) -> None:
    # Convert sandbox step costs to equivalent monthly-scaled run-rate cumulative curve (USD)
    # Using exact 10x production tier hourly-equivalent multiplier so numbers are intuitive for FinOps
    scale_factor = 1000.0  # millicents -> readable mUSD for sandbox run (exact sandbox cost * 1000)

    cum_hpa = np.cumsum([row["policies"]["reactive_hpa"]["cost_usd"] for row in timeline]) * scale_factor
    cum_naive = np.cumsum([row["policies"]["naive_ml"]["cost_usd"] for row in timeline]) * scale_factor
    cum_aegis = np.cumsum([row["policies"]["aegisops_guard"]["cost_usd"] for row in timeline]) * scale_factor
    fault_mask = np.array([row["guard"]["ground_truth_fault"] == 1 for row in timeline])
    fault_spans = find_contiguous_spans(fault_mask, t_sec)

    fig, ax = plt.subplots(figsize=(7.0, 4.0))

    for idx, (s, e) in enumerate(fault_spans):
        lbl = "Injected Fault Window" if idx == 0 else None
        ax.axvspan(s, e, color=COLORS["fault_bg"], alpha=0.8, zorder=0, label=lbl)

    ax.plot(t_sec, cum_hpa, color=COLORS["reactive_hpa"], lw=1.9, linestyle="--", label="Reactive HPA")
    ax.plot(t_sec, cum_naive, color=COLORS["naive_ml"], lw=2.1, linestyle="-.", label="Naive ML (Bi-LSTM Only)")
    ax.plot(t_sec, cum_aegis, color=COLORS["aegisops_guard"], lw=2.4, label="AegisOps Guard")

    # Shade net avoided cost region whenever AegisOps Guard spends less than Naive ML
    savings_mask = cum_naive > cum_aegis
    if savings_mask.any():
        ax.fill_between(
            t_sec,
            cum_aegis,
            cum_naive,
            where=savings_mask,
            color=COLORS["aegisops_guard"],
            alpha=0.16,
            interpolate=True,
            label="Avoided Bill-Shock Spend",
        )

    ax.set_xlabel("Experiment Timeline (seconds)")
    ax.set_ylabel("Cumulative AWS Fargate Spend (mUSD)")
    ax.set_title("Cumulative Compute Cost Trajectory Under Traffic Surge & Injected Faults", loc="left")
    ax.legend(loc="upper left", frameon=True, framealpha=0.92)

    # Secondary Y-axis in Paise/INR (scaled identically to mUSD -> INR * 1e-3 = mINR)
    ax_r = ax.twinx()
    ax_r.spines["top"].set_visible(False)
    ax_r.grid(False)
    ymin, ymax = ax.get_ylim()
    ax_r.set_ylim(ymin * usd_to_inr / 10.0, ymax * usd_to_inr / 10.0)
    ax_r.set_ylabel("Equivalent Sandbox Spend (Paise)")

    fig.tight_layout()
    save_dual(fig, "fig2_cumulative_aws_cost_curve")


def plot_fig3_sla_and_finops(report: dict) -> None:
    summary = report["summary"]
    policies = ["reactive_hpa", "naive_ml", "aegisops_guard"]
    labels = ["Reactive\nHPA", "Naive ML\n(Bi-LSTM)", "AegisOps\nGuard"]
    bar_colors = [COLORS[p] for p in policies]

    monthly_usd = [summary[p]["finops"]["projected_monthly_usd"] for p in policies]
    waste_usd = [summary[p]["finops"]["projected_monthly_waste_usd"] for p in policies]
    sla_breaches = [summary[p]["sla_breach_steps"] for p in policies]
    false_scales = [summary[p]["false_scale_steps_during_faults"] for p in policies]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.6, 3.8))
    x = np.arange(len(policies))
    w = 0.36

    # Panel (a): Projected Monthly Cloud Cost vs. Wasted Bill-Shock Cost
    b1 = ax1.bar(x - w / 2, monthly_usd, width=w, color=bar_colors, edgecolor="#1E293B", linewidth=0.7, label="Total Monthly Cost")
    b2 = ax1.bar(
        x + w / 2,
        waste_usd,
        width=w,
        color="#FCA5A5",
        edgecolor="#991B1B",
        linewidth=0.8,
        hatch="///",
        label="Wasted Over-Provisioning",
    )

    for bar in b1:
        h = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, h + max(monthly_usd) * 0.02, f"${h:,.0f}", ha="center", va="bottom", fontsize=8, fontweight="bold")
    for bar in b2:
        h = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, h + max(monthly_usd) * 0.02, f"${h:,.0f}", ha="center", va="bottom", fontsize=7.5, color="#991B1B")

    ax1.set_xticks(x)
    ax1.set_xticklabels(labels)
    ax1.set_ylabel("Projected Monthly Spend (USD, 10x Tier)")
    ax1.set_ylim(0, max(monthly_usd) * 1.22)
    ax1.set_title("(a) FinOps Cost & Bill-Shock Waste", loc="left")
    ax1.legend(loc="upper left", frameon=True, framealpha=0.92)

    # Panel (b): Reliability (SLA Breaches) & False Scale-Outs during Faults
    b3 = ax2.bar(x - w / 2, sla_breaches, width=w, color="#F59E0B", edgecolor="#78350F", linewidth=0.7, label="SLA Breach Steps (>200ms)")
    b4 = ax2.bar(x + w / 2, false_scales, width=w, color="#EF4444", edgecolor="#7F1D1D", linewidth=0.7, label="False Scale-Out Steps (Fault)")

    max_count = max(max(sla_breaches), max(false_scales), 1)
    for bar in list(b3) + list(b4):
        h = bar.get_height()
        ax2.text(bar.get_x() + bar.get_width() / 2, h + max_count * 0.03, f"{int(h)}", ha="center", va="bottom", fontsize=8.5, fontweight="bold")

    ax2.set_xticks(x)
    ax2.set_xticklabels(labels)
    ax2.set_ylabel("Number of 5-Second Intervals")
    ax2.set_ylim(0, max_count * 1.28 + 1)
    ax2.set_title("(b) SLA Violations vs. False Scale-Outs", loc="left")
    ax2.legend(loc="upper right", frameon=True, framealpha=0.92)

    fig.tight_layout()
    save_dual(fig, "fig3_sla_and_finops_comparison")


def main() -> None:
    if not REPORT_PATH.exists():
        print(f"[ERROR] Report not found: {REPORT_PATH}")
        print("Pehle `python backend/run_3way_sim.py` chalao.")
        sys.exit(1)

    with open(REPORT_PATH, encoding="utf-8") as f:
        report = json.load(f)

    timeline = report.get("timeline", [])
    if not timeline:
        print("[ERROR] Timeline empty hai.")
        sys.exit(1)

    fault_steps = sum(1 for row in timeline if row["guard"]["ground_truth_fault"] == 1)
    if fault_steps == 0:
        print(
            "[WARN] Report mein 0 fault steps hain! Figures ban jayengi, par Memory Leak / Bill-Shock "
            "shaded window dikhane ke liye full `record_all.py` + `run_3way_sim.py` zaroor chalao.\n"
        )

    step_sec = report["duration_sec"] / max(report["total_steps"], 1)
    t_sec = np.arange(len(timeline), dtype=float) * step_sec

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    plot_fig1_replica_trajectory(timeline, t_sec)
    plot_fig2_cumulative_cost(timeline, t_sec)
    plot_fig3_sla_and_finops(report)

    print(f"\n[DONE] All 300 DPI IEEE figures saved in -> {OUT_DIR}/")


if __name__ == "__main__":
    main()
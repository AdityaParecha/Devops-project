"""Generate publication-ready vector PDF figures using Matplotlib."""
from __future__ import annotations

import csv
import math
from pathlib import Path
from collections import defaultdict
import matplotlib
import matplotlib.pyplot as plt
import numpy as np

# Publication-grade Matplotlib formatting
matplotlib.rcParams['font.family'] = 'sans-serif'
matplotlib.rcParams['font.sans-serif'] = ['DejaVu Sans', 'Arial', 'Helvetica']
matplotlib.rcParams['axes.edgecolor'] = '#333333'
matplotlib.rcParams['axes.linewidth'] = 0.8
matplotlib.rcParams['grid.color'] = '#e0e0e0'
matplotlib.rcParams['grid.linestyle'] = '--'
matplotlib.rcParams['grid.linewidth'] = 0.6
matplotlib.rcParams['figure.dpi'] = 300

REPORT_DIR = Path(__file__).resolve().parent
RESULTS_CSV = REPORT_DIR / "results_summary.csv"
LOAD_CSV = REPORT_DIR / "load_trend_summary.csv"


def mean_sd(vals: list[float]) -> tuple[float, float]:
    if not vals:
        return 0.0, 0.0
    m = sum(vals) / len(vals)
    if len(vals) < 2:
        return m, 0.0
    var = sum((x - m) ** 2 for x in vals) / (len(vals) - 1)
    return m, math.sqrt(var)


def generate_all_figures():
    if not RESULTS_CSV.exists():
        print(f"Results CSV not found at {RESULTS_CSV}")
        return

    with RESULTS_CSV.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    for r in rows:
        r["detect_seconds"] = float(r["detect_seconds"]) if r.get("detect_seconds") else None
        r["correct_diagnosis"] = (r.get("correct_diagnosis") == "True")
        r["llm_prompt_tokens"] = int(r["llm_prompt_tokens"]) if r.get("llm_prompt_tokens") else 0
        r["llm_latency_seconds"] = float(r["llm_latency_seconds"]) if r.get("llm_latency_seconds") else 0.0

    # -------------------------------------------------------------
    # Figure 1: Detection Time per Case Grouped by Mode (with Error Bars)
    # -------------------------------------------------------------
    cases_order = [
        "healthy_control", "backend_stopped", "backend_killed",
        "database_stopped", "nginx_stopped", "nginx_broken_config",
        "backend_cpu_hog", "backend_disk_full", "database_slow_network"
    ]
    case_labels = [
        "Healthy", "Backend Stop", "Backend Kill",
        "DB Stop", "Nginx Stop", "Nginx BadCfg",
        "CPU Hog", "Disk Full", "DB SlowNet"
    ]
    modes = ["rules", "llm", "tiered"]
    colors = {"rules": "#2b5c8f", "llm": "#d95f02", "tiered": "#2ca02c"}

    by_case_mode = defaultdict(list)
    for r in rows:
        if r["context"] == "compact":
            by_case_mode[(r["case"], r["mode"])].append(r)

    x = np.arange(len(cases_order))
    width = 0.25

    fig, ax = plt.subplots(figsize=(10, 5))
    for i, m in enumerate(modes):
        means = []
        errors = []
        for c in cases_order:
            sub = by_case_mode[(c, m)]
            vals = [x_r["detect_seconds"] for x_r in sub if x_r["detect_seconds"] is not None]
            m_val, s_val = mean_sd(vals)
            means.append(m_val)
            errors.append(s_val)
        offset = (i - 1) * width
        ax.bar(x + offset, means, width, yerr=errors, capsize=3, label=m.capitalize(),
               color=colors[m], alpha=0.9, edgecolor='black', linewidth=0.5)

    ax.set_ylabel("Detection Time (seconds)", fontsize=11, fontweight='bold')
    ax.set_xlabel("Fault Scenario", fontsize=11, fontweight='bold')
    ax.set_title("Detection Latency per Fault Scenario by Agent Mode (Mean $\\pm$ SD)", fontsize=12, pad=12)
    ax.set_xticks(x)
    ax.set_xticklabels(case_labels, rotation=25, ha='right', fontsize=9)
    ax.grid(True, axis='y')
    ax.legend(frameon=True, facecolor='white', framealpha=0.9)
    fig.tight_layout()
    fig.savefig(REPORT_DIR / "fig1_detection_time.pdf")
    plt.close(fig)
    print("Saved fig1_detection_time.pdf")

    # -------------------------------------------------------------
    # Figure 2: Correct-Diagnosis Rate per Mode
    # -------------------------------------------------------------
    fig, ax = plt.subplots(figsize=(6, 4.5))
    by_mode = defaultdict(list)
    for r in rows:
        if r["context"] == "compact":
            by_mode[r["mode"]].append(r)

    mode_names = ["Rules", "LLM", "Tiered"]
    accuracies = []
    bar_colors = ["#2b5c8f", "#d95f02", "#2ca02c"]

    for m in ["rules", "llm", "tiered"]:
        sub = by_mode[m]
        acc = sum(1 for x_r in sub if x_r["correct_diagnosis"]) / len(sub) * 100 if sub else 0
        accuracies.append(acc)

    bars = ax.bar(mode_names, accuracies, color=bar_colors, width=0.5, edgecolor='black', linewidth=0.6)
    ax.set_ylabel("Diagnostic Accuracy (%)", fontsize=11, fontweight='bold')
    ax.set_ylim(0, 115)
    ax.set_title("Overall Diagnosis Accuracy by Operating Mode", fontsize=12, pad=12)
    ax.grid(True, axis='y')

    for bar, acc in zip(bars, accuracies):
        yval = bar.get_height()
        ax.text(bar.get_x() + bar.get_width() / 2.0, yval + 2, f"{acc:.1f}%",
                ha='center', va='bottom', fontsize=10, fontweight='bold')

    fig.tight_layout()
    fig.savefig(REPORT_DIR / "fig2_diagnosis_accuracy.pdf")
    plt.close(fig)
    print("Saved fig2_diagnosis_accuracy.pdf")

    # -------------------------------------------------------------
    # Figure 3: Prompt Tokens and LLM Latency, Compact vs Raw
    # -------------------------------------------------------------
    ablation_sub = [r for r in rows if r["mode"] == "tiered" and r["case"] in ("backend_stopped", "database_stopped", "nginx_stopped", "backend_disk_full")]
    by_ctx = defaultdict(list)
    for r in ablation_sub:
        by_ctx[r["context"]].append(r)

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(8, 4))

    ctx_labels = ["Compact Brief", "Raw JSON"]
    contexts = ["compact", "raw"]
    tok_means = [np.mean([x_r["llm_prompt_tokens"] for x_r in by_ctx[c]]) for c in contexts]
    lat_means = [np.mean([x_r["llm_latency_seconds"] for x_r in by_ctx[c]]) for c in contexts]

    ax1.bar(ctx_labels, tok_means, color=["#1f77b4", "#aec7e8"], width=0.5, edgecolor='black', linewidth=0.6)
    ax1.set_ylabel("Prompt Tokens", fontsize=10, fontweight='bold')
    ax1.set_title("Context Prompt Token Cost", fontsize=11)
    ax1.grid(True, axis='y')
    for bar, val in zip(ax1.patches, tok_means):
        ax1.text(bar.get_x() + bar.get_width() / 2.0, val + 20, f"{val:.0f}", ha='center', va='bottom', fontsize=9, fontweight='bold')

    ax2.bar(ctx_labels, lat_means, color=["#ff7f0e", "#ffbb78"], width=0.5, edgecolor='black', linewidth=0.6)
    ax2.set_ylabel("Inference Latency (seconds)", fontsize=10, fontweight='bold')
    ax2.set_title("LLM Inference Execution Time", fontsize=11)
    ax2.grid(True, axis='y')
    for bar, val in zip(ax2.patches, lat_means):
        ax2.text(bar.get_x() + bar.get_width() / 2.0, val + 0.1, f"{val:.2f}s", ha='center', va='bottom', fontsize=9, fontweight='bold')

    fig.suptitle("Context Representation Ablation (Compact Brief vs. Raw Evidence)", fontsize=12, fontweight='bold')
    fig.tight_layout()
    fig.savefig(REPORT_DIR / "fig3_context_ablation.pdf")
    plt.close(fig)
    print("Saved fig3_context_ablation.pdf")

    # -------------------------------------------------------------
    # Figure 4: Load Trend (p95 Latency & Error Rate vs Users)
    # -------------------------------------------------------------
    if LOAD_CSV.exists():
        with LOAD_CSV.open("r", encoding="utf-8") as f:
            load_rows = list(csv.DictReader(f))

        users = [int(r["users"]) for r in load_rows]
        p95 = [float(r["latency_p95_seconds"]) * 1000 for r in load_rows]
        errors = [float(r["error_rate"]) * 100 for r in load_rows]

        fig, ax1 = plt.subplots(figsize=(7, 4.5))

        color = '#1f77b4'
        ax1.set_xlabel('Concurrent Locust Users', fontsize=11, fontweight='bold')
        ax1.set_ylabel('$p_{95}$ Response Latency (ms)', color=color, fontsize=11, fontweight='bold')
        line1 = ax1.plot(users, p95, color=color, marker='o', linewidth=2, markersize=7, label='$p_{95}$ Latency')
        ax1.tick_params(axis='y', labelcolor=color)
        ax1.set_xticks(users)
        ax1.grid(True)

        ax2 = ax1.twinx()
        color = '#d62728'
        ax2.set_ylabel('HTTP Error Rate (%)', color=color, fontsize=11, fontweight='bold')
        line2 = ax2.plot(users, errors, color=color, marker='s', linestyle='--', linewidth=2, markersize=7, label='Error Rate')
        ax2.tick_params(axis='y', labelcolor=color)
        ax2.set_ylim(-0.05, max(errors) * 2.5 + 0.1)

        lines = line1 + line2
        labels = [l.get_label() for l in lines]
        ax1.legend(lines, labels, loc='upper left', frameon=True, facecolor='white')

        fig.suptitle('Application Baseline Scaling Trend (No Injected Faults)', fontsize=12, fontweight='bold')
        fig.tight_layout()
        fig.savefig(REPORT_DIR / "fig4_load_trend.pdf")
        plt.close(fig)
        print("Saved fig4_load_trend.pdf")

    # -------------------------------------------------------------
    # Figure 5: Tier Usage Breakdown in Tiered Mode
    # -------------------------------------------------------------
    fig, ax = plt.subplots(figsize=(6, 4.5))
    tiered_rows = [r for r in rows if r["mode"] == "tiered" and r["context"] == "compact"]
    tier_counts = defaultdict(int)
    for r in tiered_rows:
        tier_counts[r["tier_used"]] += 1

    labels = ["Tier 0\n(Deterministic Rules)", "Tier 1\n(Mistral 7B)", "Tier 2\n(Groq Cloud)", "Tier 3\n(Human Review)"]
    sizes = [tier_counts["T0"], tier_counts["T1"], tier_counts["T2"], tier_counts["T3"]]
    tier_colors = ["#2ca02c", "#1f77b4", "#ff7f0e", "#d62728"]

    # If any is 0, keep display clean
    active_labels = [l for l, s in zip(labels, sizes) if s > 0]
    active_sizes = [s for s in sizes if s > 0]
    active_colors = [c for c, s in zip(tier_colors, sizes) if s > 0]

    wedges, texts, autotexts = ax.pie(
        active_sizes,
        labels=active_labels,
        autopct='%1.1f%%',
        colors=active_colors,
        startangle=140,
        textprops=dict(fontsize=10),
        wedgeprops=dict(edgecolor='black', linewidth=0.8)
    )
    for autotext in autotexts:
        autotext.set_color('white')
        autotext.set_weight('bold')

    ax.set_title("Resolution Tier Distribution in Tiered Mode", fontsize=12, pad=12, fontweight='bold')
    fig.tight_layout()
    fig.savefig(REPORT_DIR / "fig5_tier_breakdown.pdf")
    plt.close(fig)
    print("Saved fig5_tier_breakdown.pdf")


if __name__ == "__main__":
    generate_all_figures()

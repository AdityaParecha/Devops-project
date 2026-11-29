"""Generate LaTeX booktabs tables and CSV summaries for research paper."""
from __future__ import annotations

import csv
import math
from pathlib import Path
from collections import defaultdict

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


def generate_tables():
    if not RESULTS_CSV.exists():
        print(f"Results CSV not found at {RESULTS_CSV}")
        return

    with RESULTS_CSV.open("r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    # Convert numeric fields
    for r in rows:
        r["detect_seconds"] = float(r["detect_seconds"]) if r.get("detect_seconds") else None
        r["fix_seconds"] = float(r["fix_seconds"]) if r.get("fix_seconds") else None
        r["correct_diagnosis"] = (r.get("correct_diagnosis") == "True")
        r["recovered"] = True if r.get("recovered") == "True" else (False if r.get("recovered") == "False" else None)
        r["explanation_correct"] = (r.get("explanation_correct") == "True")
        r["false_action"] = (r.get("false_action") == "True")
        r["llm_prompt_tokens"] = int(r["llm_prompt_tokens"]) if r.get("llm_prompt_tokens") else 0
        r["llm_output_tokens"] = int(r["llm_output_tokens"]) if r.get("llm_output_tokens") else 0
        r["llm_latency_seconds"] = float(r["llm_latency_seconds"]) if r.get("llm_latency_seconds") else 0.0

    # -------------------------------------------------------------
    # 1. Table by Case and Mode
    # -------------------------------------------------------------
    # Group by (case, mode)
    by_case_mode = defaultdict(list)
    for r in rows:
        if r["context"] == "compact":
            by_case_mode[(r["case"], r["mode"])].append(r)

    cases_order = [
        "healthy_control",
        "backend_stopped",
        "backend_killed",
        "database_stopped",
        "nginx_stopped",
        "nginx_broken_config",
        "backend_cpu_hog",
        "backend_disk_full",
        "database_slow_network",
    ]
    modes_order = ["rules", "llm", "tiered"]

    tex_case = []
    tex_case.append(r"\begin{table*}[t]")
    tex_case.append(r"\centering")
    tex_case.append(r"\small")
    tex_case.append(r"\caption{Experimental Evaluation Across 9 Fault Scenarios Under 15 Synthetic Users (3 Repeats Each)}")
    tex_case.append(r"\label{tab:case_evaluation}")
    tex_case.append(r"\begin{tabular}{@{}llccccc@{}}")
    tex_case.append(r"\toprule")
    tex_case.append(r"\textbf{Fault Scenario} & \textbf{Mode} & \textbf{Runs} & \textbf{Correct Diag.} & \textbf{Recovery Rate} & \textbf{Detect Time (s)} & \textbf{Fix Time (s)} \\ \midrule")

    for c in cases_order:
        c_label = c.replace("_", r"\_")
        first = True
        for m in modes_order:
            sub = by_case_mode[(c, m)]
            if not sub:
                continue
            n_runs = len(sub)
            n_corr = sum(1 for x in sub if x["correct_diagnosis"])
            corr_pct = f"{n_corr}/{n_runs} ({n_corr/n_runs*100:.0f}\\%)"

            rec_list = [x["recovered"] for x in sub if x["recovered"] is not None]
            if not rec_list:
                rec_str = "N/A"
            else:
                n_rec = sum(1 for x in rec_list if x)
                rec_str = f"{n_rec}/{len(rec_list)} ({n_rec/len(rec_list)*100:.0f}\\%)"

            det_vals = [x["detect_seconds"] for x in sub if x["detect_seconds"] is not None]
            d_mean, d_sd = mean_sd(det_vals)
            det_str = f"${d_mean:.2f} \\pm {d_sd:.2f}$"

            fix_vals = [x["fix_seconds"] for x in sub if x["fix_seconds"] is not None]
            if fix_vals:
                f_mean, f_sd = mean_sd(fix_vals)
                fix_str = f"${f_mean:.2f} \\pm {f_sd:.2f}$"
            else:
                fix_str = "---"

            prefix = f"\\multirow{{3}}{{*}}{{\\textbf{{{c_label}}}}} & " if first else " & "
            tex_case.append(f"{prefix}{m:<7} & {n_runs} & {corr_pct:<18} & {rec_str:<18} & {det_str:<18} & {fix_str} \\\\")
            first = False
        tex_case.append(r"\midrule")

    # Remove trailing midrule and add bottomrule
    if tex_case[-1] == r"\midrule":
        tex_case[-1] = r"\bottomrule"
    tex_case.append(r"\end{tabular}")
    tex_case.append(r"\end{table*}")

    (REPORT_DIR / "table_by_case.tex").write_text("\n".join(tex_case), encoding="utf-8")
    print(f"Generated {REPORT_DIR / 'table_by_case.tex'}")

    # -------------------------------------------------------------
    # 2. Table by Mode (Totals & Global Metrics)
    # -------------------------------------------------------------
    by_mode = defaultdict(list)
    for r in rows:
        if r["context"] == "compact":
            by_mode[r["mode"]].append(r)

    tex_mode = []
    tex_mode.append(r"\begin{table}[htbp]")
    tex_mode.append(r"\centering")
    tex_mode.append(r"\small")
    tex_mode.append(r"\caption{Overall Performance Comparison Across Agent Operating Modes}")
    tex_mode.append(r"\label{tab:mode_comparison}")
    tex_mode.append(r"\begin{tabular}{@{}lccccc@{}}")
    tex_mode.append(r"\toprule")
    tex_mode.append(r"\textbf{Mode} & \textbf{Diag. Accuracy} & \textbf{Expl. Accuracy} & \textbf{False Actions} & \textbf{Mean Prompt Tok.} & \textbf{Mean Detect Time} \\ \midrule")

    for m in ["rules", "llm", "tiered"]:
        sub = by_mode[m]
        n_tot = len(sub)
        n_corr = sum(1 for x in sub if x["correct_diagnosis"])
        corr_pct = f"{n_corr/n_tot*100:.1f}\\%"

        n_expl = sum(1 for x in sub if x["explanation_correct"])
        expl_pct = f"{n_expl/n_tot*100:.1f}\\%"

        n_false = sum(1 for x in sub if x["false_action"])

        p_tokens = [x["llm_prompt_tokens"] for x in sub]
        m_tok, _ = mean_sd(p_tokens)
        tok_str = f"{m_tok:.0f}"

        d_vals = [x["detect_seconds"] for x in sub if x["detect_seconds"] is not None]
        m_det, sd_det = mean_sd(d_vals)
        det_str = f"${m_det:.2f} \\pm {sd_det:.2f}\\text{{ s}}$"

        # Bold best values
        if m == "tiered":
            corr_pct = f"\\textbf{{{corr_pct}}}"
            expl_pct = f"\\textbf{{{expl_pct}}}"
            n_false_str = f"\\textbf{{{n_false}}}"
        elif m == "rules":
            n_false_str = f"\\textbf{{{n_false}}}"
            tok_str = f"\\textbf{{{tok_str}}}"
            det_str = f"\\textbf{{{det_str}}}"
        else:
            n_false_str = str(n_false)

        tex_mode.append(f"\\textbf{{{m.capitalize()}}} & {corr_pct} & {expl_pct} & {n_false_str} & {tok_str} & {det_str} \\\\")

    tex_mode.append(r"\bottomrule")
    tex_mode.append(r"\end{tabular}")
    tex_mode.append(r"\end{table}")

    (REPORT_DIR / "table_by_mode.tex").write_text("\n".join(tex_mode), encoding="utf-8")
    print(f"Generated {REPORT_DIR / 'table_by_mode.tex'}")

    # -------------------------------------------------------------
    # 3. Context Ablation Table (Compact vs Raw)
    # -------------------------------------------------------------
    ablation_sub = [r for r in rows if r["mode"] == "tiered" and r["case"] in ("backend_stopped", "database_stopped", "nginx_stopped", "backend_disk_full")]
    by_ctx = defaultdict(list)
    for r in ablation_sub:
        by_ctx[r["context"]].append(r)

    tex_abl = []
    tex_abl.append(r"\begin{table}[htbp]")
    tex_abl.append(r"\centering")
    tex_abl.append(r"\small")
    tex_abl.append(r"\caption{Context Window Ablation: Compact Incident Brief vs. Raw Evidence JSON}")
    tex_abl.append(r"\label{tab:context_ablation}")
    tex_abl.append(r"\begin{tabular}{@{}lcccc@{}}")
    tex_abl.append(r"\toprule")
    tex_abl.append(r"\textbf{Context Mode} & \textbf{Prompt Tokens} & \textbf{Output Tokens} & \textbf{LLM Latency (s)} & \textbf{Diag. Accuracy} \\ \midrule")

    for ctx in ["compact", "raw"]:
        sub = by_ctx[ctx]
        if not sub:
            continue
        p_tok, _ = mean_sd([x["llm_prompt_tokens"] for x in sub])
        o_tok, _ = mean_sd([x["llm_output_tokens"] for x in sub])
        lat, _ = mean_sd([x["llm_latency_seconds"] for x in sub])
        acc = sum(1 for x in sub if x["correct_diagnosis"]) / len(sub) * 100

        p_str = f"{p_tok:.0f}"
        o_str = f"{o_tok:.0f}"
        lat_str = f"${lat:.2f}\\text{{ s}}$"
        acc_str = f"{acc:.1f}\\%"

        if ctx == "compact":
            p_str = f"\\textbf{{{p_str}}}"
            lat_str = f"\\textbf{{{lat_str}}}"
            acc_str = f"\\textbf{{{acc_str}}}"

        tex_abl.append(f"\\textbf{{{ctx.capitalize()}}} & {p_str} & {o_str} & {lat_str} & {acc_str} \\\\")

    tex_abl.append(r"\bottomrule")
    tex_abl.append(r"\end{tabular}")
    tex_abl.append(r"\end{table}")

    (REPORT_DIR / "table_ablation.tex").write_text("\n".join(tex_abl), encoding="utf-8")
    print(f"Generated {REPORT_DIR / 'table_ablation.tex'}")

    # -------------------------------------------------------------
    # 4. Load Trend Table
    # -------------------------------------------------------------
    if LOAD_CSV.exists():
        with LOAD_CSV.open("r", encoding="utf-8") as f:
            load_rows = list(csv.DictReader(f))

        tex_load = []
        tex_load.append(r"\begin{table}[htbp]")
        tex_load.append(r"\centering")
        tex_load.append(r"\small")
        tex_load.append(r"\caption{Workload Scaling Trends: Latency and Throughput under Varying Locust Concurrency}")
        tex_load.append(r"\label{tab:load_scaling}")
        tex_load.append(r"\begin{tabular}{@{}ccccc@{}}")
        tex_load.append(r"\toprule")
        tex_load.append(r"\textbf{Concurrent Users} & \textbf{Throughput (req/s)} & \textbf{$p_{50}$ Latency (ms)} & \textbf{$p_{95}$ Latency (ms)} & \textbf{Error Rate} \\ \midrule")
        for lr in load_rows:
            u = lr["users"]
            rps = float(lr["requests_per_second"])
            p50 = float(lr["latency_p50_seconds"]) * 1000
            p95 = float(lr["latency_p95_seconds"]) * 1000
            err = float(lr["error_rate"]) * 100
            tex_load.append(f"{u} & {rps:.1f} & {p50:.1f} & {p95:.1f} & {err:.2f}\\% \\\\")
        tex_load.append(r"\bottomrule")
        tex_load.append(r"\end{tabular}")
        tex_load.append(r"\end{table}")

        (REPORT_DIR / "table_load_trend.tex").write_text("\n".join(tex_load), encoding="utf-8")
        print(f"Generated {REPORT_DIR / 'table_load_trend.tex'}")


if __name__ == "__main__":
    generate_tables()

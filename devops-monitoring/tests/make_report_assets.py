"""Build the paper's tables (LaTeX) and figures (vector PDF) from the REAL experiment results only.

    <python> tests/make_report_assets.py
Reads the run files listed in tests/results/experiment_manifest.log plus load_trend_*.csv.
Writes docs/report/paper/tables/*.tex, docs/report/paper/figures/*.pdf and prints a summary.
"""
from __future__ import annotations

import csv
import json
import re
import statistics as st
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "tests" / "results"
PAPER = ROOT.parent / "docs" / "report" / "paper"
TAB, FIG = PAPER / "tables", PAPER / "figures"
TAB.mkdir(parents=True, exist_ok=True)
FIG.mkdir(parents=True, exist_ok=True)

# --- which file belongs to which experiment (from the manifest, not guessed)
files = {}
for line in (RES / "experiment_manifest.log").read_text().splitlines():
    m = re.search(r"END (E\d_\w+): Saved (\S+\.json)", line)
    if m:
        files[m.group(1)] = Path(m.group(2).replace("\\", "/"))
runs = {k: json.loads(p.read_text()) for k, p in files.items()}
E1, E2, E3, E4 = (runs[k] for k in ("E1_tiered_compact", "E2_rules_baseline", "E3_llm_only", "E4_tiered_raw"))

# Re-score two fields from the raw run data (the runner's own versions were wrong for the final case list):
#  - false_action: any proposed action that is not the expected one (healthy/flag cases expect none).
#    The runner still listed cpu_hog/disk_full as "no action" cases from an older case design.
#  - recovered: only meaningful where a fix is expected; healthy/flag cases get None (not counted).
for rs in runs.values():
    for r in rs:
        exp = r.get("expect")
        want = exp.split(":")[-1] if exp and not exp.startswith("flag:") else None
        r["false_action"] = any(a != want for a in (r.get("proposed_actions") or []))
        if want is None:
            r["recovered"] = None

CASES = list(dict.fromkeys(r["case"] for r in E1))
NICE = {c: c.replace("_", r"\_") for c in CASES}


def ms(vals, fmt="{:.1f}"):
    vals = [v for v in vals if v is not None]
    if not vals:
        return "--"
    sd = st.stdev(vals) if len(vals) > 1 else 0.0
    return (fmt + r" $\pm$ " + fmt).format(st.mean(vals), sd)


def mean(vals):
    vals = [v for v in vals if v is not None]
    return st.mean(vals) if vals else None


def by_case(rs, case):
    return [r for r in rs if r["case"] == case]


def rate(rs, key):
    rs = [r for r in rs if r.get(key) is not None]
    return sum(bool(r.get(key)) for r in rs) / len(rs) if rs else 0.0


def mode_summary(rs):
    fault = [r for r in rs if r["case"] != "healthy_control"]
    # per-repeat accuracy -> mean +- sd over the 3 repeats
    reps = {}
    for i, r in enumerate(rs):
        reps.setdefault(i % len(CASES) if len(rs) == 3 * len(CASES) else 0, None)
    per_rep = []
    n = len(rs) // 3
    for k in range(3):
        chunk = [r for r in rs if True][k * n:(k + 1) * n]
        per_rep.append(chunk)
    return dict(
        diag=[rate(c, "correct_diagnosis") * 100 for c in per_rep],
        rec=[rate(c, "recovered") * 100 for c in per_rep],
        expl=[rate(c, "explanation_correct") * 100 for c in per_rep],
        false=sum(bool(r.get("false_action")) for r in rs),
        detect=[r.get("detect_seconds") for r in fault],
        fix=[r.get("fix_seconds") for r in fault if r.get("fix_seconds")],
        tokens=[r.get("llm_prompt_tokens") for r in rs if r.get("llm_prompt_tokens")],
        lat=[r.get("llm_latency_seconds") for r in rs if r.get("llm_latency_seconds")],
        n=len(rs),
    )


# runs are written in order case-by-case or repeat-by-repeat; check the order to split repeats correctly
def split_repeats(rs):
    seen, reps = {}, [[], [], []]
    for r in rs:
        i = seen.get(r["case"], 0)
        seen[r["case"]] = i + 1
        reps[min(i, 2)].append(r)
    return reps


def summary(rs):
    reps = split_repeats(rs)
    fault = [r for r in rs if r["case"] != "healthy_control"]
    return dict(
        diag=[rate(c, "correct_diagnosis") * 100 for c in reps],
        rec=[rate(c, "recovered") * 100 for c in reps],
        expl=[rate(c, "explanation_correct") * 100 for c in reps],
        false=sum(bool(r.get("false_action")) for r in rs),
        detect=[r.get("detect_seconds") for r in fault],
        fix=[r.get("fix_seconds") for r in fault if r.get("fix_seconds")],
        tokens=[r.get("llm_prompt_tokens") for r in rs if r.get("llm_prompt_tokens")],
        lat=[r.get("llm_latency_seconds") for r in rs if r.get("llm_latency_seconds")],
        n=len(rs),
    )


S = {"Rules only (T0)": summary(E2), "LLM only (T1)": summary(E3), "Tiered (proposed)": summary(E1)}

# ---------------------------------------------------------------- Table: main comparison
rows = []
metrics = [("Correct diagnosis (\\%)", "diag", max), ("Strict recovery (\\%)", "rec", max),
           ("Correct explanation (\\%)", "expl", max)]
lines = [r"\begin{table}[t]", r"\centering",
         r"\caption{Main results over 13 fault cases $\times$ 3 repeats (39 runs per mode), 15 concurrent shoppers. "
         r"Mean $\pm$ SD across the 3 repeats; best in bold.}",
         r"\label{tab:main}", r"\begin{tabular}{lccc}", r"\toprule",
         "Metric & " + " & ".join(S) + r" \\", r"\midrule"]
for label, key, best in metrics:
    means = {m: st.mean(s[key]) for m, s in S.items()}
    b = best(means.values())
    cells = []
    for m, s in S.items():
        c = ms(s[key])
        cells.append(r"\textbf{" + c + "}" if abs(means[m] - b) < 1e-9 else c)
    lines.append(f"{label} & " + " & ".join(cells) + r" \\")
det = {m: mean(s["detect"]) for m, s in S.items()}
cells = [(r"\textbf{%s}" if det[m] == min(det.values()) else "%s") % ms(s["detect"]) for m, s in S.items()]
lines.append("Time to diagnosis (s) & " + " & ".join(cells) + r" \\")
cells = [ms(s["fix"]) for s in S.values()]
lines.append("Fix + verify time (s) & " + " & ".join(cells) + r" \\")
fa = {m: s["false"] for m, s in S.items()}
cells = [(r"\textbf{%d}" if v == min(fa.values()) else "%d") % v for v in fa.values()]
lines.append("Unsafe/false actions & " + " & ".join(cells) + r" \\")
cells = [ms(s["tokens"], "{:.0f}") for s in S.values()]
lines.append("LLM prompt tokens / run & " + " & ".join(cells) + r" \\")
lines += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
(TAB / "main_results.tex").write_text("\n".join(lines))

# ---------------------------------------------------------------- Table: per case
lines = [r"\begin{table}[t]", r"\centering", r"\small",
         r"\caption{Per-case results (correct diagnosis out of 3 repeats; tiered time in seconds, mean $\pm$ SD).}",
         r"\label{tab:percase}", r"\begin{tabular}{lccccc}", r"\toprule",
         r"Fault case & Rules & LLM & Tiered & Detect (s) & Fix (s) \\", r"\midrule"]
for c in CASES:
    a, b, t = by_case(E2, c), by_case(E3, c), by_case(E1, c)
    f = lambda rs: f"{sum(bool(r['correct_diagnosis']) for r in rs)}/{len(rs)}"
    fx = ms([r.get("fix_seconds") for r in t if r.get("fix_seconds")])
    lines.append(f"{NICE[c]} & {f(a)} & {f(b)} & {f(t)} & {ms([r['detect_seconds'] for r in t])} & {fx}" + r" \\")
lines += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
(TAB / "per_case.tex").write_text("\n".join(lines))

# ---------------------------------------------------------------- Table: ablation (compact vs raw)
ab_cases = list(dict.fromkeys(r["case"] for r in E4))
comp = [r for r in E1 if r["case"] in ab_cases]
A = {"Compact brief (proposed)": summary(comp), "Raw context": summary(E4)}
lines = [r"\begin{table}[t]", r"\centering",
         r"\caption{Ablation: compact context vs raw context (tiered mode, 4 cases $\times$ 3 repeats).}",
         r"\label{tab:ablation}", r"\begin{tabular}{lcc}", r"\toprule",
         "Metric & " + " & ".join(A) + r" \\", r"\midrule"]
for label, key in [("Correct diagnosis (\\%)", "diag"), ("Strict recovery (\\%)", "rec"),
                   ("Correct explanation (\\%)", "expl")]:
    lines.append(f"{label} & " + " & ".join(ms(s[key]) for s in A.values()) + r" \\")
lines.append("LLM prompt tokens / run & " + " & ".join(ms(s["tokens"], "{:.0f}") for s in A.values()) + r" \\")
lines.append("LLM latency (s) & " + " & ".join(ms(s["lat"], "{:.2f}") for s in A.values()) + r" \\")
lines.append("Time to diagnosis (s) & " + " & ".join(ms(s["detect"]) for s in A.values()) + r" \\")
lines += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
(TAB / "ablation.tex").write_text("\n".join(lines))

# ---------------------------------------------------------------- Table + figure: load trend
lt = sorted(RES.glob("load_trend_*.csv"))[-1]
load = list(csv.DictReader(lt.open()))
lines = [r"\begin{table}[t]", r"\centering",
         r"\caption{Shop behaviour under load (Locust, 3 minutes per level, healthy system).}",
         r"\label{tab:load}", r"\begin{tabular}{rrrrrrr}", r"\toprule",
         r"Users & Requests & Req/s & p50 (ms) & p95 (ms) & Server p95 (ms) & Errors (\%) \\", r"\midrule"]
for r in load:
    lines.append(f"{r['users']} & {r['requests']} & {r['requests_per_second']} & {float(r['latency_p50_ms']):.0f} & "
                 f"{float(r['latency_p95_ms']):.0f} & {r['server_p95_ms']} & {float(r['error_rate'])*100:.1f}" + r" \\")
lines += [r"\bottomrule", r"\end{tabular}", r"\end{table}"]
(TAB / "load_trend.tex").write_text("\n".join(lines))

plt.rcParams.update({"font.size": 9, "font.family": "serif", "pdf.fonttype": 42})
COL = ["#4C72B0", "#DD8452", "#55A868"]

# Fig: accuracy by mode
fig, ax = plt.subplots(figsize=(5.5, 2.8))
labels = ["Diagnosis", "Recovery", "Explanation"]
for i, (m, s) in enumerate(S.items()):
    vals = [st.mean(s[k]) for k in ("diag", "rec", "expl")]
    sds = [st.stdev(s[k]) for k in ("diag", "rec", "expl")]
    ax.bar([x + (i - 1) * 0.26 for x in range(3)], vals, 0.26, yerr=sds, capsize=3, label=m, color=COL[i])
ax.set_xticks(range(3), labels)
ax.set_ylabel("% of runs")
ax.set_ylim(0, 105)
ax.legend(fontsize=7, loc="lower left")
fig.tight_layout()
fig.savefig(FIG / "accuracy_by_mode.pdf")

# Fig: detection time per case (tiered), mean +- sd
fig, ax = plt.subplots(figsize=(5.5, 3.2))
fc = [c for c in CASES if c != "healthy_control"]
for i, (m, rs) in enumerate([("Rules", E2), ("LLM", E3), ("Tiered", E1)]):
    mu = [mean([r["detect_seconds"] for r in by_case(rs, c)]) for c in fc]
    sd = [st.stdev([r["detect_seconds"] for r in by_case(rs, c)]) for c in fc]
    ax.barh([y + (i - 1) * 0.27 for y in range(len(fc))], mu, 0.27, xerr=sd, capsize=2,
            label=m, color=COL[[0, 1, 2][i]])
ax.set_yticks(range(len(fc)), [c.replace("_", " ") for c in fc], fontsize=7)
ax.invert_yaxis()
ax.set_xlabel("Time to diagnosis (s)")
ax.legend(fontsize=7)
fig.tight_layout()
fig.savefig(FIG / "detect_time_per_case.pdf")

# Fig: ablation tokens vs latency
fig, ax = plt.subplots(1, 2, figsize=(5.5, 2.4))
names = ["Compact", "Raw"]
for j, key, yl in [(0, "tokens", "Prompt tokens / run"), (1, "lat", "LLM latency (s)")]:
    vals = [mean(s[key]) or 0 for s in A.values()]
    sds = [st.stdev(s[key]) if len(s[key]) > 1 else 0 for s in A.values()]
    ax[j].bar(names, vals, yerr=sds, capsize=3, color=[COL[2], COL[1]])
    ax[j].set_ylabel(yl)
fig.tight_layout()
fig.savefig(FIG / "ablation_context.pdf")

# Fig: load trend
fig, ax = plt.subplots(figsize=(5.0, 2.6))
u = [int(r["users"]) for r in load]
for key, lab, c in [("latency_p50_ms", "Client p50", COL[0]), ("latency_p95_ms", "Client p95", COL[1]),
                    ("server_p95_ms", "Server p95", COL[2])]:
    ax.plot(u, [float(r[key]) for r in load], "o-", label=lab, color=c)
ax2 = ax.twinx()
ax2.bar(u, [float(r["requests_per_second"]) for r in load], width=2, alpha=0.2, color="grey")
ax2.set_ylabel("Req/s (bars)")
ax.set_xlabel("Concurrent users")
ax.set_ylabel("Latency (ms)")
ax.set_xticks(u)
ax.legend(fontsize=7, loc="upper left")
fig.tight_layout()
fig.savefig(FIG / "load_trend.pdf")

# ---------------------------------------------------------------- console summary
for m, s in {**S, **A}.items():
    print(f"{m:26s} n={s['n']:2d} diag={ms(s['diag'])} rec={ms(s['rec'])} expl={ms(s['expl'])} "
          f"false={s['false']} detect={ms(s['detect'])} fix={ms(s['fix'])} tok={ms(s['tokens'],'{:.0f}')} "
          f"lat={ms(s['lat'],'{:.2f}')}")
print("\nPer case correct diagnosis (rules / llm / tiered) and misses:")
for c in CASES:
    print(f"  {c:26s}", *(f"{sum(bool(r['correct_diagnosis']) for r in by_case(rs, c))}/3" for rs in (E2, E3, E1)),
          "| rec", *(f"{sum(bool(r['recovered']) for r in by_case(rs, c))}/3" if by_case(rs, c)[0]['recovered'] is not None else "n/a" for rs in (E2, E3, E1)),
          "| expl", *(f"{sum(bool(r['explanation_correct']) for r in by_case(rs, c))}/3" for rs in (E2, E3, E1)))
print("\nLLM-only errors:", sum("failed" in (r.get("llm_summary") or "") for r in E3), "of", len(E3))
for r in E3:
    if not r["correct_diagnosis"]:
        print("  ", r["case"], "|", (r.get("llm_summary") or "")[:140], "| actions", r.get("proposed_actions"))
print("Load:", lt.name)

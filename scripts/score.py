#!/usr/bin/env python3
"""Score experiment variants using J = w1*T + w2*M + w3*L + w4*C and hard constraints.

Lower J is better; the control variant has T = M = L = C = 1.0 and J = sum(w_i) = 1.0.
"""
import argparse
import json
import math
import statistics
import sys
from pathlib import Path

PRESETS = {
    "general": (0.55, 0.20, 0.15, 0.10),
    "server": (0.35, 0.20, 0.35, 0.10),
    "data": (0.65, 0.25, 0.05, 0.05),
}


def geomean(values):
    pos = [v for v in values if v and v > 0]
    if not pos:
        return 1.0
    return math.exp(sum(math.log(v) for v in pos) / len(pos))


def parse_weights(spec):
    if spec in PRESETS:
        return PRESETS[spec]
    parts = [float(x) for x in spec.split(",")]
    if len(parts) != 4 or any(p < 0 for p in parts) or sum(parts) <= 0:
        raise SystemExit("error: --weights must be a preset (general|server|data) or 4 non-negative numbers w1,w2,w3,w4")
    total = sum(parts)
    return tuple(p / total for p in parts)



# Two-sided 95% Student-t critical values by degrees of freedom (df = 1..30, fallback 1.96)
_T_CRIT_95 = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306,
    9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179, 13: 2.160, 14: 2.145, 15: 2.131,
    16: 2.120, 17: 2.110, 18: 2.101, 19: 2.093, 20: 2.086, 25: 2.060, 30: 2.042,
}


def t_crit_95(df):
    if df < 1:
        return 2.0
    if df in _T_CRIT_95:
        return _T_CRIT_95[df]
    if df > 30:
        return 1.96
    for k in sorted(_T_CRIT_95):
        if k >= df:
            return _T_CRIT_95[k]
    return 1.96


def log_ratio_ci_95(base_vals, cand_vals):
    """Compute 95% CI for candidate/base time ratio (slowdown = ratio - 1) on log-scale."""
    b = [math.log(x) for x in base_vals if x > 0]
    c = [math.log(x) for x in cand_vals if x > 0]
    if len(b) < 2 or len(c) < 2:
        ratio = (statistics.median(cand_vals) / statistics.median(base_vals)) if base_vals and cand_vals else 1.0
        return {"ratio_lo": round(ratio, 4), "ratio_hi": round(ratio, 4), "slowdown_lo_pct": round((ratio - 1.0) * 100.0, 2), "slowdown_hi_pct": round((ratio - 1.0) * 100.0, 2)}
    mb, mc = statistics.mean(b), statistics.mean(c)
    vb, vc = statistics.variance(b), statistics.variance(c)
    se = math.sqrt(vb / len(b) + vc / len(c))
    if se == 0.0:
        ratio = math.exp(mc - mb)
        return {"ratio_lo": round(ratio, 4), "ratio_hi": round(ratio, 4), "slowdown_lo_pct": round((ratio - 1.0) * 100.0, 2), "slowdown_hi_pct": round((ratio - 1.0) * 100.0, 2)}
    # Welch-Satterthwaite df
    num = (vb / len(b) + vc / len(c)) ** 2
    den = ((vb / len(b)) ** 2) / (len(b) - 1) + ((vc / len(c)) ** 2) / (len(c) - 1)
    df = max(1, int(round(num / den))) if den > 0 else min(len(b), len(c)) - 1
    half = t_crit_95(df) * se
    diff = mc - mb
    lo = math.exp(diff - half)
    hi = math.exp(diff + half)
    return {
        "ratio_lo": round(lo, 4),
        "ratio_hi": round(hi, 4),
        "slowdown_lo_pct": round((lo - 1.0) * 100.0, 2),
        "slowdown_hi_pct": round((hi - 1.0) * 100.0, 2),
    }


def score_report(report, weights, epsilon, control_variant=None):
    summaries = report.get("summary", [])
    if not summaries:
        raise SystemExit("error: report has no summary entries")

    variants = list(dict.fromkeys(s["variant"] for s in summaries))
    control = control_variant or variants[0]
    if control not in variants:
        raise SystemExit(f"error: control variant '{control}' not found in {variants}")

    by_variant = {v: {} for v in variants}
    for s in summaries:
        by_variant[s["variant"]][s["workload"]] = s

    runs_by_vw = {}
    for r in report.get("runs", []):
        if r.get("mode", "timing") == "timing":
            runs_by_vw.setdefault((r["variant"], r["workload"]), []).append(r["execution_time_ms"])

    workloads = list(by_variant[control].keys())
    w1, w2, w3, w4 = weights
    results = []

    for v in variants:
        t_ratios = []
        m_ratios = []
        l_ratios = []
        c_ratios = []
        slowdowns = {}
        per_workload_ci = {}
        missing = []

        for w in workloads:
            base = by_variant[control][w]
            cand = by_variant[v].get(w)
            if cand is None:
                missing.append(w)
                continue
            bt = base["execution_time_ms"]["median"]
            ct = cand["execution_time_ms"]["median"]
            t_ratio = ct / bt if bt > 0 else 1.0
            t_ratios.append(t_ratio)
            slowdowns[w] = t_ratio - 1.0  # > 0 means slower than control
            b_runs = runs_by_vw.get((control, w), [bt])
            c_runs = runs_by_vw.get((v, w), [ct])
            ci = log_ratio_ci_95(b_runs, c_runs)
            ci["median_ratio"] = round(t_ratio, 4)
            ci["median_slowdown_pct"] = round((t_ratio - 1.0) * 100.0, 2)
            per_workload_ci[w] = ci

            bm = base["peak_rss_bytes"]
            cm = cand["peak_rss_bytes"]
            m_ratios.append(cm / bm if bm > 0 else 1.0)

            bl = base["execution_time_ms"].get("p95", base["execution_time_ms"]["max"])
            cl = cand["execution_time_ms"].get("p95", cand["execution_time_ms"]["max"])
            l_ratios.append(cl / bl if bl > 0 else 1.0)

            bc = base.get("cold_time_ms", base["execution_time_ms"])["median"]
            cc = cand.get("cold_time_ms", cand["execution_time_ms"])["median"]
            c_ratios.append(cc / bc if bc > 0 else 1.0)

        T = geomean(t_ratios)
        M = geomean(m_ratios)
        L = geomean(l_ratios)
        C = geomean(c_ratios)
        J = w1 * T + w2 * M + w3 * L + w4 * C

        worst_workload = max(slowdowns, key=slowdowns.get) if slowdowns else None
        worst_slowdown = slowdowns[worst_workload] if worst_workload else 0.0

        # Constraints check:
        # Correctness & semantic parity are enforced by run.py's verify() and cross-variant checksum match.
        # Memory leak check: ensure no uncollectable GC objects were recorded.
        uncollectable = sum(
            r.get("gc_uncollectable", 0)
            for r in report.get("runs", [])
            if r.get("variant") == v
        )
        violations = []
        noise_aware_violations = []
        if missing:
            violations.append(f"missing workloads: {', '.join(missing)}")
            noise_aware_violations.append(f"missing workloads: {', '.join(missing)}")
        if uncollectable > 0:
            violations.append(f"gc_uncollectable={uncollectable}")
            noise_aware_violations.append(f"gc_uncollectable={uncollectable}")
        if worst_slowdown > epsilon:
            violations.append(
                f"worst slowdown {worst_slowdown * 100:+.2f}% on {worst_workload} > epsilon ({epsilon * 100:.2f}%)"
            )
        for w, sd in slowdowns.items():
            ci = per_workload_ci.get(w, {})
            if sd > epsilon and ci.get("slowdown_lo_pct", 0.0) > 0.0:
                noise_aware_violations.append(
                    f"statistically significant slowdown {sd * 100:+.2f}% (95% CI [{ci.get('slowdown_lo_pct', 0.0):+.2f}%, {ci.get('slowdown_hi_pct', 0.0):+.2f}%]) on {w} > epsilon ({epsilon * 100:.2f}%)"
                )

        results.append({
            "variant": v,
            "control": control,
            "T": round(T, 4),
            "M": round(M, 4),
            "L": round(L, 4),
            "C": round(C, 4),
            "J": round(J, 4),
            "geomean_speedup": round(1.0 / T, 4) if T > 0 else None,
            "worst_workload": worst_workload,
            "worst_slowdown_pct": round(worst_slowdown * 100.0, 2),
            "passes_constraints": len(violations) == 0,
            "violations": violations,
            "passes_noise_aware_gate": len(noise_aware_violations) == 0,
            "noise_aware_violations": noise_aware_violations,
            "per_workload_ci": per_workload_ci,
        })
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", help="Path to a JSON result file produced by scripts/run.py")
    parser.add_argument(
        "--weights",
        default="general",
        help="Preset (general|server|data) or comma-separated w1,w2,w3,w4 (default: general)",
    )
    parser.add_argument(
        "--epsilon",
        type=float,
        default=0.02,
        help="Maximum allowed per-workload slowdown fraction (default: 0.02 = 2%%)",
    )
    parser.add_argument("--control", help="Control variant name (default: first variant)")
    parser.add_argument("--json", action="store_true", help="Output JSON instead of a table")
    args = parser.parse_args()

    report = json.loads(Path(args.result).read_text())
    weights = parse_weights(args.weights)
    scored = score_report(report, weights, args.epsilon, args.control)

    if args.json:
        print(json.dumps({"weights": weights, "epsilon": args.epsilon, "scores": scored}, indent=2))
        return 0

    print(f"Weights (T, M, L, C) = {tuple(round(w, 3) for w in weights)}, epsilon = {args.epsilon * 100:.1f}%")
    print(f"{'variant':<22} {'T':>7} {'M':>7} {'L':>7} {'C':>7} {'J':>8} {'speedup':>8} {'max slow':>9} {'status'}")
    for r in scored:
        raw_s = "PASS" if r["passes_constraints"] else "FAIL"
        na_s = "PASS" if r["passes_noise_aware_gate"] else "FAIL"
        status = f"raw={raw_s}, noise-aware={na_s}" + ("" if r["passes_constraints"] else " (" + "; ".join(r["violations"]) + ")")
        print(
            f"{r['variant']:<22} {r['T']:>7.4f} {r['M']:>7.4f} {r['L']:>7.4f} {r['C']:>7.4f} "
            f"{r['J']:>8.4f} {r['geomean_speedup']:>7.3f}x {r['worst_slowdown_pct']:>+8.2f}% {status}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())

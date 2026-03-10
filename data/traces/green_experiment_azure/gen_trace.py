"""
green_experiment_azure trace processor.

Reads invocations.csv and durations.csv, produces a stacked bar plot
and regenerates the Dirigent / loader config files.

Usage:
    python3 gen_trace.py [--dirigent-ip HOST:PORT]

Outputs (written next to this script):
    invocations_plot.png
    config.json              (also written to cmd/)
    dirigent.json            (unchanged — already present)

Written to cmd/:
    config_dirigent_green_experiment_azure.json
    dirigent/config_containerd_green_experiment_azure.json
"""

import argparse
import json
import os
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker

OUT_DIR    = os.path.dirname(os.path.abspath(__file__))
TRACE_NAME = os.path.basename(OUT_DIR)   # "green_experiment_azure"

DEFAULT_DIRIGENT_IP = "pc91.cloudlab.umass.edu:9091"

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def parse_args():
    parser = argparse.ArgumentParser(description="green_experiment_azure processor")
    parser.add_argument(
        "--dirigent-ip",
        default=DEFAULT_DIRIGENT_IP,
        metavar="HOST:PORT",
        help=f"Dirigent control-plane address (default: {DEFAULT_DIRIGENT_IP})",
    )
    return parser.parse_args()

# ---------------------------------------------------------------------------
# Load data
# ---------------------------------------------------------------------------

def load_trace():
    inv_df = pd.read_csv(os.path.join(OUT_DIR, "invocations.csv"))
    dur_df = pd.read_csv(os.path.join(OUT_DIR, "durations.csv"))

    dur_lookup = dict(zip(dur_df["HashFunction"], dur_df["Average"]))

    META_COLS = ["HashOwner", "HashApp", "HashFunction", "Trigger"]
    sec_cols  = [c for c in inv_df.columns if c not in META_COLS]
    seconds   = np.array([int(c) for c in sec_cols])
    t_rel     = seconds - seconds[0]

    functions = []
    for _, row in inv_df.iterrows():
        func_id   = row["HashFunction"]
        inv_arr   = row[sec_cols].values.astype(int)
        total_inv = int(inv_arr.sum())
        avg_dur   = dur_lookup.get(func_id, float("nan"))
        functions.append({
            "func_id":    func_id,
            "inv_arr":    inv_arr,
            "total_inv":  total_inv,
            "avg_dur_ms": avg_dur,
        })

    functions.sort(key=lambda x: -x["total_inv"])
    return functions, t_rel, int(seconds[0])

# ---------------------------------------------------------------------------
# Config writers
# ---------------------------------------------------------------------------

def write_dirigent_config(dirigent_ip: str) -> None:
    template_path = os.path.normpath(
        os.path.join(OUT_DIR, "..", "..", "..", "cmd", "dirigent", "config_containerd.json")
    )
    out_path = os.path.normpath(
        os.path.join(OUT_DIR, "..", "..", "..", "cmd", "dirigent",
                     f"config_containerd_{TRACE_NAME}.json")
    )
    with open(template_path) as f:
        cfg = json.load(f)
    cfg["DirigentControlPlaneIP"] = dirigent_ip
    with open(out_path, "w") as f:
        json.dump(cfg, f, indent=2)
    print(f"Written cmd/dirigent/config_containerd_{TRACE_NAME}.json  (IP={dirigent_ip})")


def write_loader_config(functions, t_rel) -> None:
    duration_s = int(t_rel[-1]) + 1
    config = {
        "Seed": 42,
        "Platform": "Dirigent",
        "DirigentConfigPath": f"cmd/dirigent/config_containerd_{TRACE_NAME}.json",
        "InvokeProtocol": "http2",
        "EndpointPort": 80,
        "TracePath": f"data/traces/{TRACE_NAME}",
        "Granularity": "second",
        "OutputPathPrefix": f"data/out/{TRACE_NAME}",
        "IATDistribution": "equidistant",
        "CPULimit": "1vCPU",
        "ExperimentDuration": duration_s,
        "WarmupDuration": 0,
        "IsPartiallyPanic": False,
        "EnableZipkinTracing": False,
        "EnableMetricsScrapping": False,
        "MetricScrapingPeriodSeconds": 15,
        "AutoscalingMetric": "concurrency",
        "GRPCConnectionTimeoutSeconds": 60,
        "GRPCFunctionTimeoutSeconds": 900,
        "DAGMode": False,
    }
    trace_cfg_path = os.path.join(OUT_DIR, "config.json")
    cmd_cfg_path   = os.path.normpath(
        os.path.join(OUT_DIR, "..", "..", "..", "cmd", f"config_dirigent_{TRACE_NAME}.json")
    )
    for path in (trace_cfg_path, cmd_cfg_path):
        with open(path, "w") as f:
            json.dump(config, f, indent=2)
    print(f"Written config.json  (also at cmd/config_dirigent_{TRACE_NAME}.json)")

# ---------------------------------------------------------------------------
# Plot
# ---------------------------------------------------------------------------

def write_plot(functions, t_rel) -> None:
    total_invocations = sum(f["total_inv"] for f in functions)
    total_work_s = sum(
        f["total_inv"] * f["avg_dur_ms"] / 1000.0
        for f in functions
        if not np.isnan(f["avg_dur_ms"])
    )

    fig, ax = plt.subplots(figsize=(16, 5))
    bottom  = np.zeros(len(t_rel))
    colors  = plt.get_cmap("tab20").colors

    for i, f in enumerate(functions):
        short_id = f["func_id"][:8] + "…"
        dur_str  = f"{f['avg_dur_ms']:.0f}ms" if not np.isnan(f["avg_dur_ms"]) else "?"
        label    = f"{short_id}  total={f['total_inv']:,}  avg_dur={dur_str}"
        ax.bar(t_rel, f["inv_arr"], bottom=bottom, width=1.0,
               color=colors[i % len(colors)], label=label, linewidth=0)
        bottom += f["inv_arr"]

    ax.set_xlabel("Time (s)", fontsize=11)
    ax.set_ylabel("Invocations / s", fontsize=11)
    ax.set_title(
        f"Invocations per Second — {TRACE_NAME}  "
        f"({len(functions)} funcs, {total_invocations:,} inv, "
        f"total work ≈ {total_work_s:.0f}s)",
        fontsize=12, fontweight="bold",
    )
    ax.set_xlim(-0.5, t_rel[-1] + 0.5)
    ax.yaxis.set_major_locator(ticker.MaxNLocator(integer=True))
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    ax.legend(loc="upper left", bbox_to_anchor=(1.01, 1),
               borderaxespad=0, fontsize=7, framealpha=0.85)
    plt.ylim(0, 200)

    fig.tight_layout()
    out_path = os.path.join(OUT_DIR, "invocations_plot.png")
    fig.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    print(f"Written invocations_plot.png")

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

def print_summary(functions, t_rel) -> None:
    total_inv    = sum(f["total_inv"] for f in functions)
    total_work_s = sum(
        f["total_inv"] * f["avg_dur_ms"] / 1000.0
        for f in functions if not np.isnan(f["avg_dur_ms"])
    )
    print(
        f"\nSummary:\n"
        f"  Functions      : {len(functions)}\n"
        f"  Trace duration : {int(t_rel[-1]) + 1}s\n"
        f"  Total inv.     : {total_inv:,}\n"
        f"  Total work     : {total_work_s:.0f}s  ({total_work_s/3600:.2f}h)"
    )

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    args = parse_args()
    functions, t_rel, _ = load_trace()
    write_dirigent_config(args.dirigent_ip)
    write_loader_config(functions, t_rel)
    write_plot(functions, t_rel)
    print_summary(functions, t_rel)


if __name__ == "__main__":
    main()

"""
Green experiment load generator.

One function with a piecewise load profile:
- Base load: BASE_QPS ± Gaussian noise (std = BASE_NOISE * BASE_QPS)
- Burst intervals: peak drawn from Exponential(mean=BURST_MEAN_QPS),
  placed randomly with BURST_DENSITY fraction of time covered

Usage:
    python3 gen_trace.py [--dirigent-ip HOST:PORT]

Outputs (written next to this script):
  invocations.csv  – per-second invocation counts
  durations.csv    – duration percentile stats per function
  memory.csv       – memory allocation stats per function
  dirigent.json    – Dirigent deployment spec per function
  config.json      – loader experiment config (also written to cmd/)
"""

import argparse
import json
import os
import numpy as np
import pandas as pd
from dataclasses import dataclass
from typing import List

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

SEED = 42
np.random.seed(SEED)

DEFAULT_DIRIGENT_IP      = "clstore02.clemson.cloudlab.us:9091"

IMAGE                    = "docker.io/cvetkovic/dirigent_http2_trace_function:latest"
MEMORY_MB                = 128
SCALING_UPPER            = 10
SCALING_LOWER            = 0
ITERATION_MULTIPLIER     = 102   # Cloudlab xl170 benchmark @ 1s
IO_PERCENTAGE            = 0
EXPERIMENT_DURATION_SECONDS = 60 * 20

# --- Load shape parameters ---
BASE_QPS           = 20     # invocations/s baseline (mean)
BASE_NOISE         = 0.15   # Gaussian noise as fraction of BASE_QPS (0 = no noise)
                             # e.g. 0.15 → std = 4.5 qps around the mean
BURST_MEAN_QPS     = 40     # mean of Exponential distribution for burst peak height
BURST_DURATION_S   = 5      # length of each burst interval [s]
BURST_DENSITY      = 0.1   # fraction of time spent in bursts (0–1)

# --- Function execution ---
DUR_MEAN_MS  = 10    # execution duration mean [ms]
DUR_STD_MS   = 0     # execution duration std  [ms] (0 = deterministic)
RESP_MEAN    = 256   # response body size mean [bytes]
RESP_STD     = 64    # response body size std  [bytes]

OUT_DIR    = os.path.dirname(os.path.abspath(__file__))
TRACE_NAME = os.path.basename(OUT_DIR)   # "green_experiment_load"

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def parse_args():
    parser = argparse.ArgumentParser(description="Green experiment load generator")
    parser.add_argument(
        "--dirigent-ip",
        default=DEFAULT_DIRIGENT_IP,
        metavar="HOST:PORT",
        help=f"Dirigent control-plane address (default: {DEFAULT_DIRIGENT_IP})",
    )
    return parser.parse_args()

# ---------------------------------------------------------------------------
# Invocation schedule generation
# ---------------------------------------------------------------------------

def build_inv_per_second() -> np.ndarray:
    """
    Build per-second invocation array.

    Base layer: Gaussian noise around BASE_QPS (std = BASE_NOISE * BASE_QPS).
    Burst layer: Gaussian bell centered at a random timestamp.
      - peak drawn from Exp(mean=BURST_MEAN_QPS), added on top of base load
      - sigma = BURST_DURATION_S / 2.5  (bell width; ~±2.5σ fits within window)
      - bursts spaced at least 3*sigma apart so bells don't merge
    """
    rng   = np.random.default_rng(SEED)
    T     = EXPERIMENT_DURATION_SECONDS
    sigma = BURST_DURATION_S / 2.5
    pad   = int(np.ceil(3 * sigma))   # exclusion zone around each burst center

    # Base load with noise
    noise     = rng.normal(0, BASE_NOISE * BASE_QPS, size=T)
    inv_float = np.maximum(BASE_QPS + noise, 0.0)

    # Number of bursts to place
    n_bursts = max(1, int(round(BURST_DENSITY * T / BURST_DURATION_S)))

    seconds      = np.arange(T, dtype=float)
    centers      = []
    placed       = 0
    attempts     = 0
    while placed < n_bursts and attempts < 10_000:
        t = float(rng.integers(pad, T - pad))
        if all(abs(t - c) >= 3 * sigma for c in centers):
            peak = float(np.clip(
                rng.exponential(BURST_MEAN_QPS),
                BASE_QPS * 0.5,        # floor: at least half base
                5 * BURST_MEAN_QPS,    # ceiling: no absurd outliers
            ))
            inv_float += peak * np.exp(-0.5 * ((seconds - t) / sigma) ** 2)
            centers.append(t)
            placed += 1
        attempts += 1

    return np.maximum(np.round(inv_float).astype(int), 0)


# ---------------------------------------------------------------------------
# Duration / memory helpers
# ---------------------------------------------------------------------------

def sample_durations(total_inv: int) -> np.ndarray:
    if DUR_STD_MS == 0 or total_inv == 0:
        return np.full(max(total_inv, 1), DUR_MEAN_MS)
    return np.maximum(
        np.random.normal(DUR_MEAN_MS, DUR_STD_MS, size=total_inv),
        1.0,
    )


def duration_percentiles(samples: np.ndarray) -> dict:
    pcts = [0, 1, 25, 50, 75, 99, 100]
    return {p: float(np.percentile(samples, p)) for p in pcts}


# ---------------------------------------------------------------------------
# CSV / JSON writers
# ---------------------------------------------------------------------------

def write_invocations(inv_per_second: np.ndarray) -> None:
    seconds = list(range(1, EXPERIMENT_DURATION_SECONDS + 1))
    row = {
        "HashOwner":    "owner0",
        "HashApp":      "app0",
        "HashFunction": "func0",
        "Trigger":      "queue",
        **{s: int(inv_per_second[s - 1]) for s in seconds},
    }
    df = pd.DataFrame([row], columns=["HashOwner", "HashApp", "HashFunction", "Trigger"] + seconds)
    df.to_csv(os.path.join(OUT_DIR, "invocations.csv"), index=False)
    print(f"Written invocations.csv  ({EXPERIMENT_DURATION_SECONDS}s, "
          f"total_inv={int(inv_per_second.sum()):,})")


def write_durations(dur_samples: np.ndarray) -> None:
    p = duration_percentiles(dur_samples)
    row = {
        "HashOwner":              "owner0",
        "HashApp":                "app0",
        "HashFunction":           "func0",
        "Average":                round(float(dur_samples.mean()), 2),
        "Count":                  float(len(dur_samples)),
        "Minimum":                round(p[0],   2),
        "Maximum":                round(p[100], 2),
        "percentile_Average_0":   round(p[0],   2),
        "percentile_Average_1":   round(p[1],   2),
        "percentile_Average_25":  round(p[25],  2),
        "percentile_Average_50":  round(p[50],  2),
        "percentile_Average_75":  round(p[75],  2),
        "percentile_Average_99":  round(p[99],  2),
        "percentile_Average_100": round(p[100], 2),
    }
    pd.DataFrame([row]).to_csv(os.path.join(OUT_DIR, "durations.csv"), index=False)
    print("Written durations.csv")


def write_memory() -> None:
    row = {
        "HashOwner":                "owner0",
        "HashApp":                  "app0",
        "HashFunction":             "func0",
        "SampleCount":              1.0,
        "AverageAllocatedMb":       float(MEMORY_MB),
        "AverageAllocatedMb_pct1":  float(MEMORY_MB),
        "AverageAllocatedMb_pct5":  float(MEMORY_MB),
        "AverageAllocatedMb_pct25": float(MEMORY_MB),
        "AverageAllocatedMb_pct50": float(MEMORY_MB),
        "AverageAllocatedMb_pct75": float(MEMORY_MB),
        "AverageAllocatedMb_pct95": float(MEMORY_MB),
        "AverageAllocatedMb_pct99": float(MEMORY_MB),
        "AverageAllocatedMb_pct100":float(MEMORY_MB),
    }
    pd.DataFrame([row]).to_csv(os.path.join(OUT_DIR, "memory.csv"), index=False)
    print("Written memory.csv")


def write_dirigent(dirigent_ip: str) -> None:
    entry = {
        "HashFunction":        "func0",
        "Image":               IMAGE,
        "Port":                80,
        "Protocol":            "tcp",
        "ScalingUpperBound":   SCALING_UPPER,
        "ScalingLowerBound":   SCALING_LOWER,
        "IterationMultiplier": ITERATION_MULTIPLIER,
        "IOPercentage":        IO_PERCENTAGE,
        "EnvVars": [
            f"RESPONSE_BODY_MEAN={RESP_MEAN}",
            f"RESPONSE_BODY_STD={RESP_STD}",
        ],
        "ProgramArgs": [],
    }
    with open(os.path.join(OUT_DIR, "dirigent.json"), "w") as f:
        json.dump([entry], f, indent=2)
    print("Written dirigent.json")


def write_dirigent_config(dirigent_ip: str) -> None:
    dirigent_cfg_name = f"config_containerd_{TRACE_NAME}.json"
    dirigent_cfg_path = os.path.normpath(
        os.path.join(OUT_DIR, "..", "..", "..", "cmd", "dirigent", dirigent_cfg_name)
    )
    template_path = os.path.normpath(
        os.path.join(OUT_DIR, "..", "..", "..", "cmd", "dirigent", "config_containerd.json")
    )
    with open(template_path) as f:
        cfg = json.load(f)
    cfg["DirigentControlPlaneIP"] = dirigent_ip
    with open(dirigent_cfg_path, "w") as f:
        json.dump(cfg, f, indent=2)
    print(f"Written cmd/dirigent/{dirigent_cfg_name}  (IP={dirigent_ip})")


def write_loader_config() -> None:
    trace_path = f"data/traces/{TRACE_NAME}"
    config = {
        "Seed": SEED,
        "Platform": "Dirigent",
        "DirigentConfigPath": f"cmd/dirigent/config_containerd_{TRACE_NAME}.json",
        "InvokeProtocol": "http2",
        "EndpointPort": 80,
        "TracePath": trace_path,
        "Granularity": "second",
        "OutputPathPrefix": f"data/out/{TRACE_NAME}",
        "IATDistribution": "equidistant",
        "CPULimit": "1vCPU",
        "ExperimentDuration": EXPERIMENT_DURATION_SECONDS,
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


def write_invocations_plot(inv_per_second: np.ndarray) -> None:
    import matplotlib.pyplot as plt
    import matplotlib.ticker as ticker

    seconds = np.arange(1, EXPERIMENT_DURATION_SECONDS + 1)
    fig, ax = plt.subplots(figsize=(14, 4))
    ax.bar(seconds, inv_per_second, width=1.0, color="steelblue", linewidth=0)
    ax.axhline(BASE_QPS,      color="gray",   linestyle="--", linewidth=1, label=f"base {BASE_QPS} qps")
    ax.axhline(BURST_MEAN_QPS, color="salmon", linestyle="--", linewidth=1, label=f"burst mean {BURST_MEAN_QPS} qps")
    ax.set_xlabel("Time (s)", fontsize=11)
    ax.set_ylabel("Invocations / s", fontsize=11)
    ax.set_title(
        f"green_experiment_load — base={BASE_QPS}±{BASE_NOISE:.0%} qps, "
        f"burst~Exp({BURST_MEAN_QPS}) qps ({BURST_DURATION_S}s, density={BURST_DENSITY:.0%})",
        fontsize=12, fontweight="bold",
    )
    ax.set_xlim(0.5, EXPERIMENT_DURATION_SECONDS + 0.5)
    ax.yaxis.set_major_locator(ticker.MaxNLocator(integer=True))
    ax.legend(fontsize=9)
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    fig.tight_layout()
    out_path = os.path.join(OUT_DIR, "invocations_plot.png")
    fig.savefig(out_path, dpi=150)
    plt.close(fig)
    print("Written invocations_plot.png")


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

def print_summary(inv_per_second: np.ndarray) -> None:
    # Detect burst windows as seconds where value significantly exceeds base
    burst_mask = inv_per_second > int(BASE_QPS * (1 + 2 * BASE_NOISE) + 1)
    burst_secs = int(burst_mask.sum())
    base_secs  = EXPERIMENT_DURATION_SECONDS - burst_secs
    n_bursts   = int(np.sum(np.diff(burst_mask.astype(int)) > 0))
    burst_vals = inv_per_second[burst_mask]
    print(
        f"\nSummary:\n"
        f"  total_inv   = {int(inv_per_second.sum()):,}\n"
        f"  base_secs   = {base_secs}s  avg={inv_per_second[~burst_mask].mean():.1f} qps\n"
        f"  burst_secs  = {burst_secs}s  ({burst_secs/EXPERIMENT_DURATION_SECONDS:.1%})  "
        f"→ {n_bursts} burst(s)  peak_mean={burst_vals.mean():.1f}  peak_max={burst_vals.max()}"
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    args = parse_args()
    dirigent_ip = args.dirigent_ip

    inv_per_second = build_inv_per_second()
    dur_samples    = sample_durations(int(inv_per_second.sum()))

    write_invocations(inv_per_second)
    write_durations(dur_samples)
    write_memory()
    write_dirigent(dirigent_ip)
    write_dirigent_config(dirigent_ip)
    write_loader_config()
    write_invocations_plot(inv_per_second)
    print_summary(inv_per_second)


if __name__ == "__main__":
    main()

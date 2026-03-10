"""
Step-up RPS trace generator.

Generates a staircase load trace: RPS increases from RPS_MIN to RPS_MAX in
increments of RPS_STEP_SIZE, each level lasting STEP_SECONDS seconds.

Traffic is split between:
  - 1 warm function  (ScalingLowerBound=1): gets (100 - COLD_START_PCT)% of RPS
  - N cold functions (ScalingLowerBound=0, ScalingUpperBound=1):
      each cold function is invoked exactly ONCE — guaranteeing a fresh cold
      start for every cold invocation.
      N = total number of cold invocations across the whole experiment.

Knobs:
  RPS_MIN         – starting RPS (invocations/s across all functions)
  RPS_MAX         – ending RPS (inclusive)
  RPS_STEP_SIZE   – RPS increment per step
  STEP_SECONDS    – duration of each RPS level in seconds
  COLD_START_PCT  – percentage of invocations routed to cold functions
"""

import json
import os

import numpy as np
import pandas as pd

# ── Seed ──────────────────────────────────────────────────────────────────────
SEED = 42
rng  = np.random.default_rng(SEED)

# ── Infrastructure ────────────────────────────────────────────────────────────
DIRIGENT_IP_DEFAULT  = "ms0945.utah.cloudlab.us:9091"
IMAGE                = "docker.io/cvetkovic/dirigent_http2_trace_function:latest"
MEMORY_MB            = 128
ITERATION_MULTIPLIER = 102
IO_PERCENTAGE        = 0
DURATION_MS          = 1000     # fixed execution duration [ms]

OUT_DIR    = os.path.dirname(os.path.abspath(__file__))
TRACE_NAME = os.path.basename(OUT_DIR)

# ── Knobs ─────────────────────────────────────────────────────────────────────
RPS_MIN        = 1      # starting RPS
RPS_MAX        = 100    # ending RPS (inclusive)
RPS_STEP_SIZE  = 10     # RPS increment per step
STEP_SECONDS   = 40     # seconds per RPS level
COLD_START_PCT = 10     # % of invocations routed to cold functions

# ── Derived ───────────────────────────────────────────────────────────────────
_num_steps            = int(round((RPS_MAX - RPS_MIN) / RPS_STEP_SIZE)) + 1
EXPERIMENT_DURATION_S = _num_steps * STEP_SECONDS
_rps_levels           = [min(RPS_MIN + i * RPS_STEP_SIZE, RPS_MAX)
                          for i in range(_num_steps)]


# ── Invocation schedule ───────────────────────────────────────────────────────

def _make_invocations():
    """
    Returns:
      warm_inv      – np.ndarray[int] length EXPERIMENT_DURATION_S
                      warm function invocations per second
      cold_schedule – list of int, one entry per cold function:
                      the second (0-indexed) at which that function fires once
    """
    warm_inv      = np.zeros(EXPERIMENT_DURATION_S, dtype=int)
    cold_schedule = []   # cold_schedule[i] = second at which cold func i fires

    for t in range(EXPERIMENT_DURATION_S):
        step_idx  = min(t // STEP_SECONDS, _num_steps - 1)
        total_rps = _rps_levels[step_idx]

        cold_n = int(round(total_rps * COLD_START_PCT / 100.0))
        warm_n = total_rps - cold_n   # exact complement

        warm_inv[t] = max(0, warm_n)
        for _ in range(max(0, cold_n)):
            cold_schedule.append(t)   # one new cold function fires at second t

    return warm_inv, cold_schedule


# ── CSV / JSON writers ────────────────────────────────────────────────────────

def write_invocations(warm_inv, cold_schedule):
    T       = EXPERIMENT_DURATION_S
    seconds = list(range(1, T + 1))
    n_cold  = len(cold_schedule)

    # warm function row
    warm_row = {
        "HashOwner": "owner_warm", "HashApp": "app_warm",
        "HashFunction": "func_warm", "Trigger": "queue",
        **{s: int(warm_inv[s - 1]) for s in seconds},
    }

    # one row per cold function — fires exactly once
    cold_rows = []
    for i, t in enumerate(cold_schedule):
        row = {
            "HashOwner": f"owner_cold{i}", "HashApp": f"app_cold{i}",
            "HashFunction": f"func_cold{i}", "Trigger": "queue",
            **{s: (1 if s - 1 == t else 0) for s in seconds},
        }
        cold_rows.append(row)

    all_rows = [warm_row] + cold_rows
    cols = ["HashOwner", "HashApp", "HashFunction", "Trigger"] + seconds
    pd.DataFrame(all_rows, columns=cols).to_csv(
        os.path.join(OUT_DIR, "invocations.csv"), index=False
    )
    print(f"Written invocations.csv  "
          f"({T}s, {_num_steps} steps × {STEP_SECONDS}s, "
          f"RPS {RPS_MIN}→{RPS_MAX}, "
          f"1 warm + {n_cold} cold functions)")


def write_durations(n_cold):
    d = float(DURATION_MS)
    rows = []
    for func_id, owner, app in (
        [("func_warm", "owner_warm", "app_warm")]
        + [(f"func_cold{i}", f"owner_cold{i}", f"app_cold{i}") for i in range(n_cold)]
    ):
        rows.append({
            "HashOwner": owner, "HashApp": app, "HashFunction": func_id,
            "Average": d, "Count": 1.0,
            "Minimum": d, "Maximum": d,
            "percentile_Average_0":   d, "percentile_Average_1":   d,
            "percentile_Average_25":  d, "percentile_Average_50":  d,
            "percentile_Average_75":  d, "percentile_Average_99":  d,
            "percentile_Average_100": d,
        })
    pd.DataFrame(rows).to_csv(os.path.join(OUT_DIR, "durations.csv"), index=False)
    print(f"Written durations.csv  ({1 + n_cold} functions)")


def write_memory(n_cold):
    rows = []
    for func_id, owner, app in (
        [("func_warm", "owner_warm", "app_warm")]
        + [(f"func_cold{i}", f"owner_cold{i}", f"app_cold{i}") for i in range(n_cold)]
    ):
        rows.append({
            "HashOwner": owner, "HashApp": app, "HashFunction": func_id,
            "SampleCount": 1.0,
            **{k: float(MEMORY_MB) for k in [
                "AverageAllocatedMb", "AverageAllocatedMb_pct1",
                "AverageAllocatedMb_pct5", "AverageAllocatedMb_pct25",
                "AverageAllocatedMb_pct50", "AverageAllocatedMb_pct75",
                "AverageAllocatedMb_pct95", "AverageAllocatedMb_pct99",
                "AverageAllocatedMb_pct100",
            ]},
        })
    pd.DataFrame(rows).to_csv(os.path.join(OUT_DIR, "memory.csv"), index=False)
    print("Written memory.csv")


def write_dirigent(n_cold):
    entries = [
        {
            "HashFunction": "func_warm",
            "Image": IMAGE, "Port": 80, "Protocol": "tcp",
            "ScalingUpperBound": 200, "ScalingLowerBound": 1,
            "IterationMultiplier": ITERATION_MULTIPLIER,
            "IOPercentage": IO_PERCENTAGE,
            "EnvVars": ["RESPONSE_BODY_MEAN=512.0", "RESPONSE_BODY_STD=128.0"],
            "ProgramArgs": [],
        }
    ]
    for i in range(n_cold):
        entries.append({
            "HashFunction": f"func_cold{i}",
            "Image": IMAGE, "Port": 80, "Protocol": "tcp",
            "ScalingUpperBound": 1, "ScalingLowerBound": 0,
            "IterationMultiplier": ITERATION_MULTIPLIER,
            "IOPercentage": IO_PERCENTAGE,
            "EnvVars": ["RESPONSE_BODY_MEAN=512.0", "RESPONSE_BODY_STD=128.0"],
            "ProgramArgs": [],
        })
    with open(os.path.join(OUT_DIR, "dirigent.json"), "w") as f:
        json.dump(entries, f, indent=2)
    print(f"Written dirigent.json  (1 warm + {n_cold} cold functions)")


def write_dirigent_config(dirigent_ip):
    name     = f"config_containerd_{TRACE_NAME}.json"
    out_path = os.path.normpath(
        os.path.join(OUT_DIR, "..", "..", "..", "cmd", "dirigent", name))
    tmpl     = os.path.normpath(
        os.path.join(OUT_DIR, "..", "..", "..", "cmd", "dirigent", "config_containerd.json"))
    with open(tmpl) as f:
        cfg = json.load(f)
    cfg["DirigentControlPlaneIP"] = dirigent_ip
    with open(out_path, "w") as f:
        json.dump(cfg, f, indent=2)
    print(f"Written cmd/dirigent/{name}  (IP={dirigent_ip})")


def write_loader_config():
    config = {
        "Seed": SEED, "Platform": "Dirigent",
        "DirigentConfigPath": f"cmd/dirigent/config_containerd_{TRACE_NAME}.json",
        "InvokeProtocol": "http2", "EndpointPort": 80,
        "TracePath": f"data/traces/{TRACE_NAME}", "Granularity": "second",
        "OutputPathPrefix": f"data/out/{TRACE_NAME}",
        "IATDistribution": "equidistant", "CPULimit": "1vCPU",
        "ExperimentDuration": EXPERIMENT_DURATION_S, "WarmupDuration": 0,
        "IsPartiallyPanic": False, "EnableZipkinTracing": False,
        "EnableMetricsScrapping": False, "MetricScrapingPeriodSeconds": 15,
        "AutoscalingMetric": "concurrency",
        "GRPCConnectionTimeoutSeconds": 60, "GRPCFunctionTimeoutSeconds": 900,
        "DAGMode": False,
    }
    for path in (
        os.path.join(OUT_DIR, "config.json"),
        os.path.normpath(os.path.join(OUT_DIR, "..", "..", "..", "cmd",
                                      f"config_dirigent_{TRACE_NAME}.json")),
    ):
        with open(path, "w") as f:
            json.dump(config, f, indent=2)
    print(f"Written config.json  (also at cmd/config_dirigent_{TRACE_NAME}.json)")


# ── Plot ──────────────────────────────────────────────────────────────────────

def write_invocations_plot(warm_inv, cold_schedule):
    try:
        import matplotlib.pyplot as plt
        import matplotlib.ticker as ticker
    except ImportError:
        print("matplotlib not available, skipping plot")
        return

    T      = EXPERIMENT_DURATION_S
    t_axis = np.arange(1, T + 1)

    # cold invocations per second (from schedule)
    cold_inv = np.zeros(T, dtype=int)
    for t in cold_schedule:
        cold_inv[t] += 1
    total = warm_inv + cold_inv

    fig, ax = plt.subplots(figsize=(14, 5))
    ax.bar(t_axis, warm_inv, width=1.0, color="steelblue",
           label=f"warm (func_warm, {100-COLD_START_PCT}%)")
    ax.bar(t_axis, cold_inv, width=1.0, bottom=warm_inv, color="tomato",
           label=f"cold ({len(cold_schedule)} unique functions, {COLD_START_PCT}%)")

    for i in range(1, _num_steps):
        ax.axvline(i * STEP_SECONDS + 0.5, color="gray", linestyle="--",
                   linewidth=0.7, alpha=0.6)

    for i, rps in enumerate(_rps_levels):
        mid = i * STEP_SECONDS + STEP_SECONDS / 2
        ax.text(mid, max(total) * 1.03, f"{rps}", ha="center", va="bottom",
                fontsize=7, color="dimgray")

    ax.set_xlabel("Time (s)", fontsize=11)
    ax.set_ylabel("Invocations / s", fontsize=11)
    ax.yaxis.set_major_locator(ticker.MaxNLocator(integer=True))
    ax.set_xlim(0.5, T + 0.5)
    ax.set_title(
        f"{TRACE_NAME}  —  RPS {RPS_MIN}→{RPS_MAX}, "
        f"step={RPS_STEP_SIZE} RPS / {STEP_SECONDS}s, cold={COLD_START_PCT}%  |  "
        f"total={int(total.sum())} inv  ({len(cold_schedule)} cold functions)",
        fontsize=11, fontweight="bold",
    )
    ax.legend(loc="upper left", fontsize=9)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT_DIR, "invocations_plot.png"), dpi=150, bbox_inches="tight")
    plt.close(fig)
    print("Written invocations_plot.png")


# ── Summary ───────────────────────────────────────────────────────────────────

def print_summary(warm_inv, cold_schedule):
    cold_inv = np.zeros(EXPERIMENT_DURATION_S, dtype=int)
    for t in cold_schedule:
        cold_inv[t] += 1
    total = warm_inv + cold_inv

    print(f"\nParameters:")
    print(f"  RPS_MIN={RPS_MIN}  RPS_MAX={RPS_MAX}  RPS_STEP_SIZE={RPS_STEP_SIZE}")
    print(f"  STEP_SECONDS={STEP_SECONDS}  COLD_START_PCT={COLD_START_PCT}%")
    print(f"\nExperiment: {_num_steps} steps × {STEP_SECONDS}s = {EXPERIMENT_DURATION_S}s total")
    print(f"  Total invocations : {int(total.sum())}")
    print(f"  Warm invocations  : {int(warm_inv.sum())}")
    print(f"  Cold invocations  : {int(cold_inv.sum())}  ({len(cold_schedule)} unique cold functions)")
    print(f"\nPer-step summary:")
    for i, rps in enumerate(_rps_levels):
        s = i * STEP_SECONDS
        e = s + STEP_SECONDS
        step_total = int(total[s:e].sum())
        step_cold  = int(cold_inv[s:e].sum())
        print(f"  step {i+1:3d}  RPS={rps:5d}  t=[{s:4d}s..{e:4d}s]  "
              f"inv={step_total:6d}  cold={step_cold:5d}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--dirigent-ip", default=DIRIGENT_IP_DEFAULT,
                        help="Dirigent control plane IP:port (default: %(default)s)")
    args = parser.parse_args()

    warm_inv, cold_schedule = _make_invocations()
    n_cold = len(cold_schedule)

    write_invocations(warm_inv, cold_schedule)
    write_durations(n_cold)
    write_memory(n_cold)
    write_dirigent(n_cold)
    write_dirigent_config(args.dirigent_ip)
    write_loader_config()
    write_invocations_plot(warm_inv, cold_schedule)
    print_summary(warm_inv, cold_schedule)


if __name__ == "__main__":
    main()

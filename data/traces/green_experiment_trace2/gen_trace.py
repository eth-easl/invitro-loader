"""
FaaS trace generator — clean 6-parameter model.

Six knobs control everything:

  N_FUNCTIONS        – number of functions to simulate
  BASE_LOAD_MEAN_QPS – mean baseline inv/s per function (log-normal distributed)
  BASE_LOAD_SPREAD   – log-normal sigma; controls function heterogeneity
                       (0 = all identical, 2 = heavy-tail spread)
  LOAD_VARIANCE      – background load swing amplitude
                       (0 = flat background, 1 = strong calm/busy oscillation)
  SPIKE_FREQ_PER_MIN – expected number of global spike events per minute
  SPIKE_HEIGHT_MEAN  – mean spike amplitude in inv/s (exponentially distributed)
  SPIKE_WIDTH_S      – spike time constant [s] (larger = slower decay, wider spike)

Model:
  Background signal: smooth interpolation between random anchor load-levels.
    Controls the calm/busy variation of the whole system.
  Function profiles: base rates drawn from LogNormal(BASE_LOAD_MEAN_QPS,
    BASE_LOAD_SPREAD). Each function also has a random spikiness weight in [0,1]
    and a sensitivity weight controlling how strongly it tracks the background.
  Spikes: Poisson-timed global events. Each spike has an exponentially-distributed
    height and a symmetric exponential (Laplace) shape centred at the event time.
    Each function's contribution is spike_height × spikiness_i — spiky functions
    amplify bursts; quiet functions barely react.
  Final counts: Poisson-sampled from the continuous rate (shot noise).
"""

import json
import os
from dataclasses import dataclass
from typing import List, Optional

import numpy as np
import pandas as pd

# ──────────────────────────────────────────────────────────────────────────────
# Seed
# ──────────────────────────────────────────────────────────────────────────────

SEED = 39
rng  = np.random.default_rng(SEED)

# ──────────────────────────────────────────────────────────────────────────────
# Infrastructure settings (unchanged across experiments)
# ──────────────────────────────────────────────────────────────────────────────

DIRIGENT_IP_DEFAULT  = "ms0945.utah.cloudlab.us:9091"
IMAGE                = "docker.io/cvetkovic/dirigent_http2_trace_function:latest"
MEMORY_MB            = 128
SCALING_UPPER        = 10
SCALING_LOWER        = 0
ITERATION_MULTIPLIER = 102
IO_PERCENTAGE        = 0

MINUTES                     = 20
EXPERIMENT_DURATION_SECONDS = 60 * MINUTES

DUR_MEDIAN_MS = 800   # log-normal median execution duration [ms]
DUR_MAX_S     = 60.0   # hard cap [s]

OUT_DIR    = os.path.dirname(os.path.abspath(__file__))
TRACE_NAME = os.path.basename(OUT_DIR)

AZURE_SUBSAMPLE: Optional[str] = None

# ──────────────────────────────────────────────────────────────────────────────
# THE SIX KNOBS
# ──────────────────────────────────────────────────────────────────────────────

N_FUNCTIONS        = 20    # total number of functions
BASE_LOAD_MEAN_QPS = 0.05   # mean resting inv/s per function
BASE_LOAD_SPREAD   = 1.4   # log-normal sigma (0 → identical, 2 → heavy tail)
LOAD_VARIANCE      = 0.55  # background swing: 0 = flat, 1 = large oscillations
SPIKE_FREQ_PER_MIN = 1   # expected spikes per minute (Poisson rate)
SPIKE_HEIGHT_MEAN  = 1.5  # mean spike height in inv/s (exponential distribution)
SPIKE_WIDTH_S      = 10.0   # spike decay time constant [s]

# ──────────────────────────────────────────────────────────────────────────────
# Utilities
# ──────────────────────────────────────────────────────────────────────────────

def _smooth_gauss(signal: np.ndarray, sigma: float) -> np.ndarray:
    """Pure-numpy Gaussian smoothing with reflect padding (no scipy needed)."""
    sigma  = max(sigma, 1.0)
    radius = int(3 * sigma)
    x      = np.arange(-radius, radius + 1, dtype=float)
    kernel = np.exp(-0.5 * (x / sigma) ** 2)
    kernel /= kernel.sum()
    padded = np.pad(signal, radius, mode="reflect")
    return np.convolve(padded, kernel, mode="valid")[: len(signal)]

# ──────────────────────────────────────────────────────────────────────────────
# Background signal  (generated once, shared by all functions)
# ──────────────────────────────────────────────────────────────────────────────

def _generate_background() -> np.ndarray:
    """
    Smooth multiplicative load-level signal.
    Anchors ~every 30 s are drawn in log-space then interpolated and smoothed.
    Result is always positive; mean ≈ 1.0 when LOAD_VARIANCE = 0.
    """
    T         = EXPERIMENT_DURATION_SECONDS
    n_anchors = max(6, T // 30)
    anchor_t  = np.linspace(0, T - 1, n_anchors)
    anchor_v  = np.exp(rng.normal(0.0, LOAD_VARIANCE, n_anchors))
    fine      = np.interp(np.arange(T, dtype=float), anchor_t, anchor_v)
    # Smooth heavily so transitions are gradual (sigma ≈ half the anchor spacing)
    sigma     = max(6.0, T / (n_anchors * 2.0))
    smooth    = _smooth_gauss(fine, sigma)
    return np.clip(smooth, 0.05, None)


BACKGROUND = _generate_background()

# ──────────────────────────────────────────────────────────────────────────────
# Spike schedule  (generated once, shared by all functions)
# ──────────────────────────────────────────────────────────────────────────────

def _generate_spikes() -> List[dict]:
    """
    Poisson-timed global spike events.
    Each spike has: time t, exponential-distributed height, and a width with
    small per-spike jitter so bursts look organic rather than cookie-cutter.
    """
    T        = EXPERIMENT_DURATION_SECONDS
    n_spikes = int(rng.poisson(SPIKE_FREQ_PER_MIN * T / 60.0))
    margin   = max(SPIKE_WIDTH_S * 1.5, 5.0)
    times    = np.sort(rng.uniform(margin, T - margin, n_spikes))
    heights  = rng.exponential(SPIKE_HEIGHT_MEAN, n_spikes)
    # Width jitter: log-normal with σ=0.25 keeps most widths within [0.6×, 1.5×]
    taus     = np.maximum(SPIKE_WIDTH_S * rng.lognormal(0.0, 0.25, n_spikes), 2.0)
    return [{"t": float(t), "height": float(h), "tau": float(tau)}
            for t, h, tau in zip(times, heights, taus)]


SPIKES = _generate_spikes()

# ──────────────────────────────────────────────────────────────────────────────
# Function profiles
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class FuncProfile:
    base_qps:    float   # resting inv/s drawn from log-normal
    spikiness:   float   # [0, 1]: amplification factor for spikes
    sensitivity: float   # [0.5, 1.5]: how strongly background affects this function
    duration_ms: float   # execution duration (assigned after sorting by load)
    resp_mean:   float   # response body mean bytes
    resp_std:    float


def _make_profiles() -> List[FuncProfile]:
    profiles = []
    for _ in range(N_FUNCTIONS):
        base_qps = float(rng.lognormal(np.log(max(BASE_LOAD_MEAN_QPS, 0.01)),
                                       BASE_LOAD_SPREAD))
        base_qps = max(base_qps, 0.01)

        # Spikiness: Beta(0.5, 1.2) → skewed toward 0 so most functions are calm,
        # but a meaningful tail of functions are highly spiky.
        spikiness   = float(rng.beta(0.5, 1.2))
        sensitivity = float(rng.uniform(0.5, 1.5))
        resp_mean   = float(rng.choice([256, 512, 1024, 2048]))

        profiles.append(FuncProfile(
            base_qps=base_qps,
            spikiness=spikiness,
            sensitivity=sensitivity,
            duration_ms=1000.0,
            resp_mean=resp_mean,
            resp_std=resp_mean * 0.25,
        ))
    return profiles


PROFILES: List[FuncProfile] = _make_profiles()

# ──────────────────────────────────────────────────────────────────────────────
# Per-function data generation
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class FunctionData:
    idx:            int
    profile:        Optional[FuncProfile]
    owner:          str
    app:            str
    func_id:        str
    inv_per_second: np.ndarray
    dur_samples:    np.ndarray
    resp_mean:      float = 1024.0
    resp_std:       float = 256.0

    @classmethod
    def generate(cls, idx: int, profile: FuncProfile) -> "FunctionData":
        T       = EXPERIMENT_DURATION_SECONDS
        seconds = np.arange(T, dtype=float)

        # Background-modulated base rate.
        # sensitivity blends between flat (0.5×) and fully tracking (1.5×) the swing.
        effective_bg = 1.0 + profile.sensitivity * (BACKGROUND - 1.0)
        rate = profile.base_qps * np.maximum(effective_bg, 0.05)

        # Add spike contributions: symmetric exponential (Laplace) shape.
        for sp in SPIKES:
            rate += (profile.spikiness * sp["height"]
                     * np.exp(-np.abs(seconds - sp["t"]) / sp["tau"]))

        # Poisson sampling: shot noise that naturally scales as √rate.
        inv_per_second = rng.poisson(np.maximum(rate, 0.0))
        total_inv      = int(inv_per_second.sum())
        dur_samples    = np.full(max(total_inv, 1), profile.duration_ms)

        return cls(
            idx=idx, profile=profile,
            owner=f"owner{idx}", app=f"app{idx}", func_id=f"func{idx}",
            inv_per_second=inv_per_second, dur_samples=dur_samples,
            resp_mean=profile.resp_mean, resp_std=profile.resp_std,
        )


def generate_all_functions() -> List[FunctionData]:
    functions = [FunctionData.generate(i, p) for i, p in enumerate(PROFILES)]

    # Duration assignment: busiest functions get shortest durations (hot paths).
    raw_ms       = np.clip(
        rng.lognormal(np.log(DUR_MEDIAN_MS), 1.4, len(functions)),
        50.0, DUR_MAX_S * 1000.0,
    )
    durations_ms = np.sort(raw_ms)  # ascending: short → long

    order = np.argsort([-int(fd.inv_per_second.sum()) for fd in functions])
    for rank, func_idx in enumerate(order):
        fd     = functions[func_idx]
        dur_ms = float(durations_ms[rank])
        fd.profile.duration_ms = dur_ms
        total_inv = int(fd.inv_per_second.sum())
        fd.dur_samples = np.full(max(total_inv, 1), dur_ms)

    return functions


def load_azure_subsample(path: str) -> List[FunctionData]:
    global EXPERIMENT_DURATION_SECONDS

    df = pd.read_csv(path)
    EXPERIMENT_DURATION_SECONDS = int(np.floor(df["start_timestamp"].max())) + 1

    functions: List[FunctionData] = []
    for idx, (func_hash, group) in enumerate(df.groupby("func", sort=False)):
        app_hash       = group["app"].iloc[0]
        inv_per_second = np.zeros(EXPERIMENT_DURATION_SECONDS, dtype=int)
        for ts in group["start_timestamp"]:
            bucket = int(np.floor(ts))
            if bucket < EXPERIMENT_DURATION_SECONDS:
                inv_per_second[bucket] += 1
        dur_samples = group["duration"].values * 1000.0
        functions.append(FunctionData(
            idx=idx, profile=None,
            owner=app_hash, app=app_hash, func_id=func_hash,
            inv_per_second=inv_per_second, dur_samples=dur_samples,
        ))

    print(f"Loaded {len(functions)} function(s) from {path}  "
          f"(duration={EXPERIMENT_DURATION_SECONDS}s, "
          f"total_inv={sum(int(f.inv_per_second.sum()) for f in functions)})")
    return functions

# ──────────────────────────────────────────────────────────────────────────────
# CSV / JSON writers  (unchanged from original)
# ──────────────────────────────────────────────────────────────────────────────

def _duration_percentiles(samples: np.ndarray) -> dict:
    pcts = [0, 1, 25, 50, 75, 99, 100]
    return {p: float(np.percentile(samples, p)) for p in pcts}


def write_invocations(functions: List[FunctionData], double: bool = False) -> None:
    base_dur  = EXPERIMENT_DURATION_SECONDS
    break_s   = 120
    total_dur = (2 * base_dur + break_s) if double else base_dur

    def get_inv(fd: FunctionData, s: int) -> int:  # s is 1-indexed
        idx = s - 1
        if not double or idx < base_dur:
            return int(fd.inv_per_second[idx])
        elif idx < base_dur + break_s:
            return 0
        else:
            return int(fd.inv_per_second[idx - base_dur - break_s])

    seconds = list(range(1, total_dur + 1))
    rows = [{
        "HashOwner": fd.owner, "HashApp": fd.app,
        "HashFunction": fd.func_id, "Trigger": "queue",
        **{s: get_inv(fd, s) for s in seconds},
    } for fd in functions]
    pd.DataFrame(rows, columns=["HashOwner", "HashApp", "HashFunction", "Trigger"] + seconds
                 ).to_csv(os.path.join(OUT_DIR, "invocations.csv"), index=False)
    print(f"Written invocations.csv: {len(functions)} function(s), {total_dur}s"
          + (" (double: trace + 2min break + trace)" if double else ""))


def write_durations(functions: List[FunctionData]) -> None:
    rows = []
    for fd in functions:
        p = _duration_percentiles(fd.dur_samples)
        rows.append({
            "HashOwner": fd.owner, "HashApp": fd.app, "HashFunction": fd.func_id,
            "Average": round(float(fd.dur_samples.mean()), 2),
            "Count":   float(len(fd.dur_samples)),
            "Minimum": round(p[0],   2), "Maximum": round(p[100], 2),
            "percentile_Average_0":   round(p[0],   2),
            "percentile_Average_1":   round(p[1],   2),
            "percentile_Average_25":  round(p[25],  2),
            "percentile_Average_50":  round(p[50],  2),
            "percentile_Average_75":  round(p[75],  2),
            "percentile_Average_99":  round(p[99],  2),
            "percentile_Average_100": round(p[100], 2),
        })
    pd.DataFrame(rows).to_csv(os.path.join(OUT_DIR, "durations.csv"), index=False)
    print("Written durations.csv")


def write_memory(functions: List[FunctionData]) -> None:
    rows = [{
        "HashOwner": fd.owner, "HashApp": fd.app, "HashFunction": fd.func_id,
        "SampleCount": 1.0,
        **{k: float(MEMORY_MB) for k in [
            "AverageAllocatedMb", "AverageAllocatedMb_pct1",
            "AverageAllocatedMb_pct5", "AverageAllocatedMb_pct25",
            "AverageAllocatedMb_pct50", "AverageAllocatedMb_pct75",
            "AverageAllocatedMb_pct95", "AverageAllocatedMb_pct99",
            "AverageAllocatedMb_pct100",
        ]},
    } for fd in functions]
    pd.DataFrame(rows).to_csv(os.path.join(OUT_DIR, "memory.csv"), index=False)
    print("Written memory.csv")


def write_dirigent(functions: List[FunctionData]) -> None:
    entries = [{
        "HashFunction": fd.func_id, "Image": IMAGE,
        "Port": 80, "Protocol": "tcp",
        "ScalingUpperBound": SCALING_UPPER, "ScalingLowerBound": SCALING_LOWER,
        "IterationMultiplier": ITERATION_MULTIPLIER, "IOPercentage": IO_PERCENTAGE,
        "EnvVars": [f"RESPONSE_BODY_MEAN={fd.resp_mean}", f"RESPONSE_BODY_STD={fd.resp_std}"],
        "ProgramArgs": [],
    } for fd in functions]
    with open(os.path.join(OUT_DIR, "dirigent.json"), "w") as f:
        json.dump(entries, f, indent=2)
    print("Written dirigent.json")


def write_dirigent_config(dirigent_ip: str) -> None:
    name     = f"config_containerd_{TRACE_NAME}.json"
    out_path = os.path.normpath(os.path.join(OUT_DIR, "..", "..", "..", "cmd", "dirigent", name))
    tmpl     = os.path.normpath(os.path.join(OUT_DIR, "..", "..", "..", "cmd", "dirigent", "config_containerd.json"))
    with open(tmpl) as f:
        cfg = json.load(f)
    cfg["DirigentControlPlaneIP"] = dirigent_ip
    with open(out_path, "w") as f:
        json.dump(cfg, f, indent=2)
    print(f"Written cmd/dirigent/{name}  (IP={dirigent_ip})")


def write_loader_config(functions: List[FunctionData], double: bool = False) -> None:
    effective_duration = (2 * EXPERIMENT_DURATION_SECONDS + 120) if double else EXPERIMENT_DURATION_SECONDS
    config = {
        "Seed": SEED, "Platform": "Dirigent",
        "DirigentConfigPath": f"cmd/dirigent/config_containerd_{TRACE_NAME}.json",
        "InvokeProtocol": "http2", "EndpointPort": 80,
        "TracePath": f"data/traces/{TRACE_NAME}", "Granularity": "second",
        "OutputPathPrefix": f"data/out/{TRACE_NAME}",
        "IATDistribution": "equidistant", "CPULimit": "1vCPU",
        "ExperimentDuration": effective_duration, "WarmupDuration": 0,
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

# ──────────────────────────────────────────────────────────────────────────────
# Plot
# ──────────────────────────────────────────────────────────────────────────────

def write_invocations_plot(functions: List[FunctionData], double: bool = False) -> None:
    import matplotlib.pyplot as plt
    import matplotlib.ticker as ticker

    base_dur  = EXPERIMENT_DURATION_SECONDS
    break_s   = 120
    T         = (2 * base_dur + break_s) if double else base_dur
    t_axis    = np.arange(1, T + 1)

    # Build per-function invocation arrays for the full (possibly doubled) trace
    def build_inv(fd: FunctionData) -> np.ndarray:
        if not double:
            return fd.inv_per_second
        return np.concatenate([
            fd.inv_per_second,
            np.zeros(break_s, dtype=int),
            fd.inv_per_second,
        ])

    sorted_fns = sorted(functions, key=lambda fd: int(fd.inv_per_second.sum()), reverse=True)
    colors     = plt.get_cmap("tab20").colors

    fig, (ax_inv, ax_bg) = plt.subplots(
        2, 1, figsize=(15, 7),
        gridspec_kw={"height_ratios": [3, 1]},
        sharex=True,
    )

    # ── Stacked invocation bars ──────────────────────────────────────────────
    bottom = np.zeros(T)
    for fd in sorted_fns:
        inv = build_inv(fd)
        total_inv = int(fd.inv_per_second.sum())
        if fd.profile is not None:
            label = (f"{fd.func_id}  {total_inv} inv  "
                     f"base={fd.profile.base_qps:.1f}  "
                     f"spike={fd.profile.spikiness:.2f}  "
                     f"dur={fd.profile.duration_ms/1000:.1f}s")
        else:
            label = (f"{fd.func_id[:10]}  {total_inv} inv  "
                     f"dur≈{fd.dur_samples.mean()/1000:.1f}s")
        ax_inv.bar(t_axis, inv, bottom=bottom, width=1.0,
                   color=colors[fd.idx % len(colors)], label=label, linewidth=0)
        bottom += inv

    # Mark spike times with faint red verticals (synthetic mode only)
    if AZURE_SUBSAMPLE is None:
        for sp in SPIKES:
            ax_inv.axvline(sp["t"], color="red", alpha=0.25, linewidth=0.8, linestyle="--")
            if double:
                ax_inv.axvline(base_dur + break_s + sp["t"],
                               color="red", alpha=0.25, linewidth=0.8, linestyle="--")

    # Mark the break region
    if double:
        ax_inv.axvspan(base_dur, base_dur + break_s, color="gray", alpha=0.15, label="2-min break")

    ax_inv.set_ylabel("Invocations / s", fontsize=11)
    ax_inv.yaxis.set_major_locator(ticker.MaxNLocator(integer=True))
    ax_inv.legend(loc="upper left", bbox_to_anchor=(1.01, 1),
                  borderaxespad=0, fontsize=7, framealpha=0.85)
    ax_inv.grid(axis="y", linestyle="--", alpha=0.35)

    # ── Background signal ────────────────────────────────────────────────────
    if AZURE_SUBSAMPLE is None:
        bg = np.concatenate([BACKGROUND, np.ones(break_s), BACKGROUND]) if double else BACKGROUND
        ax_bg.plot(t_axis, bg, color="steelblue", linewidth=1.5, label="background")
        ax_bg.fill_between(t_axis, bg, 1.0,
                           where=(bg >= 1.0), alpha=0.25, color="orange",
                           label="above baseline")
        ax_bg.fill_between(t_axis, bg, 1.0,
                           where=(bg < 1.0), alpha=0.25, color="lightblue",
                           label="below baseline")
        if double:
            ax_bg.axvspan(base_dur, base_dur + break_s, color="gray", alpha=0.15)
        ax_bg.axhline(1.0, color="gray", linewidth=0.8, linestyle=":")
        ax_bg.set_ylabel("Load mult.", fontsize=9)
        ax_bg.legend(fontsize=7, loc="upper left", bbox_to_anchor=(1.01, 1),
                     borderaxespad=0)
    ax_bg.set_xlabel("Time (s)", fontsize=11)
    ax_bg.grid(axis="y", linestyle="--", alpha=0.3)

    total_work_s = sum(
        int(fd.inv_per_second.sum())
        * (fd.profile.duration_ms if fd.profile else fd.dur_samples.mean())
        / 1000.0
        for fd in functions
    )
    if double:
        total_work_s *= 2
    n_spikes = len(SPIKES) if AZURE_SUBSAMPLE is None else "—"
    double_tag = "  |  doubled" if double else ""
    ax_inv.set_title(
        f"{TRACE_NAME}  —  {len(functions)} funcs  |  {n_spikes} spikes  |  "
        f"total work ≈ {total_work_s:.0f}s  ({total_work_s / 3600:.2f}h){double_tag}",
        fontsize=12, fontweight="bold",
    )
    ax_inv.set_xlim(0.5, T + 0.5)

    fig.tight_layout()
    out_path = os.path.join(OUT_DIR, "invocations_plot.png")
    fig.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    print("Written invocations_plot.png")

# ──────────────────────────────────────────────────────────────────────────────
# Summary
# ──────────────────────────────────────────────────────────────────────────────

def print_summary(functions: List[FunctionData]) -> None:
    print(f"\nParameters:")
    print(f"  N_FUNCTIONS={N_FUNCTIONS}  BASE_LOAD_MEAN_QPS={BASE_LOAD_MEAN_QPS}"
          f"  BASE_LOAD_SPREAD={BASE_LOAD_SPREAD}")
    print(f"  LOAD_VARIANCE={LOAD_VARIANCE}  SPIKE_FREQ_PER_MIN={SPIKE_FREQ_PER_MIN}"
          f"  SPIKE_HEIGHT_MEAN={SPIKE_HEIGHT_MEAN}  SPIKE_WIDTH_S={SPIKE_WIDTH_S}")

    if AZURE_SUBSAMPLE is None:
        print(f"\nSpikes ({len(SPIKES)}):")
        for i, sp in enumerate(SPIKES):
            print(f"  [{i:2d}] t={sp['t']:6.1f}s  height={sp['height']:6.2f} inv/s"
                  f"  tau={sp['tau']:.1f}s")

    print(f"\nFunctions ({len(functions)}):")
    for fd in sorted(functions, key=lambda f: int(f.inv_per_second.sum()), reverse=True):
        if fd.profile:
            print(f"  {fd.func_id:8s}  inv={int(fd.inv_per_second.sum()):5d}"
                  f"  base_qps={fd.profile.base_qps:.2f}"
                  f"  spikiness={fd.profile.spikiness:.2f}"
                  f"  sensitivity={fd.profile.sensitivity:.2f}"
                  f"  dur={fd.profile.duration_ms/1000:.1f}s")
        else:
            print(f"  {fd.func_id[:12]}  inv={int(fd.inv_per_second.sum()):5d}"
                  f"  dur_mean={fd.dur_samples.mean():.0f}ms")

# ──────────────────────────────────────────────────────────────────────────────
# Main
# ──────────────────────────────────────────────────────────────────────────────

def main() -> None:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--dirigent-ip", default=DIRIGENT_IP_DEFAULT,
                        help="Dirigent control plane IP:port (default: %(default)s)")
    parser.add_argument("--double", action="store_true", default=True,
                        help="Generate trace, hold a 2-minute break, then repeat it")
    args = parser.parse_args()

    if AZURE_SUBSAMPLE is not None:
        functions = load_azure_subsample(AZURE_SUBSAMPLE)
    else:
        functions = generate_all_functions()

    write_invocations(functions, args.double)
    write_durations(functions)
    write_memory(functions)
    write_dirigent(functions)
    write_dirigent_config(args.dirigent_ip)
    write_loader_config(functions, args.double)
    write_invocations_plot(functions, args.double)
    print_summary(functions)


if __name__ == "__main__":
    main()

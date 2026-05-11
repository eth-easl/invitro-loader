#!/usr/bin/env python3
"""
Generate two paired green-experiment traces by sampling from the Azure hourly
invocation distribution.

Pipeline:
  1. Compute per-hour invocation rate from the full Azure trace.
  2. Fit an empirical distribution over hours (prob ∝ invocation count).
  3. Sample M_WINDOWS hours for each trace.
  4. Each sampled hour becomes a SLOT_MIN-minute output slot at that hour's RPS
     (scaled so the busiest hour hits MAX_RPS).
  5. Each slot's per-function shape is a random 5-min window from data/traces/50,
     all 50 functions scaled together to the slot's target invocation count.
  6. Slots are separated by BREAK_MIN-minute silences.

Two independent hour samples → two output folders (one per cluster).
"""

import json
import os
import warnings

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

warnings.filterwarnings('ignore')

# ── Config ────────────────────────────────────────────────────────────────────

CLUSTER1_IP      = "ms1110.utah.cloudlab.us:9091"
CLUSTER2_IP      = "c220g2-011328.wisc.cloudlab.us:9091"

AZURE_TRACE_PATH = '/data/AzureFunctionsInvocationTraceForTwoWeeksJan2021.txt'
REF_DIR          = os.path.join(os.path.dirname(os.path.abspath(__file__)), '100')

RANDOM_SEED   = 33
MAX_RPS       = 30
M_WINDOWS     = 30     # default number of data slots when MOCK_RPS is None
SLOT_MIN      = 1
BREAK_MIN     = 0
CLIP_RPS      = MAX_RPS
WARMUP        = False
WARMUP_SLOT_S = 2 * 60   # warmup bucket is always 2 minutes, independent of SLOT_MIN

# Override RPS per slot instead of sampling. None = sample from Azure distribution.
# Length of the list also determines the number of slots for that trace.
MOCK_RPS1     = None   # e.g. [60, 30, 10, 5]
MOCK_RPS2     = None

SLOT_S  = SLOT_MIN  * 60
BREAK_S = BREAK_MIN * 60
HOUR_S  = 3600
_N_SLOTS = M_WINDOWS + (1 if WARMUP else 0)
TOTAL_S  = _N_SLOTS * SLOT_S + (_N_SLOTS - 1) * BREAK_S

# ── Paths ─────────────────────────────────────────────────────────────────────

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CMD_DIR    = os.path.normpath(os.path.join(SCRIPT_DIR, '..', '..', 'cmd'))

BASE_NAME  = f"azure_green_hourly"
SHUF1_NAME = f"{BASE_NAME}_shuf1"
SHUF2_NAME = f"{BASE_NAME}_shuf2"
SHUF1_DIR  = os.path.join(SCRIPT_DIR, SHUF1_NAME)
SHUF2_DIR  = os.path.join(SCRIPT_DIR, SHUF2_NAME)
os.makedirs(SHUF1_DIR, exist_ok=True)
os.makedirs(SHUF2_DIR, exist_ok=True)

print(f"Slot    : {SLOT_MIN} min ({SLOT_S}s)   Break: {BREAK_MIN} min ({BREAK_S}s)")
print(f"Windows : {M_WINDOWS}   Total: {TOTAL_S}s ({TOTAL_S/60:.0f} min)")
print(f"MAX_RPS : {MAX_RPS}   CLIP_RPS: {CLIP_RPS}")

# ── Load Azure trace ──────────────────────────────────────────────────────────

print("\nLoading Azure trace …")
df = pd.read_csv(AZURE_TRACE_PATH)
TRACE_TOTAL_S = int(df['end_timestamp'].max()) + 1
print(f"  Invocations : {len(df):,}   Span: {TRACE_TOTAL_S/86400:.1f} days")

df['hour'] = (df['end_timestamp'] // HOUR_S).astype(int)
hourly     = df.groupby('hour').size()
hourly_rps = hourly / HOUR_S
scale      = MAX_RPS / hourly_rps.max()
probs      = None  # uniform sampling over hours

print(f"\nHourly distribution:")
print(f"  Hours with data : {len(hourly)}")
print(f"  Peak RPS        : {hourly_rps.max():.3f}  → scaled to {MAX_RPS}")
print(f"  Mean RPS        : {hourly_rps.mean():.3f}  → scaled to {hourly_rps.mean()*scale:.2f}")

# ── Load reference trace (traces/50) ─────────────────────────────────────────

print("\nLoading reference trace (traces/50) …")
_ref_inv_df   = pd.read_csv(os.path.join(REF_DIR, 'invocations.csv'))
_META_COLS    = {"HashOwner", "HashApp", "HashFunction", "Trigger"}
_ref_sec_cols = [c for c in _ref_inv_df.columns if c not in _META_COLS]

ref_meta   = _ref_inv_df[['HashOwner', 'HashApp', 'HashFunction', 'Trigger']].copy()
ref_matrix = _ref_inv_df[_ref_sec_cols].values.astype(float)  # (N_FUNCS, REF_LEN)

N_FUNCS        = ref_matrix.shape[0]
REF_LEN        = ref_matrix.shape[1]
REF_MAX_OFFSET = REF_LEN - SLOT_S

ref_dur_df  = pd.read_csv(os.path.join(REF_DIR, 'durations.csv'))
ref_mem_df  = pd.read_csv(os.path.join(REF_DIR, 'memory.csv'))
with open(os.path.join(REF_DIR, 'dirigent.json')) as f:
    ref_dirigent = json.load(f)

agg = ref_matrix.sum(axis=0)
print(f"  Functions : {N_FUNCS}   Duration: {REF_LEN}s")
print(f"  Peak agg  : {agg.max():.0f} inv/s   Mean agg: {agg.mean():.2f} inv/s")
print(f"  Max offset for 5-min window: {REF_MAX_OFFSET}")

# use average duration from the reference trace for total-work annotation
avg_dur_ms = ref_dur_df['Average'].mean()

# warmup burst: shortest function (by average) runs at MAX_RPS in the middle half
_avg_lookup = ref_dur_df.set_index('HashFunction')['Average'].to_dict()
_warmup_shortest_j = min(
    range(N_FUNCS),
    key=lambda j: _avg_lookup.get(ref_meta.iloc[j]['HashFunction'], float('inf'))
)
print(f"  Warmup burst fn : index {_warmup_shortest_j}  "
      f"avg={_avg_lookup.get(ref_meta.iloc[_warmup_shortest_j]['HashFunction'], float('nan')):.1f}ms")

# ── Build trace ───────────────────────────────────────────────────────────────

def scale_matrix(mat, target_total, rng):
    """
    Scale a (N_FUNCS, SLOT_S) matrix to target_total total invocations,
    preserving the relative per-function per-second distribution.
    """
    total = mat.sum()
    if target_total <= 0 or total == 0:
        return np.zeros_like(mat, dtype=int)
    scaled  = mat * (target_total / total)
    floored = np.floor(scaled).astype(int)
    leftover = target_total - int(floored.sum())
    if leftover > 0:
        flat_rem  = (scaled - floored).flatten()
        total_rem = flat_rem.sum()
        p = flat_rem / total_rem if total_rem > 0 else np.ones(len(flat_rem)) / len(flat_rem)
        flat_f = floored.flatten()
        np.add.at(flat_f, rng.choice(len(flat_f), size=leftover, replace=True, p=p), 1)
        floored = flat_f.reshape(mat.shape)
    return floored


def build_trace(mock_rps, rng):
    n_windows = len(mock_rps) if mock_rps is not None else M_WINDOWS
    if WARMUP:
        total_s = WARMUP_SLOT_S + BREAK_S + n_windows * SLOT_S + (n_windows - 1) * BREAK_S
    else:
        total_s = n_windows * SLOT_S + (n_windows - 1) * BREAK_S

    sampled_hours = rng.choice(hourly_rps.index.values, size=n_windows, replace=False)

    if mock_rps is not None:
        slot_rps_arr = list(mock_rps)
    else:
        slot_rps_arr = [float(hourly_rps[h] * scale) for h in sampled_hours]

    max_slot_rps = int(max(slot_rps_arr))

    inv           = np.zeros((N_FUNCS, total_s), dtype=int)
    slot_rps_list = []
    slot_windows  = []
    data_offset   = (WARMUP_SLOT_S + BREAK_S) if WARMUP else 0

    if WARMUP:
        # [0, 10s): one invocation per function, spread uniformly
        for j in range(N_FUNCS):
            s = int(j * 10 / N_FUNCS)
            inv[j, s] += 1
        # [25%, 75%) of warmup slot: shortest function at max slot RPS for this trace
        burst_start = WARMUP_SLOT_S // 4
        burst_end   = 3 * WARMUP_SLOT_S // 4
        inv[_warmup_shortest_j, burst_start:burst_end] = max_slot_rps
        # [75%, 100%): silence (already zeros)

    for i in range(n_windows):
        slot_rps = slot_rps_arr[i]
        slot_offset = data_offset + i * (SLOT_S + BREAK_S)
        slot_rps_list.append(slot_rps)

        total_slot = round(slot_rps * SLOT_S)
        w_start    = int(rng.integers(0, REF_MAX_OFFSET + 1))
        window     = ref_matrix[:, w_start:w_start + SLOT_S]
        scaled_win = np.clip(scale_matrix(window, total_slot, rng), 0, CLIP_RPS)

        inv[:, slot_offset:slot_offset + SLOT_S] += scaled_win
        slot_windows.append(scaled_win)

    return inv, slot_rps_list, slot_windows, sampled_hours, total_s


print("\nBuilding trace 1 …")
rng1 = np.random.default_rng(RANDOM_SEED)
inv1, rps1, wins1, hours1, total_s1 = build_trace(MOCK_RPS1, rng1)
print(f"  hours: {sorted(hours1.tolist())}  total_s: {total_s1}s")

print("\nBuilding trace 2 …")
rng2 = np.random.default_rng(RANDOM_SEED + 1)
inv2, rps2, wins2, hours2, total_s2 = build_trace(MOCK_RPS2, rng2)
print(f"  hours: {sorted(hours2.tolist())}  total_s: {total_s2}s")

# ── Write outputs ─────────────────────────────────────────────────────────────

def write_trace(inv, slot_rps_list, slot_windows, sampled_hours, total_s,
                out_dir, trace_name, dirigent_ip):
    total_inv = int(inv.sum())
    sec_cols  = [str(s) for s in range(total_s)]

    print(f"\n── Writing {trace_name} ──")
    print(f"   dir          : {out_dir}")
    print(f"   functions    : {N_FUNCS}")
    print(f"   invocations  : {total_inv:,}")
    print(f"   duration     : {total_s}s  ({total_s/60:.0f} min)")

    # ── invocations.csv ────────────────────────────────────────────────────────
    rows = []
    for j in range(N_FUNCS):
        row = ref_meta.iloc[j].to_dict()
        row.update({str(s): int(inv[j, s]) for s in range(total_s)})
        rows.append(row)
    pd.DataFrame(rows, columns=['HashOwner', 'HashApp', 'HashFunction', 'Trigger'] + sec_cols) \
      .to_csv(os.path.join(out_dir, 'invocations.csv'), index=False)
    print(f"   invocations.csv written  ({N_FUNCS} rows × {total_s} cols)")

    # ── durations.csv / memory.csv — copied from reference ────────────────────
    ref_dur_df.to_csv(os.path.join(out_dir, 'durations.csv'), index=False)
    ref_mem_df.to_csv(os.path.join(out_dir, 'memory.csv'), index=False)
    print(f"   durations.csv / memory.csv copied from reference")

    # ── config.json ───────────────────────────────────────────────────────────
    config = {
        "Seed":                        42,
        "Platform":                    "Dirigent",
        "DirigentConfigPath":          f"cmd/dirigent/config_containerd_{trace_name}.json",
        "InvokeProtocol":              "http2",
        "EndpointPort":                80,
        "TracePath":                   f"data/traces/{trace_name}",
        "Granularity":                 "second",
        "OutputPathPrefix":            f"data/out/{trace_name}",
        "IATDistribution":             "equidistant",
        "CPULimit":                    "1vCPU",
        "ExperimentDuration":          total_s,
        "WarmupDuration":              0,
        "IsPartiallyPanic":            False,
        "EnableZipkinTracing":         False,
        "EnableMetricsScrapping":      False,
        "MetricScrapingPeriodSeconds": 15,
        "AutoscalingMetric":           "concurrency",
        "GRPCConnectionTimeoutSeconds":60,
        "GRPCFunctionTimeoutSeconds":  900,
        "DAGMode":                     False,
    }
    with open(os.path.join(out_dir, 'config.json'), 'w') as f:
        json.dump(config, f, indent=2)
    cmd_loader_path = os.path.join(CMD_DIR, f'config_dirigent_{trace_name}.json')
    os.makedirs(os.path.dirname(cmd_loader_path), exist_ok=True)
    with open(cmd_loader_path, 'w') as f:
        json.dump(config, f, indent=2)

    template_path = os.path.join(CMD_DIR, 'dirigent', 'config_containerd.json')
    with open(template_path) as f:
        containerd_cfg = json.load(f)
    containerd_cfg['DirigentControlPlaneIP'] = dirigent_ip
    cmd_dirigent_path = os.path.join(CMD_DIR, 'dirigent', f'config_containerd_{trace_name}.json')
    with open(cmd_dirigent_path, 'w') as f:
        json.dump(containerd_cfg, f, indent=2)
    print(f"   config.json + cmd/dirigent configs written")

    # ── dirigent.json — from reference with corrected image ───────────────────
    patched_dirigent = [
        {**entry, "Image": "docker.io/cvetkovic/dirigent_http2_trace_function:latest"}
        for entry in ref_dirigent
    ]
    with open(os.path.join(out_dir, 'dirigent.json'), 'w') as f:
        json.dump(patched_dirigent, f, indent=2)
    print(f"   dirigent.json copied from reference  ({len(ref_dirigent)} entries)")

    # ── invocations_plot.png — stacked by function ────────────────────────────
    BIN_S  = 10
    n_bins = total_s // BIN_S
    t_bins = np.arange(n_bins) * BIN_S
    colors = plt.get_cmap('tab20').colors

    # per-function per-bin counts
    per_func_bins = inv[:, :n_bins * BIN_S].reshape(N_FUNCS, n_bins, BIN_S).sum(axis=2).astype(float)
    # sort by total descending so biggest functions are at the bottom
    order  = np.argsort(-per_func_bins.sum(axis=1))

    fig, ax = plt.subplots(figsize=(22, 5))
    bottom = np.zeros(n_bins)
    for rank, j in enumerate(order):
        short_id = ref_meta.iloc[j]['HashFunction'][:8] + '…'
        ax.bar(t_bins, per_func_bins[j], bottom=bottom, width=BIN_S,
               color=colors[rank % len(colors)], edgecolor='none', label=short_id)
        bottom += per_func_bins[j]

    if WARMUP:
        ax.axvspan(0, WARMUP_SLOT_S, color='#888888', alpha=0.15, zorder=0, label='warmup')

    ax.set_xlabel('Time (s)', fontsize=11)
    ax.set_ylabel(f'Invocations / {BIN_S}s', fontsize=11)
    total_work_s = total_inv * avg_dur_ms / 1000.0
    warmup_tag   = f'  [warmup {WARMUP_SLOT_S}s: 10s fan-out + {WARMUP_SLOT_S//4}–{3*WARMUP_SLOT_S//4}s burst]' if WARMUP else ''
    ax.set_title(
        f'{trace_name}  —  {N_FUNCS} functions  {total_inv:,} invocations  |  '
        f'total work: {total_work_s:.0f}s ({total_work_s/3600:.2f}h){warmup_tag}\n'
        f'slot RPS: {[f"{r:.1f}" for r in slot_rps_list]}',
        fontsize=10, fontweight='bold'
    )
    ax.set_xlim(0, total_s)
    ax.grid(axis='y', linestyle='--', alpha=0.4)

    plt.tight_layout()
    fig.savefig(os.path.join(out_dir, 'invocations_plot.png'), dpi=150, bbox_inches='tight')
    plt.close(fig)
    print(f"   invocations_plot.png written")


write_trace(inv1, rps1, wins1, hours1, total_s1, SHUF1_DIR, SHUF1_NAME, CLUSTER1_IP)
write_trace(inv2, rps2, wins2, hours2, total_s2, SHUF2_DIR, SHUF2_NAME, CLUSTER2_IP)

# ── Hourly distribution plot ──────────────────────────────────────────────────

print("\nWriting hourly_distribution.png …")
fig, ax = plt.subplots(figsize=(14, 5))
ax.bar(hourly_rps.index % 24, hourly_rps.values,
       width=0.8, color='#4C72B0', edgecolor='none', alpha=0.5, label='all hours')
for h, color, label in [(hours1, '#DD8452', 'trace 1'), (hours2, '#55A868', 'trace 2')]:
    ax.scatter(h % 24, hourly_rps[h].values, color=color, s=60, zorder=5, label=label)
ax.axhline(hourly_rps.max(), color='red', linestyle='--', linewidth=1,
           label=f'peak → {MAX_RPS} RPS')
ax.set_xlabel('Hour of day (modulo)', fontsize=11)
ax.set_ylabel('Avg invocations / s', fontsize=11)
ax.set_title('Azure trace — hourly RPS distribution  (sampled points highlighted)', fontsize=12)
ax.legend(fontsize=9)
ax.grid(axis='y', linestyle='--', alpha=0.4)
plt.tight_layout()
for d in (SHUF1_DIR, SHUF2_DIR):
    fig.savefig(os.path.join(d, 'hourly_distribution.png'), dpi=150, bbox_inches='tight')
plt.close(fig)

# ── Summary ───────────────────────────────────────────────────────────────────

print(f"""
Done.

  Trace 1 → {SHUF1_DIR}
    cluster IP  : {CLUSTER1_IP}
    hours       : {sorted(hours1.tolist())}

  Trace 2 → {SHUF2_DIR}
    cluster IP  : {CLUSTER2_IP}
    hours       : {sorted(hours2.tolist())}

  Functions   : {N_FUNCS}  (from traces/50)
  Slot        : {SLOT_MIN} min + {BREAK_MIN}-min break
  Total       : {TOTAL_S}s ({TOTAL_S/60:.0f} min)
""")

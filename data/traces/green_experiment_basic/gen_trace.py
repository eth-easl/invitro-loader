import csv

# Define invocations: (HashOwner, HashApp, HashFunction, Trigger, second, count)
invocations = [
    ("ownerA", "appA", "funcA", "queue", 1,  5),
    ("ownerA", "appA", "funcA", "queue", 2,  10),
    ("ownerA", "appA", "funcA", "queue", 3,  5),
    ("ownerA", "appA", "funcA", "queue", 120, 5),
    ("ownerA", "appA", "funcA", "queue", 121, 10),
    ("ownerA", "appA", "funcA", "queue", 122, 5),

    ("ownerA", "appA", "funcA", "queue", 130, 0),

    ("ownerB", "appB", "funcB", "queue", 30, 5),
    ("ownerB", "appB", "funcB", "queue", 31, 10),
    ("ownerB", "appB", "funcB", "queue", 32, 5),
]

# -----------------------------------------------------------------------
# Everything below generates the CSV — no need to touch it
# -----------------------------------------------------------------------

# Collect all unique functions (preserving order of first appearance)
seen = {}
for owner, app, func, trigger, ts, count in invocations:
    key = (owner, app, func, trigger)
    if key not in seen:
        seen[key] = {}
    seen[key][ts] = seen[key].get(ts, 0) + count

duration = max(ts for _, _, _, _, ts, _ in invocations)

header = ["HashOwner", "HashApp", "HashFunction", "Trigger"] + list(range(1, duration + 1))

rows = []
for (owner, app, func, trigger), ts_map in seen.items():
    row = [owner, app, func, trigger] + [ts_map.get(s, 0) for s in range(1, duration + 1)]
    rows.append(row)

output_path = "invocations.csv"
with open(output_path, "w", newline="") as f:
    writer = csv.writer(f)
    writer.writerow(header)
    writer.writerows(rows)

print(f"Written {output_path}: {len(rows)} function(s), {duration} second(s)")

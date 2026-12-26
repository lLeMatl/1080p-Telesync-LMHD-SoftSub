#!/usr/bin/env python3
"""Select low-motion one-minute chunks for harder compression.

Reads ffmpeg signalstats YDIF dump (ydif.txt) and chunks.tsv
(name duration size per line), writes selected 0-based chunk indexes
(one per line) to out_path. Selection: chunks whose mean YDIF <= 2.2,
largest first, until estimated savings >= 50 MB or 30 chunks selected.
"""
import bisect
import re
import sys

PTS_RE = re.compile(r"pts_time[:=]([0-9.eE+-]+)")


def main() -> None:
    ydif_path, chunks_path, out_path = sys.argv[1:4]

    times = []
    vals = []
    cur = None
    with open(ydif_path, errors="ignore") as f:
        for line in f:
            line = line.strip()
            if line.startswith("frame:"):
                m = PTS_RE.search(line)
                if m:
                    try:
                        cur = float(m.group(1))
                    except ValueError:
                        cur = None
            elif cur is not None and "lavfi.signalstats.YDIF=" in line:
                try:
                    v = float(line.split("=", 1)[1])
                except ValueError:
                    continue
                times.append(cur)
                vals.append(v)

    chunks = []
    with open(chunks_path) as f:
        for line in f:
            parts = line.split()
            if len(parts) < 3:
                continue
            chunks.append((parts[0], float(parts[1]), int(parts[2])))

    ranges = []
    start = 0.0
    for _name, dur, _size in chunks:
        ranges.append((start, start + dur))
        start += dur

    easy = []
    for idx, ((_name, _dur, size), (s, e)) in enumerate(zip(chunks, ranges)):
        lo = bisect.bisect_left(times, s)
        hi = bisect.bisect_left(times, e)
        if hi <= lo:
            continue
        mean = sum(vals[lo:hi]) / (hi - lo)
        if mean <= 2.2:
            easy.append((idx, size, mean))

    easy_sorted = sorted(easy, key=lambda x: x[1], reverse=True)
    selected = []
    est = 0
    for idx, size, _mean in easy_sorted:
        if est >= 50_000_000 or len(selected) >= 30:
            break
        selected.append(idx)
        est += int(size * 0.62)
    selected.sort()

    with open(out_path, "w") as f:
        for i in selected:
            f.write(f"{i}\n")

    print(
        f"chunks={len(chunks)} easy={len(easy)} selected={len(selected)} "
        f"est_savings={est} indexes={','.join(map(str, selected))}"
    )


if __name__ == "__main__":
    main()

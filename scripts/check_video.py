#!/usr/bin/env python3
"""
Video health check: frame timing / freezes (lag) and audio-video offset.

Usage: python scripts/check_video.py <video file> <report.md>

Methods
- Lag / stutter: ffprobe frame timestamps (gaps, duplicates), FFmpeg freezedetect
  (frozen frames) and decode-error counting.
- A/V offset: audio onset envelope vs. video motion envelope, normalised
  cross-correlation over several windows of the file. A consistent offset
  across windows = fixed delay; a linearly changing offset = drift.
  (Coarse, works best on films with action/motion. For lip-sync on faces,
  SyncNet is run as a separate step in the workflow.)
"""
import json
import re
import subprocess
import sys

import numpy as np

GRID_HZ = 100          # analysis grid: 10 ms
MAX_LAG_MS = 2000      # search range for offset
WIN_S = 60             # window length for correlation
FRACTIONS = [0.10, 0.25, 0.40, 0.55, 0.70, 0.85]


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def probe(path):
    out = run(["ffprobe", "-v", "error", "-print_format", "json",
               "-show_format", "-show_streams", path]).stdout
    return json.loads(out)


def frame_timing(path, dur):
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0",
               "-show_entries", "frame=pts_time", "-of", "csv=p=0", path]).stdout
    pts = np.array([float(x) for x in out.split() if re.match(r"^-?[\d.]+$", x)])
    if len(pts) < 3:
        return {"frames": len(pts)}
    d = np.diff(pts)
    med = float(np.median(d))
    gaps = np.where(d > 1.5 * med)[0]
    dups = np.where(d < 0.2 * med)[0]
    worst = sorted(((float(d[i]) - med, float(pts[i])) for i in gaps), reverse=True)[:10]
    return {
        "frames": int(len(pts)),
        "median_frame_ms": round(med * 1000, 2),
        "gaps": int(len(gaps)),
        "gap_total_s": round(float(np.sum(d[gaps] - med)), 2) if len(gaps) else 0.0,
        "duplicates": int(len(dups)),
        "worst_gaps": [{"at_s": round(t, 2), "extra_ms": round(e * 1000, 1)} for e, t in worst],
        "pts_span_s": round(float(pts[-1] - pts[0]), 2),
        "duration_s": dur,
    }


def freezes_and_errors(path):
    p = run(["ffmpeg", "-hide_banner", "-nostdin", "-v", "info", "-i", path,
             "-map", "0:v:0", "-vf", "freezedetect=n=0.002:d=0.5",
             "-f", "null", "-"])
    err = p.stderr
    starts = [float(x) for x in re.findall(r"freeze_start: ([\d.]+)", err)]
    durs = [float(x) for x in re.findall(r"freeze_duration: ([\d.]+)", err)]
    errors = [l for l in err.splitlines()
              if re.search(r"corrupt|invalid data|error while decoding|decode error|non-existing pps",
                           l, re.I)]
    worst = sorted(zip(durs, starts), reverse=True)[:10]
    return {
        "freeze_count": len(durs),
        "freeze_total_s": round(float(sum(durs)), 2),
        "worst_freezes": [{"at_s": round(s, 2), "dur_s": round(d, 2)} for d, s in worst],
        "decode_error_lines": len(errors),
        "decode_error_samples": errors[:5],
    }


def audio_envelope(path, a_start):
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-i", path,
                        "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                       capture_output=True)
    x = np.frombuffer(p.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    hop = 160  # 10 ms at 16 kHz
    n = len(x) // hop
    rms = np.sqrt(np.mean(x[: n * hop].reshape(n, hop) ** 2, axis=1) + 1e-10)
    logE = np.log(rms)
    onset = np.maximum(np.diff(logE, prepend=logE[0]), 0.0)
    t = a_start + np.arange(n) / 100.0
    return t, onset


def video_motion(path, fps, v_start):
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-i", path,
                        "-map", "0:v:0", "-vf", "scale=96:54,format=gray",
                        "-f", "rawvideo", "-"], capture_output=True)
    w, h = 96, 54
    fsz = w * h
    buf = np.frombuffer(p.stdout, dtype=np.uint8)
    nf = len(buf) // fsz
    frames = buf[: nf * fsz].reshape(nf, fsz).astype(np.float32)
    motion = np.zeros(nf, dtype=np.float32)
    motion[1:] = np.mean(np.abs(np.diff(frames, axis=0)), axis=1)
    t = v_start + np.arange(nf) / fps
    return t, motion


def xcorr_offset(t_a, a, t_v, v, centre, dur):
    """Return (offset_ms, peak_corr) for window centred at `centre`.
    offset > 0 means audio is LATER than video (audio must move earlier)."""
    grid_t = np.arange(centre - dur / 2 - MAX_LAG_MS / 1000 - 1,
                       centre + dur / 2 + MAX_LAG_MS / 1000 + 1, 0.01)
    A = np.interp(grid_t, t_a, a)
    V = np.interp(grid_t, t_v, v)
    step = 1  # 10 ms
    lags = np.arange(-MAX_LAG_MS // 10, MAX_LAG_MS // 10 + 1)
    base = int(round((dur / 2) / 0.01))
    centre_idx = int(round((centre - grid_t[0]) / 0.01))
    v_seg = V[centre_idx - base: centre_idx + base]
    v_seg = (v_seg - v_seg.mean()) / (v_seg.std() + 1e-9)
    scores = []
    for L in lags:
        s = centre_idx - base + L * step
        a_seg = A[s: s + 2 * base]
        if len(a_seg) != len(v_seg):
            scores.append(-1.0)
            continue
        a_seg = (a_seg - a_seg.mean()) / (a_seg.std() + 1e-9)
        scores.append(float(np.mean(a_seg * v_seg)))
    scores = np.array(scores)
    k = int(np.argmax(scores))
    return int(lags[k] * 10), float(scores[k])


def main():
    path, report_path = sys.argv[1], sys.argv[2]
    info = probe(path)
    fmt = info.get("format", {})
    dur = float(fmt.get("duration", 0))
    streams = info.get("streams", [])
    v = next(s for s in streams if s["codec_type"] == "video")
    a = next((s for s in streams if s["codec_type"] == "audio"), None)
    fps_str = v.get("avg_frame_rate", "0/1")
    fps = eval(fps_str) if fps_str not in ("0/0", "0/1") else 23.976
    v_start = float(v.get("start_time", 0) or 0)
    a_start = float(a.get("start_time", 0) or 0) if a else 0.0

    lines = []
    lines.append("# نتیجه بررسی ویدیو\n")
    lines.append(f"- فایل: `{path.split('/')[-1]}`")
    lines.append(f"- مدت: {dur/60:.1f} دقیقه")
    lines.append(f"- ویدیو: {v.get('codec_name')} {v.get('width')}x{v.get('height')} @ {fps:.3f} fps")
    if a:
        lines.append(f"- صدا: {a.get('codec_name')} {a.get('channels')} کانال {a.get('sample_rate')} Hz")
    lines.append(f"- start_time ویدیو: {v_start:.3f}s، صدا: {a_start:.3f}s "
                 f"(اختلاف کانتینر: {(a_start - v_start)*1000:.0f} ms)\n")

    print("== frame timing ==", flush=True)
    ft = frame_timing(path, dur)
    print(json.dumps(ft, ensure_ascii=False), flush=True)
    print("== freeze / decode ==", flush=True)
    fz = freezes_and_errors(path)
    print(json.dumps(fz, ensure_ascii=False), flush=True)

    lines.append("## ۱. بررسی لگ / افت فریم\n")
    lines.append(f"- تعداد فریم: {ft.get('frames')}")
    lines.append(f"- فاصله میانگین بین فریم‌ها: {ft.get('median_frame_ms')} ms")
    lines.append(f"- فاصله‌های غیرعادی (بیش از ۱.۵ برابر): {ft.get('gaps')} مورد، "
                 f"جمعاً {ft.get('gap_total_s')} ثانیه")
    lines.append(f"- فریم‌های تکراری/فشرده در زمان: {ft.get('duplicates')}")
    if ft.get("worst_gaps"):
        lines.append("- بزرگ‌ترین فاصله‌ها (زمان، اضافه‌تأخیر):")
        for g in ft["worst_gaps"][:5]:
            lines.append(f"  - {g['at_s']} s — +{g['extra_ms']} ms")
    lines.append(f"- فریم ثابت/یخ‌زده (freezedetect، بیش از ۰.۵ ثانیه): {fz['freeze_count']} مورد، "
                 f"جمعاً {fz['freeze_total_s']} ثانیه")
    if fz["worst_freezes"]:
        lines.append("- طولانی‌ترین فریز‌ها:")
        for f_ in fz["worst_freezes"][:5]:
            lines.append(f"  - {f_['at_s']} s — {f_['dur_s']} s")
    lines.append(f"- خطاهای دیکد: {fz['decode_error_lines']}")
    for e in fz["decode_error_samples"]:
        lines.append(f"  - `{e[:160]}`")
    lines.append("")

    print("== audio/video offset ==", flush=True)
    t_a, a_env = audio_envelope(path, a_start)
    t_v, v_mot = video_motion(path, fps, v_start)
    results = []
    for f in FRACTIONS:
        c = dur * f
        if c - WIN_S / 2 < 5 or c + WIN_S / 2 > dur - 5:
            continue
        off, peak = xcorr_offset(t_a, a_env, t_v, v_mot, c, WIN_S)
        results.append((c, off, peak))
        print(f"window@{c:.0f}s offset={off}ms corr={peak:.3f}", flush=True)

    lines.append("## ۲. بررسی سینک صدا و تصویر (تحلیل حرکت/انرژی صدا)\n")
    if results:
        offs = np.array([r[1] for r in results])
        peaks = np.array([r[2] for r in results])
        med = float(np.median(offs))
        spread = float(offs.max() - offs.min())
        slope = 0.0
        if len(results) >= 3:
            slope = float(np.polyfit([r[0] for r in results], offs, 1)[0]) * 3600  # ms/hour
        lines.append("| زمان (s) | اختلاف (ms) | همبستگی |")
        lines.append("|---|---|---|")
        for c, o, p in results:
            lines.append(f"| {c:.0f} | {o:+d} | {p:.2f} |")
        lines.append("")
        lines.append(f"- میانه اختلاف: **{med:+.0f} ms** (مثبت = صدا دیرتر از تصویر)")
        lines.append(f"- پراکندگی بین بخش‌ها: {spread:.0f} ms")
        lines.append(f"- شیب تغییر (drift): {slope:+.0f} ms در ساعت")
        if np.mean(peaks) < 0.15:
            verdict = "نامطمئن: همبستگی ضعیف است (فیلم گفتاری/کم‌حرکت). به نتیجه SyncNet تکیه کنید."
        elif abs(med) <= 45 and spread <= 60 and abs(slope) < 50:
            verdict = "سینک خوب است؛ اختلاف ثابت و ناچیز."
        elif spread > 80 or abs(slope) >= 50:
            verdict = "ناهماهنگی متغیر/درحال تغییر (drift) — احتمال مشکل در سینک."
        else:
            verdict = f"صدا حدود {abs(med):.0f} ms {'جلوتر' if med < 0 else 'عقب‌تر'} از تصویر است."
        lines.append(f"\n**نتیجه:** {verdict}\n")
    else:
        lines.append("فیلم برای تحلیل سینک خیلی کوتاه است.\n")

    lines.append("## ۳. SyncNet (لب و صدای گفتار)\n")
    lines.append("نتیجه در بخش Logs مرحله SyncNet در همین اجرا ثبت شده است "
                 "(خط `AV offset`؛ هر فریم ≈ ۴۰ ms).\n")

    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    print("\n".join(lines))


if __name__ == "__main__":
    main()

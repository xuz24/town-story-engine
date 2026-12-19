"""Prepare an external voiceover: tighten pauses, speed to a target length, force-align every word.

    python bounce/tools/vo_prep.py <clip_dir> <script.txt> [target_seconds=89] [max_pause=0.22]

Reads <clip_dir>/audio/vo_raw.(mp3|wav). Writes <clip_dir>/audio/vo.wav (48 kHz mono) and
<clip_dir>/timings.json = {"words": [...], "times": [[start, end], ...]}.
"""
import json
import os
import subprocess
import sys
import wave

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "audio_tools"))
import narrate as N  # noqa: E402

clip, script = sys.argv[1], sys.argv[2]
target = float(sys.argv[3]) if len(sys.argv) > 3 else 89.0
maxp = float(sys.argv[4]) if len(sys.argv) > 4 else 0.22
A = os.path.join(clip, "audio")
raw = [os.path.join(A, f) for f in os.listdir(A) if f.startswith("vo_raw")][0]
SR = N.SR


def read(path, sr):
    tmp = os.path.join(A, "_tmp.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", path, "-ar", str(sr), "-ac", "1", tmp], check=True)
    f = wave.open(tmp)
    a = np.frombuffer(f.readframes(f.getnframes()), np.int16).astype(np.float32) / 32768
    f.close()
    return a


def write(path, a, sr):
    w = wave.open(path, "w")
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
    w.writeframes((np.clip(a, -1, 1) * 32767).astype(np.int16).tobytes()); w.close()


a = read(raw, SR)
a = N.tidy(a, SR, maxp)
d0 = len(a) / SR
fit = "--fit" in sys.argv[5:]
if fit:
    # Reserve a short tail so time stretching never cuts the last syllable.
    speed = d0 / max(0.1, target - 0.15)
    if not 0.8 <= speed <= 1.25:
        edit = "lengthen" if speed < 0.8 else "shorten"
        count = len(open(script, encoding="utf8").read().split())
        suggested = round(count * (target - 0.15) / max(0.01, d0))
        sys.exit(f"Voice is {d0:.1f}s for {target:g}s. Revise review to {edit} the narration "
                 f"from {count} to about {suggested} words. Preserve the premise.")
else:
    speed = min(1.25, max(1.0, d0 / target))
tight = os.path.join(A, "_tight.wav")
write(tight, a, SR)
out48 = os.path.join(A, "vo.wav")
filters = "atempo=%.6f" % speed
if fit:
    filters += f",apad=whole_dur={target}"
subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", tight, "-filter:a", filters, "-ar", "48000",
                "-ac", "1", out48], check=True)
a = read(out48, SR)
dur = len(a) / SR
if fit and abs(dur - target) > 1/48:
    sys.exit(f"Voice is {dur:.2f}s after adjustment. Shorten the review for {target:g}s.")
toks = open(script, encoding="utf8").read().split()
align = N.aligner()
T = align(a, toks)
T = N.fill(T, toks, dur)
json.dump(dict(words=toks, times=[[round(s, 3), round(e, 3)] for s, e in T], duration=round(dur, 3)),
          open(os.path.join(clip, "timings.json"), "w"), indent=0)
miss = sum(1 for x in align(a, toks) if x is None)
print("raw %.1fs  tidy %.1fs  speed %.3f  final %.1fs  words %d  unaligned %d" % (
    len(read(raw, SR)) / SR, d0, speed, dur, len(toks), miss))

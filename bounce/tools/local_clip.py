"""Publish validated local clips and guard the expensive render boundary."""

import hashlib
import json
import os
import subprocess
import sys
import time
import wave
from pathlib import Path

import director
from local_llm import ROOT, Session, narration, require, write


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def fingerprint(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(folder):
    d = Path(folder)
    if not (d / "local.json").exists():
        return
    bundle = read(d / "local.json")
    require(bundle.get("ready"), "unfinished local clip, run local generation again")
    for name, digest in bundle["files"].items():
        require((d / name).is_file() and fingerprint(d / name) == digest, f"stale {name}, regenerate local clip")
    if bundle.get("baseline"):
        from benchmark import validate_direct

        validate_direct(read(d / "plan.json"), read(d / "timings.json"))
    else:
        plan, _ = director.direct(*bundle["semantic"], read(d / "timings.json"),
                                  check_hook=(d / "generation/skill.json").exists())
        require(plan == read(d / "plan.json"), "scene changed since validation, rerun local")


def voice(d, text, cfg, target=None):
    """Keep the local path offline. Never fall through to edge or overwrite user recordings."""
    audio = d / "audio"
    audio.mkdir(exist_ok=True)
    provider = cfg.get("local_voice", "say" if sys.platform == "darwin" else "kokoro")
    require(provider in ("say", "kokoro"), "local_voice must be say or kokoro")
    key = dict(text=text, provider=provider, voice=cfg["voice"])
    if target is not None:
        key["target"] = target
    cache = d / "generation" / "voice.json"
    if (
        cache.exists()
        and read(cache)["input"] == key
        and all((d / n).exists() and fingerprint(d / n) == h for n, h in read(cache)["files"].items())
    ):
        return read(d / "timings.json")
    # Use an isolated directory so stale raw recordings cannot win vo_prep's glob.
    work = d / "generation" / provider
    (work / "audio").mkdir(parents=True, exist_ok=True)
    (work / "script.txt").write_text(text, encoding="utf8")
    if provider == "say":
        subprocess.run(["say", "-f", str(work / "script.txt"), "-o", str(work / "audio/vo_raw.aiff")], check=True)
        require((work / "audio/vo_raw.aiff").stat().st_size > 4096, "empty macOS voice output")
    else:
        sys.path.insert(0, str(ROOT / "audio_tools"))
        import make_voice

        require(make_voice.kokoro_ready(), "install and cache Kokoro before running offline")
        make_voice.kokoro(text, cfg["voice"]["kokoro_voice"], cfg["voice"]["speed"], str(work / "audio"))
    cmd = [sys.executable, str(ROOT / "bounce/tools/vo_prep.py"), str(work), str(work / "script.txt")]
    if target is not None:
        cmd += [str(target), "0.22", "--fit"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode:
        lines = (result.stderr or result.stdout).strip().splitlines()
        detail = lines[-1] if lines else "voice alignment failed"
        if detail.startswith("Voice is "):
            raise ValueError(detail)
        raise RuntimeError(detail)
    if result.stdout:
        print(result.stdout.strip(), file=sys.stderr)
    tm = read(work / "timings.json")
    director.timing([text], tm)
    with wave.open(str(work / "audio/vo.wav")) as wav:
        require(abs(wav.getnframes() / wav.getframerate() - tm["duration"]) < 0.05, "audio duration mismatch")
    files = {}
    for name in ("audio/vo.wav", "timings.json"):
        os.replace(work / name, d / name)
        files[name] = fingerprint(d / name)
    write(cache, dict(input=key, files=files))
    return tm


def publish(d, stub, plan, reports, semantic):
    (d / "story.py").write_text(stub, encoding="utf8")
    (d / "script.txt").write_text(" ".join(b["text"] for b in plan["beats"]), encoding="utf8")
    write(d / "plan.json", plan)
    write(d / "validation.json", reports)
    files = {
        name: fingerprint(d / name)
        for name in ("story.py", "script.txt", "plan.json", "timings.json", "audio/vo.wav")
    }
    write(d / "local.json", dict(ready=True, files=files, semantic=semantic, baseline=semantic is None))


def generate(folder, premise, cfg, stub, rerun=None, session=None):
    d = Path(folder)
    require(not d.exists() or (d / "local.json").exists() or not any(d.iterdir()), "use a fresh clip name")
    d.mkdir(parents=True, exist_ok=True)
    work = d / "generation"
    require(not (work/"skill.json").exists(), "use stage for a Claude Code clip")
    if not premise:
        require((work / "premise.json").exists(), "provide --text with the premise")
        premise = read(work / "premise.json")
    session = session or Session(work, cfg["llm"], rerun)
    write(d / "local.json", dict(ready=False))
    work.mkdir(exist_ok=True)
    write(work / "premise.json", premise)
    start = time.monotonic()

    def validate(lines, board, moves):
        nonlocal result, tm
        if tm is None:
            director.direct(lines, board, moves)
            try:
                tm = voice(d, narration(dict(lines=lines)), cfg)
            except (OSError, ValueError) as exc:
                raise RuntimeError(f"offline voice failed: {exc}") from exc
        result = director.direct(lines, board, moves, tm)

    result = tm = None
    try:
        semantic = session.generate(premise, validate)
        publish(d, stub, *result, semantic)
    except Exception as exc:
        write(d / "validation.json", dict(error=str(exc)))
        raise
    finally:
        write(work / "run.json", dict(events=session.events, seconds=time.monotonic() - start))
    print("Validated", len(result[1]), "beats in", d)

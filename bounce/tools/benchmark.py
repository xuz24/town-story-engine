"""Paired runs against the original plan_story interface and the semantic director."""

import argparse
import math
import re
import subprocess
import sys
import time
from pathlib import Path

import director
import local_clip as clips
import local_llm as llm
import picture_check

sys.path.insert(0, str(llm.ROOT))
import make_video
import settings

CASES = [
    "In this town, every time you tell a lie, you fall over. A teacher asks Jake whether he finished his homework. Jake says yes and immediately falls. The teacher says she never lies, then falls over too.",
    "In this town, waves make people jump. In the park Mia walks toward Kai. Mia waves, Kai jumps in surprise, then Kai waves back and Mia jumps.",
    "In this town, bragging makes you sit down. In the school hallway Jake brags to Mia and sits. Mia gasps. Jake stands. At the park the principal approaches Jake, brags, then sits while Mia gasps.",
]
DIRECT = (
    """Stage the premise as a complete plan.json. English narration in 3-16 lines, 3-12 words each.
One beat per line. Use only the fields shown. Example fragment:
{"cast":{"jake":"red","mrs":"teacher"},"beats":[{"text":"Jake fell right over.","set":"school_hall",
"place":{"jake":[-4,0,-25],"mrs":[4,0,25]},"do":[{"who":"jake","do":"fall","at":"w1"}]}]}
Place every visible role with x,y,yaw in studs and degrees. Stay 5 studs apart near y=0.
Yaw 0 faces camera, -90 right. at=wN is zero-based word, fall impact lands on that word.
Use nod shock wave sit stand get_up jump fall or walk/run (add to:[x,y]) or hold (add item:"homework").
Keep continuity, show each named action. Camera is automatic. Use 1-3 distinct avatars: """
    + ", ".join(llm.AVATARS)
    + ". Sets: "
    + ", ".join(llm.SETS)
)


def coordinates(p, n):
    llm.require(
        type(p) is list
        and len(p) == n
        and all(type(v) in (float, int) and math.isfinite(v) and abs(v) <= 360 for v in p),
        "invalid coordinates",
    )


def validate_direct(plan, tm=None):
    llm.fields(plan, "cast beats")
    beats = plan["beats"]
    llm.require(type(beats) is list and 3 <= len(beats) <= 16, "need 3-16 beats")
    for b in beats:
        if isinstance(b, dict):
            b.setdefault("life", [0, 0])
        llm.fields(b, "text set place do life")
        llm.require(b["life"] == [0, 0], "benchmark uses no random extras")
        llm.require(type(b["place"]) is dict and b["place"], "place at least one actor")
    board = dict(cast=plan["cast"], beats=[dict(set=b["set"], focus=next(iter(b["place"]))) for b in beats])
    llm.storyboard(board, len(beats))
    lines = [b["text"] for b in beats]
    llm.narration(dict(lines=lines))
    director.timing(lines, tm)
    for i, b in enumerate(beats):
        llm.require(set(b["place"]) <= set(plan["cast"]), "unknown role")
        for p in b["place"].values():
            coordinates(p, 3)
        llm.require(type(b["do"]) is list and len(b["do"]) <= 8, "expected up to eight actions")
        for a in b["do"]:
            llm.require(
                type(a) is dict
                and a.get("do") in "walk run jump nod shock wave fall sit stand get_up hold".split(),
                f"beat {i + 1} unsupported action",
            )
            v = a["do"]
            llm.fields(a, "who do at" + (" to" if v in ("walk", "run") else " item" if v == "hold" else ""))
            llm.require(
                a["who"] in list(b["place"])
                and type(a["at"]) is str
                and re.fullmatch("w[0-9]{1,2}", a["at"])
                and int(a["at"][1:]) < len(lines[i].split()),
                f"beat {i + 1} unknown actor or word cue",
            )
            if "to" in a:
                coordinates(a["to"], 2)
            if "item" in a:
                llm.require(a["item"] == "homework", "only homework supported")
    candidate = director.engine.Plan.from_data(plan, tm)
    rows = []
    for i, b in enumerate(beats):
        scene = director.engine.build_beat(candidate, i)
        llm.require(scene.duration >= 0.65, "too short")
        report = director.inspect(scene)
        report["missing"] = picture_check.check_beat(b)[0]
        report["truncated"] = [
            a.name
            for a in scene.actors
            if not getattr(a, "extra", False)
            and any(t > scene.duration + 0.01 for ch in a.ch.values() for t, _, _ in ch.keys)
        ]
        rows.append(report)
    if any(any(r.values()) for r in rows):
        raise llm.SceneError(
            "fix staging " + str([(i + 1, r) for i, r in enumerate(rows) if any(r.values())])[:290], rows
        )
    return rows


def baseline(d, premise, cfg, session):
    llm.write(d / "local.json", dict(ready=False))

    def validate(plan):
        nonlocal reports
        validate_direct(plan)
        text = " ".join(b["text"] for b in plan["beats"])
        try:
            tm = clips.voice(d, text, cfg)
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"offline voice failed: {exc}") from exc
        reports = validate_direct(plan, tm)

    reports = None
    plan = session.stage("direct", DIRECT, premise, validate)
    clips.publish(d, make_video.STUB, plan, reports, None)


def metrics(events, reports):
    first = [e for e in events if e["attempt"] == 1]
    usage = [e["usage"] for e in events]
    return dict(
        first_attempt_schema={e["stage"]: e.get("schema", False) for e in first},
        first_attempt_valid={e["stage"]: e["valid"] for e in first},
        retries=len(events) - len(first),
        calls=len(events),
        model_seconds=sum(e["model_seconds"] for e in events),
        tokens=sum(u["total_tokens"] for u in usage)
        if usage and all(isinstance(u, dict) and type(u.get("total_tokens")) is int for u in usage)
        else None,
        unsupported_actions=sum("unsupported action" in e.get("error", "") for e in events),
        intersections=sum(len(r["intersections"]) for r in reports) if reports else None,
        visibility_failures=sum(len(r["visibility"]) for r in reports) if reports else None,
        missing_visuals=sum(len(r.get("missing", [])) for r in reports) if reports else None,
    )


def run(d, mode, premise, cfg, preview):
    d.mkdir(parents=True, exist_ok=True)
    session = llm.Session(d / "generation", cfg["llm"])
    start = time.monotonic()
    row = dict(mode=mode, premise=premise, model=cfg["llm"]["model"], render_seconds=None, ok=False)
    reports = None
    try:
        if mode == "direct":
            baseline(d, premise, cfg, session)
        else:
            clips.generate(d, premise, cfg, make_video.STUB, session=session)
        reports = clips.read(d / "validation.json")
        row["generation_seconds"] = time.monotonic() - start
        if preview:
            tick = time.monotonic()
            try:
                subprocess.run(
                    [
                        sys.executable,
                        str(llm.ROOT / "bounce/tools/story_render.py"),
                        str(d),
                        "--res",
                        "180x320",
                        "--samples",
                        "1",
                        "--jobs",
                        str(cfg["render_jobs"]),
                    ],
                    check=True,
                )
            finally:
                row["render_seconds"] = time.monotonic() - tick
        row["ok"] = True
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        row["error"] = str(exc)
        if reports is None:
            llm.write(d / "validation.json", dict(error=str(exc), attempts=session.events))
            for event in reversed(session.events):
                if event.get("report"):
                    r = event["report"]
                    reports = r if isinstance(r, list) else [r]
                    break
    row.setdefault("generation_seconds", time.monotonic() - start)
    row.update(metrics(session.events, reports))
    row["attempts"] = session.events
    llm.write(d / "metrics.json", row)
    print(mode, d.name, row["ok"], row.get("error", ""))
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("name")
    ap.add_argument("--model")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--case", type=int, choices=range(1, len(CASES) + 1))
    args = ap.parse_args()
    cfg = settings.load()
    cfg["llm"]["stages"] = {}  # identical sampling and model options in both arms
    if args.model:
        cfg["llm"]["model"] = args.model
    if not re.fullmatch("[a-zA-Z0-9_-]+", args.name) or not cfg["llm"]["model"]:
        ap.error("provide a new run name and model ID")
    root = Path(make_video.CLIPS) / args.name
    root.mkdir(exist_ok=False)
    llm.write(root / "config.json", cfg["llm"])
    results = []
    for i, premise in enumerate(CASES, 1):
        if not args.case or args.case == i:
            for mode in ("direct", "staged"):
                results.append(run(root / f"{i}_{mode}", mode, premise, cfg, args.preview))
                llm.write(root / "results.json", results)
    if not all(r["ok"] for r in results):
        sys.exit(1)


if __name__ == "__main__":
    main()

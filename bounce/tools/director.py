"""Translate semantic beats into bounded, timed plan_story inputs."""

import math

import picture_check
import plan_story as engine
import shot_check
from local_llm import SceneError, actions, narration, require, storyboard

FPS = engine.FPS
MOVING = {"walk", "run", "approach", "enter", "exit"}
FALL = {"fall", "say_fall"}


def timing(lines, tm):
    if tm is None:
        return
    require(type(tm) is dict and tm.get("words") == " ".join(lines).split(), "voice words differ from narration")
    times, duration = tm.get("times"), tm.get("duration")

    def number(x):
        return type(x) in (float, int) and math.isfinite(x)

    require(
        number(duration) and 0 < duration <= 300 and type(times) is list and len(times) == len(tm["words"]),
        "invalid duration or timestamp count",
    )
    end = 0
    for i, pair in enumerate(times):
        require(
            type(pair) is list
            and len(pair) == 2
            and all(map(number, pair))
            and end <= pair[0] < pair[1] <= duration,
            f"invalid word interval {i}",
        )
        end = pair[1]


def spawn(names, location):
    left, bottom, right, top = engine.setinfo.SETS[location]["stage"]
    y = (bottom + top) / 2
    gap = min(9, (right - left - 4) / max(1, len(names) - 1))
    require(gap >= 5, "set too narrow for cast")
    return {n: [(left + right) / 2 + (j - (len(names) - 1) / 2) * gap, y] for j, n in enumerate(names)}


def destination(who, target, pos, location, verb):
    x, y = pos[who]
    left, bottom, right, top = engine.setinfo.SETS[location]["stage"]
    options = []
    for dx, dy in ((4, 0), (-4, 0), (3, 2), (-3, 2), (0, 4), (0, -4), (2.6, 0), (-2.6, 0)):
        q = [x + dx, y + dy]
        if not (left + 1.8 <= q[0] <= right - 1.8 and bottom + 1.5 <= q[1] <= top - 1.5):
            continue

        # Closest point on the entire segment, including both endpoints.
        def clearance(p):
            u = min(1, max(0, ((p[0] - x) * dx + (p[1] - y) * dy) / (dx * dx + dy * dy)))
            return math.dist(p, [x + u * dx, y + u * dy])

        if any(clearance(p) < 4.8 for n, p in pos.items() if n != who):
            continue
        goal = pos[target] if target else [0, y]
        gain = math.dist([x, y], goal) - math.dist(q, goal)
        if verb == "approach" and gain <= 0.5:
            continue
        options.append(((-gain if verb == "exit" else gain), q))
    require(options, f"no clear {verb} path for {who}, change target or action")
    return max(options)[1]


def camera_errors(scene):
    """Test at each output frame, stopping on the first bad frame for each candidate."""
    errors = set()
    for k in range(round(scene.duration * FPS)):
        t = k / FPS
        cam = scene.camera_at(t)
        p = cam.sample(t)["pos"]
        for a in cam.info["subjects"]:
            if not a.visible_at(t):
                errors.add("hidden subject " + a.name)
                continue
            errors.update(shot_check._shot_problems(scene, t, cam, a, [o for o in scene.actors if o != a]))
            box = a.bounds(t)
            if shot_check._inside(p, box["min"], box["max"]) or p[2] <= 0.1:
                errors.add("INSIDE: camera intersects subject or floor")
            for name, rect in engine.propinfo.SURFACES.get(scene.set, {}).items():
                x, y, r, s, h = rect
                if shot_check._seg_box(p, a.bounds(t)["head"], [x, y, 0], [r, s, h]) is not None:
                    errors.add("BLOCK: " + name)
        if errors:
            break
    return sorted(errors)


def inspect(scene):
    collisions = scene.collisions(fps=FPS, skip_extras=False)
    left, bottom, right, top = engine.setinfo.SETS[scene.set]["stage"]
    outside = set()
    for k in range(round(scene.duration * FPS)):
        for a in scene.actors:
            if getattr(a, "extra", False):
                continue
            x, y, _ = a.world(k / FPS)["loc"]
            if not (left <= x <= right and bottom <= y <= top):
                outside.add(a.name)
    return dict(intersections=collisions, visibility=camera_errors(scene), outside=sorted(outside))


def shots(verb, who, other, duration, impact, angle, wide, cue):
    moving = verb in MOVING
    size = "wide" if wide or moving or verb in FALL | {"jump", "rise", "sit", "stand"} else "medium"
    shot = dict(
        on=who, size=size, height="chest", world_az=True, az=angle, follow=moving, move="push", amount=0.12
    )
    cuts = [dict(shot, at=0)]
    if impact:
        cuts[0].update(height="high", amount=0.05, kick=impact)
        if impact > 1.25:
            cuts = [dict(shot, at=0, size="medium"), dict(cuts[0], at=impact - 0.44)]
        if other and duration - impact > 1.35:
            cuts.append(dict(on=other, size="medium", az=0, world_az=True, at=impact + 0.55))
    elif verb in {"surprise", "reveal"}:
        cuts[0]["punch"] = cue + 0.16
    elif verb in {"talk", "confront"} and other and duration > 1.9:
        cuts.insert(0, dict(on=[who, other], at=0, size="group", az=0, world_az=True))
        cuts[1].update(at=duration * 0.42, size="medium" if wide else "close")
    result = []
    for j, sh in enumerate(cuts):
        length = (cuts[j + 1]["at"] if j + 1 < len(cuts) else duration) - sh["at"]
        count = math.ceil(length / 3)
        for m in range(count):
            part = dict(sh, at=sh["at"] + length * m / count)
            if m:
                part.update(amount=0.19, height="high" if part.get("height") == "chest" else "chest")
            for fx in ("kick", "punch"):
                if fx in part and not part["at"] <= part[fx] < part["at"] + length / count:
                    del part[fx]
            result.append(part)
    return result


def cue_time(verb, words, b, start, duration):
    stems = {
        "jump": "jump",
        "wave": "wav",
        "sit": "sit",
        "stand": "st",
        "rise": "ris",
        "surprise": "gasp",
        "confront": "point",
        "reveal": "reveal",
    }
    stem = stems.get(verb)
    if stem:
        for j, w in enumerate(words):
            if w.startswith(stem) or (verb == "sit" and w == "sat"):
                reserve = {"jump": 1.1, "wave": 1.0}.get(verb, 0.58)
                return max(0.08, min(duration - reserve, b["_wt"][j] - start / FPS))
    return 0.08


def direct(lines, board, moves, tm=None, *, check_hook=False):
    narration(dict(lines=lines))
    storyboard(board, len(lines))
    actions(moves, board)
    lines = [" ".join(s.split()) for s in lines]
    timing(lines, tm)
    plan = dict(
        cast=board["cast"], beats=[dict(text=s, set=b["set"], life=[0, 0]) for s, b in zip(lines, board["beats"])]
    )
    candidate = engine.Plan.from_data(plan, tm)
    reports = []
    previous = None
    states_yaw = {}
    for i, (b, frame, a) in enumerate(zip(candidate.p["beats"], board["beats"], moves["actions"])):
        who, target, verb = frame["focus"], a["target"], a["verb"]
        location = frame["set"]
        start, end = engine.frames_of(b["_t0"], b["_t1"])
        duration = (end - start) / FPS

        def ensure(condition, reason):
            require(condition, f"beat {i + 1} ({who}): {reason}")

        ensure(duration >= 0.65, "line too short for animation")
        if location != previous or i == 1:  # opening cutaway illustrates the rule
            pos = spawn(list(board["cast"]), location)
            states = {}
            absent = set()
            # Keep future entrants off stage.
            for j in range(i, len(lines)):
                if board["beats"][j]["set"] != location or (i == 0 and j > 0):
                    break
                if moves["actions"][j]["verb"] == "enter":
                    n = board["beats"][j]["focus"]
                    if not any(
                        n in (board["beats"][k]["focus"], moves["actions"][k]["target"]) for k in range(i, j)
                    ):
                        absent.add(n)
        previous = location
        if verb == "enter":
            absent.discard(who)
        ensure(who not in absent and target not in absent, "actor has exited or hasn't entered")
        state = states.get(who)
        if state == "fallen":
            ensure(verb in {"rise", "talk", "laugh"}, "submit rise for this beat before another physical action")
        elif state == "seated":
            ensure(verb in {"talk", "laugh", "stand"}, "seated actor needs stand")
        else:
            ensure(verb not in {"rise", "stand"}, "already standing")
        active = {n: p for n, p in pos.items() if n not in absent}
        other = target or next((n for n in active if n != who and n not in states), None)

        def facing(n):
            partner = other if n == who else who
            if not partner:
                return 0
            return -32 if active[n][0] < active[partner][0] else 32

        place = {n: p + [states_yaw[n] if n in states else facing(n)] for n, p in active.items()}
        b.update(place=place, initial=dict(states), do=[])

        def add(v, t=0.08, n=who, **kw):
            if v == "wave" and duration - t < 1.0:
                kw["cycles"] = 1
            b["do"].append(dict(who=n, do=v, at=t, **kw))

        impact = None
        words = [engine._norm(w) for w in b["text"].split()]
        cue = cue_time(verb, words, b, start, duration)
        wave_jump = verb == "jump" and bool({"wave", "waved", "waves", "waving"} & set(words))
        if wave_jump:
            ensure(other and other not in states, "a wave needs a second standing actor")
            add("wave", 0.04, other)
            cue = min(0.48, max(0.28, duration - 1.1))
        elif i == 0 and verb in {"jump", "sit", "wave", "surprise"}:
            cue = 0.08
        if verb in FALL:
            idx = next(
                (j for j, w in enumerate(words) if w in ("fell", "fall", "falls", "falling")), len(words) - 1
            )
            # The hook is a cutaway. Leave room for the nod AND land within the first second.
            latest = duration - 0.38
            with_speech = verb == "say_fall" and latest >= 0.57
            if i == 0:
                impact = min(latest, 0.72 if with_speech else 0.36)
            else:
                impact = min(latest, max(0.57 if with_speech else 0.27, b["_wt"][idx] - start / FPS))
            if with_speech:
                add("nod")
                add("face", face="smug")
            add("fall", impact, direction=-1, face="shock")
            states[who] = "fallen"
            for j, n in enumerate(active):
                t = impact + 0.12 + 0.06 * j
                if n not in states and t + 0.28 < duration:
                    add("shock", t, n)
        elif verb in MOVING:
            dest = destination(who, target, active, location, verb)
            add("run" if verb == "run" else "walk", 0, to=dest, stop=True)
            pos[who] = dest
            if verb == "exit":
                absent.add(who)
        elif verb in ("sit", "stand", "rise"):
            add("get_up" if verb == "rise" else verb, cue)
            if verb == "sit":
                states[who] = "seated"
            else:
                del states[who]
        elif verb in {"talk", "laugh"}:
            speech = 0.08
            if state == "fallen":
                ensure(duration >= 1.0, "use rise alone on this short beat")
                add("get_up")
                del states[who]
                speech = 0.58
            add("nod", speech)
            laughing = verb == "laugh" or bool(set(words) & {"laugh", "laughing", "laughed"})
            add("face", speech, face="joy" if laughing else "talk")
            if laughing and speech + 0.75 < duration:
                add("nod", speech + 0.4)
            add("face", duration - 0.16, face="neutral")
            if not state:
                add("pose", pose="shrug" if "?" in b["text"] else "hips")
            if other and other not in states:
                add("nod", duration * 0.5, other)
        elif verb == "confront":
            add("point", cue, xy=active[target], face="angry")
        elif verb == "reveal":
            add("pose", cue, pose="both_arms_up", face="joy")
            if other and other not in states:
                add("shock", cue + 0.18, other)
        else:
            add("shock" if verb == "surprise" else verb, cue)
        if {"homework", "notebook"} & set(words):
            add("hold", item="homework")
        states_yaw = {n: place[n][2] for n in states}
        missing, _, warnings = picture_check.check_beat(b)
        if missing:
            raise SceneError(
                f"beat {i + 1} {who}: missing visual evidence {missing}",
                dict(missing=missing, visibility=[], intersections=[]),
            )
        if other in states:
            other = None
        angles = [0, -22, 22, -40, 40]
        if verb in MOVING:
            angles = [(-1 if dest[0] > place[who][0] else 1) * v for v in (36, 52, 25, 0)]
        for j, angle in enumerate(angles):
            b["shots"] = shots(verb, who, other, duration, impact, angle, j > 0, cue)
            if wave_jump:
                b["shots"][0].update(on=[who, other], size="group")
            if state == "fallen" and verb in {"talk", "laugh"}:
                b["shots"] = shots("rise", who, None, duration, None, angle, True, cue)
            if j and not wave_jump and len(b["shots"]) > 1 and b["shots"][0]["size"] == "group":
                b["shots"][0]["on"] = who
                b["shots"][0]["size"] = "wide"
            scene = engine.build_beat(candidate, i)
            report = inspect(scene)
            if report["intersections"] or report["outside"] or not report["visibility"]:
                break
        if any(report.values()):
            raise SceneError(f"beat {i + 1} {verb} unsafe {report}", report)
        if i == 0 and check_hook:
            ok, detail = shot_check.hook_action(scene)
            ensure(ok, f"HOOK: {detail}. Patch action 1 only. Use fall for a fall rule, "
                       "or choose a visible jump, walk or run that illustrates the premise.")
        actor = next(x for x in scene.actors if x.name == who)
        if verb in MOVING:
            ensure(math.dist(actor.world(duration - 1 / FPS)["loc"][:2], dest) < 0.18, "movement truncated")
        ensure(
            max((t for x in scene.actors for ch in x.ch.values() for t, _, _ in ch.keys), default=0)
            <= duration + 0.01,
            "animation longer than line",
        )
        reports.append(dict(report, missing=missing, warnings=warnings, seconds=duration, camera_attempts=j + 1))
        plan["beats"][i].update({k: v for k, v in b.items() if not k.startswith("_")})
    return plan, reports

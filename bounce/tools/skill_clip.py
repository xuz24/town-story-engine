"""Claude Code supplies JSON via stdin. No inference client is constructed here."""

from pathlib import Path

import director
import local_clip
import local_llm as schema

STEPS = (*schema.STAGES, "build")


def numbered(state):
    return {str(i): line for i, line in enumerate(state["review"]["lines"], 1)}


def pending(state, step):
    return [i for i in numbered(state) if i not in state.get(step, {})]


def next_step(state):
    for step in ("story", "review"):
        if step not in state:
            return step
    for step in ("board", "actions"):
        if pending(state, step):
            return step
    return "build"


def status(state):
    """Return just the next task, including choices available on this installation."""
    step = next_step(state)
    out = dict(next=step, target_seconds=state["target"])
    if step in ("story", "review"):
        out.update(premise=state["premise"], instructions=schema.SCRIPT)
        if state["target"]:
            out["suggested_words"] = round(state["target"] * 2.8)
        if step == "review":
            out["draft"] = state["story"]["lines"]
    elif step in ("board", "actions"):
        ids = pending(state, step)
        lines = numbered(state)
        out.update(missing=ids, cast=state.get("cast"), lines={i: lines[i] for i in ids})
        if step == "board":
            out.update(sets=schema.SETS, avatars=schema.AVATARS)
        else:
            out.update(
                verbs=schema.VERBS,
                focus={i: state["board"][i]["focus"] for i in ids},
                hints={i: schema.suggestions(lines[i]) for i in ids},
            )
    return out


def semantic(state):
    keys = numbered(state)
    board = dict(cast=state["cast"], beats=[state["board"][i] for i in keys])
    return state["review"]["lines"], board, dict(actions=[state["actions"][i] for i in keys])


def update(state, step, data):
    """Validate one submission before saving. Revisions invalidate dependent stages."""
    schema.require(STEPS.index(step) <= STEPS.index(next_step(state)), f"finish {next_step(state)} first")
    if step in ("story", "review"):
        schema.narration(data)
        schema.supported(data["lines"])
        if data != state.get(step):
            for key in ("cast", "board", "actions", "review"):
                state.pop(key, None)
            state[step] = data
        return
    schema.require(isinstance(data, dict), "expected a JSON object")
    if step == "board":
        schema.fields(data, "cast beats" if "cast" in data else "beats")
        cast = data.get("cast", state.get("cast"))
        schema.require(cast is not None, "include cast in the first board submission")
        if cast != state.get("cast"):
            state["cast"] = cast
            state.pop("board", None)
            state.pop("actions", None)
        rows = data["beats"]
    else:
        schema.fields(data, "actions")
        rows = data["actions"]
    lines = numbered(state)
    schema.require(isinstance(rows, dict) and rows, "send a nonempty object keyed by beat number")
    for i, row in rows.items():
        schema.require(i in lines, f"unknown beat {i}, expected 1 through {len(lines)}")
        try:
            if step == "board":
                board = dict(cast=cast, beats=[row])
                schema.storyboard(board, 1)
                schema.supported([lines[i]], board)
                if row != state.get("board", {}).get(i):
                    state.get("actions", {}).pop(i, None)
            else:
                board = dict(cast=state["cast"], beats=[state["board"][i]])
                schema.actions(dict(actions=[row]), board)
        except ValueError as exc:
            reason = str(exc).removeprefix("beat 1 ").removeprefix("line 1 ")
            raise ValueError(f"beat {i}: {reason}") from exc
        state.setdefault(step, {})[i] = row


def run(folder, step, raw, premise, target, cfg, stub):
    d = Path(folder)
    path = d / "generation/skill.json"
    marker = d / "local.json"
    if path.exists():
        state = local_clip.read(path)
        schema.require(premise is None or premise == state["premise"], "use a new clip name for a new premise")
        schema.require(target is None or target == state["target"], "target changed, use a new clip name")
    else:
        schema.require(not d.exists() or not any(d.iterdir()), "use a fresh clip name for Claude Code")
        schema.require(step is None and premise and premise.strip(), "start with stage NAME --text 'premise'")
        schema.require(target is None or 0 < target <= 300, "target must be positive and at most 300 seconds")
        state = dict(premise=premise, target=target)
        path.parent.mkdir(parents=True, exist_ok=True)
        schema.write(marker, dict(ready=False))
        schema.write(path, state)
    if step is None:
        if local_clip.read(marker).get("ready"):
            return dict(next="check", seconds=local_clip.read(d / "timings.json")["duration"])
        return status(state)
    if step != "build":
        update(state, step, schema.decode(raw))
        schema.write(marker, dict(ready=False))
        schema.write(path, state)
        return status(state)

    schema.require(next_step(state) == "build", f"finish {next_step(state)} first")
    schema.write(marker, dict(ready=False))
    inputs = semantic(state)
    try:
        director.direct(*inputs)
        tm = local_clip.voice(d, schema.narration(state["review"]), cfg, target=state["target"])
        plan, report = director.direct(*inputs, tm)
        local_clip.publish(d, stub, plan, report, inputs)
    except Exception as exc:
        schema.write(d / "validation.json", dict(error=str(exc)))
        raise
    return dict(next="check", seconds=tm["duration"])

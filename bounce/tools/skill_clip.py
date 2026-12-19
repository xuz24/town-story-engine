"""Claude Code supplies JSON via stdin. No inference client is constructed here."""

import hashlib
import json
import math
import re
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


def word_budget(state, cfg):
    target = state["target"]
    if not target:
        return None
    # Estimate first. The actual recording and alignment remain authoritative.
    rate = 2.8
    if cfg.get("local_voice") == "kokoro":
        rate = 3.05 * cfg.get("voice", {}).get("speed", 1.1)
    return round(target * rate)


def length_plan(state, cfg):
    """Choose a reachable total and line count, independent of the draft length."""
    budget = word_budget(state, cfg)
    if budget is None:
        return None
    low, high = max(9, math.ceil(budget * 0.83)), min(192, math.floor(budget * 1.2))
    schema.require(low <= high, "duration outside the supported script range, choose a different target")
    goal = min(high, max(low, budget))
    count = min(16, max(3, round(goal / 8.5)))
    return dict(
        suggested_words=goal,
        word_range=[low, high],
        suggested_lines=count,
        words_per_line=[goal // count, math.ceil(goal / count)],
    )


def expansion(lines, plan):
    """Fill a short draft with additional beats. Leave the final payoff in place."""
    count = sum(len(line.split()) for line in lines)
    low, high = plan["word_range"]
    slots = 16 - len(lines)
    if count >= low or count + slots * 12 < low:
        return None
    extra = min(max(3, plan["suggested_words"] - count), slots * 12, high - count)
    n = min(slots, max(1, round(extra / 8.5)))
    if extra < 3 or extra > n * 12:
        return None
    return dict(
        draft_words=count,
        add_lines=n,
        words_per_new_line=[extra // n, math.ceil(extra / n)],
        insert_before=len(lines),
        instruction="Add new events. Send only the new lines with insert_before, or replace the full review.",
    )


def fall_hook(state):
    opening = state["review"]["lines"][0]
    rule = re.split(r"[.!?]", state["premise"], maxsplit=1)[0]
    return bool(
        re.search(r"\b(?:fall|falls|fell|falling)\b", opening, re.I)
        or (re.match(r"^in this (town|world)\b", rule, re.I) and re.search(r"\bfalls?\b", rule, re.I))
    )


def role(value, cast):
    # Only translate an avatar when it maps uniquely and isn't itself a role.
    if not isinstance(value, str) or value in cast:
        return value
    matches = [k for k, v in cast.items() if v == value]
    return matches[0] if len(matches) == 1 else value


def status(state, cfg):
    """Return just the next task, including choices available on this installation."""
    step = next_step(state)
    out = dict(next=step, target_seconds=state["target"])
    if step in ("story", "review"):
        out.update(premise=state["premise"], instructions=schema.SCRIPT)
        plan = length_plan(state, cfg)
        if plan:
            out.update(plan)
            out["instructions"] = (
                'Use {"lines":[...]} with one spoken English sentence per entry. '
                f"Aim for {plan['suggested_lines']} lines. The draft line count can change. "
                "Use 3-16 lines of 3-12 words each. Add beats instead of stretching sentences. "
                "Show the rule first, then cause, reaction and payoff. Up to three characters. "
                "Use speech, walking, waving, laughter, sitting, falls or jumps. No props except homework. No labels or stage directions."
            )
        if step == "review":
            out["draft"] = state.get("review_draft", state["story"]["lines"])
            if plan:
                addition = expansion(out["draft"], plan)
                if addition:
                    out["expand"] = addition
    elif step in ("board", "actions"):
        ids = pending(state, step)
        lines = numbered(state)
        out.update(missing=ids, cast=state.get("cast"), lines={i: lines[i] for i in ids})
        if step == "board":
            out.update(
                sets=schema.SETS,
                avatars=schema.AVATARS,
                focus_rule="Use the speaking or acting role ID (cast key), never the listener or avatar.",
            )
        else:
            out.update(
                verbs=schema.VERBS,
                targets={i: [k for k in state["cast"] if k != state["board"][i]["focus"]] + [None] for i in ids},
                focus={i: state["board"][i]["focus"] for i in ids},
                hints={i: schema.suggestions(lines[i]) for i in ids},
            )
            if "1" in ids:
                out["hints"]["1"] = (
                    ["fall"]
                    if fall_hook(state)
                    else ["Show the rule with immediate movement. A pose or talk alone cannot open a clip."]
                )
    return out


def semantic(state):
    keys = numbered(state)
    board = dict(cast=state["cast"], beats=[state["board"][i] for i in keys])
    return state["review"]["lines"], board, dict(actions=[state["actions"][i] for i in keys])


def update(state, step, data, cfg):
    """Validate one submission before saving. Revisions invalidate dependent stages."""
    schema.require(STEPS.index(step) <= STEPS.index(next_step(state)), f"finish {next_step(state)} first")
    if step in ("story", "review"):
        plan = length_plan(state, cfg)
        inserting = step == "review" and isinstance(data, dict) and "insert_before" in data
        if inserting:
            schema.fields(data, "insert_before lines")
            schema.require("review" not in state, "Review already accepted. Continue with the next stage.")
            draft = state.get("review_draft", state["story"]["lines"])
            index = data["insert_before"]
            schema.require(type(index) is int and 1 <= index <= len(draft), "choose a draft line number")
            schema.require(isinstance(data["lines"], list) and data["lines"], "provide new lines")
            index -= 1
            if draft[index : index + len(data["lines"])] == data["lines"]:
                return
            schema.require(
                len(draft) + len(data["lines"]) <= 16,
                f"Only {16 - len(draft)} more lines fit. Send a full review to restructure.",
            )
            data = dict(lines=draft[:index] + data["lines"] + draft[index:])
        try:
            text = schema.narration(data)
        except ValueError as exc:
            if plan and "words per line" in str(exc):
                raise ValueError(
                    f"{exc}. Aim for {plan['suggested_lines']} lines. The line count can change."
                ) from exc
            raise
        schema.supported(data["lines"])
        if step == "review" and plan:
            count = len(text.split())
            low, high = plan["word_range"]
            if count < low and inserting and "review" not in state and expansion(data["lines"], plan):
                state["review_draft"] = data["lines"]
                return
            if not low <= count <= high:
                hint = (
                    f"{count} words for {state['target']:g}s. Use {low}-{high} words. "
                    f"Change the line count to about {plan['suggested_lines']}. "
                    "Keep each line at 3-12 words."
                )
                draft = state.get("review_draft", state["story"]["lines"])
                addition = expansion(draft, plan)
                if count < low and addition and "review" not in state:
                    hint += (
                        f" Or add {addition['add_lines']} new lines to the saved draft using "
                        f'{{"insert_before":{len(draft)},"lines":[...]}}.'
                    )
                raise ValueError(hint)
        if step == "review" or data != state.get(step):
            state.pop("review_draft", None)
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
                schema.fields(row, "set focus")
                schema.require(isinstance(cast, dict), "cast must map roles to avatars")
                row["focus"] = role(row["focus"], cast)
                # A direct attribution like "Leo told Sarah" names the speaker first.
                speaker = re.match(r"^([a-z0-9]+) (?:told|asked|said|says|asks|tells)\b", lines[i], re.I)
                if speaker and speaker[1].lower() in cast and row["focus"] in list(cast):
                    row["focus"] = speaker[1].lower()
                board = dict(cast=cast, beats=[row])
                schema.storyboard(board, 1)
                schema.supported([lines[i]], board)
                if row != state.get("board", {}).get(i):
                    state.get("actions", {}).pop(i, None)
            else:
                board = dict(cast=state["cast"], beats=[state["board"][i]])
                schema.fields(row, "verb target")
                focus = state["board"][i]["focus"]
                row["target"] = role(row["target"], state["cast"])
                if row["target"] == focus and row["verb"] == "talk" and len(state["cast"]) == 2:
                    row["target"] = next(k for k in state["cast"] if k != focus)
                if row["target"] is not None and (
                    row["target"] == focus or row["target"] not in list(state["cast"])
                ):
                    others = [k for k in state["cast"] if k != focus]
                    raise ValueError(
                        f"focus is {focus}. Pick a different role from {others} or correct board focus."
                    )
                schema.actions(dict(actions=[row]), board)
        except ValueError as exc:
            reason = str(exc).removeprefix("beat 1 ").removeprefix("line 1 ")
            raise ValueError(f"beat {i}: {reason}") from exc
        state.setdefault(step, {})[i] = row


def run(folder, step, raw, premise, target, cfg, stub):
    """Keep repeated failures bounded across separate Claude Code tool invocations."""
    work = Path(folder) / "generation"
    path = work / "skill.json"
    if not step or not path.exists():
        return _run(folder, step, raw, premise, target, cfg, stub)
    log = work / "corrections.json"
    history = local_clip.read(log) if log.exists() else {}
    # Old script failures predate the new review format and laugh support.
    history_key = step + "-v2" if step in ("story", "review") else step
    previous = history.get(history_key, [])
    # A failed validation is deterministic for unchanged inputs. Do not run it again.
    payload = raw
    if raw:
        try:
            payload = schema.decode(raw)
        except ValueError:
            pass

    def signature():
        inputs = [local_clip.read(path), payload, cfg.get("local_voice"), cfg.get("voice")]

        return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()

    current = signature()
    failed = next((item for item in previous if item["signature"] == current), None)
    if failed:
        raise ValueError(
            f"STOP. Unchanged {step} already failed. Report this error and end the turn: " + failed["error"]
        )
    try:
        result = _run(folder, step, raw, premise, target, cfg, stub)
    except ValueError as exc:
        history[history_key] = previous[-2:] + [dict(signature=signature(), error=str(exc))]
        schema.write(log, history)
        if len(history[history_key]) >= 3:
            raise ValueError(
                f"STOP. {step} failed after two corrections. Report this error and end the turn: {exc}"
            ) from exc
        raise
    if previous and "message" not in result:
        history.pop(history_key)
        schema.write(log, history)
    return result


def _run(folder, step, raw, premise, target, cfg, stub):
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
        length_plan(state, cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        schema.write(marker, dict(ready=False))
        schema.write(path, state)
    if step is None:
        if local_clip.read(marker).get("ready"):
            return dict(next="check", seconds=local_clip.read(d / "timings.json")["duration"])
        return status(state, cfg)
    if step != "build":
        data = schema.decode(raw)
        update(state, step, data, cfg)
        if state == local_clip.read(path):
            info = _run(folder, None, None, None, None, cfg, stub)
            return dict(info, message="Already accepted. Do not resubmit. Continue with next.")
        schema.write(marker, dict(ready=False))
        schema.write(path, state)
        return status(state, cfg)

    schema.require(next_step(state) == "build", f"finish {next_step(state)} first")
    schema.write(marker, dict(ready=False))
    inputs = semantic(state)
    repairs = []
    try:
        first = inputs[2]["actions"][0]
        if fall_hook(state) and first["verb"] in {"talk", "reveal", "surprise"}:
            first["verb"] = "fall"
            schema.write(path, state)
            repairs.append("Beat 1 now shows the premise with fall.")
        director.direct(*inputs, check_hook=True)
        tm = local_clip.voice(d, schema.narration(state["review"]), cfg, target=state["target"])
        plan, report = director.direct(*inputs, tm, check_hook=True)
        local_clip.publish(d, stub, plan, report, inputs)
    except Exception as exc:
        schema.write(d / "validation.json", dict(error=str(exc)))
        raise
    return dict(next="check", seconds=tm["duration"], repairs=repairs)

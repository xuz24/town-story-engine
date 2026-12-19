# Manual staging for exact scripts and custom clips

For a new script, preserve every word. Use a fresh name. For an existing manual clip, keep its files and skip completed steps. Never apply this procedure inside a folder with `local.json`.

## Start a new clip

```
python3 make_video.py new <name> --text "<the whole script>"
python3 make_video.py cast
```

That makes `bounce/clips/<name>/` with `script.txt` and a starter `plan.json` (one beat per sentence).
Look at `assets/cast_lineup.jpg` to choose who plays whom. Ask the user only if they care ("Want to pick the
characters, or should I?"). Need someone who doesn't exist (a coach, a robot kid)? Use the `new-character` skill.

## Write plan.json

For the first manual video in a session, consult these files.
1. `bounce/STORY_PIPELINE.md` (all rules: hooks, sets, props, verbs, checks): the whole file.
2. The docstring at the top of `bounce/tools/plan_story.py` (the plan.json format and every verb).
3. `examples/demo/plan.json` (a small working example).

Fill in every beat using the following rules.
- `"cast"`: role -> character name (`{"leo": "red", "mia": "mia"}`).
- Each beat: `"set"` (the place the line names: school_front, school_hall, cafeteria, bedroom, driveway, park,
  playground, dining_room, doctor_office, north_pole, baseplate, ...), `"place"` (where everyone stands:
  `[x, y, yaw]`, yaw 0 faces the camera), `"do"` (actions on words: `"at": "w3"` = the 4th word of that beat).
- **Beat 1 is the hook:** the rule happening with big motion from the first frame (run, fall, crash, crowd...).
- Every object, place and action a line names must be on screen (props, `hold`, verbs). See STORY_PIPELINE.
- Shots are automatic. Add `"shots"` only to fix a problem. Sizes are `wide`, `medium`, `close`, `xclose`.
- Busy places get extras automatically; `"life": [walkers, groups]` changes it (`[0, 0]` = nobody).
- If no set fits a place in the script, you can build one (STORY_PIPELINE "Making and keeping new sets"), or pick
  the closest set. Tell the user which.

## Voice

Use an existing user recording at `bounce/clips/<name>/audio/vo_raw.mp3` when provided. Preserve it. For offline narration on a Mac without a recording, first generate the raw audio with the installed system voice if it suits the request.

```sh
say -f bounce/clips/<name>/script.txt -o bounce/clips/<name>/audio/vo_raw.aiff
```

Verify there is exactly one matching, playable `audio/vo_raw.*` for the current script before offline alignment. Without a raw file the manual voice command can contact online providers, even when Kokoro is selected. Never use `--redo` on a recording or for offline work.

```sh
python3 make_video.py voice <name> --target <seconds>
```

Use the requested duration in seconds, or omit `--target` for the default. For online narration with a changed script, use `--redo` only to replace previously generated speech.

## Check and fix

```
python3 make_video.py check <name>
```

Fix **every** problem it lists in plan.json, then run it again. What the tags mean and how to fix each is in
STORY_PIPELINE section 5 (PICTURE, BACK, BLOCK, INSIDE, EDGE, TINY, CLIP, HOOK). Typical fixes: turn people to face
the camera, move them apart, give a shot a different `az` or size, fewer extras (`life`).

Return to the main skill for preview, visual review and delivery.

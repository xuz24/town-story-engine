# Local shorts on a 24 GB Mac mini

Run from the project root on the machine with the models, Python dependencies, FFmpeg and Blender. Use the Python environment that runs the existing engine. Run `python3 setup_check.py` to inspect the installation. The legacy setup check includes Edge TTS, which local generation does not use.

## Claude Code workflow

Use the `make-town-video` skill with the model already running in Claude Code. Python needs no chat client configuration or key for this path. Start a fresh project with `python3 make_video.py stage sample --text "Your premise" --target 30`. Omit the target for natural speech duration. Run `python3 make_video.py stage sample` to see the next task and supported choices.

Submit each JSON object on stdin to `python3 make_video.py stage sample STEP`. See the [skill](.claude/skills/make-town-video/SKILL.md) for examples. Story and review each use a lines array. Board and actions use objects keyed by one-based line numbers, so you can submit a partial batch or patch one beat. Python stores validated submissions in `generation/skill.json`. Send corrections through the command. Start a new name for a different premise or target.

Timed scripts get a suggested line count and word range based on the current voice. For example, 30 seconds at Kokoro speed 1.1 suggests 12 lines of 8–9 words and accepts 84–121 words across 3–16 lines. A full review can change the draft length. If a short draft has room, `expand` suggests extra lines before the ending. Send only new sentences to review using the current one-based index, for example `{"insert_before":7,"lines":["Mia asked Ben if he was telling the truth."]}`. Partial additions are saved. Follow the returned `next` and updated index after each batch. A full review replaces these additions. Changing the story clears them.

Run `python3 make_video.py stage sample build` when all IDs are filled. It checks the animation before voice synthesis and again after alignment. A requested target permits a tempo factor of 0.8–1.25 with a short silence at the end. A larger adjustment requires revising the script. Use `check`, `draft` and `final` as usual.

A timed review gets an early word-count check using an estimated speaking rate. The actual audio determines final timing. For a fall rule, choose `fall` for the opening demonstration. The director checks motion before TTS and again after alignment. It corrects a static opening on a fall rule, leaves room for speech on `say_fall` and can get a fallen speaker up before dialogue.

Python remembers the last three failed validations per step in `generation/corrections.json`. Repeated failed inputs are rejected before more work. An unchanged failure or three failed attempts signals `STOP` to Claude Code. A corrected submission can resume the clip. The skill cannot interrupt a model that keeps generating text without calling a tool.

## Optional direct oMLX client and benchmarks

The following configuration applies to `make_video.py local` and the benchmark suite. It is independent of the Claude Code skill.

Use the exact ID advertised by the running server. A local name such as “Gemma 4 12B” may differ from the ID. Start with one model loaded and one Blender worker. Inference calls run serially. The engine does not unload models from the server.

```sh
curl http://127.0.0.1:8000/v1/models
```

Merge the following keys into `settings.json` beside `make_video.py`. Adjust the port and replace the model placeholder. Existing settings still take precedence over defaults, including an older value of three for `render_jobs`.

```json
{
  "render_jobs": 1,
  "local_voice": "say",
  "llm": {
    "base_url": "http://127.0.0.1:8000/v1",
    "model": "EXACT_SERVER_ID",
    "temperature": 0.25,
    "max_tokens": 1200,
    "timeout": 180,
    "retries": 2,
    "extra": {},
    "stages": {}
  }
}
```

```sh
python3 make_video.py local lies --text "In this town, every time you tell a lie, you fall over. A teacher asks Jake whether he finished his homework. Jake says yes and immediately falls. The teacher says she never lies, then falls over too." --draft
python3 make_video.py check lies
python3 make_video.py final lies --jobs 1
```

The draft is 180×320 at one sample. Omit `--draft` to stop after narration, alignment and validation. Use `draft`, `preview` (540×960) or `final` (1080×1920) on a prepared clip. Each render replaces `bounce/clips/lies/out.mp4`. Use `--final` on the local command for a single invocation. Check voice, music, captions and the punchline before publishing.

On macOS the local command uses the default installed `say` voice. For cached Kokoro, install the optional `kokoro-onnx` package, prepare the two model files using the existing Kokoro setup and set `local_voice` to `kokoro`. It uses `voice.kokoro_voice` and `voice.speed`. Local generation stops if the selected offline voice is unavailable. The original `voice` command still has online fallbacks.

## Model options and retries

- The endpoint receives non-streaming POSTs at `base_url/chat/completions`. Set the optional bearer token through the environment variable `TOWN_API_KEY`. Keep secrets out of request options. Prompts, raw content and sampling options are logged locally.
- `--model` overrides the configured ID for one invocation. Repeat it when resuming if the configured model differs. Switch settings to match the active model. `llm.extra` passes additional request fields through. For servers that accept them, examples include `{"chat_template_kwargs":{"enable_thinking":false}}` and `{"response_format":{"type":"json_object"}}`. These options depend on the model template and server. Start with empty extras. A separate reasoning field is ignored.
- `llm.stages` can override request fields by stage, for example `{"story":{"temperature":0.6},"actions":{"temperature":0.1,"max_tokens":800}}`. Timeout is in seconds per request. Two retries means up to three calls per stage. The retry includes the original task, supported choices and a short error. A complete JSON fence is unwrapped. Extra prose, duplicate keys, hidden planning tags and unsupported references fail validation.
- Resume with `python3 make_video.py local lies`. Force one stage with `python3 make_video.py local lies --rerun actions`. Choices are `story`, `review`, `board`, `actions`. A changed prompt, input, endpoint or sampling configuration invalidates that stage. Unchanged results can reuse downstream caches. Voice reuse also checks the script, voice configuration and output hashes. Use a new name for a separate take.
- Look under `bounce/clips/lies/generation/` for the premise, validated stage JSON, `attempts.jsonl`, run statistics and voice intermediates. `validation.json` records the final checks. `local.json` holds semantic inputs and fingerprints. A failed run leaves the clip marked unfinished. Rerun the local command to recover. Keep hand-authored clips in separate directories.

## Design and audit

The previous writing and staging instructions live in `.claude/skills/` and `bounce/STORY_PIPELINE.md`. The original CLI starts a skeleton. An assistant or author supplies the script and sets, avatars, marks, yaw, word cues, verbs, camera and continuity. There was no local LLM client. `plan_story` reconstructs each beat independently. Its permissive timing search and clamped cues can hide mismatches. Automatic coverage can select the first actor instead of the speaker. The original obstruction fallback samples only two times and `check` is advisory. Previews used four workers regardless of settings.

The new path keeps `plan_story`, the R6 moves, camera rigs, asset catalogues, picture vocabulary, voice alignment, renderer and mixer. The model receives a small vocabulary at each decision. No conversation history is required.

| Stage | Validated result |
| --- | --- |
| story, review | Each returns one object with `lines`, 3–16 English lines of 3–12 words each. Only reviewed narration reaches TTS. |
| board | `cast` maps 1–3 lowercase role IDs to distinct available avatars. Each entry of `beats` supplies `set` and `focus` for the corresponding line. |
| actions | Each entry of `actions` supplies `verb` and `target` (another role or null). The prompt repeats the roles, each focus and suggested actions for recognized words. |
| director | Python plans movement, shots and transitions. A preliminary build uses estimated timing. The final build uses actual word times rounded to the 24 fps timeline. |

For example, a beat with `{"set":"school_hall","focus":"jake"}` and action `{"verb":"say_fall","target":"mrs"}` puts the speaker on camera, cues a nod, lands the fall near the spoken word and lets standing witnesses react. The director can cut to a reaction when there is time.

Supported verbs are `talk laugh confront approach walk run enter exit fall say_fall rise sit stand surprise reveal wave jump`. Approach and confront require a target. Sitting uses the floor. Enter and exit are short walks with presence changes across cuts. The first line is a separate rule illustration. Later beats in the same set retain marks and seated or fallen states. Set changes reset staging. Named witnesses provide background reactions. Random crowds are disabled.

The director uses clear acting rectangles, segment clearance, posed body bounds, known furniture surfaces and frame-by-frame subject checks. It tries alternate camera angles before rejecting a shot. The render entry point checks local clip fingerprints and rebuilds the timed plan before Blender. Legacy hand-authored plans retain their existing workflow.

## Paired evaluation

```sh
python3 -m unittest discover -s tests -v
python3 bounce/tools/benchmark.py gemma_trial --model "GEMMA_SERVER_ID" --case 1 --preview
python3 bounce/tools/benchmark.py gemma_suite --model "GEMMA_SERVER_ID" --preview
python3 bounce/tools/benchmark.py qwen_suite --model "QWEN_SERVER_ID" --preview
```

Use fresh run names. The cases progress from Jake and the teacher to a reciprocal jump gag and a three-person story with seating, recovery and a location change. Each pair uses identical premises, model options, retry limits and renderer settings. Per-stage overrides are disabled for comparison. The direct baseline is a one-call adapter for a bounded subset of the original low-level plan format with the original automatic camera. It approximates the authoring task. It cannot reproduce a historical Claude conversation. Both arms disable random extras and gate previews on validation.

Inspect `bounce/clips/<run>/results.json`, `config.json` and each case directory. Failed cases are recorded and the suite exits nonzero after trying both arms. Each successful preview includes the video, frame sheets and segment bakes. Omit `--preview` to skip rendering. Model time excludes validation and voice. Generation time includes them. Render time includes post-production. Missing token usage is null. Unsupported actions count rejected attempts. Schema and complete validation are reported separately per stage. Intersections count overlapping pairs per beat. Camera errors report the first failing frame per beat. Missing visuals count vocabulary mismatches. Rejected candidates are recorded in attempt logs. Review story fidelity, speaker identity, timing and comedy manually alongside these proxies.

## Limits

The local vocabulary is deliberately narrower than hand-authored plans. It covers six sets and a small selection of bundled avatars. There is one primary action per line. Planning uses straight segments and bounding boxes, without Blender mesh ray casts or full navigation. Accessories, partial occlusion, inferred acting intent and spoken-word alignment errors can escape checks. The narration filter cannot detect every natural-language aside. Very short lines or conflicting cues may require a rewritten premise or review pass. Server throughput, memory use, reasoning options and output quality need measurement on the target Mini.

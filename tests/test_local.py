import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bounce/tools"))
import benchmark
import director
import local_clip
import local_llm as llm

import settings

LINES = [
    "In this town, every time you tell a lie, you fall over.",
    "A teacher asks Jake whether he finished his homework.",
    "Jake says yes and immediately falls.",
    "The teacher says she never lies, then falls over too.",
]


def example():
    board = dict(
        cast={"jake": "red", "mrs": "teacher"},
        beats=[dict(set="school_hall", focus=w) for w in ("jake", "mrs", "jake", "mrs")],
    )
    moves = dict(
        actions=[
            dict(verb=v, target=t)
            for v, t in zip(["fall", "talk", "say_fall", "say_fall"], [None, "jake", "mrs", None])
        ]
    )
    return LINES, board, moves


class Model(unittest.TestCase):
    def test_strict(self):
        for raw in ("{} text", '{"x":1,"x":2}', '{"x":NaN}', "<think>hi</think>{}"):
            with self.assertRaises(ValueError):
                llm.decode(raw)
        for bad in ("# a heading", "Narrator: Hi there", "Scene 1 takes place", 123, "[falls over now]"):
            with self.assertRaises(ValueError):
                llm.narration(dict(lines=[bad] + LINES))
        for obj in ({"cast": {}, "beats": []}, {"cast": {"a": "../red"}, "beats": []}, []):
            with self.assertRaises(ValueError):
                llm.storyboard(obj, 4)

    def test_retry_cache(self):
        lines, board, moves = example()
        cfg = dict(model="test", base_url="local", temperature=0.3, max_tokens=900, retries=1, timeout=1)
        responses = iter([dict(lines=lines)] * 2 + [board, {}, moves, moves])

        def send(url, req, timeout):
            return json.dumps(next(responses)), {"total_tokens": 10}

        with tempfile.TemporaryDirectory() as tmp:
            s = llm.Session(tmp, cfg, send=send)
            for rerun in (None, None, "actions"):
                s.rerun = rerun
                self.assertEqual(s.generate("lies", lambda *args: None), example())
            self.assertEqual([e["stage"] for e in s.events], list(llm.STAGES) + ["actions"] * 2)
            s.send = lambda *args: ("oops", None)
            with self.assertRaisesRegex(ValueError, "actions failed"):
                s.generate("lies", lambda *args: None)


def timings(lines):
    words = " ".join(lines).split()
    return dict(
        words=words,
        times=[[i * 0.32, (i + 1) * 0.32] for i in range(len(words))],
        duration=len(words) * 0.32 + 0.35,
    )


class Director(unittest.TestCase):
    def test_timed_render_and_continuity(self):
        data = example()
        tm = timings(LINES)
        plan, reports = director.direct(*data, tm)
        self.assertTrue(all(not r["visibility"] and not r["intersections"] for r in reports))
        self.assertEqual(plan["beats"][3]["initial"], {"jake": "fallen"})
        p = director.engine.Plan.from_data(plan, tm)
        before, after = [director.engine.build_beat(p, i).bake(24)["frames"] for i in (2, 3)]
        self.assertLess(
            director.math.dist(before[-1]["actors"]["jake"]["loc"], after[0]["actors"]["jake"]["loc"]), 0.1
        )
        self.assertEqual(
            sum(len(director.engine.build_beat(p, i).bake(24)["frames"]) for i in range(4)),
            round(tm["duration"] * 24),
        )
        tm["times"][3] = [0, 1]
        with self.assertRaisesRegex(ValueError, "interval"):
            director.direct(*data, tm)

    def test_templates(self):
        for verb in llm.VERBS:
            with self.subTest(verb=verb):
                _, board, moves = example()
                board["beats"][1]["focus"] = "jake"
                moves["actions"][1:] = [
                    dict(verb={"stand": "sit", "rise": "fall"}.get(verb, "talk"), target=None),
                    dict(verb=verb, target="mrs"),
                    dict(verb="talk", target=None),
                ]
                plan, _ = director.direct(["This is how it happens."] * 4, board, moves)
                if verb == "exit":
                    self.assertNotIn("jake", plan["beats"][3]["place"])
                if verb == "approach":
                    self.assertEqual(plan["beats"][2]["do"][0]["to"], plan["beats"][3]["place"]["jake"][:2])

    def test_invalid(self):
        lines, b, m = example()
        for bad in ("dance", None, {}, ["talk"]):
            m["actions"][2]["verb"] = bad
            with self.assertRaisesRegex(ValueError, "unsupported action"):
                director.direct(lines, b, m)
        m["actions"][2]["verb"] = "talk"
        with self.assertRaisesRegex(ValueError, "visual evidence"):
            director.direct(lines, b, m)
        with self.assertRaises(ValueError):
            llm.supported(["At the park he spoke."], b)
        for field in ("focus", "set"):
            _, b, m = example()
            b["beats"][1][field] = "made_up"
            with self.assertRaises(ValueError):
                director.direct(lines, b, m)

    def test_progression(self):
        cases = [
            (
                [
                    "Here a wave makes people jump.",
                    "Mia walked toward Kai.",
                    "Mia waved at Kai.",
                    "Kai jumped in surprise.",
                    "Kai waved right back.",
                    "Now Mia jumped too.",
                ],
                ["mia", "kai"],
                [0, 0, 0, 1, 1, 0],
                ["jump", "approach", "wave", "jump", "wave", "jump"],
                0,
            ),
            (
                [
                    "Bragging makes you sit.",
                    "Jake bragged and sat.",
                    "Mia gasped in surprise.",
                    "Jake stood back up.",
                    "The principal approached Jake.",
                    "She bragged and sat.",
                    "Mia gasped once more.",
                ],
                ["red", "mia", "principal"],
                [0, 0, 1, 0, 2, 2, 1],
                ["sit", "sit", "surprise", "stand", "approach", "sit", "surprise"],
                4,
            ),
        ]
        for lines, names, focus, verbs, change in cases:
            b = dict(
                cast={n: n for n in names},
                beats=[
                    dict(set="park" if j >= change else "school_hall", focus=names[k]) for j, k in enumerate(focus)
                ],
            )
            m = dict(
                actions=[
                    dict(verb=v, target=names[1 if k == 0 else 0] if v == "approach" else None)
                    for k, v in zip(focus, verbs)
                ]
            )
            director.direct(lines, b, m, timings(lines))


class Integration(unittest.TestCase):
    def test_publish_and_render_guard(self):
        lines, b, m = example()
        cfg = settings.load()
        cfg["llm"].update(model="fake", retries=1)
        replies = iter([dict(lines=lines)] * 2 + [b, dict(actions=[dict(verb="dance", target=None)] * 4), m])

        def send(url, body, timeout):
            return json.dumps(next(replies)), dict(total_tokens=20)

        def voice(d, text, cfg):
            self.assertEqual(text, " ".join(lines))
            (d / "audio").mkdir(exist_ok=True)
            (d / "audio/vo.wav").write_bytes(b"mock")
            llm.write(d / "timings.json", timings(lines))
            return timings(lines)

        with tempfile.TemporaryDirectory() as tmp, patch.object(local_clip, "voice", voice):
            d = Path(tmp) / "test"
            session = llm.Session(d / "generation", cfg["llm"], send=send)
            with patch.object(llm, "Session", return_value=session):
                row = benchmark.run(d, "staged", benchmark.CASES[0], cfg, False)
            self.assertTrue(row["ok"], row.get("error"))
            self.assertEqual((row["retries"], row["tokens"], row["unsupported_actions"]), (1, 100, 1))
            local_clip.verify(d)
            (d / "plan.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "stale"):
                local_clip.verify(d)

    def test_baseline(self):
        beat = dict(
            text="Jake looked at us.",
            set="baseplate",
            place=dict(jake=[0, 0, 0]),
            do=[dict(who="jake", do="nod", at="w0")],
        )
        p = dict(cast={"jake": "red"}, beats=[beat] * 3)
        self.assertEqual(len(benchmark.validate_direct(p)), 3)
        p["cast"]["mrs"] = "teacher"
        beat["place"]["mrs"] = [0, 0, 0]
        with self.assertRaises(llm.SceneError):
            benchmark.validate_direct(p)
        beat["do"][0]["at"] = "w25"
        with self.assertRaisesRegex(ValueError, "cue"):
            benchmark.validate_direct(p)

    def test_openai_request(self):
        cfg = dict(
            settings.DEFAULTS["llm"],
            model="local-id",
            extra={"chat_template_kwargs": {"enable_thinking": False}},
            stages={"story": {"temperature": 0.55}},
        )
        result = dict(
            choices=[dict(message=dict(content=json.dumps(dict(lines=LINES)), reasoning_content="private"))]
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(result).encode())) as url,
        ):
            s = llm.Session(tmp, cfg)
            self.assertEqual(s.stage("story", "generate", "input", llm.narration)["lines"], LINES)
            req = url.call_args.args[0]
            self.assertEqual(req.full_url, cfg["base_url"] + "/chat/completions")
            body = json.loads(req.data)
            self.assertEqual(body["model"], "local-id")
            self.assertEqual(body["temperature"], 0.55)
            self.assertFalse(body["chat_template_kwargs"]["enable_thinking"])
            self.assertNotIn("private", (Path(tmp) / "attempts.jsonl").read_text())

    def test_endpoint_access(self):
        cfg = dict(settings.DEFAULTS["llm"], model="kokoro")
        err = urllib.error.HTTPError(cfg["base_url"], 401, "API key required", {}, io.BytesIO())
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict("os.environ", {}, clear=True),
            patch("urllib.request.urlopen", side_effect=err) as url,
        ):
            session = llm.Session(tmp, cfg)
            with self.assertRaisesRegex(ValueError, "voice model"):
                session.stage("story", "generate", "input", llm.narration)
            url.assert_not_called()
            cfg["model"] = "local-chat"
            with self.assertRaisesRegex(llm.EndpointAccessError, "story failed: HTTP 401"):
                session.stage("story", "generate", "input", llm.narration)
            url.assert_called_once()
            self.assertFalse(url.call_args.args[0].has_header("Authorization"))
            self.assertIn("TOWN_API_KEY not sent", (Path(tmp) / "attempts.jsonl").read_text())

    def test_old_demo(self):
        plan = director.engine.Plan.from_data(local_clip.read(llm.ROOT / "examples/demo/plan.json"))
        for i in range(len(plan.segments())):
            scene = director.engine.build_beat(plan, i)
            self.assertTrue(scene.cuts)
            self.assertFalse(scene.collisions())


class SkillStages(unittest.TestCase):
    def setUp(self):
        import skill_clip

        self.runner = skill_clip.run
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name) / "fresh"
        self.state = self.d / "generation/skill.json"
        self.cfg = {"voice": {}}
        self.assertEqual(self.submit(premise="Lies", target=30)["next"], "story")

    def submit(self, step=None, data=None, premise=None, target=None):
        return self.runner(self.d, step, json.dumps(data), premise, target, self.cfg, "stub")

    def test_twelve_beats_resume_and_corrections(self):
        lines = ["Jake told the whole truth this time."] * 12
        script = {"lines": lines}
        self.assertEqual(self.submit("story", script)["draft"], lines)
        self.assertEqual(self.submit("review", script)["missing"], [str(i) for i in range(1, 13)])
        beat = {"set": "park", "focus": "jake"}
        act = {"verb": "talk", "target": None}
        for start in (1, 5, 9):
            info = self.submit(
                "board", {"cast": {"jake": "red"}, "beats": {str(i): beat for i in range(start, start + 4)}}
            )
        self.assertEqual(info["next"], "actions")
        self.submit("actions", {"actions": {str(i): act for i in range(1, 13) if i != 7}})
        self.assertEqual(self.submit()["missing"], ["7"])
        with self.assertRaisesRegex(ValueError, "finish actions"):
            self.submit("build")
        before = self.state.read_bytes()
        with self.assertRaisesRegex(ValueError, "beat 7"):
            self.submit("actions", {"actions": {"2": dict(act, verb="wave"), "7": dict(act, verb="dance")}})
        self.assertEqual(self.state.read_bytes(), before)
        self.assertEqual(self.submit("actions", {"actions": {"7": act}})["next"], "build")
        self.assertEqual(self.submit("board", {"beats": {"4": dict(beat, set="school_hall")}})["missing"], ["4"])
        self.assertEqual(self.submit("review", {"lines": LINES * 2})["next"], "board")
        self.assertNotIn("actions", local_clip.read(self.state))

    def test_no_second_client(self):
        self.d = self.d.parent / "short"
        self.submit(premise="Lies", target=13)
        lines, board, moves = example()

        def indexed(rows):
            return {str(i): r for i, r in enumerate(rows, 1)}

        def offline(d, text, cfg, target):
            self.assertEqual(text, " ".join(lines))
            self.assertEqual(target, 13)
            (d / "audio").mkdir()
            (d / "audio/vo.wav").write_bytes(b"mock")
            times = timings(lines)
            llm.write(d / "timings.json", times)
            return times

        with (
            patch("urllib.request.urlopen", side_effect=AssertionError("network request")),
            patch.object(llm, "Session", side_effect=AssertionError("second client")),
            patch.object(local_clip, "voice", offline),
        ):
            self.submit("story", dict(lines=lines))
            self.submit("review", dict(lines=lines))
            self.submit("board", dict(cast=board["cast"], beats=indexed(board["beats"])))
            self.submit("actions", dict(actions=indexed(moves["actions"])))
            self.assertEqual(self.submit("build")["next"], "check")
            self.assertEqual(self.submit()["next"], "check")
            local_clip.verify(self.d)
            self.submit("actions", {"actions": {"2": {"verb": "wave", "target": None}}})
            with self.assertRaisesRegex(ValueError, "unfinished"):
                local_clip.verify(self.d)

    def test_reject_out_of_order_and_old_clips(self):
        with self.assertRaisesRegex(ValueError, "finish story"):
            self.submit("review", dict(lines=LINES))
        with self.assertRaisesRegex(ValueError, "new clip name"):
            self.submit(premise="different")
        with self.assertRaisesRegex(ValueError, "use stage"):
            local_clip.generate(self.d, "Lies", self.cfg, "stub")
        self.d = self.d.parent / "old"
        self.d.mkdir()
        (self.d / "script.txt").write_text("old")
        with self.assertRaisesRegex(ValueError, "fresh clip"):
            self.submit(premise="Lies")
        self.assertEqual((self.d / "script.txt").read_text(), "old")

    def test_short_review_and_loop(self):
        self.cfg.update(local_voice="kokoro", voice=dict(speed=1.1))
        info = self.submit("story", dict(lines=LINES))
        self.assertEqual(info["suggested_words"], 101)
        with self.assertRaisesRegex(ValueError, "37 words"):
            self.submit("review", dict(lines=LINES))
        with self.assertRaisesRegex(ValueError, "STOP"):
            self.submit("review", dict(lines=LINES))
        with self.assertRaisesRegex(ValueError, "words"):
            self.submit("review", dict(lines=LINES[:3]))
        with self.assertRaisesRegex(ValueError, "STOP"):
            self.submit("review", dict(lines=LINES))
        with self.assertRaisesRegex(ValueError, "after two corrections"):
            self.submit("review", dict(lines=LINES[1:]))
        self.assertEqual(self.submit()["next"], "review")
        self.assertEqual(self.submit("review", dict(lines=LINES * 3))["next"], "board")

    def test_reported_leo_sequence(self):
        self.d = self.d.parent / "leo"
        self.submit(premise="In this town every lie makes you fall.")
        lines = [
            "In this town, every lie makes you fall.",
            "Leo told Sarah he finished his work.",
            "Suddenly, Leo hit the ground with a thud.",
            "Sarah looked at him, shocked.",
            "Leo sighed and admitted he hadn't.",
            "He fell again, landing flat on his face.",
        ]
        self.submit("story", dict(lines=lines))
        self.submit("review", dict(lines=lines))
        board = {
            str(i): dict(set="school_front" if i == 1 else "school_hall", focus=n)
            for i, n in enumerate("ben nora ben nora ben ben".split(), 1)
        }
        info = self.submit("board", dict(cast=dict(leo="ben", sarah="nora"), beats=board))
        self.assertEqual(info["focus"]["2"], "leo")
        self.assertEqual(info["targets"]["2"], ["sarah", None])
        self.assertEqual(info["hints"]["1"], ["fall"])
        moves = {
            str(i): dict(verb=v, target="nora" if i == 2 else None)
            for i, v in enumerate("say_fall talk fall surprise talk say_fall".split(), 1)
        }
        self.submit("actions", dict(actions=moves))
        with (
            patch.object(local_clip, "voice", return_value=timings(lines)),
            patch.object(local_clip, "publish") as publish,
        ):
            self.assertEqual(self.submit("build")["next"], "check")
            plan = publish.call_args.args[2]
            fall = next(a for a in plan["beats"][0]["do"] if a["do"] == "fall")
            self.assertTrue(0.57 <= fall["at"] < 1)
            self.assertIn("get_up", [a["do"] for a in plan["beats"][4]["do"]])
            self.submit("actions", dict(actions={"1": dict(verb="reveal", target=None)}))
            self.assertTrue(self.submit("build")["repairs"])
            self.assertEqual(publish.call_args.args[2]["beats"][0]["do"][0]["do"], "fall")

    def test_hook_preflight_before_voice(self):
        script = dict(lines=["Jake spoke to his best friend today."] * 12)
        self.submit("story", script)
        self.submit("review", script)
        self.submit(
            "board",
            dict(
                cast=dict(jake="red"), beats={str(i): dict(set="school_hall", focus="jake") for i in range(1, 13)}
            ),
        )
        self.submit("actions", dict(actions={str(i): dict(verb="talk", target=None) for i in range(1, 13)}))
        with patch.object(local_clip, "voice") as voice:
            with self.assertRaisesRegex(ValueError, "HOOK"):
                self.submit("build")
            with patch.object(director, "direct") as direct:
                with self.assertRaisesRegex(ValueError, "STOP"):
                    self.submit("build")
                direct.assert_not_called()
            voice.assert_not_called()

    def test_seven_line_review_expands_in_batches(self):
        self.cfg.update(local_voice="kokoro", voice={"speed": 1.1})
        draft = [
            "In this town, every lie makes you fall to the ground.",
            "Mia told Ben she liked his hat.",
            "Ben stood up and said he didn't have a hat.",
            "Ben fell flat on the grass.",
            "Mia's eyes widened in shock.",
            "Ben looked up and sighed.",
            "He admitted he was just joking.",
        ]
        info = self.submit("story", dict(lines=draft))
        self.assertEqual(info["word_range"], [84, 121])
        self.assertEqual((info["suggested_lines"], info["words_per_line"]), (12, [8, 9]))
        self.assertEqual(info["expand"]["draft_words"], 50)
        self.assertEqual(info["expand"]["add_lines"], 6)
        with self.assertRaisesRegex(ValueError, "add 6 new lines"):
            self.submit("review", dict(lines=draft))
        extra = [
            "Mia asked why he was acting so strangely.",
            "Ben laughed and pointed straight at his head.",
            "He said it was a very special disguise.",
            "Mia asked if it made him completely invisible.",
            "Ben whispered that nobody could see him now.",
            "He fell again before she could answer him.",
        ]
        partial = dict(insert_before=7, lines=extra[:3])
        info = self.submit("review", partial)
        self.assertEqual(info["next"], "review")
        self.assertEqual(info["expand"]["insert_before"], 10)
        self.assertEqual(self.submit("review", partial)["draft"], info["draft"])
        self.assertEqual(self.submit()["draft"], draft[:-1] + extra[:3] + draft[-1:])
        with self.assertRaisesRegex(ValueError, "3-12 words"):
            self.submit("review", dict(insert_before=10, lines=["Too short."]))
        self.assertEqual(self.submit()["draft"], info["draft"])
        result = self.submit("review", dict(insert_before=10, lines=extra[3:]))
        self.assertEqual(result["next"], "board")
        self.assertEqual(list(result["lines"].values()), draft[:-1] + extra + draft[-1:])

    def test_feasible_length_guidance(self):
        import skill_clip

        for seconds in range(4, 81):
            plan = skill_clip.length_plan({"target": seconds}, self.cfg)
            n = plan["suggested_lines"]
            lo, hi = plan["words_per_line"]
            self.assertTrue(3 <= n <= 16 and 3 <= lo <= hi <= 12)
            self.assertTrue(lo * n <= plan["suggested_words"] <= hi * n)
        self.submit("story", dict(lines=LINES))
        with self.assertRaisesRegex(ValueError, r"1 \(13 words\).*2 \(14 words\).*10 lines"):
            self.submit("review", dict(lines=["word " * 13, "word " * 14, "This is fine."]))

    def test_laugh_is_visible(self):
        lines, board, moves = example()
        lines = list(lines)
        lines[1] = "The teacher laughed at Jake's answer."
        llm.supported(lines)
        self.assertEqual(llm.suggestions(lines[1]), ["laugh"])
        moves["actions"][1]["verb"] = "laugh"
        plan, _ = director.direct(lines, board, moves)
        scene = director.engine.build_beat(director.engine.Plan.from_data(plan), 1)
        actor = next(a for a in scene.actors if a.name == "mrs")
        self.assertEqual(actor.face_at(0.4), "joy")

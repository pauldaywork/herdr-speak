import array
import base64
import contextlib
import http.server
import io
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import wave
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
# speak.py reads these at import time; keep tests away from real plugin state.
os.environ["HERDR_PLUGIN_STATE_DIR"] = tempfile.mkdtemp()
os.environ["HERDR_PLUGIN_CONFIG_DIR"] = tempfile.mkdtemp()
# Never reach the real herdr (panes, notifications) from a test; tests that need it fake it.
_no_herdr = Path(tempfile.mkdtemp()) / "herdr"
_no_herdr.write_text("#!/bin/sh\nexit 1\n")
_no_herdr.chmod(0o755)
os.environ["HERDR_BIN_PATH"] = str(_no_herdr)
sys.path.insert(0, str(ROOT))

import speak  # noqa: E402

# Settings for the tests of Kokoro's path: captioned speech and word timings.
KOKORO = dict(speak.DEFAULTS, **speak.KOKORO_DEFAULTS)

FAKE_CLAUDE = """#!/bin/sh
printf '%s\\n' "$@" > "$FAKE_ARGS"
cat > /dev/null
echo '{"type":"stream_event","event":{"delta":{"type":"text_delta","text":"Step one. "}}}'
echo '{"type":"stream_event","event":{"delta":{"type":"text_delta","text":"Step two."}}}'
"""


def fake_command(folder, name, body):
    path = Path(folder) / name
    path.write_text(body)
    path.chmod(0o755)
    return path


def fake_server(test, reply):
    """Answer every POST on a local port with reply; return its base URL and the requests, as (path, headers, body)."""
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((self.path, dict(self.headers), body))
            self.send_response(200)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)  # cleanups run last-added first
    return f"http://127.0.0.1:{server.server_address[1]}", requests


class RewriteStreamTest(unittest.TestCase):
    def rewrite(self, **kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            fake_command(tmp, "claude", FAKE_CLAUDE)
            args = Path(tmp) / "args"
            env = {"PATH": f"{tmp}:{os.environ['PATH']}", "FAKE_ARGS": str(args)}
            with mock.patch.dict(os.environ, env):
                out = "".join(speak.rewrite_stream("# Plan", dict(speak.DEFAULTS), **kwargs))
            return out, args.read_text()

    def test_plan_prompt_is_sent_and_text_streams_back(self):
        out, args = self.rewrite(prompt=speak.PLAN_PROMPT, timeout=5)
        self.assertEqual(out, "Step one. Step two.")
        self.assertIn(speak.PLAN_PROMPT.read_text(), args)

    def test_plan_timeout_defaults_to_five_minutes(self):
        self.assertEqual(speak.DEFAULTS["planRewriteTimeout"], 300)


def fake_synthesize(text, config, seed=None):
    yield b"\0" * 4800  # 0.1 s of silence


def fake_captioned(text, config):
    return b"\0" * 4800, []  # 0.1 s of silence, no word timings


# Word timings Kokoro returned for "It costs $5, e.g. about 3.5 times more. Then we stop! Why?"
KOKORO_WORDS = [
    {"word": w, "start_time": t} for w, t in [
        ("It", -0.02), ("costs", 0.11), ("five", 0.48), ("dollars", 0.81), (",", 1.38),
        ("e-g-", 1.48), ("about", 1.8), ("three", 2.05), ("point", 2.28), ("five", 2.56),
        ("times", 2.88), ("more", 3.26), (".", 3.83), ("Then", 4.0), ("we", 4.15),
        ("stop", 4.27), ("!", 4.78), ("Why", 4.92), ("?", 5.58),
    ]
]


class LoadConfigTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.config_dir = Path(tempfile.mkdtemp())
        (self.home / ".pi").mkdir()
        (self.home / ".pi" / "speak.json").write_text(json.dumps({"providers": {"openai-compatible": {
            "baseUrl": "http://127.0.0.1:8880/v1", "model": "kokoro", "voice": "af_heart", "rate": 1.2,
        }}}))

    def load(self, own=None):
        if own is not None:
            (self.config_dir / "config.json").write_text(json.dumps(own))
        with mock.patch.object(speak, "CONFIG_DIR", self.config_dir), \
                mock.patch.object(speak.Path, "home", return_value=self.home):
            return speak.load_config()

    def test_without_config_json_qwen_speaks_with_talk_backs_settings(self):
        config = self.load()
        self.assertEqual(config["engine"], "qwen")
        self.assertEqual((config["baseUrl"], config["model"], config["voice"]),
                         ("http://127.0.0.1:8881/v1", "qwen3-tts", "dylan"))
        self.assertEqual(config["instructions"], speak.WARM_TONE)
        self.assertEqual((config["language"], config["subtalkerTopK"], config["seed"]), ("English", 20, None))
        self.assertEqual(config["parakeetUrl"], "http://127.0.0.1:5092")
        self.assertEqual((config["container"], config["startTimeout"]), ("qwen3-tts", 300))
        self.assertEqual(config["image"],
                         "ghcr.io/serveurpersocom/qwentts.cpp:cuda13-2edb35f87b709a070b2d5379f77e5c52a1daa585")

    def test_the_kokoro_engine_reads_the_pi_voice_settings(self):
        config = self.load({"engine": "kokoro"})
        self.assertEqual((config["baseUrl"], config["model"], config["voice"], config["speed"]),
                         ("http://127.0.0.1:8880/v1", "kokoro", "af_heart", 1.2))
        self.assertEqual((config["container"], config["image"], config["startTimeout"]), ("kokoro-tts", None, 120))

    def test_config_json_overrides_the_defaults_and_pi(self):
        self.assertEqual(self.load({"engine": "kokoro", "voice": "af_sky"})["voice"], "af_sky")
        self.assertEqual(self.load({"voice": "ryan"})["voice"], "ryan")

    def test_a_config_json_that_isnt_an_object_is_ignored(self):
        self.assertEqual(self.load([1, 2])["engine"], "qwen")


class PlayTest(unittest.TestCase):
    def setUp(self):
        self.config = dict(speak.DEFAULTS, player=["sh", "-c", "cat > /dev/null"])

    def play(self, chunks):
        with mock.patch.object(speak, "synthesize", fake_synthesize):
            return speak.play(chunks, self.config)

    def test_spoken_file_keeps_dots_in_the_name(self):
        self.assertEqual(speak.spoken_file(Path("proj/v1.2-plan"), ".opus").name, "v1.2-plan.opus")

    def test_every_chunk_is_spoken(self):
        self.assertTrue(self.play(["First sentence.", "Second sentence."]))

    def test_a_rewrite_that_dies_partway_keeps_what_was_spoken(self):
        def chunks():
            yield "First sentence."
            raise RuntimeError("rewrite died")

        with contextlib.redirect_stderr(io.StringIO()) as note:
            self.assertTrue(self.play(chunks()))
        self.assertIn("stopped partway", note.getvalue())

    def spoken(self, chunks, config):
        calls = []

        def record(text, config, seed=None):
            calls.append((text, seed))
            yield b"\0" * 4800

        with mock.patch.object(speak, "synthesize", record):
            speak.play(chunks, config)
        return calls

    def test_every_chunk_shares_one_seed(self):
        [(_, first), (_, second)] = self.spoken(["One.", "Two."], self.config)
        self.assertIsNotNone(first)
        self.assertEqual(first, second)

    def test_qwen_reads_the_cleaned_fallback_in_blocks(self):
        calls = []

        def record(text, config, seed=None):
            calls.append(text)
            yield b"\0" * 4800

        with mock.patch.object(speak, "synthesize", record):
            speak.say_cleaned("One. Two. Three.", self.config)
        self.assertEqual(calls, ["One. Two.", "Three."])


FAKE_HERDR_SNAPSHOT = """#!/bin/sh
cat "$FAKE_SNAPSHOT"
"""


class LastAnswerPaneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        transcript = self.tmp / "session.jsonl"
        transcript.write_text("".join(json.dumps(entry) + "\n" for entry in [
            {"type": "user", "message": {"content": "Question?"}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "The agent's answer."}]}},
        ]))
        snapshot = {"result": {"snapshot": {"focused_pane_id": "overlay", "panes": [
            {"pane_id": "overlay"},
            {"pane_id": "agent", "agent": "claude", "agent_status": "idle",
             "agent_session": {"kind": "path", "value": str(transcript)}},
        ]}}}
        (self.tmp / "snapshot.json").write_text(json.dumps(snapshot))
        self.env = {
            "HERDR_BIN_PATH": str(fake_command(self.tmp, "herdr", FAKE_HERDR_SNAPSHOT)),
            "FAKE_SNAPSHOT": str(self.tmp / "snapshot.json"),
            "HERDR_PANE_ID": "overlay",
        }

    def test_a_pane_id_reads_that_panes_answer_not_the_overlays(self):
        with mock.patch.dict(os.environ, self.env):
            self.assertEqual(speak.last_answer("agent"), "The agent's answer.")

    def test_without_a_pane_id_it_reads_the_pane_the_key_was_pressed_in(self):
        with mock.patch.dict(os.environ, self.env), self.assertRaisesRegex(RuntimeError, "no supported agent"):
            speak.last_answer()


class LastAnswerWhileWorkingTest(unittest.TestCase):
    """herdr can still call a pane working after its agent has ended the turn."""

    def last_answer(self, agent, entries):
        tmp = Path(tempfile.mkdtemp())
        transcript = tmp / "session.jsonl"
        transcript.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
        snapshot = {"result": {"snapshot": {"panes": [
            {"pane_id": "agent", "agent": agent, "agent_status": "working",
             "agent_session": {"kind": "path", "value": str(transcript)}},
        ]}}}
        (tmp / "snapshot.json").write_text(json.dumps(snapshot))
        env = {
            "HERDR_BIN_PATH": str(fake_command(tmp, "herdr", FAKE_HERDR_SNAPSHOT)),
            "FAKE_SNAPSHOT": str(tmp / "snapshot.json"),
        }
        with mock.patch.dict(os.environ, env):
            return speak.last_answer("agent")

    def claude(self, text, stop_reason):
        return {"type": "assistant", "message": {
            "content": [{"type": "text", "text": text}], "stop_reason": stop_reason}}

    def pi(self, role, text, stop_reason=None):
        message = {"role": role, "content": [{"type": "text", "text": text}]}
        if stop_reason:
            message["stopReason"] = stop_reason
        return {"type": "message", "message": message}

    def test_claude_reads_a_turn_that_ended_with_end_turn(self):
        self.assertEqual(self.last_answer("claude", [
            {"type": "user", "message": {"content": "First?"}},
            self.claude("First answer.", "end_turn"),
            {"type": "user", "message": {"content": "Second?"}},
            self.claude("Second answer.", "end_turn"),
        ]), "Second answer.")

    def test_claude_skips_a_turn_still_using_tools(self):
        self.assertEqual(self.last_answer("claude", [
            {"type": "user", "message": {"content": "First?"}},
            self.claude("First answer.", "end_turn"),
            {"type": "user", "message": {"content": "Second?"}},
            self.claude("Let me look.", "tool_use"),
        ]), "First answer.")

    def test_pi_reads_a_turn_that_ended_with_stop(self):
        self.assertEqual(self.last_answer("pi", [
            self.pi("user", "First?"),
            self.pi("assistant", "First answer.", "stop"),
            self.pi("user", "Second?"),
            self.pi("assistant", "Second answer.", "stop"),
        ]), "Second answer.")

    def test_pi_reads_a_turn_that_was_aborted(self):
        self.assertEqual(self.last_answer("pi", [
            self.pi("user", "First?"),
            self.pi("assistant", "First answer.", "stop"),
            self.pi("user", "Second?"),
            self.pi("assistant", "Half an answer.", "aborted"),
        ]), "Half an answer.")


class ParagraphsTest(unittest.TestCase):
    def test_blank_lines_split_paragraphs(self):
        self.assertEqual(speak.paragraphs("One.\n\nTwo\nlines.\n\n\nThree.\n"), ["One.", "Two\nlines.", "Three."])

    def test_a_line_of_spaces_is_blank(self):
        self.assertEqual(speak.paragraphs("A\n   \nB"), ["A", "B"])

    def test_a_fenced_code_block_with_blank_lines_stays_whole(self):
        text = "Intro.\n\n```py\na = 1\n\nb = 2\n```\n\nAfter."
        self.assertEqual(speak.paragraphs(text), ["Intro.", "```py\na = 1\n\nb = 2\n```", "After."])

    def test_a_tilde_fence_is_closed_only_by_tildes(self):
        text = "~~~\n```\n\nstill code\n~~~\n\nAfter."
        self.assertEqual(speak.paragraphs(text), ["~~~\n```\n\nstill code\n~~~", "After."])

    def test_an_unclosed_fence_keeps_the_rest_whole(self):
        self.assertEqual(speak.paragraphs("Intro.\n\n```\nx\n\ny"), ["Intro.", "```\nx\n\ny"])

    def test_nothing_but_blank_lines_has_no_paragraphs(self):
        self.assertEqual(speak.paragraphs("\n \n\n"), [])

    def test_fzf_input_numbers_each_paragraph_and_ends_each_with_nul(self):
        self.assertEqual(speak.paragraph_input(["One.", "Two\nlines."]), "0\tOne.\x001\tTwo\nlines.\x00")

    def test_picked_paragraphs_keep_their_original_order(self):
        # fzf prints them in the order they were ticked.
        paras = ["One.", "Two.", "```\ncode\n```"]
        self.assertEqual(speak.chosen_text(paras, "2\x000\x00"), "One.\n\n```\ncode\n```")

    def test_nothing_picked_is_empty(self):
        self.assertEqual(speak.chosen_text(["One."], ""), "")


class SpokenPathsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def git(self, *args):
        subprocess.run(["git", *args], check=True, capture_output=True)

    def commit(self, repo):
        self.git("-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                 "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "init")

    def test_project_is_the_repository_name(self):
        repo = self.tmp / "myrepo"
        (repo / "docs").mkdir(parents=True)
        self.git("init", "-q", str(repo))
        self.assertEqual(speak.spoken_location(repo / "docs" / "plan.md"), ("myrepo", "docs--plan"))

    def test_project_of_a_worktree_is_the_main_repository(self):
        repo = self.tmp / "myrepo"
        self.git("init", "-q", str(repo))
        self.commit(repo)
        self.git("-C", str(repo), "worktree", "add", "-q", str(self.tmp / "wt-feature"))
        self.assertEqual(speak.spoken_location(self.tmp / "wt-feature" / "plan.md"), ("myrepo", "plan"))

    def test_project_outside_git_is_the_folder_name(self):
        (self.tmp / "plans").mkdir()
        self.assertEqual(speak.spoken_location(self.tmp / "plans" / "x.md"), ("plans", "x"))

    def test_folder_name_is_used_when_git_cannot_run(self):
        (self.tmp / "plans").mkdir()
        with mock.patch.object(speak.subprocess, "run", side_effect=FileNotFoundError("git")):
            self.assertEqual(speak.spoken_location(self.tmp / "plans" / "x.md"), ("plans", "x"))

    def test_same_file_name_in_different_folders_gets_different_bases(self):
        repo = self.tmp / "myrepo"
        (repo / "docs").mkdir(parents=True)
        self.git("init", "-q", str(repo))
        config = dict(speak.DEFAULTS, spokenDir=str(self.tmp / "spoken"))
        top = speak.spoken_base(repo / "README.md", config)
        nested = speak.spoken_base(repo / "docs" / "README.md", config)
        self.assertEqual(top, self.tmp / "spoken" / "myrepo" / "README")
        self.assertEqual(nested, self.tmp / "spoken" / "myrepo" / "docs--README")

    def test_a_worktree_file_has_the_same_base_as_in_the_main_checkout(self):
        repo = self.tmp / "myrepo"
        (repo / "docs").mkdir(parents=True)
        self.git("init", "-q", str(repo))
        self.commit(repo)
        self.git("-C", str(repo), "worktree", "add", "-q", str(self.tmp / "wt-feature"))
        (self.tmp / "wt-feature" / "docs").mkdir(exist_ok=True)
        config = dict(speak.DEFAULTS, spokenDir=str(self.tmp / "spoken"))
        self.assertEqual(
            speak.spoken_base(self.tmp / "wt-feature" / "docs" / "plan.md", config),
            speak.spoken_base(repo / "docs" / "plan.md", config),
        )

    def test_spoken_dir_defaults_to_the_state_dir_and_expands_home(self):
        self.assertEqual(speak.spoken_dir(dict(speak.DEFAULTS)), speak.STATE_DIR / "spoken")
        config = dict(speak.DEFAULTS, spokenDir="~/Audio/plans")
        self.assertEqual(speak.spoken_dir(config), Path.home() / "Audio" / "plans")

    def test_spoken_base_uses_project_and_file_stem(self):
        (self.tmp / "plans").mkdir()
        config = dict(speak.DEFAULTS, spokenDir=str(self.tmp / "spoken"))
        base = speak.spoken_base(self.tmp / "plans" / "big-plan.md", config)
        self.assertEqual(base, self.tmp / "spoken" / "plans" / "big-plan")

    def test_saved_audio_only_when_newer_than_the_source(self):
        source = self.tmp / "plan.md"
        source.write_text("# Plan")
        base = self.tmp / "spoken" / "plan"
        self.assertIsNone(speak.saved_audio(source, base))
        base.parent.mkdir()
        audio = speak.spoken_file(base, ".opus")
        audio.write_bytes(b"x")
        now = time.time()
        os.utime(source, (now - 60, now - 60))
        self.assertEqual(speak.saved_audio(source, base), audio)
        os.utime(source, (now + 60, now + 60))
        self.assertIsNone(speak.saved_audio(source, base))


class SelectionBaseTest(unittest.TestCase):
    NOW = time.mktime((2026, 9, 30, 13, 30, 5, 0, 0, -1))

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.config = dict(speak.DEFAULTS, spokenDir=str(self.tmp / "spoken"))

    def git(self, *args):
        subprocess.run(["git", *args], check=True, capture_output=True)

    def test_named_by_date_and_time_under_the_main_repository(self):
        repo = self.tmp / "myrepo"
        self.git("init", "-q", str(repo))
        self.git("-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                 "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "init")
        self.git("-C", str(repo), "worktree", "add", "-q", str(self.tmp / "wt-feature"))
        (self.tmp / "wt-feature" / "src").mkdir()
        base = speak.selection_base(self.tmp / "wt-feature" / "src", self.config, self.NOW)
        self.assertEqual(base, self.tmp / "spoken" / "myrepo" / "selection-2026-09-30-133005")

    def test_outside_git_the_project_is_the_folder_name(self):
        (self.tmp / "notes").mkdir()
        base = speak.selection_base(self.tmp / "notes", self.config, self.NOW)
        self.assertEqual(base, self.tmp / "spoken" / "notes" / "selection-2026-09-30-133005")


class PlayFileTest(unittest.TestCase):
    def test_saved_audio_is_decoded_into_the_player(self):
        tmp = Path(tempfile.mkdtemp())
        out = tmp / "played.pcm"
        config = dict(speak.DEFAULTS, player=["sh", "-c", f"cat > '{out}'"])
        with mock.patch.multiple(speak, synthesize_captioned=fake_captioned,
                                 rewrite_stream=lambda text, config, prompt, timeout: iter(["Hello."])):
            speak.render("# Hello", config, tmp / "hello", timeout=5)
        speak.play_file(tmp / "hello.opus", config)
        self.assertGreater(out.stat().st_size, 0)


class WorkerPlanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "proj").mkdir()
        self.source = self.tmp / "proj" / "plan.md"
        self.source.write_text("# Plan\n\n- [ ] Step one\n")
        past = time.time() - 60
        os.utime(self.source, (past, past))
        self.config = dict(
            KOKORO,
            spokenDir=str(self.tmp / "spoken"),
            player=["sh", "-c", "cat > /dev/null"],
        )
        self.audio = self.tmp / "spoken" / "proj" / "plan.opus"
        self.prompts = []

    def fake_rewrite(self, text, config, prompt, timeout):
        self.prompts.append((prompt, timeout))
        return iter(["Spoken plan. It has one step."])

    def run_worker(self, **patches):
        """Run worker_plan with fakes for Claude, Kokoro and herdr; return the mocks it used."""
        fakes = dict(
            load_config=lambda: self.config,
            ensure_tts=lambda config: None,
            synthesize=fake_synthesize,
            synthesize_captioned=fake_captioned,
            rewrite_stream=self.fake_rewrite,
            FEED_WAIT=0.1,
        )
        fakes.update(patches)
        mocks = dict(play_file=mock.DEFAULT, show_plan=mock.DEFAULT, open_player=mock.DEFAULT,
                     notify=mock.DEFAULT, play=mock.DEFAULT,
                     show_preparing=mock.DEFAULT, close_preparing=mock.DEFAULT)
        mocks = {name: value for name, value in mocks.items() if name not in patches}
        with mock.patch.multiple(speak, **fakes), mock.patch.multiple(speak, **mocks) as used, \
                contextlib.redirect_stderr(io.StringIO()):
            speak.worker_plan(str(self.source))
        return used

    def titles(self, notify):
        return [call.args[0] for call in notify.call_args_list]

    def test_the_plan_opens_in_place_of_the_spinner_while_it_renders(self):
        order = []
        used = self.run_worker(
            show_preparing=mock.Mock(side_effect=lambda label: order.append(("spinner", label))),
            close_preparing=mock.Mock(side_effect=lambda: order.append(("close",))),
            show_plan=mock.Mock(side_effect=lambda path, spoken=None: order.append(("plan",))),
        )
        # show_plan closes the spinner pane itself; preparing() closes it again, a no-op, on the way out.
        self.assertEqual(order, [("spinner", "the plan"), ("plan",), ("close",)])
        used["open_player"].assert_called_once()

    def test_first_play_rewrites_with_the_plan_prompt_and_saves_outside_the_project(self):
        self.run_worker()
        self.assertEqual(self.prompts, [(speak.PLAN_PROMPT, 300)])
        folder = self.tmp / "spoken" / "proj"
        self.assertEqual((folder / "plan.md").read_text(), "Spoken plan. It has one step.\n")
        self.assertTrue(self.audio.exists())
        self.assertEqual(sorted(p.name for p in (self.tmp / "proj").iterdir()), ["plan.md"])

    def test_first_play_shows_the_plan_and_plays_it_before_the_audio_is_saved(self):
        def open_player(path, audio, paused):
            self.assertFalse(self.audio.exists(), "the player waited for the whole recording")

        player = mock.Mock(side_effect=open_player)
        used = self.run_worker(open_player=player)
        player.assert_called_once()
        self.assertTrue(self.audio.exists())
        used["play"].assert_not_called()
        used["show_plan"].assert_called_once_with(
            str(self.source.resolve()), str(speak.LIVE_AUDIO.with_suffix(".md")))
        self.assertEqual(self.titles(used["notify"]), ["Speak: preparing the plan"])

    def test_the_player_starts_playing(self):
        player = mock.Mock()
        self.run_worker(open_player=player)
        player.assert_called_once_with(str(self.source.resolve()), speak.LIVE_AUDIO, paused=False)

    def test_second_play_of_an_unchanged_file_replays_the_saved_audio(self):
        self.run_worker()
        used = self.run_worker()
        used["play_file"].assert_called_once_with(self.audio, self.config)
        used["open_player"].assert_not_called()
        self.assertEqual(len(self.prompts), 1)

    def test_an_edited_file_is_rewritten_again(self):
        self.run_worker()
        future = time.time() + 60
        os.utime(self.source, (future, future))
        used = self.run_worker()
        used["play_file"].assert_not_called()
        self.assertEqual(len(self.prompts), 2)

    def test_a_failed_rewrite_shows_the_plan_and_speaks_the_fallback_unsaved(self):
        spoken = []

        def broken(text, config, prompt, timeout):
            raise RuntimeError("claude exited 1")
            yield

        def record(text, config, seed=None):
            spoken.append(text)
            yield b"\0" * 4800

        used = self.run_worker(rewrite_stream=broken, synthesize=record, play=speak.play)
        self.assertEqual(spoken, [speak.strip_markdown(self.source.read_text())])
        self.assertFalse((self.tmp / "spoken").exists() and any((self.tmp / "spoken").rglob("*.*")))
        used["show_plan"].assert_called_once_with(str(self.source.resolve()))
        used["open_player"].assert_not_called()

    def test_a_kokoro_failure_is_reported_and_nothing_plays(self):
        def down(text, config):
            raise speak.urllib.error.URLError("connection refused")

        used = self.run_worker(synthesize_captioned=down)
        self.assertEqual(self.titles(used["notify"])[-1], "Speak: TTS failed")
        used["play"].assert_not_called()
        used["open_player"].assert_not_called()
        self.assertFalse(self.audio.exists())

    def test_a_corrupt_saved_audio_is_reported_and_replaced(self):
        self.run_worker()
        self.audio.write_bytes(b"not audio")
        used = self.run_worker(play_file=speak.play_file)
        self.assertEqual(self.titles(used["notify"])[0], "Speak: couldn't replay the saved audio")
        used["open_player"].assert_called_once_with(str(self.source.resolve()), speak.LIVE_AUDIO, paused=False)
        self.assertEqual(len(self.prompts), 2)
        replayed = self.tmp / "played.pcm"
        speak.play_file(self.audio, dict(self.config, player=["sh", "-c", f"cat > '{replayed}'"]))
        self.assertGreater(replayed.stat().st_size, 0)
    def test_a_rewrite_that_fails_once_playing_closes_the_panes_and_reads_the_cleaned_text(self):
        order = []

        def speech(deltas, config):
            for n in range(2):
                yield f"Block {n}.", b"\0" * 4800, [(0.0, f"Block {n}.")]
            raise RuntimeError("claude exited 1")

        self.run_worker(
            kokoro_speech=speech,
            open_player=mock.Mock(side_effect=lambda *args, **kwargs: order.append("player")),
            close_audio_panes=mock.Mock(side_effect=lambda: order.append("closed")),
            show_plan=mock.Mock(side_effect=lambda path, spoken=None: order.append("plan")),
            play=mock.Mock(side_effect=lambda chunks, config: order.append("cleaned")),
        )
        self.assertEqual(order, ["plan", "player", "closed", "plan", "cleaned"])
        self.assertFalse(self.audio.exists())


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp()) / "proj" / "plan"
        self.config = dict(KOKORO)

    def render(self, rewrite, captioned=fake_captioned, **kwargs):
        with mock.patch.multiple(speak, rewrite_stream=rewrite, synthesize_captioned=captioned):
            speak.render("# Plan", self.config, self.base, timeout=5, **kwargs)

    def test_saves_the_text_and_audio(self):
        self.render(lambda text, config, prompt, timeout: iter(["First step. Second step."]))
        self.assertEqual(speak.spoken_file(self.base, ".md").read_text(), "First step. Second step.\n")
        self.assertGreater(speak.spoken_file(self.base, ".opus").stat().st_size, 0)
        self.assertFalse(speak.spoken_file(self.base, ".txt").exists())

    def test_a_server_without_captions_falls_back_to_one_line_per_chunk(self):
        def missing(text, config):
            raise urllib.error.HTTPError("http://x/dev/captioned_speech", 404, "Not Found", {}, None)

        with mock.patch.object(speak, "synthesize", fake_synthesize):
            self.render(lambda text, config, prompt, timeout: iter(["First step. Second step."]), captioned=missing)
        self.assertGreater(speak.spoken_file(self.base, ".opus").stat().st_size, 0)
        self.assertEqual(speak.spoken_file(self.base, ".lrc").read_text().count("\n"), 1)

    def test_a_failed_rewrite_raises_and_saves_nothing(self):
        def broken(text, config, prompt, timeout):
            yield "First step. "
            raise RuntimeError("claude exited 1")

        with self.assertRaises(RuntimeError):
            self.render(broken)
        self.assertEqual(list(self.base.parent.iterdir()), [])

    def test_an_encoder_that_fails_raises_and_saves_nothing(self):
        with mock.patch.object(speak, "AUDIO_FORMAT", ["-f", "nosuchformat"]), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(RuntimeError):
            self.render(lambda text, config, prompt, timeout: iter(["Speak this."]))
        self.assertEqual(list(self.base.parent.iterdir()), [])

    def test_an_encoder_that_dies_midway_raises_and_saves_nothing(self):
        bin_dir = self.base.parent.parent
        fake_command(bin_dir, "ffmpeg", "#!/bin/sh\nexit 1\n")

        with mock.patch.dict(os.environ, {"PATH": f"{bin_dir}:{os.environ['PATH']}"}), \
                mock.patch.multiple(speak, synthesize_captioned=lambda text, config: (b"\0" * 1_000_000, []),
                                    rewrite_stream=lambda text, config, prompt, timeout: iter(["Speak this."])), \
                contextlib.redirect_stderr(io.StringIO()) as note, self.assertRaises(RuntimeError):
            speak.render("# Plan", self.config, self.base, timeout=5)
        self.assertEqual(note.getvalue().count("encoder failed"), 1)
        self.assertEqual(list(self.base.parent.iterdir()), [])

    def test_each_chunk_without_timings_is_one_lrc_line_at_its_audio_start(self):
        # sentences() cuts after "here. " (20 chars); each chunk is 0.1 s of fake audio.
        self.render(lambda text, config, prompt, timeout: iter(["First step is here. ", "Second step."]))
        self.assertEqual(speak.spoken_file(self.base, ".lrc").read_text(),
                         "[00:00.00]First step is here.\n[00:00.10]Second step.\n")

    def test_kokoro_timings_split_a_chunk_into_sentences(self):
        def captioned(text, config):
            words = [{"word": "One", "start_time": 0.0}, {"word": ".", "start_time": 0.3},
                     {"word": "Two", "start_time": 0.5}, {"word": ".", "start_time": 0.8}]
            return b"\0" * 48000, words

        self.render(lambda text, config, prompt, timeout: iter(["One. Two."]), captioned=captioned)
        self.assertEqual(speak.spoken_file(self.base, ".lrc").read_text(), "[00:00.00]One.\n[00:00.50]Two.\n")

    def test_keep_source_saves_the_raw_text(self):
        self.render(lambda text, config, prompt, timeout: iter(["Spoken."]), keep_source=True)
        self.assertEqual(speak.spoken_file(self.base, ".txt").read_text(), "# Plan")

    def test_the_audio_appears_after_every_other_file(self):
        seen, real_replace = set(), Path.replace

        def replace(path, target):
            seen.update(p.name for p in self.base.parent.iterdir())
            return real_replace(path, target)

        with mock.patch.object(speak.Path, "replace", replace):
            self.render(lambda text, config, prompt, timeout: iter(["Spoken."]), keep_source=True)
        self.assertEqual(seen, {"plan.txt", "plan.md", "plan.lrc", "plan.opus.part"})

    def test_sigterm_mid_render_leaves_no_partial_files(self):
        child = (
            "import sys, time\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from pathlib import Path\n"
            "import speak\n"
            "def rewrite(text, config, prompt, timeout):\n"
            "    yield 'First step of the plan. Then more.'\n"
            "    time.sleep(60)\n"
            "speak.rewrite_stream = rewrite\n"
            "speak.synthesize_captioned = lambda text, config: (b'\\0' * 480000, [])\n"
            "speak.exit_on_sigterm()\n"
            "speak.render('# Plan', dict(speak.DEFAULTS, **speak.KOKORO_DEFAULTS), Path(sys.argv[1]), keep_source=True)\n"
        )
        env = dict(os.environ, HERDR_PLUGIN_STATE_DIR=tempfile.mkdtemp())
        process = subprocess.Popen([sys.executable, "-c", child, str(self.base)], env=env)
        try:
            deadline = time.monotonic() + 10
            part = speak.spoken_file(self.base, ".opus.part")
            while not part.exists():
                self.assertLess(time.monotonic(), deadline, "the render never started saving")
                time.sleep(0.05)
            process.terminate()
            self.assertEqual(process.wait(timeout=10), 143)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        self.assertEqual(list(self.base.parent.iterdir()), [])

    def test_a_failed_rewrite_keeping_the_source_saves_nothing(self):
        def broken(text, config, prompt, timeout):
            yield "First step. "
            raise RuntimeError("claude exited 1")

        with self.assertRaises(RuntimeError):
            self.render(broken, keep_source=True)
        self.assertEqual(list(self.base.parent.iterdir()), [])

    def test_a_failure_writing_the_captions_saves_nothing(self):
        real_write = Path.write_text

        def write_text(path, *args, **kwargs):
            if path.suffix == ".lrc":
                raise OSError("disk full")
            return real_write(path, *args, **kwargs)

        with mock.patch.object(speak.Path, "write_text", write_text), self.assertRaises(OSError):
            self.render(lambda text, config, prompt, timeout: iter(["Spoken."]), keep_source=True)
        self.assertEqual(list(self.base.parent.iterdir()), [])

    def test_an_empty_rewrite_raises_and_saves_nothing(self):
        with self.assertRaises(RuntimeError):
            self.render(lambda text, config, prompt, timeout: iter([]))
        self.assertEqual(list(self.base.parent.iterdir()), [])


class RecordingTest(unittest.TestCase):
    def test_the_source_is_saved_at_the_start_and_removed_on_abort(self):
        base = Path(tempfile.mkdtemp()) / "proj" / "selection-1"
        recording = speak.Recording(base, source="Picked text.")
        recording.start()
        self.assertEqual(speak.spoken_file(base, ".txt").read_text(), "Picked text.")
        recording.abort()
        self.assertEqual(list(base.parent.iterdir()), [])


class RenderLiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.base = self.tmp / "proj" / "plan"
        self.events = []
        self.reader = None
        for patch in (mock.patch.object(speak, "LIVE_AUDIO", self.tmp / "live.pcm"),
                      mock.patch.object(speak, "FEED_WAIT", 5)):
            patch.start()
            self.addCleanup(patch.stop)

    def speech(self, count):
        """A stand-in for kokoro_speech: count blocks of 0.1 s each, block n's PCM all bytes of n."""
        def speech(deltas, config):
            for n in range(1, count + 1):
                self.events.append(f"block {n}")
                yield f"Block {n}.", bytes([n]) * 4800, [(0.0, f"Block {n}.")]
        return speech

    def show(self):
        """Note what is there when the panes open, and start a player on the FIFO, as mpv would."""
        self.events.append("show")
        self.at_show = {
            "lyrics": (self.tmp / "live.lrc").read_text(),
            "text": (self.tmp / "live.md").read_text(),
            "saved": sorted(p.name for p in self.base.parent.iterdir()),
        }
        self.heard = bytearray()

        def play():
            with open(self.tmp / "live.pcm", "rb") as fifo:
                self.heard.extend(fifo.read())

        self.reader = threading.Thread(target=play, daemon=True)
        self.reader.start()

    def render(self, count, keep_source=False, show=True):
        with mock.patch.multiple(speak, kokoro_speech=self.speech(count),
                                 rewrite_stream=lambda text, config, prompt, timeout: iter([])):
            speak.render("# Plan", dict(KOKORO), self.base, timeout=5, keep_source=keep_source,
                         show=self.show if show else None)
        if self.reader:
            self.reader.join(5)
            self.assertFalse(self.reader.is_alive(), "the player never saw the end")

    def test_the_panes_open_after_two_blocks_while_the_rest_renders(self):
        self.render(3)
        self.assertEqual(self.events, ["block 1", "block 2", "show", "block 3"])

    def test_the_player_hears_every_block_in_order_then_the_end(self):
        self.render(3)
        self.assertEqual(bytes(self.heard), b"\1" * 4800 + b"\2" * 4800 + b"\3" * 4800)

    def test_the_live_captions_grow_with_each_block_and_end_as_the_saved_ones(self):
        self.render(3)
        self.assertEqual(self.at_show["lyrics"], "[00:00.00]Block 1.\n[00:00.10]Block 2.\n")
        saved = speak.spoken_file(self.base, ".lrc").read_text()
        self.assertEqual(saved, "[00:00.00]Block 1.\n[00:00.10]Block 2.\n[00:00.20]Block 3.\n")
        self.assertEqual((self.tmp / "live.lrc").read_text(), saved)

    def test_the_live_text_grows_with_each_block_and_ends_as_the_saved_text(self):
        self.render(3)
        self.assertEqual(self.at_show["text"], "Block 1.\n\nBlock 2.\n")
        saved = speak.spoken_file(self.base, ".md").read_text()
        self.assertEqual(saved, "Block 1.\n\nBlock 2.\n\nBlock 3.\n")
        self.assertEqual((self.tmp / "live.md").read_text(), saved)

    def test_a_text_shorter_than_the_head_start_opens_the_panes_when_it_ends(self):
        self.render(1)
        self.assertEqual(self.events, ["block 1", "show"])
        self.assertEqual(bytes(self.heard), b"\1" * 4800)

    def test_the_saved_files_appear_only_once_everything_has_rendered(self):
        self.render(3, keep_source=True)
        self.assertIn("plan.txt", self.at_show["saved"])
        for name in ("plan.md", "plan.lrc", "plan.opus"):
            self.assertNotIn(name, self.at_show["saved"])
        for suffix in (".md", ".lrc", ".opus"):
            self.assertTrue(speak.spoken_file(self.base, suffix).exists(), suffix)

    def test_without_show_nothing_plays_live(self):
        self.render(3, show=False)
        self.assertFalse((self.tmp / "live.pcm").exists())
        self.assertTrue(speak.spoken_file(self.base, ".opus").exists())
    def failing_speech(self, count):
        def speech(deltas, config):
            for n in range(1, count + 1):
                yield f"Block {n}.", b"\0" * 4800, [(0.0, f"Block {n}.")]
            raise RuntimeError("claude exited 1")
        return speech

    def test_a_render_that_fails_once_playing_closes_its_panes_and_saves_nothing(self):
        with mock.patch.multiple(speak, kokoro_speech=self.failing_speech(2), close_audio_panes=mock.DEFAULT,
                                 rewrite_stream=lambda text, config, prompt, timeout: iter([])) as used, \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(RuntimeError):
            speak.render("# Plan", dict(KOKORO), self.base, timeout=5, keep_source=True, show=lambda: None)
        used["close_audio_panes"].assert_called_once_with()
        self.assertEqual(list(self.base.parent.iterdir()), [])

    def test_a_render_that_fails_before_playing_leaves_the_old_live_captions_alone(self):
        (self.tmp / "live.lrc").write_text("[00:00.00]Old.\n")
        with mock.patch.multiple(speak, kokoro_speech=self.failing_speech(1),
                                 rewrite_stream=lambda text, config, prompt, timeout: iter([])), \
                self.assertRaises(RuntimeError):
            speak.render("# Plan", dict(KOKORO), self.base, timeout=5, show=mock.Mock())
        self.assertEqual((self.tmp / "live.lrc").read_text(), "[00:00.00]Old.\n")

    def test_a_render_that_fails_before_playing_leaves_the_old_live_text_alone(self):
        (self.tmp / "live.md").write_text("Old.\n")
        with mock.patch.multiple(speak, kokoro_speech=self.failing_speech(1),
                                 rewrite_stream=lambda text, config, prompt, timeout: iter([])), \
                self.assertRaises(RuntimeError):
            speak.render("# Plan", dict(KOKORO), self.base, timeout=5, show=mock.Mock())
        self.assertEqual((self.tmp / "live.md").read_text(), "Old.\n")

    def test_a_render_that_fails_before_playing_leaves_the_spinner_to_preparing(self):
        show = mock.Mock()
        with mock.patch.multiple(speak, kokoro_speech=self.failing_speech(1), close_audio_panes=mock.DEFAULT,
                                 rewrite_stream=lambda text, config, prompt, timeout: iter([])) as used, \
                self.assertRaises(RuntimeError):
            speak.render("# Plan", dict(KOKORO), self.base, timeout=5, show=show)
        show.assert_not_called()
        used["close_audio_panes"].assert_not_called()

    def test_a_render_cancelled_once_playing_closes_its_panes_and_saves_nothing(self):
        marks = self.tmp / "marks"
        child = (
            "import sys, time\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from pathlib import Path\n"
            "import speak\n"
            "marks = Path(sys.argv[2])\n"
            "def speech(deltas, config):\n"
            "    for n in range(3):\n"
            "        yield f'Block {n}.', b'\\0' * 4800, [(0.0, f'Block {n}.')]\n"
            "    time.sleep(60)\n"
            "speak.kokoro_speech = speech\n"
            "speak.rewrite_stream = lambda text, config, prompt, timeout: iter([])\n"
            "speak.LIVE_AUDIO = marks.parent / 'live.pcm'\n"
            "speak.close_audio_panes = lambda: marks.write_text(marks.read_text() + 'closed\\n')\n"
            "speak.exit_on_sigterm()\n"
            "speak.render('# Plan', dict(speak.DEFAULTS, **speak.KOKORO_DEFAULTS), Path(sys.argv[1]),\n"
            "             keep_source=True, show=lambda: marks.write_text('shown\\n'))\n"
        )
        env = dict(os.environ, HERDR_PLUGIN_STATE_DIR=tempfile.mkdtemp())
        process = subprocess.Popen([sys.executable, "-c", child, str(self.base), str(marks)], env=env,
                                   stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 10
            while not (marks.exists() and marks.read_text()):
                self.assertLess(time.monotonic(), deadline, "the panes never opened")
                time.sleep(0.05)
            process.terminate()  # what pressing the key again does, through stop()
            self.assertEqual(process.wait(timeout=10), 143)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        self.assertEqual(marks.read_text(), "shown\nclosed\n")
        self.assertEqual(list(self.base.parent.iterdir()), [])


class CaptionLinesTest(unittest.TestCase):
    TEXT = "It costs $5, e.g. about 3.5 times more.\nThen we stop! Why?"

    def test_sentences_start_at_kokoros_word_after_each_sentence_end(self):
        self.assertEqual(speak.caption_lines(10.0, self.TEXT, KOKORO_WORDS), [
            (10.0, "It costs $5, e.g. about 3.5 times more."),
            (14.0, "Then we stop!"),
            (14.92, "Why?"),
        ])

    def test_sentence_ends_that_dont_line_up_make_one_line(self):
        text = "Mr. Smith left. Then we stop! Why?"  # "Mr. Smith" splits here but not in Kokoro's tokens
        self.assertEqual(speak.caption_lines(10.0, text, KOKORO_WORDS), [(10.0, text)])

    def test_no_timings_make_one_flattened_line(self):
        self.assertEqual(speak.caption_lines(2.5, "One.\n\nTwo  three.", []), [(2.5, "One. Two three.")])

    def test_a_single_sentence_is_one_line_whatever_the_timings(self):
        self.assertEqual(speak.caption_lines(0.0, "Just one.", KOKORO_WORDS), [(0.0, "Just one.")])


class LrcTest(unittest.TestCase):
    def test_stamps_are_minutes_seconds_and_hundredths(self):
        self.assertEqual(speak.lrc_stamp(0), "[00:00.00]")
        self.assertEqual(speak.lrc_stamp(83.456), "[01:23.46]")
        self.assertEqual(speak.lrc_stamp(59.999), "[01:00.00]")

    def test_one_line_per_caption(self):
        self.assertEqual(speak.lrc_text([(0.0, "One."), (1.5, "Two.")]), "[00:00.00]One.\n[00:01.50]Two.\n")


class SynthesizeCaptionedTest(unittest.TestCase):
    def setUp(self):
        self.requests = []
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                test.requests.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                body = test.reply
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        port = self.server.server_address[1]
        self.config = dict(KOKORO, baseUrl=f"http://127.0.0.1:{port}/v1", voice="af_bella")

    def test_asks_the_dev_endpoint_for_pcm_with_timestamps(self):
        words = [{"word": "Hi", "start_time": 0.0, "end_time": 0.2}]
        self.reply = json.dumps({"audio": base64.b64encode(b"\1\2\3\4").decode(), "timestamps": words}).encode()
        audio, got = speak.synthesize_captioned("Hi.", self.config)
        self.assertEqual((audio, got), (b"\1\2\3\4", words))
        [(path, body)] = self.requests
        self.assertEqual(path, "/dev/captioned_speech")
        self.assertEqual(body, {"model": "kokoro", "voice": "af_bella", "input": "Hi.", "speed": 1.0,
                                "response_format": "pcm", "stream": False, "return_timestamps": True})

    def test_a_base_url_with_a_path_prefix_keeps_it(self):
        self.reply = json.dumps({"audio": "AAAA", "timestamps": []}).encode()
        port = self.server.server_address[1]
        speak.synthesize_captioned("Hi.", dict(self.config, baseUrl=f"http://127.0.0.1:{port}/kokoro/v1/"))
        self.assertEqual([path for path, body in self.requests], ["/kokoro/dev/captioned_speech"])

    def test_a_reply_without_audio_raises(self):
        self.reply = b'{"detail": "nope"}'
        with self.assertRaises(RuntimeError):
            speak.synthesize_captioned("Hi.", self.config)

    def test_a_reply_that_isnt_json_raises(self):
        self.reply = b"<html>"
        with self.assertRaises(RuntimeError):
            speak.synthesize_captioned("Hi.", self.config)


class PlanFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.stamp = time.time() - 1000

    def touch(self, relative, age):
        path = self.tmp / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# x")
        os.utime(path, (self.stamp - age, self.stamp - age))
        return path

    def test_markdown_files_newest_first_across_roots(self):
        old = self.touch("proj/docs/old.md", 300)
        new = self.touch("proj/new.MD", 100)
        plan = self.touch("plans/mid.md", 200)
        self.touch("proj/notes.txt", 0)
        found = speak.plan_files([self.tmp / "proj", self.tmp / "plans", self.tmp / "missing"])
        self.assertEqual(found, [new, plan, old])

    def test_hidden_dependency_and_spoken_folders_are_skipped(self):
        keep = self.touch("proj/keep.md", 0)
        self.touch("proj/.git/x.md", 0)
        self.touch("proj/node_modules/pkg/README.md", 0)
        self.touch("proj/spoken/proj/plan.md", 0)
        found = speak.plan_files([self.tmp / "proj"], exclude=self.tmp / "proj" / "spoken")
        self.assertEqual(found, [keep])

    def test_a_file_reached_twice_is_listed_once(self):
        only = self.touch("proj/plan.md", 0)
        self.assertEqual(speak.plan_files([self.tmp / "proj", self.tmp / "proj"]), [only])

    def test_depth_is_limited(self):
        shallow = self.touch("proj/a/b.md", 0)
        self.touch("proj/a/b/c/d.md", 0)
        self.assertEqual(speak.plan_files([self.tmp / "proj"], max_depth=2), [shallow])


class PickerLinesTest(unittest.TestCase):
    def test_a_file_deleted_after_the_walk_is_skipped(self):
        tmp = Path(tempfile.mkdtemp()).resolve()
        (tmp / "here.md").write_text("# x")
        lines = speak.picker_lines([tmp / "gone.md", tmp / "here.md"], tmp, tmp)
        self.assertEqual([line.split("\t")[0] for line in lines], [str(tmp / "here.md")])

    def test_labels_are_relative_to_cwd_then_home(self):
        tmp = Path(tempfile.mkdtemp()).resolve()
        home, cwd = tmp / "home", tmp / "home" / "proj"
        paths = [cwd / "docs" / "a.md", home / ".claude" / "plans" / "b.md", tmp / "c.md"]
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# x")
        lines = speak.picker_lines(paths, cwd, home)
        self.assertEqual([line.split("\t")[0] for line in lines], [str(p) for p in paths])
        labels = [line.split("\t")[1].split("  ", 1)[1] for line in lines]
        self.assertEqual(labels, ["docs/a.md", "~/.claude/plans/b.md", str(tmp / "c.md")])
        self.assertRegex(lines[0].split("\t")[1], r"^\d{4}-\d\d-\d\d \d\d:\d\d  ")


FAKE_HERDR = """#!/bin/sh
printf '%s\\n' "$@" > "$FAKE_ARGS"
"""


class OpenPickerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.args = self.tmp / "args"
        self.env = {
            "HERDR_BIN_PATH": str(fake_command(self.tmp, "herdr", FAKE_HERDR)),
            "FAKE_ARGS": str(self.args),
            "HERDR_PLUGIN_ID": "speak",
            "HERDR_PANE_ID": "pane-7",
            "HERDR_PLUGIN_CONTEXT_JSON": json.dumps({"focused_pane_cwd": "/work/proj"}),
        }

    def test_opens_the_overlay_picker_in_the_focused_pane_cwd(self):
        with mock.patch.dict(os.environ, self.env), mock.patch.object(speak, "stop", return_value=False):
            speak.open_picker()
        self.assertEqual(self.args.read_text().split("\n")[:-1], [
            "plugin", "pane", "open", "--plugin", "speak", "--entrypoint", "plan-picker",
            "--placement", "overlay", "--cwd", "/work/proj", "--focus",
            "--env", "SPEAK_TARGET_PANE=pane-7",
        ])

    def test_pressing_it_while_speaking_only_stops(self):
        with mock.patch.dict(os.environ, self.env), mock.patch.object(speak, "stop", return_value=True):
            speak.open_picker()
        self.assertFalse(self.args.exists())


FAKE_HERDR_PANES = """#!/bin/sh
# Logs each call and keeps a list of live panes, like enough of herdr for these tests.
echo "$*" >> "$FAKE_LOG"
case "$1 $2" in
    "pane get") grep -qx "$3" "$FAKE_LIVE" ;;
    "pane close") grep -vx "$3" "$FAKE_LIVE" > "$FAKE_LIVE.new"; mv "$FAKE_LIVE.new" "$FAKE_LIVE" ;;
    "plugin pane")
        n=$(( $(wc -l < "$FAKE_LIVE") + $(grep -c close "$FAKE_LOG") + 1 ))
        echo "p$n" >> "$FAKE_LIVE"
        printf '{"result":{"plugin_pane":{"pane":{"pane_id":"p%s"}}}}\\n' "$n" ;;
esac
"""


class SpeakSelectionTest(unittest.TestCase):
    def run_action(self, context, stopped=False):
        env = {"HERDR_PLUGIN_CONTEXT_JSON": json.dumps(context)}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(speak, "stop", return_value=stopped), \
                mock.patch.object(speak, "start_worker") as start, \
                mock.patch.object(speak, "notify") as notify:
            speak.speak_selection()
        return start, notify

    def test_a_selection_is_handed_to_a_worker(self):
        start, notify = self.run_action({"selected_text": "Some answer.", "focused_pane_cwd": "/w"})
        start.assert_called_once_with(["--selection"])
        notify.assert_not_called()

    def test_nothing_selected_is_reported(self):
        for context in ({}, {"selected_text": None}, {"selected_text": "  \n"}):
            start, notify = self.run_action(context)
            start.assert_not_called()
            notify.assert_called_once_with(
                "Speak: nothing selected",
                "Press prefix+[ for copy mode, select the text, then press the key.")

    def test_pressing_it_while_preparing_only_cancels(self):
        start, notify = self.run_action({"selected_text": "Some answer."}, stopped=True)
        start.assert_not_called()
        notify.assert_not_called()

    def test_the_cli_command_runs_the_action(self):
        with mock.patch.dict(os.environ, {"HERDR_PLUGIN_CONTEXT_JSON": "{}"}), \
                mock.patch.object(speak, "stop", return_value=False), \
                mock.patch.object(speak, "notify") as notify:
            self.assertEqual(speak.main(["speak.py", "selection"]), 0)
        self.assertEqual(notify.call_args.args[0], "Speak: nothing selected")


class WorkerSelectionTest(unittest.TestCase):
    SELECTED = "The **selected** part of an answer."

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "proj").mkdir()
        self.config = dict(KOKORO, spokenDir=str(self.tmp / "spoken"))
        self.rewrites = []

    def fake_rewrite(self, text, config, prompt, timeout):
        self.rewrites.append((text, prompt, timeout))
        return iter(["The selected part. Said aloud."])

    def run_worker(self, **patches):
        fakes = dict(load_config=lambda: self.config, ensure_tts=lambda config: None,
                     synthesize_captioned=fake_captioned, rewrite_stream=self.fake_rewrite, FEED_WAIT=0.1)
        fakes.update(patches)
        mocks = {name: mock.DEFAULT for name in ("show_selection", "notify", "show_preparing", "close_preparing")
                 if name not in patches}
        context = {"selected_text": self.SELECTED, "focused_pane_cwd": str(self.tmp / "proj")}
        with mock.patch.dict(os.environ, {"HERDR_PLUGIN_CONTEXT_JSON": json.dumps(context)}), \
                mock.patch.multiple(speak, **fakes), mock.patch.multiple(speak, **mocks) as used, \
                contextlib.redirect_stderr(io.StringIO()):
            speak.worker_selection()
        return used

    def saved(self):
        folder = self.tmp / "spoken" / "proj"
        return sorted(p.name for p in folder.iterdir()) if folder.exists() else []

    def test_saves_the_selection_its_rewrite_captions_and_audio(self):
        self.run_worker()
        names = self.saved()
        self.assertEqual(len(names), 4)
        self.assertRegex(names[0], r"^selection-\d{4}-\d\d-\d\d-\d{6}\.lrc$")
        stem = names[0][:-len(".lrc")]
        self.assertEqual(names, [f"{stem}.lrc", f"{stem}.md", f"{stem}.opus", f"{stem}.txt"])
        folder = self.tmp / "spoken" / "proj"
        self.assertEqual((folder / f"{stem}.txt").read_text(), self.SELECTED)
        self.assertEqual((folder / f"{stem}.md").read_text(), "The selected part. Said aloud.\n")

    def test_rewrites_with_the_plan_prompt_and_the_answer_timeout(self):
        self.run_worker()
        self.assertEqual(self.rewrites, [(self.SELECTED, speak.PLAN_PROMPT, 60)])

    def test_shows_the_panes_with_the_selection_saved_before_the_audio(self):
        def show(base):
            self.assertEqual(speak.spoken_file(base, ".txt").read_text(), self.SELECTED)
            self.assertFalse(speak.spoken_file(base, ".opus").exists(), "the panes waited for the whole recording")

        shown = mock.Mock(side_effect=show)
        used = self.run_worker(show_selection=shown)
        [call] = shown.call_args_list
        self.assertRegex(call.args[0].name, r"^selection-\d{4}-\d\d-\d\d-\d{6}$")
        self.assertTrue(speak.spoken_file(call.args[0], ".opus").exists())
        self.assertEqual([c.args[0] for c in used["notify"].call_args_list], ["Speak: preparing the selection"])

    def test_a_failed_rewrite_is_reported_and_saves_and_shows_nothing(self):
        def broken(text, config, prompt, timeout):
            yield "The selected part. "
            raise RuntimeError("claude exited 1")

        used = self.run_worker(rewrite_stream=broken)
        self.assertEqual(self.saved(), [])
        used["show_selection"].assert_not_called()
        self.assertEqual(used["notify"].call_args.args, ("Speak: couldn't prepare the selection", "claude exited 1"))

    def test_the_panes_open_in_place_of_the_spinner(self):
        order = []
        self.run_worker(
            show_preparing=mock.Mock(side_effect=lambda label: order.append(("spinner", label))),
            close_preparing=mock.Mock(side_effect=lambda: order.append(("close",))),
            show_selection=mock.Mock(side_effect=lambda base: order.append(("panes",))),
        )
        self.assertEqual(order, [("spinner", "the selection"), ("panes",), ("close",)])

    def test_the_spinner_closes_when_preparing_fails(self):
        def broken(text, config, prompt, timeout):
            raise RuntimeError("claude exited 1")
            yield

        used = self.run_worker(rewrite_stream=broken)
        used["close_preparing"].assert_called_once_with()

    def test_a_kokoro_failure_is_reported_as_tts(self):
        def down(text, config):
            raise speak.urllib.error.URLError("connection refused")

        used = self.run_worker(synthesize_captioned=down)
        self.assertEqual(used["notify"].call_args.args[0], "Speak: TTS failed")
        used["show_selection"].assert_not_called()
        self.assertEqual(self.saved(), [])

    def test_a_stream_cut_off_mid_reply_is_reported(self):
        def cut(text, config):
            raise speak.http.client.IncompleteRead(b"")

        used = self.run_worker(synthesize_captioned=cut)
        self.assertEqual(used["notify"].call_args.args[0], "Speak: couldn't prepare the selection")
        used["show_selection"].assert_not_called()
        self.assertEqual(self.saved(), [])

    def test_a_speech_server_not_starting_is_reported(self):
        def fails(config):
            raise RuntimeError("docker start failed")

        used = self.run_worker(ensure_tts=fails)
        self.assertEqual(used["notify"].call_args.args,
                         ("Speak: couldn't start the speech server", "docker start failed"))
        self.assertEqual(self.rewrites, [])

    def test_a_rewrite_that_fails_once_playing_closes_the_panes_and_is_reported(self):
        def speech(deltas, config):
            for n in range(2):
                yield f"Block {n}.", b"\0" * 4800, [(0.0, f"Block {n}.")]
            raise RuntimeError("claude exited 1")

        closed = mock.Mock()
        used = self.run_worker(kokoro_speech=speech, close_audio_panes=closed)
        used["show_selection"].assert_called_once()
        closed.assert_called_once_with()
        self.assertEqual(used["notify"].call_args.args, ("Speak: couldn't prepare the selection", "claude exited 1"))
        self.assertEqual(self.saved(), [])


class WorkerAnswerTest(unittest.TestCase):
    CHOSEN = "First kept paragraph.\n\nSecond kept paragraph."

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "proj").mkdir()
        self.chosen = self.tmp / "chosen.md"
        self.chosen.write_text(self.CHOSEN)
        self.config = dict(KOKORO, spokenDir=str(self.tmp / "spoken"))
        self.rewrites = []

    def fake_rewrite(self, text, config, prompt, timeout):
        self.rewrites.append((text, prompt, timeout))
        return iter(["Two paragraphs. Said aloud."])

    def run_worker(self, path=None, **patches):
        fakes = dict(load_config=lambda: self.config, ensure_tts=lambda config: None,
                     synthesize_captioned=fake_captioned, rewrite_stream=self.fake_rewrite, FEED_WAIT=0.1)
        fakes.update(patches)
        mocks = {name: mock.DEFAULT for name in ("show_selection", "notify", "show_preparing", "close_preparing")
                 if name not in patches}
        # The paragraph picker starts the worker in the key pane's cwd.
        with mock.patch.object(speak.Path, "cwd", return_value=self.tmp / "proj"), \
                mock.patch.multiple(speak, **fakes), mock.patch.multiple(speak, **mocks) as used, \
                contextlib.redirect_stderr(io.StringIO()):
            speak.worker_answer(str(path or self.chosen))
        return used

    def test_saves_the_picked_text_as_a_selection_of_the_cwds_project(self):
        self.run_worker()
        folder = self.tmp / "spoken" / "proj"
        [txt] = folder.glob("selection-*.txt")
        self.assertRegex(txt.name, r"^selection-\d{4}-\d\d-\d\d-\d{6}\.txt$")
        self.assertEqual(txt.read_text(), self.CHOSEN)
        self.assertTrue(txt.with_suffix(".opus").exists())

    def test_rewrites_with_the_plan_prompt_and_the_answer_timeout(self):
        self.run_worker()
        self.assertEqual(self.rewrites, [(self.CHOSEN, speak.PLAN_PROMPT, 60)])

    def test_the_spinner_and_notification_name_the_answer(self):
        used = self.run_worker()
        used["show_preparing"].assert_called_once_with("the answer")
        self.assertEqual([c.args[0] for c in used["notify"].call_args_list], ["Speak: preparing the answer"])
        used["show_selection"].assert_called_once()

    def test_a_missing_file_is_reported_and_prepares_nothing(self):
        used = self.run_worker(path=self.tmp / "gone.md")
        self.assertEqual(used["notify"].call_args.args[0], "Speak: nothing to read")
        used["show_preparing"].assert_not_called()
        self.assertEqual(self.rewrites, [])

    def test_the_cli_runs_it(self):
        with mock.patch.object(speak, "worker_answer") as worker_answer:
            self.assertEqual(speak.main(["speak.py", "worker", "--answer", "/s/chosen.md"]), 0)
        worker_answer.assert_called_once_with("/s/chosen.md")


class PanesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.log = self.tmp / "log"
        self.live = self.tmp / "live"
        self.live.write_text("")
        self.env = {
            "HERDR_BIN_PATH": str(fake_command(self.tmp, "herdr", FAKE_HERDR_PANES)),
            "FAKE_LOG": str(self.log),
            "FAKE_LIVE": str(self.live),
            "HERDR_PLUGIN_ID": "speak",
            "SPEAK_TARGET_PANE": "w1",
            "HERDR_PANE_ID": "w2",
        }
        patches = [
            mock.patch.dict(os.environ, self.env),
            mock.patch.object(speak, "PANES_FILE", self.tmp / "panes.json"),
            mock.patch.object(speak, "player_socket", return_value=Path("/s/mpv.sock")),
            mock.patch.object(speak, "LIVE_AUDIO", self.tmp / "live.pcm"),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        (self.tmp / "live.lrc").write_text("[00:00.00]Hi.\n")

    def calls(self, prefix=""):
        return [line for line in self.log.read_text().splitlines() if line.startswith(prefix)]

    def saved(self, name, captions=True):
        """A saved base under the temp spoken folder, with its .lrc when captions is true."""
        base = self.tmp / "spoken" / "proj" / name
        base.parent.mkdir(parents=True, exist_ok=True)
        if captions:
            speak.spoken_file(base, ".lrc").write_text("[00:00.00]Hi.\n")
        return base

    def test_a_plan_opens_read_only_beside_the_pane_the_key_was_pressed_in(self):
        speak.show_plan("/work/proj/docs/plan.md")
        self.assertEqual(self.calls("plugin"), [
            "plugin pane open --plugin speak --entrypoint plan-view --placement split"
            " --direction right --cwd /work/proj/docs --env SPEAK_PLAN=/work/proj/docs/plan.md"
            " --no-focus --target-pane w1",
        ])

    def test_a_rewritten_plan_opens_its_spoken_text_as_a_second_tab(self):
        spoken = self.tmp / "plan.md"
        spoken.write_text("Spoken.\n")
        speak.show_plan("/work/proj/docs/plan.md", str(spoken))
        self.assertEqual(self.calls("plugin"), [
            "plugin pane open --plugin speak --entrypoint plan-view --placement split"
            " --direction right --cwd /work/proj/docs --env SPEAK_PLAN=/work/proj/docs/plan.md"
            f" --env SPEAK_SPOKEN={spoken} --no-focus --target-pane w1",
        ])

    def test_a_spoken_file_that_is_missing_is_left_out(self):
        speak.show_plan("/work/plan.md", str(self.tmp / "gone.md"))
        self.assertNotIn("SPEAK_SPOKEN", self.calls("plugin")[0])

    def test_the_same_plan_and_spoken_text_reuse_the_open_pane(self):
        spoken = self.tmp / "plan.md"
        spoken.write_text("Spoken.\n")
        speak.show_plan("/work/plan.md", str(spoken))
        speak.show_plan("/work/plan.md", str(spoken))
        self.assertEqual(len(self.calls("plugin")), 1)

    def test_other_spoken_text_reopens_the_pane(self):
        spoken, live = self.tmp / "plan.md", self.tmp / "live.md"
        spoken.write_text("Saved.\n")
        live.write_text("Live.\n")
        speak.show_plan("/work/plan.md")
        speak.show_plan("/work/plan.md", str(spoken))
        speak.show_plan("/work/plan.md", str(live))
        self.assertEqual(len(self.calls("plugin")), 3)
        self.assertEqual(self.calls("pane close"), ["pane close p1", "pane close p2"])
        self.assertIn(f"SPEAK_SPOKEN={live}", self.calls("plugin")[2])

    def test_the_same_plan_reuses_its_open_pane(self):
        speak.show_plan("/work/plan.md")
        speak.show_plan("/work/plan.md")
        self.assertEqual(len(self.calls("plugin")), 1)

    def test_a_plan_pane_you_closed_opens_again(self):
        speak.show_plan("/work/plan.md")
        self.live.write_text("")
        speak.show_plan("/work/plan.md")
        self.assertEqual(len(self.calls("plugin")), 2)

    def test_the_player_opens_under_the_plan(self):
        speak.show_plan("/work/plan.md")
        speak.open_player("/work/plan.md", Path("/s/plan.opus"), paused=True)
        self.assertEqual(self.calls("plugin")[-1],
            "plugin pane open --plugin speak --entrypoint plan-player --placement split"
            " --direction down --cwd /work --env SPEAK_AUDIO=/s/plan.opus --env SPEAK_SOCKET=/s/mpv.sock --env SPEAK_PAUSE=1"
            " --no-focus --target-pane p1")

    def test_the_captions_and_player_share_one_socket(self):
        audio = speak.spoken_file(self.saved("plan"), ".opus")
        speak.open_player("/work/plan.md", audio, paused=False)
        captions, player = self.calls("plugin")
        self.assertIn("--env SPEAK_SOCKET=/s/mpv.sock", captions)
        self.assertIn("--env SPEAK_SOCKET=/s/mpv.sock", player)

    def test_a_playing_player_has_no_pause_flag(self):
        speak.show_plan("/work/plan.md")
        speak.open_player("/work/plan.md", Path("/s/plan.opus"), paused=False)
        self.assertNotIn("SPEAK_PAUSE", self.calls("plugin")[-1])

    def test_a_new_player_replaces_the_old_one(self):
        speak.show_plan("/work/plan.md")
        speak.open_player("/work/plan.md", Path("/s/plan.opus"), paused=True)
        speak.open_player("/work/plan.md", Path("/s/plan.opus"), paused=False)
        self.assertEqual(self.calls("pane close"), ["pane close p2"])

    def test_a_different_plan_replaces_the_plan_and_player_panes(self):
        speak.show_plan("/work/a.md")
        speak.open_player("/work/a.md", Path("/s/a.opus"), paused=True)
        speak.show_plan("/work/b.md")
        self.assertEqual(sorted(self.calls("pane close")), ["pane close p1", "pane close p2"])
        self.assertIn("SPEAK_PLAN=/work/b.md", self.calls("plugin")[-1])

    def test_a_plan_with_captions_opens_them_between_the_plan_and_the_player(self):
        audio = speak.spoken_file(self.saved("docs--plan"), ".opus")
        speak.show_plan("/work/docs/plan.md")
        speak.open_player("/work/docs/plan.md", audio, paused=False)
        self.assertEqual(self.calls("plugin")[1:], [
            "plugin pane open --plugin speak --entrypoint captions --placement split --direction down"
            f" --cwd /work/docs --env SPEAK_LYRICS={audio.with_suffix('.lrc')} --env SPEAK_SOCKET=/s/mpv.sock --no-focus --target-pane p1",
            "plugin pane open --plugin speak --entrypoint plan-player --placement split --direction down"
            f" --cwd /work/docs --env SPEAK_AUDIO={audio} --env SPEAK_SOCKET=/s/mpv.sock --no-focus --target-pane p2",
        ])
        entry = {"plan": "/work/docs/plan.md"}
        self.assertEqual(json.loads(speak.PANES_FILE.read_text()), {
            "plan": dict(entry, pane="p1", spoken=None), "captions": dict(entry, pane="p2"), "player": dict(entry, pane="p3"),
        })

    def test_replaying_a_plan_replaces_its_captions_and_player(self):
        audio = speak.spoken_file(self.saved("plan"), ".opus")
        speak.show_plan("/work/plan.md")
        speak.open_player("/work/plan.md", audio, paused=False)
        speak.open_player("/work/plan.md", audio, paused=False)
        self.assertEqual(sorted(self.calls("pane close")), ["pane close p2", "pane close p3"])

    def test_without_a_plan_pane_the_player_opens_beside_the_key_pane(self):
        speak.open_player("/work/plan.md", Path("/s/plan.opus"), paused=True)
        self.assertIn("--direction right", self.calls("plugin")[-1])
        self.assertTrue(self.calls("plugin")[-1].endswith("--target-pane w1"))

    def test_the_paragraph_picker_opens_focused_beside_the_key_pane_replacing_the_audio_panes(self):
        speak.show_plan("/work/a.md")
        speak.open_player("/work/a.md", Path("/s/a.opus"), paused=False)
        speak.open_paragraphs(Path("/work/proj"))
        self.assertEqual(sorted(self.calls("pane close")), ["pane close p1", "pane close p2"])
        self.assertEqual(self.calls("plugin")[-1],
            "plugin pane open --plugin speak --entrypoint paragraphs --placement split --direction right"
            " --cwd /work/proj --env SPEAK_TARGET_PANE=w1 --focus --target-pane w1")
        self.assertEqual(json.loads(speak.PANES_FILE.read_text()), {})

    def test_preparing_opens_a_spinner_pane_where_the_panes_will_go(self):
        speak.show_preparing("the selection")
        self.assertEqual(self.calls("plugin"), [
            "plugin pane open --plugin speak --entrypoint preparing --placement split --direction right"
            f" --cwd {Path.home()} --env SPEAK_LABEL=the selection --no-focus --target-pane w1",
        ])

    def test_preparing_targets_the_key_pane_without_a_picker(self):
        with mock.patch.dict(os.environ):
            del os.environ["SPEAK_TARGET_PANE"]
            speak.show_preparing("the selection")
        self.assertTrue(self.calls("plugin")[-1].endswith("--target-pane w2"))

    def test_preparing_replaces_open_panes(self):
        speak.show_plan("/work/a.md")
        speak.open_player("/work/a.md", Path("/s/a.opus"), paused=False)
        speak.show_preparing("the plan")
        self.assertEqual(sorted(self.calls("pane close")), ["pane close p1", "pane close p2"])

    def test_the_finished_panes_replace_the_spinner(self):
        speak.show_preparing("the selection")
        speak.show_selection(self.saved("selection-1"))
        self.assertEqual(self.calls("pane close"), ["pane close p1"])
        speak.show_preparing("the plan")
        speak.show_plan("/work/a.md")
        self.assertIn("pane close p5", self.calls("pane close"))

    def test_close_preparing_closes_only_the_spinner(self):
        speak.show_preparing("the selection")
        speak.close_preparing()
        self.assertEqual(self.calls("pane close"), ["pane close p1"])
        self.assertEqual(json.loads(speak.PANES_FILE.read_text()), {})

    def test_close_stops_speech_and_closes_every_audio_pane(self):
        speak.show_selection(self.saved("selection-1"))
        with mock.patch.object(speak, "stop") as stop:
            speak.close_panes()
        stop.assert_called_once_with()
        self.assertEqual(sorted(self.calls("pane close")), ["pane close p1", "pane close p2", "pane close p3"])
        self.assertEqual(json.loads(speak.PANES_FILE.read_text()), {})

    def test_close_skips_panes_already_closed_by_hand(self):
        speak.show_selection(self.saved("selection-1"))
        self.live.write_text("")
        with mock.patch.object(speak, "stop"):
            speak.close_panes()
        self.assertEqual(self.calls("pane close"), [])
        self.assertEqual(json.loads(speak.PANES_FILE.read_text()), {})

    def test_the_cli_command_closes_the_panes(self):
        with mock.patch.object(speak, "close_panes") as close:
            self.assertEqual(speak.main(["speak.py", "close"]), 0)
        close.assert_called_once_with()

    def test_a_failure_is_reported(self):
        failing = fake_command(self.tmp, "herdr-fails", "#!/bin/sh\necho 'no such pane' >&2\nexit 1\n")
        with mock.patch.dict(os.environ, {"HERDR_BIN_PATH": str(failing)}), \
                mock.patch.object(speak, "notify") as notify:
            speak.show_plan("/work/plan.md")
        notify.assert_called_once_with("Speak: couldn't open a pane", "no such pane")

    def test_a_selection_opens_its_text_captions_and_player_in_a_column(self):
        base = self.saved("selection-1")
        with mock.patch.dict(os.environ):
            del os.environ["SPEAK_TARGET_PANE"]  # the selection action runs in the key pane
            speak.show_selection(base)
        folder = base.parent
        self.assertEqual(self.calls("plugin"), [
            "plugin pane open --plugin speak --entrypoint plan-view --placement split --direction right"
            f" --cwd {folder} --env SPEAK_PLAN={folder}/selection-1.txt"
            f" --env SPEAK_SPOKEN={self.tmp}/live.md --no-focus --target-pane w2",
            "plugin pane open --plugin speak --entrypoint captions --placement split --direction down"
            f" --cwd {folder} --env SPEAK_LYRICS={self.tmp}/live.lrc --env SPEAK_SOCKET=/s/mpv.sock --no-focus --target-pane p1",
            "plugin pane open --plugin speak --entrypoint plan-player --placement split --direction down"
            f" --cwd {folder} --env SPEAK_AUDIO={self.tmp}/live.pcm --env SPEAK_SOCKET=/s/mpv.sock --no-focus --target-pane p2",
        ])
        entry = {"plan": f"{folder}/selection-1.txt"}
        self.assertEqual(json.loads(speak.PANES_FILE.read_text()), {
            "plan": dict(entry, pane="p1"), "captions": dict(entry, pane="p2"), "player": dict(entry, pane="p3"),
        })

    def test_picked_paragraphs_open_beside_the_agent_pane_not_the_picker(self):
        # From the paragraph picker, HERDR_PANE_ID (w2) is the picker, which has closed.
        speak.show_selection(self.saved("selection-1"))
        self.assertTrue(self.calls("plugin")[0].endswith("--target-pane w1"))

    def test_a_selection_replaces_an_open_plan_and_its_player(self):
        speak.show_plan("/work/a.md")
        speak.open_player("/work/a.md", Path("/s/a.opus"), paused=False)
        speak.show_selection(self.saved("selection-1"))
        self.assertEqual(sorted(self.calls("pane close")), ["pane close p1", "pane close p2"])

    def test_a_new_selection_replaces_the_last_one(self):
        speak.show_selection(self.saved("selection-1"))
        speak.show_selection(self.saved("selection-2"))
        self.assertEqual(sorted(self.calls("pane close")), ["pane close p1", "pane close p2", "pane close p3"])

    def test_a_plan_replaces_an_open_selection(self):
        speak.show_selection(self.saved("selection-1"))
        speak.show_plan("/work/a.md")
        self.assertEqual(sorted(self.calls("pane close")), ["pane close p1", "pane close p2", "pane close p3"])
        self.assertIn("SPEAK_PLAN=/work/a.md", self.calls("plugin")[-1])

    def test_a_selection_whose_captions_pane_fails_puts_the_player_under_the_text(self):
        script = FAKE_HERDR_PANES.replace(
            '"plugin pane")\n', '"plugin pane")\n        case "$*" in *"--entrypoint captions"*) echo boom >&2; exit 1 ;; esac\n')
        flaky = fake_command(self.tmp, "herdr-flaky", script)
        with mock.patch.dict(os.environ, {"HERDR_BIN_PATH": str(flaky)}), mock.patch.object(speak, "notify"):
            speak.show_selection(self.saved("selection-1"))
        self.assertTrue(self.calls("plugin")[-1].endswith("--target-pane p1"))
        self.assertIn("--entrypoint plan-player", self.calls("plugin")[-1])
        entry = {"plan": str(self.tmp / "spoken" / "proj" / "selection-1.txt")}
        self.assertEqual(json.loads(speak.PANES_FILE.read_text()), {
            "plan": dict(entry, pane="p1"), "player": dict(entry, pane="p2"),
        })

    def test_a_selection_whose_text_pane_fails_opens_nothing_else(self):
        failing = fake_command(self.tmp, "herdr-fails", "#!/bin/sh\necho 'no such pane' >&2\nexit 1\n")
        with mock.patch.dict(os.environ, {"HERDR_BIN_PATH": str(failing)}), \
                mock.patch.object(speak, "notify") as notify:
            speak.show_selection(self.saved("selection-1"))
        notify.assert_called_once_with("Speak: couldn't open a pane", "no such pane")


class PlayerCommandTest(unittest.TestCase):
    def test_mpv_stays_open_with_a_progress_bar(self):
        command = speak.player_command("/s/plan.opus", paused=False, socket_path="/s/mpv.sock")
        self.assertEqual(command[0], "mpv")
        self.assertEqual(command[-1], "/s/plan.opus")
        for flag in ("--no-video", "--keep-open=yes", "--term-osd-bar"):
            self.assertIn(flag, command)
        self.assertNotIn("--pause", command)

    def test_paused_starts_paused(self):
        self.assertIn("--pause", speak.player_command("/s/plan.opus", paused=True, socket_path="/s/mpv.sock"))

    def test_mpv_answers_on_the_socket_the_captions_ask(self):
        self.assertIn("--input-ipc-server=/s/mpv.sock",
                      speak.player_command("/s/plan.opus", paused=False, socket_path="/s/mpv.sock"))

    def test_each_player_gets_its_own_socket_in_the_state_dir(self):
        first, second = speak.player_socket(), speak.player_socket()
        self.assertNotEqual(first, second)
        self.assertEqual(first.parent, speak.STATE_DIR)
        self.assertEqual(first.suffix, ".sock")

    def test_the_player_pane_runs_mpv_with_its_socket(self):
        env = {"SPEAK_AUDIO": "/s/plan.opus", "SPEAK_SOCKET": "/s/mpv.sock"}
        with mock.patch.dict(os.environ, env), mock.patch.object(speak.os, "execvp") as execvp:
            speak.run_player()
        execvp.assert_called_once_with("mpv", speak.player_command("/s/plan.opus", False, "/s/mpv.sock"))

    def test_the_live_fifo_is_read_as_raw_pcm_with_room_to_seek_back(self):
        command = speak.player_command(speak.LIVE_AUDIO, paused=False, socket_path="/s/mpv.sock")
        for flag in ("--demuxer=rawaudio", "--demuxer-rawaudio-rate=24000", "--demuxer-rawaudio-channels=mono",
                     "--demuxer-rawaudio-format=s16le", "--cache=yes", "--demuxer-max-back-bytes=1GiB"):
            self.assertIn(flag, command)
        self.assertEqual(command[-1], str(speak.LIVE_AUDIO))

    def test_the_live_player_loads_no_scripts_that_would_read_the_fifo_too(self):
        # mpv-mpris opens the file as well; on a FIFO it took about half the audio.
        self.assertIn("--load-scripts=no", speak.player_command(speak.LIVE_AUDIO, False, "/s/mpv.sock"))

    def test_saved_audio_plays_as_a_file(self):
        command = speak.player_command("/s/plan.opus", False, "/s/mpv.sock")
        self.assertNotIn("--demuxer=rawaudio", command)
        self.assertNotIn("--load-scripts=no", command)


class FeedTest(unittest.TestCase):
    def setUp(self):
        self.fifo = Path(tempfile.mkdtemp()) / "live.pcm"
        patch = mock.patch.object(speak, "FEED_WAIT", 5)
        patch.start()
        self.addCleanup(patch.stop)

    def player(self, keep=None):
        """Read the FIFO in a thread, as mpv does; with keep, quit after that many bytes. Returns (bytes read, thread)."""
        heard = bytearray()

        def read():
            with open(self.fifo, "rb") as fifo:
                heard.extend(fifo.read(keep) if keep else fifo.read())

        thread = threading.Thread(target=read, daemon=True)
        thread.start()
        return heard, thread

    def test_it_makes_a_fifo_in_place_of_whatever_was_there(self):
        self.fifo.write_text("stale")
        speak.Feed(self.fifo)
        self.assertTrue(stat.S_ISFIFO(self.fifo.stat().st_mode))

    def test_the_player_hears_every_chunk_in_order_then_the_end(self):
        feed = speak.Feed(self.fifo)
        feed.add(b"one")  # queued before the player opens
        heard, thread = self.player()
        feed.start()
        feed.add(b"two")
        feed.end()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "the player never saw the end")
        self.assertEqual(bytes(heard), b"onetwo")

    def test_a_player_that_quits_ends_the_feed_quietly(self):
        feed = speak.Feed(self.fifo)
        heard, thread = self.player(keep=3)
        feed.start()
        feed.add(b"one")
        thread.join(5)
        feed.add(b"\0" * 1_000_000)  # more than the pipe holds: the write fails with EPIPE
        feed.end()
        self.assertEqual(bytes(heard), b"one")

    def test_with_no_player_it_gives_up_after_the_wait(self):
        with mock.patch.object(speak, "FEED_WAIT", 0.2), contextlib.redirect_stderr(io.StringIO()) as note:
            feed = speak.Feed(self.fifo)
            feed.start()
            feed.add(b"x")
            started = time.monotonic()
            feed.end()
        self.assertLess(time.monotonic() - started, 2)
        self.assertIn("never opened", note.getvalue())



class ViewCommandTest(unittest.TestCase):
    def test_a_plan_alone_opens_read_only_as_markdown_as_before(self):
        self.assertEqual(speak.view_command("/w/plan.md", None),
                         ["nvim", "-R", "-c", "set filetype=markdown", "/w/plan.md"])

    def test_a_spoken_rewrite_opens_as_a_second_tab_labelled_and_switched_by_tab(self):
        command = speak.view_command("/s/sel.txt", "/s/sel.md")
        self.assertEqual(command[:4], ["nvim", "-R", "-c", "set filetype=markdown"])
        self.assertEqual(command[-3:], ["-p", "/s/sel.txt", "/s/sel.md"])
        self.assertIn("set showtabline=2", command)
        self.assertIn("nnoremap <Tab> gt", command)
        [tabline] = [arg for arg in command if arg.startswith("let &tabline")]
        self.assertIn("Original", tabline)
        self.assertIn("Spoken", tabline)

    @unittest.skipUnless(shutil.which("nvim"), "nvim not installed")
    def test_nvim_opens_both_read_only_as_markdown(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "sel.txt").write_text("# Picked\n")
            (folder / "sel.md").write_text("Spoken.\n")
            out = folder / "out"
            command = speak.view_command(str(folder / "sel.txt"), str(folder / "sel.md"))
            probe = (f"redir! > {out} | echo tabpagenr('$') &ft &readonly maparg('<Tab>', 'n')"
                     " | tabnext | echo tabpagenr() &ft &readonly | redir END")
            subprocess.run([command[0], "--headless", *command[1:-3], "-c", probe, "-c", "qa!", *command[-3:]],
                           capture_output=True, timeout=10, check=False)
            self.assertEqual(out.read_text().split(), ["2", "markdown", "1", "gt", "2", "markdown", "1"])

    @unittest.skipUnless(shutil.which("nvim"), "nvim not installed")
    def test_nvim_shows_the_spoken_text_as_it_grows(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "sel.txt").write_text("# Picked\n")
            spoken = folder / "live.md"
            spoken.write_text("Block 1.\n")
            out = folder / "out"
            command = speak.view_command(str(folder / "sel.txt"), str(spoken))

            def grow():
                time.sleep(1)
                partial = folder / "live.md.part"
                partial.write_text("Block 1.\n\nBlock 2.\n")
                partial.replace(spoken)  # replaced whole, as render does

            threading.Thread(target=grow, daemon=True).start()
            probe = f"tabnext | redir! > {out} | echo getline('$') &modified | redir END"
            subprocess.run([command[0], "--headless", *command[1:-3], "-c", "sleep 2500m", "-c", probe,
                            "-c", "qa!", *command[-3:]], capture_output=True, timeout=15, check=False)
            self.assertEqual(out.read_text().split(), ["Block", "2.", "0"])

    def test_the_pane_becomes_nvim_with_both_files(self):
        with mock.patch.dict(os.environ, {"SPEAK_PLAN": "/s/sel.txt", "SPEAK_SPOKEN": "/s/sel.md"}), \
                mock.patch.object(speak.os, "execvp") as execvp:
            speak.run_view()
        execvp.assert_called_once_with("nvim", speak.view_command("/s/sel.txt", "/s/sel.md"))

    def test_without_a_spoken_file_the_pane_opens_the_plan_alone(self):
        with mock.patch.dict(os.environ, {"SPEAK_PLAN": "/w/plan.md"}), \
                mock.patch.object(speak.os, "execvp") as execvp:
            os.environ.pop("SPEAK_SPOKEN", None)
            speak.run_view()
        execvp.assert_called_once_with("nvim", speak.view_command("/w/plan.md", None))

    def test_a_missing_nvim_is_reported(self):
        with mock.patch.dict(os.environ, {"SPEAK_PLAN": "/w/plan.md"}), \
                mock.patch.object(speak.os, "execvp", side_effect=FileNotFoundError("nvim")), \
                mock.patch.object(speak, "notify") as notify:
            speak.run_view()
        self.assertEqual(notify.call_args.args[0], "Speak: nvim not found")

    def test_the_cli_runs_it(self):
        with mock.patch.object(speak, "run_view") as run:
            self.assertEqual(speak.main(["speak.py", "view"]), 0)
        run.assert_called_once_with()


class PreparingLineTest(unittest.TestCase):
    def test_shows_the_spinner_frame_what_is_preparing_and_the_seconds(self):
        self.assertEqual(speak.preparing_line("the selection", 7, "⠹"), " ⠹ Preparing the selection… 7s")

    def test_cancel_hint_names_the_key_that_started_it(self):
        self.assertIn("prefix+shift+a", speak.cancel_hint("the selection"))
        self.assertIn("prefix+shift+v", speak.cancel_hint("the plan"))
        self.assertIn("prefix+shift+v", speak.cancel_hint("the answer"))


def fake_mpv(test, replies):
    """A Unix socket answering every connection with replies, one JSON line each; returns its path and the requests."""
    path = Path(tempfile.mkdtemp()) / "mpv.sock"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen()
    requests = []

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                requests.append(conn.makefile().readline())
                conn.sendall("".join(json.dumps(reply) + "\n" for reply in replies).encode())

    threading.Thread(target=serve, daemon=True).start()
    test.addCleanup(server.close)
    return path, requests


EARLIER, CURRENT, PLAIN = "\x1b[2m", "\x1b[1;33m", "\x1b[0m"


class CaptionsTest(unittest.TestCase):
    def test_an_lrc_is_read_as_seconds_and_lines_skipping_anything_else(self):
        text = "[00:01.50]One.\n\nnot a caption\n[01:02.25]Two.\n[00:03.00]\n"
        self.assertEqual(speak.parse_lrc(text), [(1.5, "One."), (62.25, "Two."), (3.0, "")])

    def test_what_lrc_text_writes_reads_back(self):
        captions = [(0.0, "One."), (1.1, "Two.")]
        self.assertEqual(speak.parse_lrc(speak.lrc_text(captions)), captions)

    def test_the_current_caption_is_the_last_to_start_by_then(self):
        captions = [(0.0, "One."), (1.5, "Two."), (3.0, "Three.")]
        self.assertEqual(speak.current_caption(captions, 0.0), 0)
        self.assertEqual(speak.current_caption(captions, 1.49), 0)
        self.assertEqual(speak.current_caption(captions, 1.5), 1)
        self.assertEqual(speak.current_caption(captions, 99), 2)
        self.assertEqual(speak.current_caption([(0.5, "Late.")], 0.1), -1)
        self.assertEqual(speak.current_caption(captions, None), -1)

    def test_earlier_lines_are_faint_and_the_current_one_bold_as_before(self):
        captions = [(0.0, "One."), (1.0, "Two."), (2.0, "Three.")]
        self.assertEqual(speak.caption_rows(captions, 1, 40, 10),
                         [f"{EARLIER}One.{PLAIN}", f"{CURRENT}Two.{PLAIN}", "Three."])

    def test_long_lines_wrap_to_the_pane(self):
        self.assertEqual(speak.caption_rows([(0.0, "one two three")], 0, 7, 10),
                         [f"{CURRENT}one two{PLAIN}", f"{CURRENT}three{PLAIN}"])

    def test_the_current_line_stays_mid_pane_once_the_lines_overflow_it(self):
        captions = [(float(n), f"L{n}") for n in range(10)]
        self.assertEqual(speak.caption_rows(captions, 6, 40, 4),
                         [f"{EARLIER}L4{PLAIN}", f"{EARLIER}L5{PLAIN}", f"{CURRENT}L6{PLAIN}", "L7"])

    def test_before_anything_plays_the_first_lines_show_plain(self):
        captions = [(float(n), f"L{n}") for n in range(10)]
        self.assertEqual(speak.caption_rows(captions, -1, 40, 3), ["L0", "L1", "L2"])

    def test_mpvs_time_comes_from_its_socket_past_any_event_lines(self):
        path, requests = fake_mpv(self, [{"event": "playback-restart"},
                                         {"data": 12.5, "request_id": 1, "error": "success"}])
        self.assertEqual(speak.mpv_time(path), 12.5)
        self.assertEqual(json.loads(requests[0]), {"command": ["get_property", "time-pos"], "request_id": 1})

    def test_no_time_while_mpv_has_no_position_or_isnt_there(self):
        path, _ = fake_mpv(self, [{"request_id": 1, "error": "property unavailable"}])
        self.assertIsNone(speak.mpv_time(path))
        self.assertIsNone(speak.mpv_time(Path(tempfile.mkdtemp()) / "gone.sock"))

    def test_each_frame_reads_the_lrc_again_so_new_blocks_appear(self):
        lyrics = Path(tempfile.mkdtemp()) / "live.lrc"
        lyrics.write_text("[00:00.00]One.\n")
        path, _ = fake_mpv(self, [{"data": 1.2, "request_id": 1, "error": "success"}])
        size = os.terminal_size((40, 10))
        self.assertEqual(speak.caption_frame(lyrics, path, size), [f"{CURRENT}One.{PLAIN}"])
        lyrics.write_text("[00:00.00]One.\n[00:01.00]Two.\n")
        self.assertEqual(speak.caption_frame(lyrics, path, size), [f"{EARLIER}One.{PLAIN}", f"{CURRENT}Two.{PLAIN}"])

    def test_a_missing_lrc_or_player_shows_what_it_can(self):
        size = os.terminal_size((40, 10))
        gone = Path(tempfile.mkdtemp())
        self.assertEqual(speak.caption_frame(gone / "live.lrc", gone / "mpv.sock", size), [])
        (gone / "live.lrc").write_text("[00:00.00]One.\n")
        self.assertEqual(speak.caption_frame(gone / "live.lrc", gone / "mpv.sock", size), ["One."])


class PickTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.plan = self.tmp / "plan.md"
        self.plan.write_text("# Plan")
        past = time.time() - 60
        os.utime(self.plan, (past, past))
        self.config = dict(speak.DEFAULTS, spokenDir=str(self.tmp / "spoken"))

    def pick(self, fzf):
        real_run, self.fzf_calls = subprocess.run, []

        def run(command, *args, **kwargs):
            if command[0] != "fzf":
                return real_run(command, *args, **kwargs)
            self.fzf_calls.append((command, kwargs))
            return fzf

        with mock.patch.object(speak, "load_config", return_value=self.config), \
                mock.patch.object(speak.Path, "cwd", return_value=self.tmp), \
                mock.patch.object(speak.subprocess, "run", side_effect=run), \
                mock.patch.object(speak, "stop"), \
                mock.patch.object(speak, "start_worker") as self.start, \
                mock.patch.object(speak, "show_plan") as self.show, \
                mock.patch.object(speak, "open_player") as self.player:
            speak.pick_plan()

    def chosen(self):
        return subprocess.CompletedProcess([], 0, stdout=f"{self.plan}\t2026-09-30 10:00  plan.md\n")

    def test_a_new_plan_is_handed_to_a_worker_to_prepare(self):
        self.pick(self.chosen())
        [(command, kwargs)] = self.fzf_calls
        self.assertIn(str(self.plan), kwargs["input"])
        self.start.assert_called_once_with(["--plan", str(self.plan)])
        self.show.assert_not_called()  # the worker shows it once the audio is ready
        self.player.assert_not_called()

    def test_a_plan_with_saved_audio_plays_in_the_player(self):
        audio = speak.spoken_file(speak.spoken_base(self.plan, self.config), ".opus")
        audio.parent.mkdir(parents=True)
        audio.write_bytes(b"x")
        self.pick(self.chosen())
        self.show.assert_called_once_with(
            str(self.plan), str(speak.spoken_file(speak.spoken_base(self.plan, self.config), ".md")))
        self.player.assert_called_once_with(str(self.plan), audio, paused=False)
        self.start.assert_not_called()

    def test_a_missing_fzf_is_reported(self):
        with mock.patch.object(speak, "load_config", return_value=self.config), \
                mock.patch.object(speak.Path, "cwd", return_value=self.tmp), \
                mock.patch.object(speak.subprocess, "run", side_effect=FileNotFoundError("fzf")), \
                mock.patch.object(speak, "notify") as notify, \
                mock.patch.object(speak, "start_worker") as start:
            speak.pick_plan()
        notify.assert_called_once_with("Speak: fzf not found", "Install fzf to pick a plan.")
        start.assert_not_called()

    def test_escape_starts_nothing(self):
        self.pick(subprocess.CompletedProcess([], 130, stdout=""))
        self.start.assert_not_called()
        self.show.assert_not_called()
        self.player.assert_not_called()


class PickModeTest(unittest.TestCase):
    def pick(self, stdout="", returncode=0, error=None):
        self.calls = []

        def run(command, *args, **kwargs):
            self.calls.append((command, kwargs))
            if error:
                raise error
            return subprocess.CompletedProcess(command, returncode, stdout=stdout)

        with mock.patch.object(speak.subprocess, "run", side_effect=run), \
                mock.patch.multiple(speak, pick_plan=mock.DEFAULT, pick_answer=mock.DEFAULT,
                                    notify=mock.DEFAULT) as used:
            speak.pick()
        return used

    def test_offers_files_then_the_last_answer_without_a_search_box(self):
        self.pick(returncode=130)
        [(command, kwargs)] = self.calls
        self.assertEqual(command[0], "fzf")
        self.assertIn("--no-input", command)
        self.assertEqual(kwargs["input"], "Files\nLast answer")

    def test_files_runs_the_plan_picker(self):
        used = self.pick("Files\n")
        used["pick_plan"].assert_called_once_with()
        used["pick_answer"].assert_not_called()

    def test_last_answer_runs_the_paragraph_picker(self):
        used = self.pick("Last answer\n")
        used["pick_answer"].assert_called_once_with()
        used["pick_plan"].assert_not_called()

    def test_escape_runs_neither(self):
        used = self.pick(returncode=130)
        used["pick_plan"].assert_not_called()
        used["pick_answer"].assert_not_called()

    def test_a_missing_fzf_is_reported(self):
        used = self.pick(error=FileNotFoundError("fzf"))
        used["notify"].assert_called_once_with("Speak: fzf not found", "Install fzf to pick a plan.")
        used["pick_plan"].assert_not_called()


class PickAnswerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.answer = self.tmp / "answer.md"
        patch = mock.patch.object(speak, "ANSWER_FILE", self.answer)
        patch.start()
        self.addCleanup(patch.stop)

    def pick(self, last_answer):
        with mock.patch.dict(os.environ, {"SPEAK_TARGET_PANE": "agent-1"}), \
                mock.patch.object(speak.Path, "cwd", return_value=Path("/work/proj")), \
                mock.patch.multiple(speak, last_answer=last_answer, open_paragraphs=mock.DEFAULT,
                                    notify=mock.DEFAULT) as used:
            speak.pick_answer()
        return used

    def test_the_key_panes_answer_is_saved_and_the_paragraph_picker_opens(self):
        last_answer = mock.Mock(return_value="Note.\n\nAnswer.")
        used = self.pick(last_answer)
        last_answer.assert_called_once_with("agent-1")
        self.assertEqual(self.answer.read_text(), "Note.\n\nAnswer.")
        used["open_paragraphs"].assert_called_once_with(Path("/work/proj"))

    def test_no_answer_is_reported_and_opens_nothing(self):
        used = self.pick(mock.Mock(side_effect=RuntimeError("The agent hasn't written an answer yet.")))
        used["notify"].assert_called_once_with("Speak: nothing to read", "The agent hasn't written an answer yet.")
        used["open_paragraphs"].assert_not_called()


class RunParagraphsTest(unittest.TestCase):
    ANSWER = "Interim note.\n\nThe real answer.\n\n```sh\nmake\n\nmake test\n```"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.answer = self.tmp / "answer.md"
        self.answer.write_text(self.ANSWER)
        self.chosen = self.tmp / "chosen.md"
        for patch in (mock.patch.object(speak, "ANSWER_FILE", self.answer),
                      mock.patch.object(speak, "CHOSEN_FILE", self.chosen)):
            patch.start()
            self.addCleanup(patch.stop)

    def run_picker(self, fzf=None, error=None):
        self.fzf_calls = []

        def run(command, *args, **kwargs):
            self.fzf_calls.append((command, kwargs))
            if error:
                raise error
            return fzf

        with mock.patch.object(speak.subprocess, "run", side_effect=run), \
                mock.patch.multiple(speak, stop=mock.DEFAULT, start_worker=mock.DEFAULT, notify=mock.DEFAULT) as used:
            speak.run_paragraphs()
        return used

    def test_every_paragraph_is_offered_numbered(self):
        self.run_picker(subprocess.CompletedProcess([], 130, stdout=""))
        [(command, kwargs)] = self.fzf_calls
        self.assertEqual(command, speak.paragraph_command())
        self.assertEqual(kwargs["input"], speak.paragraph_input(speak.paragraphs(self.ANSWER)))

    def test_enter_speaks_the_ticked_paragraphs_in_order(self):
        used = self.run_picker(subprocess.CompletedProcess([], 0, stdout="2\x001\x00"))
        self.assertEqual(self.chosen.read_text(), "The real answer.\n\n```sh\nmake\n\nmake test\n```")
        used["stop"].assert_called_once_with()
        used["start_worker"].assert_called_once_with(["--answer", str(self.chosen)])

    def test_escape_speaks_nothing(self):
        used = self.run_picker(subprocess.CompletedProcess([], 130, stdout=""))
        used["start_worker"].assert_not_called()
        self.assertFalse(self.chosen.exists())

    def test_a_missing_fzf_is_reported(self):
        used = self.run_picker(error=FileNotFoundError("fzf"))
        used["notify"].assert_called_once_with("Speak: fzf not found", "Install fzf to pick paragraphs.")
        used["start_worker"].assert_not_called()

    def test_a_missing_answer_is_reported(self):
        self.answer.unlink()
        used = self.run_picker(subprocess.CompletedProcess([], 0, stdout="0\x00"))
        self.assertEqual(used["notify"].call_args.args[0], "Speak: nothing to read")
        self.assertEqual(self.fzf_calls, [])

    def test_all_are_ticked_and_space_toggles_without_a_search_box(self):
        command = speak.paragraph_command()
        for flag in ("--multi", "--read0", "--print0", "--no-input"):
            self.assertIn(flag, command)
        binds = [command[i + 1] for i, arg in enumerate(command) if arg == "--bind"]
        self.assertIn("load:select-all", binds)
        self.assertIn("space:toggle", binds)
        self.assertEqual(command[command.index("--accept-nth") + 1], "1")
        self.assertEqual(command[command.index("--with-shell") + 1], "sh -c")

    def test_the_cli_runs_it(self):
        with mock.patch.object(speak, "run_paragraphs") as run:
            self.assertEqual(speak.main(["speak.py", "paragraphs"]), 0)
        run.assert_called_once_with()


class ManifestTest(unittest.TestCase):
    def setUp(self):
        import tomllib
        self.manifest = tomllib.loads((ROOT / "herdr-plugin.toml").read_text())

    def test_the_selection_action_runs_in_panes_and_the_selection_menu(self):
        [action] = [a for a in self.manifest["actions"] if a["id"] == "selection"]
        self.assertEqual(action["command"], ["python3", "speak.py", "selection"])
        self.assertEqual(sorted(action["contexts"]), ["pane", "selection"])

    def test_the_text_pane_runs_speak_view_and_names_tab(self):
        # Plans and a selection's original text (a .txt of an agent's markdown) share it.
        self.assertNotIn("text-view", [p["id"] for p in self.manifest["panes"]])
        [pane] = [p for p in self.manifest["panes"] if p["id"] == "plan-view"]
        self.assertTrue(pane["command"][-1].endswith('speak.py" view'))
        self.assertIn("tab", pane["title"])

    def test_the_actions_are_stop_close_plan_selection_and_shutdown(self):
        # speak.last and speak.last-verbatim are gone: Last answer in speak.plan replaces them.
        self.assertEqual(sorted(a["id"] for a in self.manifest["actions"]),
                         ["close", "plan", "selection", "shutdown", "stop"])

    def test_the_shutdown_action_runs_speak_shutdown(self):
        [action] = [a for a in self.manifest["actions"] if a["id"] == "shutdown"]
        self.assertEqual(action["command"], ["python3", "speak.py", "shutdown"])

    def test_the_close_action_runs_speak_close(self):
        [action] = [a for a in self.manifest["actions"] if a["id"] == "close"]
        self.assertEqual(action["command"], ["python3", "speak.py", "close"])

    def test_the_preparing_pane_runs_speak_preparing(self):
        [pane] = [p for p in self.manifest["panes"] if p["id"] == "preparing"]
        self.assertTrue(pane["command"][-1].endswith('speak.py" preparing'))

    def test_the_captions_pane_runs_speak_captions(self):
        [pane] = [p for p in self.manifest["panes"] if p["id"] == "captions"]
        self.assertTrue(pane["command"][-1].endswith('speak.py" captions'))

    def test_requires_the_herdr_the_selection_context_was_checked_on(self):
        self.assertEqual(self.manifest["min_herdr_version"], "0.9.1")

    def test_the_paragraphs_pane_is_a_split_running_speak_paragraphs(self):
        [pane] = [p for p in self.manifest["panes"] if p["id"] == "paragraphs"]
        self.assertEqual(pane["placement"], "split")
        self.assertTrue(pane["command"][-1].endswith('speak.py" paragraphs'))


class SpeechTextTest(unittest.TestCase):
    """Ported from talk-back's helper/speechText.spec.ts."""

    def test_markdown_is_removed_and_code_skipped(self):
        self.assertEqual(speak.strip_inline_markdown("Hi\n**one** [two](http://x)\n```js\nx()\n```\nDone."),
                         "Hi\none two\n\nDone.")  # the skipped code leaves a paragraph break
        self.assertEqual(speak.strip_inline_markdown("One.\n\n- two"), "One.\n\n- two")  # the break stays
        self.assertEqual(speak.strip_inline_markdown("One.\n\n\n\nTwo.\n\n"), "One.\n\nTwo.\n\n")

    def test_sentences_split_on_end_punctuation(self):
        self.assertEqual(speak.split_sentences("Hi there. How are you? Good!  "), ["Hi there.", "How are you?", "Good!"])
        self.assertEqual(speak.split_sentences("No end"), ["No end"])
        self.assertEqual(speak.split_sentences("Say \"it's fine.\" Then wait (a bit.) Ok."),
                         ["Say \"it's fine.\"", "Then wait (a bit.)", "Ok."])

    def test_finished_sentences_split_off_from_the_one_still_being_written(self):
        f = speak.finished_sentences
        self.assertEqual(f("Hi there. How are"), ("Hi there. ", "How are"))
        self.assertEqual(f("Hi there."), ("", "Hi there."))  # the next piece may be "5"
        self.assertEqual(f("Hi there.\n\n"), ("", "Hi there.\n\n"))  # a paragraph, or a list?
        self.assertEqual(f('He said "go." Then'), ('He said "go." ', "Then"))
        self.assertEqual(f("No end"), ("", "No end"))
        self.assertEqual(f("See:\n```\nx. y\n"), ("", "See:\n```\nx. y\n"))  # not inside code
        self.assertEqual(f("```\nx. y\n``` Done. Next"), ("```\nx. y\n``` Done. ", "Next"))

    def test_sentences_are_marked_where_a_paragraph_or_the_reply_ends(self):
        self.assertEqual(speak.to_sentences("One. Two.\n\nThree. ", False),
                         [("One.", False), ("Two.", True), ("Three.", False)])
        self.assertEqual(speak.to_sentences("Four.", True), [("Four.", True)])


class TakeBlockTest(unittest.TestCase):
    """Ported from talk-back's helper/speaker.spec.ts."""

    def test_a_later_block_stops_at_max_chars_or_once_it_has_whole_paragraphs_of_four(self):
        long = "a" * int(speak.MAX_BLOCK_CHARS * 0.6)
        self.assertEqual(speak.take_block([(long, False), (long, False), ("b", False)], False), 1)
        self.assertEqual(speak.take_block([("a", False), ("b", True), ("c", False), ("d", True), ("e", False)], False), 4)

    def test_the_first_block_is_two_sentences(self):
        self.assertEqual(speak.take_block([("a", False), ("b", True), ("c", False)], True), 2)
        self.assertEqual(speak.take_block([("a", True)], True), 1)


def reading_at_once():
    """Run blocks()' reader to the end as it starts: the reply written before any of it is spoken."""
    class Thread:
        def __init__(self, target, daemon):
            self.target = target

        def start(self):
            self.target()

    return mock.patch.object(speak.threading, "Thread", Thread)


class BlocksTest(unittest.TestCase):
    """Ported from talk-back's helper/speaker.ts Speaker."""
    TEXT = "Hello. How are **you**? Fine. A.\n\nB. C. D.\n\nE. F."

    def texts(self, deltas):
        with reading_at_once():
            return [speak.block_text(block) for block in speak.blocks(deltas)]

    def test_two_sentences_then_whole_paragraphs_of_at_least_four(self):
        self.assertEqual(self.texts([self.TEXT]), ["Hello. How are you?", "Fine. A. B. C. D.", "E. F."])

    def test_each_block_knows_whether_it_ends_a_paragraph(self):
        with reading_at_once():
            self.assertEqual([block[-1][1] for block in speak.blocks([self.TEXT])], [False, True, True])

    def test_a_reply_shorter_than_the_first_block_is_one_block(self):
        self.assertEqual(self.texts(["Only one."]), ["Only one."])

    def test_a_later_block_takes_what_is_written_without_waiting(self):
        more = threading.Event()

        def deltas():
            yield "One. Two. Three. Four"  # "Three." is finished once "Four" starts
            more.wait(2)
            yield ". Five."

        out = speak.blocks(deltas())
        self.assertEqual(speak.block_text(next(out)), "One. Two.")
        self.assertEqual(speak.block_text(next(out)), "Three.")  # doesn't wait for more text
        more.set()
        self.assertEqual(" ".join(speak.block_text(block) for block in out), "Four. Five.")

    def test_a_stream_cut_off_is_raised_after_what_came_before(self):
        def deltas():
            yield "One. Two. Three. Four"
            raise RuntimeError("cut off")

        out = speak.blocks(deltas())
        self.assertEqual(speak.block_text(next(out)), "One. Two.")
        self.assertEqual(speak.block_text(next(out)), "Three.")
        with self.assertRaisesRegex(RuntimeError, "cut off"):
            next(out)

    def test_nothing_makes_no_blocks(self):
        self.assertEqual(self.texts(["", "  "]), [])


def pcm_frame(sample):
    """20 ms of 24 kHz s16 PCM, every sample the same."""
    return array.array("h", [sample] * 480).tobytes()


LOUD = pcm_frame(3000)  # about -21 dB
SOFT = pcm_frame(100)  # about -50 dB: a quiet breath
# A noise-like frame at about -30 dB: a sample that flips sign every step.
HISS = array.array("h", [1000 if i % 2 else -1000 for i in range(480)]).tobytes()


class SighGateTest(unittest.TestCase):
    """Ported from talk-back's helper/sighGate.spec.ts."""

    def gate(self, frames):
        """Each frame's first sample after the gate, as L, s, h or . (silence)."""
        gate = speak.SighGate()
        pcm = b"".join(frames)
        out = []
        for at in range(0, len(pcm), 777):  # chunks that split frames
            out += gate.push(pcm[at:at + 777])
        out += gate.end()
        audio = b"".join(out)
        self.assertEqual(len(audio), len(pcm))
        labels = {3000: "L", 100: "s", -1000: "h"}
        return "".join(labels.get(array.array("h", audio[i * 960:i * 960 + 2])[0], ".") for i in range(len(frames)))

    def test_a_sigh_of_360_ms_or_more_of_breathy_noise_is_silenced(self):
        # One frame of voice doesn't break a sigh.
        self.assertEqual(self.gate([LOUD, *[HISS] * 10, LOUD, *[HISS] * 10, LOUD]), "L" + "." * 21 + "L")

    def test_an_s_in_a_word_and_a_quiet_breath_are_kept(self):
        self.assertEqual(self.gate([LOUD, *[HISS] * 14, LOUD]), "L" + "h" * 14 + "L")
        self.assertEqual(self.gate([LOUD, pcm_frame(0), *[SOFT] * 20, LOUD]), "L." + "s" * 20 + "L")


class SynthesizeTest(unittest.TestCase):
    def synthesize(self, reply, config, **kwargs):
        url, self.requests = fake_server(self, reply)
        return b"".join(speak.synthesize("Hi.", dict(config, baseUrl=f"{url}/v1"), **kwargs))

    def body(self):
        [(path, headers, body)] = self.requests
        self.assertEqual(path, "/v1/audio/speech")
        return json.loads(body)

    def test_qwen_gets_talk_backs_request_with_the_seed(self):
        self.synthesize(LOUD, speak.DEFAULTS, seed=7)
        self.assertEqual(self.body(), {
            "model": "qwen3-tts", "voice": "dylan", "instructions": speak.WARM_TONE, "language": "English",
            "input": "Hi.", "response_format": "pcm", "stream": True, "subtalker_top_k": 20, "seed": 7,
        })

    def test_without_a_seed_none_is_sent(self):
        self.synthesize(LOUD, speak.DEFAULTS)
        self.assertNotIn("seed", self.body())

    def test_qwens_audio_passes_through_the_sigh_gate(self):
        self.assertEqual(self.synthesize(LOUD + HISS * 20 + LOUD, speak.DEFAULTS), LOUD + bytes(960 * 20) + LOUD)

    def test_kokoro_gets_its_own_request_and_its_audio_as_it_is(self):
        audio = LOUD + HISS * 20
        self.assertEqual(self.synthesize(audio, KOKORO, seed=7), audio)
        self.assertEqual(self.body(), {"model": "kokoro", "voice": "af_bella", "input": "Hi.", "speed": 1.0,
                                       "response_format": "pcm", "stream": True})

    def test_a_configured_seed_is_every_recordings_seed(self):
        self.assertEqual(speak.new_seed(dict(speak.DEFAULTS, seed=7)), 7)
        self.assertIsInstance(speak.new_seed(speak.DEFAULTS), int)



class ParakeetTest(unittest.TestCase):
    PCM = LOUD * 50  # 1 s

    def test_pcm_is_wrapped_as_24_khz_mono_16_bit_wav(self):
        with wave.open(io.BytesIO(speak.wav_bytes(self.PCM))) as wav:
            self.assertEqual((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()), (24000, 1, 2))
            self.assertEqual(wav.readframes(wav.getnframes()), self.PCM)

    def test_the_blocks_wav_is_sent_for_verbose_json_and_segment_starts_come_back(self):
        reply = {"text": "One. Two.", "segments": [{"start": 0, "text": "One."}, {"start": 0.62, "text": "Two."}]}
        url, requests = fake_server(self, json.dumps(reply).encode())
        self.assertEqual(speak.segment_starts(self.PCM, dict(speak.DEFAULTS, parakeetUrl=url)), [0.0, 0.62])
        [(path, headers, body)] = requests
        self.assertEqual(path, "/v1/audio/transcriptions")
        self.assertTrue(headers["Content-Type"].startswith("multipart/form-data; boundary="))
        self.assertIn(b'name="response_format"\r\n\r\nverbose_json\r\n', body)
        self.assertIn(speak.wav_bytes(self.PCM), body)

    def test_parakeet_down_or_a_reply_without_segments_gives_none(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(speak.segment_starts(self.PCM, dict(speak.DEFAULTS, parakeetUrl="http://127.0.0.1:9")))
            url, _ = fake_server(self, b'{"text": "One."}')
            self.assertIsNone(speak.segment_starts(self.PCM, dict(speak.DEFAULTS, parakeetUrl=url)))

    def test_a_reply_cut_off_mid_stream_gives_none(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.side_effect = speak.http.client.IncompleteRead(b"")
        with mock.patch.object(speak.urllib.request, "urlopen", return_value=response), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(speak.segment_starts(self.PCM, dict(speak.DEFAULTS)))

    def test_one_segment_a_sentence_times_each_sentence(self):
        self.assertEqual(speak.segment_captions(["One.", "Two\nthree."], [0.0, 0.62]),
                         [(0.0, "One."), (0.62, "Two three.")])

    def test_a_segment_count_that_doesnt_match_makes_one_line(self):
        self.assertEqual(speak.segment_captions(["One.", "Two."], [0.0]), [(0.0, "One. Two.")])
        self.assertEqual(speak.segment_captions(["One.", "Two."], None), [(0.0, "One. Two.")])


class RenderQwenTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp()) / "proj" / "plan"
        self.calls = []  # (text, seed) sent to Qwen

    def render(self, rewrite, starts):
        def synthesize(text, config, seed=None):
            self.calls.append((text, seed))
            yield b"\0" * 4800  # 0.1 s

        with mock.patch.multiple(speak, synthesize=synthesize, segment_starts=lambda pcm, config: starts,
                                 rewrite_stream=lambda text, config, prompt, timeout: iter([rewrite])), \
                reading_at_once():
            speak.render("# Plan", dict(speak.DEFAULTS), self.base, timeout=5)
        return speak.spoken_file(self.base, ".lrc").read_text()

    def test_blocks_share_one_seed_and_take_their_caption_times_from_parakeet(self):
        lrc = self.render("One. Two.\n\nThree. Four. Five. Six.", [0.0, 0.05])
        self.assertEqual([text for text, _ in self.calls], ["One. Two.", "Three. Four. Five. Six."])
        self.assertEqual(len({seed for _, seed in self.calls}), 1)
        # Block two starts after block one's 0.1 s and the 1 s paragraph pause.
        # Parakeet's two segments don't match its four sentences, so it is one line.
        self.assertEqual(lrc, "[00:00.00]One.\n[00:00.05]Two.\n[00:01.10]Three. Four. Five. Six.\n")

    def test_mid_paragraph_the_pause_is_shorter(self):
        self.assertEqual(self.render("One. Two. Three.", None), "[00:00.00]One. Two.\n[00:00.40]Three.\n")

    def test_without_parakeet_each_block_is_one_line(self):
        self.assertEqual(self.render("One. Two.\n\nThree. Four. Five. Six.", None),
                         "[00:00.00]One. Two.\n[00:01.10]Three. Four. Five. Six.\n")

    def test_the_text_and_audio_are_saved(self):
        self.render("One. Two.\n\nThree.", None)
        self.assertEqual(speak.spoken_file(self.base, ".md").read_text(), "One. Two.\n\nThree.\n")
        self.assertGreater(speak.spoken_file(self.base, ".opus").stat().st_size, 0)


class EnsureServiceTest(unittest.TestCase):
    """Ported from talk-back's helper/services.spec.ts."""

    def setUp(self):
        self.commands = []
        self.config = dict(speak.DEFAULTS, startTimeout=5)
        self.service = {"name": "parakeet", "url": "http://127.0.0.1:5092", "image": "img",
                        "args": ["--gpus", "all"], "files": [], "warm_up": None}

    def ensure(self, health, inspect_code=0, fail=None, **service):
        """ensure_service with /health answering health in turn, docker inspect exiting
        inspect_code, and commands named fail exiting 1."""
        def run(command, **kwargs):
            self.commands.append(command)
            if command[0] == "curl" and fail != "curl":
                Path(command[command.index("-o") + 1]).write_bytes(b"gguf")
            inspect = command[:3] == ["docker", "container", "inspect"]
            code = inspect_code if inspect else int(command[0] == fail)
            return subprocess.CompletedProcess(command, code, stdout="", stderr="boom" if code else "")

        with mock.patch.object(speak, "healthy", side_effect=list(health)), \
                mock.patch.object(speak.subprocess, "run", run), \
                mock.patch.object(speak.time, "sleep"), mock.patch.object(speak, "notify"):
            return speak.ensure_service(dict(self.service, **service), self.config)

    def test_a_healthy_server_is_left_alone(self):
        self.assertFalse(self.ensure([True]))
        self.assertEqual(self.commands, [])

    def test_an_existing_container_is_started(self):
        self.assertTrue(self.ensure([False, False, True]))
        self.assertEqual(self.commands[-1], ["docker", "start", "parakeet"])

    def test_a_missing_container_is_run(self):
        self.assertTrue(self.ensure([False, True], inspect_code=1))
        self.assertEqual(self.commands[-1], ["docker", "run", "-d", "--name", "parakeet", "--restart",
                                             "unless-stopped", "--gpus", "all", "img"])

    def test_kokoro_without_an_image_gets_the_one_for_the_gpu(self):
        with mock.patch.object(speak, "gpu_image", return_value="kokoro-img"):
            self.ensure([False, True], inspect_code=1, image=None)
        self.assertEqual(self.commands[-1][-1], "kokoro-img")

    def test_missing_model_files_are_downloaded_through_a_part_file_first(self):
        folder = Path(tempfile.mkdtemp())
        (folder / "b.gguf").write_bytes(b"already here")
        files = [(folder / "a.gguf", "http://hf/a.gguf"), (folder / "b.gguf", "http://hf/b.gguf")]
        self.ensure([False, True], files=files)
        self.assertEqual(self.commands[0],
                         ["curl", "-fsSL", "--create-dirs", "-o", str(folder / "a.gguf.part"), "http://hf/a.gguf"])
        self.assertEqual([c[0] for c in self.commands].count("curl"), 1)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["a.gguf", "b.gguf"])
        self.assertEqual(self.commands[-1], ["docker", "start", "parakeet"])

    def test_a_failed_download_stops_the_start(self):
        files = [(Path(tempfile.mkdtemp()) / "a.gguf", "http://hf/a.gguf")]
        with self.assertRaisesRegex(RuntimeError, "Downloading http://hf/a.gguf failed: boom"):
            self.ensure([False], fail="curl", files=files)
        self.assertNotIn("docker", [c[0] for c in self.commands])

    def test_a_failed_docker_start_raises(self):
        with self.assertRaisesRegex(RuntimeError, "docker start parakeet failed: boom"):
            self.ensure([False], fail="docker")

    def test_it_gives_up_after_the_timeout(self):
        self.config["startTimeout"] = 0
        with self.assertRaisesRegex(RuntimeError, "parakeet didn't become healthy within 0 seconds"):
            self.ensure([False])

    def test_a_remote_server_or_auto_start_off_starts_nothing(self):
        self.assertFalse(self.ensure([False], url="http://tts.example:5092"))
        self.config["autoStart"] = False
        self.assertFalse(self.ensure([False]))
        self.assertEqual(self.commands, [])


class ServicesTest(unittest.TestCase):
    def test_qwen_runs_like_talk_back_with_its_models_in_home(self):
        home = Path("/home/someone")
        with mock.patch.object(speak.Path, "home", return_value=home):
            service = speak.qwen_service(dict(speak.DEFAULTS))
        folder = home / "models" / "qwen3-tts"
        hf = "https://huggingface.co/Serveurperso/Qwen3-TTS-GGUF/resolve/main"
        self.assertEqual((service["name"], service["url"], service["image"]),
                         ("qwen3-tts", "http://127.0.0.1:8881/v1", speak.DEFAULTS["image"]))
        self.assertEqual(service["args"], [
            "--gpus", "all", "-p", "127.0.0.1:8881:8080", "-v", f"{folder}:/models:ro",
            "-e", "MODEL_PATH=/models/qwen-talker-1.7b-customvoice-Q8_0.gguf",
            "-e", "CODEC_PATH=/models/qwen-tokenizer-12hz-Q8_0.gguf",
            "-e", "TTS_LANG=English", "-e", "MODEL_ALIAS=qwen3-tts",
        ])
        self.assertEqual(service["files"], [
            (folder / "qwen-talker-1.7b-customvoice-Q8_0.gguf", f"{hf}/qwen-talker-1.7b-customvoice-Q8_0.gguf"),
            (folder / "qwen-tokenizer-12hz-Q8_0.gguf", f"{hf}/qwen-tokenizer-12hz-Q8_0.gguf"),
        ])

    def test_parakeet_runs_like_talk_back(self):
        service = speak.parakeet_service(dict(speak.DEFAULTS))
        self.assertEqual((service["name"], service["url"], service["image"], service["files"]),
                         ("parakeet", "http://127.0.0.1:5092", "ghcr.io/achetronic/parakeet:0.12.0-cuda", []))
        self.assertEqual(service["args"], [
            "--gpus", "all", "-p", "127.0.0.1:5092:5092", "-e", "PARAKEET_WORKERS=1",
            "-e", "PARAKEET_LONG_AUDIO=true", "-e", "PARAKEET_CHUNK_SECONDS=30",
            "-e", "PARAKEET_CHUNK_OVERLAP_SECONDS=5",
        ])

    def test_kokoro_runs_as_before(self):
        service = speak.kokoro_service(dict(KOKORO))
        self.assertEqual((service["name"], service["image"], service["warm_up"]), ("kokoro-tts", None, None))
        self.assertEqual(service["args"], ["--gpus", "all", "-p", "127.0.0.1:8880:8880"])

    def test_warming_up_sends_one_tiny_request_to_each(self):
        spoken, heard = [], []

        def synthesize(text, config, seed=None):
            spoken.append(text)
            yield b""

        with mock.patch.multiple(speak, synthesize=synthesize,
                                 segment_starts=lambda pcm, config: heard.append(len(pcm))):
            speak.qwen_service(dict(speak.DEFAULTS))["warm_up"]()
            speak.parakeet_service(dict(speak.DEFAULTS))["warm_up"]()
        self.assertEqual((spoken, heard), (["Hi."], [24000]))  # half a second of silence

    def test_a_failed_warm_up_is_only_logged(self):
        def down():
            raise OSError("connection refused")

        with contextlib.redirect_stderr(io.StringIO()) as note:
            speak.warm_up({"name": "qwen3-tts", "warm_up": down})
        self.assertIn("warm-up of qwen3-tts failed", note.getvalue())

    def test_healthy_takes_kokoros_and_qwens_answers(self):
        def answers(body):
            with mock.patch.object(speak.urllib.request, "urlopen", return_value=io.BytesIO(body)):
                return speak.healthy("http://127.0.0.1:8881/v1")

        self.assertTrue(answers(b'{"status": "ok"}'))  # Qwen and Parakeet
        self.assertTrue(answers(b'{"status": "healthy"}'))  # Kokoro
        self.assertFalse(answers(b'{"status": "loading"}'))
        self.assertFalse(answers(b"[]"))
        self.assertFalse(speak.healthy("http://127.0.0.1:9"))  # nothing listening


class EnsureTtsTest(unittest.TestCase):
    """As talk-back's helper/main.ts starts up: Promise.all of both starts, then void warmUp(config)."""

    def setUp(self):
        self.tried, self.warmed, self.warm = [], [], threading.Semaphore(0)

    def ensure(self, outcomes, config):
        """ensure_tts with each service's start giving outcomes[name]: True, False, or an exception to raise."""
        def ensure_service(service, config):
            self.tried.append(service["name"])
            if isinstance(outcomes[service["name"]], Exception):
                raise outcomes[service["name"]]
            return outcomes[service["name"]]

        def warm_up(service):
            self.warmed.append(service["name"])
            self.warm.release()

        with mock.patch.object(speak, "ensure_service", ensure_service), mock.patch.object(speak, "warm_up", warm_up):
            speak.ensure_tts(config)

    def test_qwen_and_parakeet_start_together(self):
        both = threading.Barrier(2, timeout=2)

        def ensure_service(service, config):
            both.wait()  # breaks if one only starts once the other is up
            return True

        with mock.patch.object(speak, "ensure_service", ensure_service), \
                mock.patch.object(speak, "warm_up", lambda service: None):
            speak.ensure_tts(dict(speak.DEFAULTS))

    def test_a_failed_start_raises_at_once_like_promise_all(self):
        release = threading.Event()

        def ensure_service(service, config):
            if service["name"] == "qwen3-tts":
                release.wait(5)  # Qwen still starting
                return True
            raise RuntimeError("no GPU")

        started = time.monotonic()
        try:
            with mock.patch.object(speak, "ensure_service", ensure_service), \
                    mock.patch.object(speak, "warm_up", lambda service: None), \
                    self.assertRaisesRegex(RuntimeError, "no GPU"):
                speak.ensure_tts(dict(speak.DEFAULTS))
            self.assertLess(time.monotonic() - started, 2)
        finally:
            release.set()

    def test_both_are_warmed_up_every_time_even_when_already_running(self):
        self.ensure({"qwen3-tts": False, "parakeet": False}, dict(speak.DEFAULTS))
        for _ in range(2):
            self.assertTrue(self.warm.acquire(timeout=2))
        self.assertEqual(sorted(self.warmed), ["parakeet", "qwen3-tts"])

    def test_parakeet_failing_to_start_stops_the_speech(self):
        with self.assertRaisesRegex(RuntimeError, "no GPU"):
            self.ensure({"qwen3-tts": False, "parakeet": RuntimeError("no GPU")}, dict(speak.DEFAULTS))
        self.assertEqual(self.warmed, [])

    def test_qwen_failing_to_start_raises(self):
        with self.assertRaisesRegex(RuntimeError, "docker start failed"):
            self.ensure({"qwen3-tts": RuntimeError("docker start failed"), "parakeet": True}, dict(speak.DEFAULTS))
        self.assertEqual(self.warmed, [])

    def test_kokoro_starts_only_kokoro_without_a_warm_up(self):
        self.ensure({"kokoro-tts": True}, dict(KOKORO))
        self.assertEqual((self.tried, self.warmed), (["kokoro-tts"], []))


class ShutdownTest(unittest.TestCase):
    def test_shutdown_stops_speech_then_the_servers_in_the_background(self):
        tmp = Path(tempfile.mkdtemp())
        with mock.patch.object(speak, "stop") as stop, mock.patch.object(speak.subprocess, "Popen") as popen, \
                mock.patch.object(speak, "LOG_FILE", tmp / "speak.log"), \
                mock.patch.object(speak, "PID_FILE", tmp / "worker.pid"):
            speak.shutdown()
        stop.assert_called_once()
        self.assertEqual(popen.call_args.args[0][-1], "stop-servers")
        self.assertTrue(popen.call_args.kwargs["start_new_session"])
        self.assertFalse((tmp / "worker.pid").exists())  # so a speak key can't cancel it

    def stop_servers(self, config, code=0):
        commands = []

        def run(command, **kwargs):
            commands.append(command)
            return subprocess.CompletedProcess(command, code, stdout="", stderr="Error: boom" if code else "")

        with mock.patch.object(speak, "load_config", return_value=config), \
                mock.patch.object(speak.subprocess, "run", run), mock.patch.object(speak, "notify") as notify:
            speak.stop_servers()
        return commands, notify.call_args.args

    def test_qwen_and_parakeet_are_stopped(self):
        commands, note = self.stop_servers(dict(speak.DEFAULTS))
        self.assertEqual(commands, [["docker", "stop", "qwen3-tts", "parakeet"]])
        self.assertEqual(note[0], "Speak: speech servers stopped")

    def test_with_kokoro_only_kokoro_is_stopped(self):
        commands, _ = self.stop_servers(dict(KOKORO))
        self.assertEqual(commands, [["docker", "stop", "kokoro-tts"]])

    def test_a_failed_stop_is_reported(self):
        _, note = self.stop_servers(dict(speak.DEFAULTS), code=1)
        self.assertEqual(note, ("Speak: couldn't stop the speech servers", "Error: boom"))

    def test_main_runs_both_commands(self):
        for command, name in (("shutdown", "shutdown"), ("stop-servers", "stop_servers")):
            with mock.patch.object(speak, name) as run:
                self.assertEqual(speak.main(["speak.py", command]), 0)
            run.assert_called_once()


if __name__ == "__main__":
    unittest.main()

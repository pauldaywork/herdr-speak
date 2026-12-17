# Match talk-back's start-up and add a VRAM key Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make herdr-speak's Qwen3-TTS path group speech, start its servers and warm them up exactly as talk-back does, and add a `speak.shutdown` action that stops the Qwen3-TTS and Parakeet containers to free their VRAM.

**Architecture:** Everything stays in `speak.py`, with tests in `tests/test_speak.py`. `blocks()` becomes a port of talk-back's `Speaker`: the rewrite is read on its own thread, and each block is taken from whatever sentences have arrived when the block before it is done. `ensure_tts()` starts Qwen and Parakeet together, as talk-back's `Promise.all`, fails if either fails, then warms both up in the background, as talk-back's `void warmUp(config)`. A new `shutdown` command stops speech and runs `docker stop` in a detached process.

**Tech Stack:** Python 3.14 standard library (`threading`, `concurrent.futures`, `subprocess`), `unittest`, Docker CLI, herdr plugin manifest (`herdr-plugin.toml`).

**Spec:** Taskwarrior task `5adcb941-6863-4fe9-9de8-e99b58438feb` — its description and notes (`task rc.json.array=on 5adcb941 export`). talk-back's source is the reference: `~/Projects/talk-back/helper/speaker.ts` (`takeBlock`, `Speaker.add`, `end`, `queue`), `helper/main.ts` lines 36-42 (start-up and warm-up), `helper/services.ts` (`ensureService`, `warmUp`).

## Global Constraints

- Copy talk-back exactly; don't adapt or harden it. The one kept deviation: the 60 s timeout on each Qwen read in `synthesize` stays.
- Block taking as talk-back's Speaker: the first block waits for two finished sentences unless the reply ends sooner; a later block takes whatever sentences are written when the block before it is done, without waiting.
- On each speak request start Qwen and Parakeet together and wait for both, like `Promise.all`; if either fails to start, notify and don't speak. Nothing starts or warms up until something is spoken.
- After both are up, warm up both in the background on every speak request: one "Hi." to Qwen and half a second of silence to Parakeet, failures ignored.
- The download curl is talk-back's: `curl -fsSL --create-dirs -o <file>.part <url>`.
- New action `speak.shutdown`, suggested key `prefix+shift+q`: stops any speech in progress, then `docker stop` on the qwen3-tts and parakeet containers in a detached process, and notifies the result.
- Never stop the containers in any other case (no idle timeout, not on `speak.close`, not on `stop`): other tools such as talk-back may be using them.
- Kokoro's path (`engine: "kokoro"`, `sentences()`, `synthesize_captioned`) is out of scope and must not change.
- Run tests with `python3 -m unittest` from the repo root. Commits are Conventional Commits.

---

### Task 1: Take blocks as talk-back's Speaker does

**Files:**
- Modify: `speak.py` — `blocks()` (around line 676)
- Test: `tests/test_speak.py` — `BlocksTest` (around line 1704), `RenderQwenTest` (around line 1842)

**Interfaces:**
- Consumes: `finished_sentences(text) -> (finished, rest)`, `split_sentences(text) -> list[str]`, `to_sentences(text, ends_reply) -> list[(str, bool)]`, `take_block(sentences, first) -> int`, `FIRST_BLOCK_SENTENCES`, all existing and unchanged.
- Produces: `blocks(deltas)` — same signature and yield type as now (lists of `(sentence, ends_paragraph)`); `qwen_speech` and `say_cleaned` keep calling it unchanged. An exception from `deltas` is raised from `blocks` once the sentences before it have been taken.

The reader thread makes block boundaries depend on timing, as in talk-back. Tests that need fixed boundaries run the reader to the end as soon as it starts (the reply written before any of it is spoken) with the `reading_at_once()` helper below.

- [ ] **Step 1: Write the failing tests**

First, in `tests/test_speak.py`, move the misplaced main block to the end of the file. It sits after `RenderQwenTest` (around line 1879), so `python3 tests/test_speak.py` runs before the classes below it exist. Delete these lines there and append them as the file's last lines:

```python
if __name__ == "__main__":
    unittest.main()
```

Then add this helper just above `class BlocksTest`:

```python
def reading_at_once():
    """Run blocks()' reader to the end as it starts: the reply written before any of it is spoken."""
    class Thread:
        def __init__(self, target, daemon):
            self.target = target

        def start(self):
            self.target()

    return mock.patch.object(speak.threading, "Thread", Thread)
```

Replace the whole `BlocksTest` class with:

```python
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
```

(`test_the_blocks_dont_depend_on_how_the_text_streams` is removed on purpose: with talk-back's block taking, they do.)

In `RenderQwenTest.render`, run the reader at once so its block boundaries stay fixed. Change:

```python
        with mock.patch.multiple(speak, synthesize=synthesize, segment_starts=lambda pcm, config: starts,
                                 rewrite_stream=lambda text, config, prompt, timeout: iter([rewrite])):
            speak.render("# Plan", dict(speak.DEFAULTS), self.base, timeout=5)
```

to:

```python
        with mock.patch.multiple(speak, synthesize=synthesize, segment_starts=lambda pcm, config: starts,
                                 rewrite_stream=lambda text, config, prompt, timeout: iter([rewrite])), \
                reading_at_once():
            speak.render("# Plan", dict(speak.DEFAULTS), self.base, timeout=5)
```

- [ ] **Step 2: Run the tests to see them fail**

Run: `python3 -m unittest tests.test_speak.BlocksTest -v`
Expected: `test_a_later_block_takes_what_is_written_without_waiting` FAILS after about 2 s (`'Three. Four. Five.' != 'Three.'`), and `test_a_stream_cut_off_is_raised_after_what_came_before` ERRORS with `RuntimeError: cut off` (the current `blocks()` raises before yielding `Three.`). The others pass.

- [ ] **Step 3: Port the Speaker's block taking**

In `speak.py`, replace the whole `blocks` function with:

```python
def blocks(deltas):
    """The streamed rewrite as blocks of (sentence, ends_paragraph), as talk-back's Speaker takes them.

    The rewrite is read on its own thread, as Speaker.add gets it. The first
    block waits for two finished sentences, unless the reply ends sooner. A
    later block takes whatever sentences are written by the time the block
    before it is done, so speech never waits for text. A stream that fails is
    raised once the sentences before it are taken.
    """
    ready = threading.Condition()
    sentences, state = [], {"ended": False, "error": None}

    def read():
        pending, started, tail = "", False, []
        try:
            for delta in deltas:
                # shortcut: markdown spanning a sentence end (a link like [a. b](url)) is stripped per finished piece, so it can survive when the text streams in small pieces; strip each delta first if rewrites start containing links.
                finished, rest = finished_sentences(pending + delta)
                if not started and len(split_sentences(finished)) < FIRST_BLOCK_SENTENCES:
                    pending += delta
                    continue
                pending, started = rest, True
                if finished:
                    with ready:
                        sentences.extend(to_sentences(finished, False))
                        ready.notify()
            tail = to_sentences(pending, True)
        except Exception as error:  # noqa: BLE001 - raised where the blocks are taken
            state["error"] = error
        with ready:
            sentences.extend(tail)
            state["ended"] = True
            ready.notify()

    threading.Thread(target=read, daemon=True).start()
    first = True
    while True:
        with ready:
            ready.wait_for(lambda: sentences or state["ended"])
            if not sentences:
                if state["error"]:
                    raise state["error"]
                return
            n = take_block(sentences, first)
            block = sentences[:n]
            del sentences[:n]
        first = False
        yield block
```

- [ ] **Step 4: Run the tests to see them pass**

Run: `python3 -m unittest tests.test_speak.BlocksTest tests.test_speak.RenderQwenTest tests.test_speak.TakeBlockTest -v`
Expected: all PASS.

Then the whole suite: `python3 -m unittest`
Expected: `OK`.

- [ ] **Step 5: Commit**

```bash
git add speak.py tests/test_speak.py
git commit -m "feat(speak): take blocks as talk-back's speaker does"
```

---

### Task 2: Start and warm up Qwen and Parakeet as talk-back does

**Files:**
- Modify: `speak.py` — imports (top), `ensure_service` curl call (around line 386), `ensure_tts` and `start_parakeet` (around lines 425-449)
- Modify: `README.md` — the "The plugin starts both for you" paragraph (around line 48)
- Test: `tests/test_speak.py` — `EnsureServiceTest.test_missing_model_files_are_downloaded_through_a_part_file_first` (around line 1925), `EnsureTtsTest` (around line 2027)

**Interfaces:**
- Consumes: `ensure_service(service, config) -> bool`, `qwen_service(config)`, `parakeet_service(config)`, `kokoro_service(config)`, `warm_up(service)`, all existing and unchanged.
- Produces: `ensure_tts(config)` — same signature. For Qwen it now raises when either Qwen or Parakeet fails to start (`RuntimeError`/`OSError` from `ensure_service`). The callers `worker_plan` and `prepare_selection` already catch those and notify "Speak: couldn't start the speech server"; they need no change. `start_parakeet` is deleted.

- [ ] **Step 1: Write the failing tests**

In `EnsureServiceTest.test_missing_model_files_are_downloaded_through_a_part_file_first`, change the expected curl command to talk-back's:

```python
        self.assertEqual(self.commands[0],
                         ["curl", "-fsSL", "--create-dirs", "-o", str(folder / "a.gguf.part"), "http://hf/a.gguf"])
```

Replace the whole `EnsureTtsTest` class with:

```python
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
```

- [ ] **Step 2: Run the tests to see them fail**

Run: `python3 -m unittest tests.test_speak.EnsureTtsTest tests.test_speak.EnsureServiceTest -v`
Expected FAILS: `test_missing_model_files_are_downloaded_through_a_part_file_first` (argv has `--speed-limit`), `test_qwen_and_parakeet_start_together` (ERROR, `BrokenBarrierError`: Qwen starts alone first), `test_both_are_warmed_up_every_time_even_when_already_running` (nothing warmed), `test_parakeet_failing_to_start_stops_the_speech` (no exception raised).

- [ ] **Step 3: Implement talk-back's start-up**

In `speak.py`, add `import concurrent.futures` to the imports, after `import base64`:

```python
import base64
import concurrent.futures
import contextlib
```

In `ensure_service`, replace the curl call:

```python
        result = subprocess.run(
            ["curl", "-fsSL", "--create-dirs",
             "--speed-limit", "1024", "--speed-time", "60", "-o", str(part), url], capture_output=True, text=True, check=False,
        )
```

with:

```python
        result = subprocess.run(
            ["curl", "-fsSL", "--create-dirs", "-o", str(part), url], capture_output=True, text=True, check=False,
        )
```

Replace the whole `ensure_tts` function and delete the whole `start_parakeet` function, putting this in their place:

```python
def ensure_tts(config):
    """Start the servers config's engine speaks through.

    For Qwen, as talk-back starts up: Qwen and Parakeet start together and both
    must come up, then both are warmed up in the background, every time.
    """
    if config["engine"] == "kokoro":
        ensure_service(kokoro_service(config), config)
        return
    services = [qwen_service(config), parakeet_service(config)]
    with concurrent.futures.ThreadPoolExecutor() as pool:
        for start in [pool.submit(ensure_service, service, config) for service in services]:
            start.result()
    for service in services:
        threading.Thread(target=warm_up, args=(service,), daemon=True).start()
```

- [ ] **Step 4: Run the tests to see them pass**

Run: `python3 -m unittest tests.test_speak.EnsureTtsTest tests.test_speak.EnsureServiceTest -v`
Expected: all PASS.

Then `grep -n start_parakeet speak.py tests/test_speak.py` — expected: no output.

Then the whole suite: `python3 -m unittest`
Expected: `OK`.

- [ ] **Step 5: Update the README**

In `README.md`, in the paragraph that starts "The plugin starts both for you.", replace these two sentences:

```
It waits up to five minutes for each server, because the first `docker run` also downloads the image, and then sends one short request so the first real one isn't slow. A notification tells you it is starting. If Parakeet won't start, speech still plays, with one caption line per block.
```

with:

```
Nothing starts until you ask for something to be spoken. Then it starts both at once and waits up to five minutes for them, because the first `docker run` also downloads the image. A notification tells you it is starting. If either won't start, a notification says so and nothing is spoken. Each time you ask, it also sends each server one short request in the background, so the first real one isn't slow. The plugin never stops them, since other tools may use them too; `speak.shutdown` does, when you want the VRAM back.
```

Also, earlier in the same README (the paragraph about the `.lrc` around line 21), change:

```
When Parakeet hears a different number of sentences than the block has, or isn't running, that block is one caption line.
```

to:

```
When Parakeet hears a different number of sentences than the block has, or its request fails, that block is one caption line.
```

- [ ] **Step 6: Commit**

```bash
git add speak.py tests/test_speak.py README.md
git commit -m "feat(speak): start and warm up both servers as talk-back does"
```

---

### Task 3: A shutdown action that frees the servers' VRAM

**Files:**
- Modify: `speak.py` — "Process control" section (around line 1719): new `shutdown` and `stop_servers`; `main` (around line 1761)
- Modify: `herdr-plugin.toml` — new `[[actions]]` entry after `close`
- Modify: `README.md` — actions table (around line 31), keys block (around line 88), key notes (around lines 109-111)
- Test: `tests/test_speak.py` — `ManifestTest` (around line 1619), new `ShutdownTest` class after `EnsureTtsTest`
- Outside the repo, last step only: `~/.config/herdr/config.toml`

**Interfaces:**
- Consumes: `stop() -> bool`, `load_config() -> dict`, `notify(title, body=None)`, `LOG_FILE`, `PID_FILE`, existing.
- Produces: `shutdown()` — `speak.py shutdown`; `stop_servers()` — `speak.py stop-servers`. `shutdown` writes no `PID_FILE`, so a speak key pressed meanwhile can't cancel the stop.

- [ ] **Step 1: Write the failing tests**

In `ManifestTest`, replace `test_the_actions_are_stop_close_plan_and_selection` with:

```python
    def test_the_actions_are_stop_close_plan_selection_and_shutdown(self):
        # speak.last and speak.last-verbatim are gone: Last answer in speak.plan replaces them.
        self.assertEqual(sorted(a["id"] for a in self.manifest["actions"]),
                         ["close", "plan", "selection", "shutdown", "stop"])

    def test_the_shutdown_action_runs_speak_shutdown(self):
        [action] = [a for a in self.manifest["actions"] if a["id"] == "shutdown"]
        self.assertEqual(action["command"], ["python3", "speak.py", "shutdown"])
```

Add this class after `EnsureTtsTest`, before the `if __name__ == "__main__":` block at the end of the file:

```python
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
```

- [ ] **Step 2: Run the tests to see them fail**

Run: `python3 -m unittest tests.test_speak.ShutdownTest tests.test_speak.ManifestTest -v`
Expected: the `ShutdownTest` tests ERROR with `AttributeError: module 'speak' has no attribute 'shutdown'` (or `stop_servers`), and the two manifest tests FAIL.

- [ ] **Step 3: Implement the action**

In `speak.py`, after the `stop` function, add:

```python
def shutdown():
    """Stop any speech, then the speech servers in a detached process: docker stop can take seconds."""
    stop()
    with open(LOG_FILE, "a") as log:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "stop-servers"],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
        )


def stop_servers():
    """docker stop the speech servers to free their VRAM.

    Only speak.shutdown stops them: other tools, such as talk-back, may be using them.
    """
    config = load_config()
    names = [config["container"], *(["parakeet"] if config["engine"] == "qwen" else [])]
    result = subprocess.run(["docker", "stop", *names], capture_output=True, text=True, check=False)
    if result.returncode == 0:
        notify("Speak: speech servers stopped",
               f"{' and '.join(names)} stopped; their VRAM is free until you next speak something.")
    else:
        notify("Speak: couldn't stop the speech servers", result.stderr.strip()[-300:])
```

In `main`, after the `close` branch:

```python
    elif command == "close":
        close_panes()
```

add:

```python
    elif command == "shutdown":
        shutdown()
    elif command == "stop-servers":
        stop_servers()
```

and change the usage line:

```python
        print(f"usage: {argv[0]} stop | close | plan | selection | pick | paragraphs | player | captions | preparing",
              file=sys.stderr)
```

to:

```python
        print(f"usage: {argv[0]} stop | close | shutdown | stop-servers | plan | selection | pick | paragraphs"
              " | player | captions | preparing", file=sys.stderr)
```

In `herdr-plugin.toml`, after the `close` action's block (ending `command = ["python3", "speak.py", "close"]`), add:

```toml

# Press to free the GPU: stop any speech, then the Qwen3-TTS and Parakeet
# containers. The next thing you speak starts them again. Nothing else stops
# them, since other tools such as talk-back share them.
[[actions]]
id = "shutdown"
title = "Speak: stop the speech servers to free their VRAM"
contexts = ["pane"]
command = ["python3", "speak.py", "shutdown"]
```

- [ ] **Step 4: Run the tests to see them pass**

Run: `python3 -m unittest tests.test_speak.ShutdownTest tests.test_speak.ManifestTest -v`
Expected: all PASS.

Then the whole suite: `python3 -m unittest`
Expected: `OK`.

- [ ] **Step 5: Document the key**

In `README.md`'s actions table, after the `speak.close` row, add:

```
| `speak.shutdown` | `prefix+shift+q` | Stop any speech, then the Qwen3-TTS and Parakeet containers, to free their VRAM. The next thing you speak starts them again. Nothing else stops them, since other tools may use them. |
```

In the `toml` keys block, after the `speak.close` entry, add:

```toml

[[keys.command]]
key = "prefix+shift+q"
type = "plugin_action"
command = "speak.shutdown"
description = "speak: stop the speech servers to free their VRAM"
```

Change the last sentence of the keys section:

```
The plan, selection and close keys avoid herdr's own bindings: `prefix+shift+p` renames a pane, `prefix+shift+r` reloads the config and `prefix+shift+x` closes a tab.
```

to:

```
The plugin's keys avoid herdr's own bindings: `prefix+shift+p` renames a pane, `prefix+shift+r` reloads the config and `prefix+shift+x` closes a tab.
```

- [ ] **Step 6: Commit**

```bash
git add speak.py tests/test_speak.py herdr-plugin.toml README.md
git commit -m "feat(speak): add a shutdown action that frees the servers' VRAM"
```

- [ ] **Step 7 (controller, outside the repo): bind the key**

In `~/.config/herdr/config.toml`, after the `speak.close` binding (the block with `key = "prefix+shift+b"`), add:

```toml

# Free the GPU: stop any speech, then the Qwen3-TTS and Parakeet containers.
# The next speak starts them again. Q for quit; free in herdr's defaults.
[[keys.command]]
key = "prefix+shift+q"
type = "plugin_action"
command = "speak.shutdown"
description = "speak: stop the speech servers to free their VRAM"
```

Then run `herdr config check` (expected: no errors) and `herdr server reload-config`. Also change that file's comment "Speak through local Kokoro" above the `speak.plan` binding to "Speak through local Qwen3-TTS".

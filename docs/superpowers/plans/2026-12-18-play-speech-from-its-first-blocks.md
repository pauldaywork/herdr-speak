# Play and show speech from its first blocks Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Once text is rewritten for speech, open the text, captions and player panes and start playing as soon as the first two blocks are rendered, then add each later block to the audio and the captions while it plays, instead of waiting for the whole recording.

**Architecture:** Everything stays in `speak.py`, with tests in `tests/test_speak.py`. A new `Feed` writes each block's PCM into a FIFO in the state dir from a thread, and mpv reads that FIFO as raw audio. sptlrx is replaced by a small captions pane in `speak.py` that re-reads an `.lrc` and asks mpv for its position over mpv's IPC socket every 250 ms. `render()` gets a `show` callback. It calls it after the second block, then feeds the FIFO and rewrites a live `.lrc` after every block. `Recording` still saves `.md`, `.lrc` and `.opus` only on `finish()`. A render cancelled or failed after `show` closes its panes.

**Tech Stack:** Python 3 standard library (`os.mkfifo`, `threading`, `queue`, `socket` AF_UNIX, `select`, `termios`/`tty`, `textwrap`, `bisect`), `unittest`, mpv 0.41 (`--demuxer=rawaudio`, `--input-ipc-server`), herdr plugin manifest (`herdr-plugin.toml`).

**Spec:** Taskwarrior task `280a39b7-b445-475f-bb31-eb7fa7cbc0a7`. Its description and notes are the spec: `task rc.json.array=on 280a39b7-b445-475f-bb31-eb7fa7cbc0a7 export`.

## Global Constraints

- Playback and the panes start only after the first 2 blocks have rendered, or when the text ends if it has fewer. The spinner shows until then.
- The player is fed through a FIFO in the state dir. A feeder thread writes each block's PCM, pauses included. mpv reads it as raw audio: `--demuxer=rawaudio`, 24000 Hz, mono, s16le, `--cache=yes` and a large `--demuxer-max-back-bytes` so seeking back works. When mpv catches up it waits. A paused or quit mpv never stalls rendering: EPIPE just stops the feed.
- **Found while planning (mpv 0.41, this machine):** the system-wide mpv-mpris script (`/etc/mpv/scripts/mpris.so`) opens the played file too. On a FIFO it steals about half the audio. The live player must pass `--load-scripts=no`. With it, everything plays, mpv waits while the FIFO is starved and ends only when the writer closes. A paused mpv still reads ahead (120 s were written in 0.01 s), seeking back works, and `duration` grows as data arrives.
- sptlrx is replaced by a captions pane in `speak.py`. Every 250 ms it re-reads the `.lrc` it was given and gets mpv's `time-pos` over the `--input-ipc-server` socket. It shows the lines with the current one bold and the earlier ones faint, as sptlrx's style does now. It also serves saved replays. The sptlrx and mpv-mpris requirements go.
- While streaming, the captions go to a live `.lrc` in the state dir, rewritten after each block. `Recording` keeps its rule that the saved `.md`/`.lrc`/`.opus` appear only on `finish()`. A selection's `.txt` is written at the start, for the text pane, and `abort()` still removes it.
- All three flows stream, on both qwen and kokoro, since all go through `render()`: plan, selection and last-answer paragraphs. A saved plan's replay and the cleaned-text fallback when the rewrite fails are unchanged.
- Pressing the starting key again, or `speak.close`, while blocks are still rendering stops the worker and saves nothing. It closes the spinner, text, captions and player panes. Until rendering finishes, the key therefore cancels rather than starting a new selection.
- Out of scope: seeking forward past what has rendered, rendering blocks ahead in parallel to close gaps, and changing how blocks are grouped or rewritten.
- Run the tests with `python3 -m unittest tests.test_speak` from the repo root (213 pass today, in about 7 s). pytest isn't installed.
- Commits are Conventional Commits with scope `speak`, or `docs(readme)` for the README.

---

### Task 1: A captions pane that asks mpv for its time

Replace sptlrx with a pane drawn by `speak.py`. It parses the `.lrc`, picks the current line for a time, and polls mpv's IPC socket. Every player now opens that socket, and the captions and player panes are handed the same path.

**Files:**
- Modify: `speak.py`: imports (top), add `parse_lrc`, `current_caption`, `caption_rows`, `mpv_time`, `caption_frame`, `player_socket`, rewrite `run_captions` (around line 1648), delete `sptlrx_config` (around line 1631), change `open_player` (around line 1478), `player_command` (around line 1509) and `run_player` (around line 1521)
- Modify: `herdr-plugin.toml`: the `captions` pane comment
- Test: `tests/test_speak.py`: delete `RunCaptionsTest` (around line 1373), add `CaptionsTest`, change `PlayerCommandTest` (around line 1350) and `PanesTest` (around line 1112)

**Interfaces:**
- Consumes: `lrc_stamp`/`lrc_text` (existing; the `.lrc` format is `[mm:ss.cc]text\n`), `STATE_DIR`, `open_pane`, `load_panes`/`save_panes`.
- Produces:
  - `parse_lrc(text: str) -> list[tuple[float, str]]`
  - `current_caption(captions, seconds: float | None) -> int` (-1 before the first caption or with no time)
  - `caption_rows(captions, current: int, width: int, height: int) -> list[str]`
  - `mpv_time(path) -> float | None`
  - `caption_frame(lyrics, socket_path, size: os.terminal_size) -> list[str]`
  - `player_socket() -> Path`
  - `player_command(audio, paused, socket_path) -> list[str]` (new third parameter)
  - The captions pane reads env `SPEAK_LYRICS` and `SPEAK_SOCKET`, and the player pane reads `SPEAK_AUDIO`, `SPEAK_SOCKET` and optionally `SPEAK_PAUSE`. `open_player` sets `SPEAK_SOCKET` on both panes to one fresh `player_socket()`.

- [ ] **Step 1: Write the failing tests**

Add `import socket` to the imports at the top of `tests/test_speak.py`, in alphabetical order.

Delete the whole `class RunCaptionsTest` and add this in its place:

```python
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

    def test_earlier_lines_are_faint_and_the_current_one_bold_as_sptlrx_showed_them(self):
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
```

Replace `class PlayerCommandTest` with:

```python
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
```

In `PanesTest.setUp`, add a patch to the `patches` list so every player gets one known socket:

```python
            mock.patch.object(speak, "player_socket", return_value=Path("/s/mpv.sock")),
```

Then add `SPEAK_SOCKET` to the expected pane commands in `PanesTest`:
- `test_the_player_opens_under_the_plan`: the expected string becomes
  `"... --direction down --cwd /work --env SPEAK_AUDIO=/s/plan.opus --env SPEAK_SOCKET=/s/mpv.sock --env SPEAK_PAUSE=1 --no-focus --target-pane p1"` (keep the same leading part).
- `test_a_plan_with_captions_opens_them_between_the_plan_and_the_player`: after `--env SPEAK_LYRICS={audio.with_suffix('.lrc')}` insert ` --env SPEAK_SOCKET=/s/mpv.sock`, and after `--env SPEAK_AUDIO={audio}` insert ` --env SPEAK_SOCKET=/s/mpv.sock`.
- `test_a_selection_opens_its_text_captions_and_player_in_a_column`: after `--env SPEAK_LYRICS={folder}/selection-1.lrc` insert ` --env SPEAK_SOCKET=/s/mpv.sock`, and after `--env SPEAK_AUDIO={folder}/selection-1.opus` insert ` --env SPEAK_SOCKET=/s/mpv.sock`.

Add this test to `PanesTest`:

```python
    def test_the_captions_and_player_share_one_socket(self):
        audio = speak.spoken_file(self.saved("plan"), ".opus")
        speak.open_player("/work/plan.md", audio, paused=False)
        captions, player = self.calls("plugin")
        self.assertIn("--env SPEAK_SOCKET=/s/mpv.sock", captions)
        self.assertIn("--env SPEAK_SOCKET=/s/mpv.sock", player)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python3 -m unittest tests.test_speak.CaptionsTest tests.test_speak.PlayerCommandTest tests.test_speak.PanesTest`
Expected: FAIL/ERROR. `parse_lrc`, `player_socket` and the others don't exist yet, `player_command()` takes no `socket_path`, and no pane command has `SPEAK_SOCKET`.

- [ ] **Step 3: Write the implementation**

In `speak.py`, add to the imports, keeping them alphabetical: `import bisect`, `import select`, `import socket`, `import termios`, `import textwrap`, `import tty`. Keep `shutil`, which `run_captions` still uses for the terminal size.

Delete `sptlrx_config` and replace `run_captions` with:

```python
LRC_LINE = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\](.*)")


def parse_lrc(text):
    """(seconds, line) captions from an .lrc's time-tagged lines, in order; other lines are skipped."""
    captions = []
    for line in text.splitlines():
        if match := LRC_LINE.fullmatch(line):
            captions.append((int(match[1]) * 60 + float(match[2]), match[3]))
    return captions


def current_caption(captions, seconds):
    """The index of the caption playing at seconds: the last to start by then, or -1 before the first or with no time."""
    if seconds is None:
        return -1
    return bisect.bisect_right([start for start, _ in captions], seconds) - 1


# sptlrx's look, which these captions replace: earlier lines faint, the current one bold yellow.
EARLIER, CURRENT, PLAIN = "\x1b[2m", "\x1b[1;33m", "\x1b[0m"


def caption_rows(captions, current, width, height):
    """The captions pane's rows: each caption wrapped to width and styled, scrolled to keep the current one mid-pane."""
    rows, at = [], 0
    for index, (_, line) in enumerate(captions):
        if index == current:
            at = len(rows)
        style = EARLIER if index < current else CURRENT if index == current else ""
        rows += [f"{style}{piece}{PLAIN}" if style else piece for piece in textwrap.wrap(line, max(width, 1)) or [""]]
    top = max(0, at - height // 2)
    return rows[top:top + height]


def mpv_time(path):
    """mpv's position in seconds, asked over its IPC socket at path; None while mpv isn't answering or has no position."""
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(1)
            client.connect(str(path))
            client.sendall(b'{"command": ["get_property", "time-pos"], "request_id": 1}\n')
            with client.makefile(encoding="utf-8") as replies:
                for line in replies:
                    reply = json.loads(line)
                    if reply.get("request_id") == 1:  # mpv may send event lines first
                        return reply.get("data") if reply.get("error") == "success" else None
    except (OSError, ValueError):
        pass
    return None


def caption_frame(lyrics, socket_path, size):
    """The captions pane's rows now: the .lrc read afresh, so blocks added while it renders appear, mpv's line highlighted."""
    try:
        captions = parse_lrc(Path(lyrics).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        captions = []
    return caption_rows(captions, current_caption(captions, mpv_time(socket_path)), size.columns, size.lines)


def run_captions():
    """Run in the captions pane: redraw SPEAK_LYRICS in step with the mpv on SPEAK_SOCKET every 250 ms, until q."""
    lyrics, socket_path = os.environ["SPEAK_LYRICS"], os.environ["SPEAK_SOCKET"]
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    tty.setcbreak(fd)
    sys.stdout.write("\x1b[?25l")  # hide the cursor
    shown = None
    try:
        while True:
            size = shutil.get_terminal_size()
            rows = caption_frame(lyrics, socket_path, size)
            if (size, rows) != shown:
                sys.stdout.write("\x1b[H\x1b[2J" + "\n".join(rows))
                sys.stdout.flush()
                shown = (size, rows)
            # b"" is stdin closing with the pane.
            if select.select([fd], [], [], 0.25)[0] and os.read(fd, 1) in (b"q", b"Q", b""):
                return
    except KeyboardInterrupt:
        pass
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        sys.stdout.write("\x1b[?25h")
        sys.stdout.flush()
```

Add `player_socket` just above `open_player`:

```python
PLAYER_SOCKETS = itertools.count()


def player_socket():
    """A new path for a player's IPC socket, which its captions pane asks for the time.

    Each player gets its own, so an mpv that is closing and removes its socket never removes a new one's.
    """
    return STATE_DIR / f"mpv-{os.getpid()}-{next(PLAYER_SOCKETS)}.sock"
```

In `open_player`, make one socket and give it to both panes. These lines change:

```python
    cwd = Path(path).parent
    socket_path = str(player_socket())
    lyrics = Path(audio).with_suffix(".lrc")
    if lyrics.exists():
        captions = open_pane("captions", direction, target, cwd,
                             {"SPEAK_LYRICS": str(lyrics), "SPEAK_SOCKET": socket_path})
        ...
    env = {"SPEAK_AUDIO": str(audio), "SPEAK_SOCKET": socket_path}
```

`player_command` and `run_player` become:

```python
def player_command(audio, paused, socket_path):
    """mpv on audio, kept open at the end, with a time line, a progress bar and an IPC socket for the captions."""
    command = [
        "mpv", "--no-video", "--audio-display=no", "--keep-open=yes", "--term-osd-bar",
        "--msg-level=all=warn,statusline=status",
        "--term-status-msg=${?pause==yes:Paused }${time-pos} / ${duration}",
        f"--input-ipc-server={socket_path}",
    ]
    if paused:
        command.append("--pause")
    return command + [str(audio)]


def run_player():
    """Run in the player pane: become mpv on the audio the pane was opened with."""
    command = player_command(
        os.environ["SPEAK_AUDIO"], bool(os.environ.get("SPEAK_PAUSE")), os.environ["SPEAK_SOCKET"],
    )
    try:
        os.execvp(command[0], command)
    except OSError:
        notify("Speak: mpv not found", "Install mpv to replay and scrub saved plans.")
```

In `herdr-plugin.toml`, replace the comment above `[[panes]] id = "captions"` with:

```toml
# Opened between the text pane and the player: the spoken rewrite as captions in
# step with the mpv player under it, the spoken sentence in bold and the ones
# before it faint. q closes it.
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python3 -m unittest tests.test_speak`
Expected: all pass. No test may mention `sptlrx` any more: `grep -n sptlrx speak.py tests/test_speak.py` prints nothing.

- [ ] **Step 5: Check the pane by hand against a real mpv**

Run this in a terminal. It needs mpv and audio output, and the repo root as the working directory:

```bash
d=$(mktemp -d) && printf '[00:00.00]First line.\n[00:02.00]Second line.\n[00:04.00]Third line.\n' > "$d/t.lrc" \
  && ffmpeg -loglevel error -f lavfi -i "sine=frequency=220:duration=6" "$d/t.opus" \
  && (mpv --no-terminal --input-ipc-server="$d/mpv.sock" "$d/t.opus" &) \
  && SPEAK_LYRICS="$d/t.lrc" SPEAK_SOCKET="$d/mpv.sock" python3 speak.py captions
```

Expected: the three lines, each turning bold yellow in turn every 2 s, with the earlier lines faint. `q` quits and gives back a normal cursor.

- [ ] **Step 6: Commit**

```bash
git add speak.py tests/test_speak.py herdr-plugin.toml
git commit -m "feat(speak): draw captions from mpv's IPC time instead of sptlrx

The captions pane re-reads its .lrc and asks mpv for time-pos over a
socket every 250 ms, so it can follow captions that grow while a
recording renders. sptlrx only loaded an .lrc when the MPRIS track
changed."
```

(End the message with the Co-Authored-By line the session's attribution asks for.)

---

### Task 2: A live player fed through a FIFO

**Files:**
- Modify: `speak.py`: add `import errno`, `LIVE_AUDIO`, `LIVE_PLAYER`, `FEED_WAIT` and `class Feed` (put them after `class Recording`, around line 968), and change `player_command`
- Test: `tests/test_speak.py`: add `FeedTest`, extend `PlayerCommandTest`

**Interfaces:**
- Consumes: `player_command(audio, paused, socket_path)` and `mpv_time(path)` from Task 1, and `STATE_DIR`.
- Produces:
  - `LIVE_AUDIO: Path` = `STATE_DIR / "live.pcm"`, the FIFO. Its live captions are `LIVE_AUDIO.with_suffix(".lrc")`, which is where `open_player` already looks for them.
  - `FEED_WAIT: float` = seconds the feed waits for a player to open the FIFO (10). Tests patch it.
  - `Feed(fifo: Path)`: `__init__` replaces whatever is at `fifo` with a new FIFO. `add(audio: bytes)` queues PCM and never blocks. `start()` starts the writer thread. `end()` queues the end, then joins: it returns once everything is written and the FIFO is closed, or once the player has quit or never came. Call `end()` only after `start()`.
  - `player_command` adds `LIVE_PLAYER` when the audio's suffix is `.pcm`.

- [ ] **Step 1: Write the failing tests**

Add `import stat` to the test imports, in alphabetical order. Add these to `PlayerCommandTest`:

```python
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
```

Add a new class after `PlayerCommandTest`:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python3 -m unittest tests.test_speak.FeedTest tests.test_speak.PlayerCommandTest`
Expected: ERROR. `speak.LIVE_AUDIO` and `speak.Feed` don't exist yet.

- [ ] **Step 3: Write the implementation**

Add `import errno` to `speak.py`'s imports. After `class Recording` add:

```python
# A FIFO the player reads a render's PCM from as it is made; its captions so far are live.lrc beside it.
LIVE_AUDIO = STATE_DIR / "live.pcm"
# How long a feed waits for the player to open the FIFO before giving up on playing it.
FEED_WAIT = 10
# mpv on LIVE_AUDIO: AUDIO_FORMAT's raw PCM, cached so seeking back works while it still grows.
# Scripts such as mpv-mpris open the file too, and on a FIFO what they read is audio lost.
LIVE_PLAYER = [
    "--demuxer=rawaudio", "--demuxer-rawaudio-rate=24000", "--demuxer-rawaudio-channels=mono",
    "--demuxer-rawaudio-format=s16le", "--cache=yes", "--demuxer-max-back-bytes=1GiB", "--load-scripts=no",
]


class Feed:
    """Writes a render's PCM into the player's FIFO from a thread, as each block is made.

    Rendering never waits on the player: a paused mpv still reads ahead, and
    one that quits, or doesn't open the FIFO within FEED_WAIT, just ends the feed.
    """

    def __init__(self, fifo):
        self.fifo = Path(fifo)
        self.chunks = queue.Queue()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.fifo.unlink(missing_ok=True)
        os.mkfifo(self.fifo)

    def add(self, audio):
        self.chunks.put(audio)

    def start(self):
        self.thread.start()

    def end(self):
        """Write what is queued, then close the FIFO, which the player takes as the end."""
        self.chunks.put(None)
        self.thread.join()

    def run(self):
        deadline = time.monotonic() + FEED_WAIT
        while True:
            try:
                # Without O_NONBLOCK this would wait forever for a player that never came.
                fd = os.open(self.fifo, os.O_WRONLY | os.O_NONBLOCK)
                break
            except OSError as error:
                if error.errno != errno.ENXIO or time.monotonic() > deadline:
                    print(f"the player never opened {self.fifo}: {error!r}", file=sys.stderr)
                    return
                time.sleep(0.1)
        os.set_blocking(fd, True)
        try:
            with open(fd, "wb") as out:
                while (audio := self.chunks.get()) is not None:
                    out.write(audio)
                    out.flush()
        except BrokenPipeError:
            pass  # the player quit; the recording is still saved
```

In `player_command`, just before `if paused:`, add:

```python
    if Path(audio).suffix == ".pcm":
        command += LIVE_PLAYER
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python3 -m unittest tests.test_speak`
Expected: all pass.

- [ ] **Step 5: Smoke-test against real mpv**

Run this from the repo root:

```bash
python3 - <<'EOF'
import subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, ".")
import speak
folder = Path(tempfile.mkdtemp())
fifo, sock = folder / "live.pcm", folder / "mpv.sock"
feed = speak.Feed(fifo)
command = speak.player_command(fifo, False, sock)
mpv = subprocess.Popen([command[0], "--ao=null", *command[1:]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
feed.start()
feed.add(b"\0" * 48000 * 3)
time.sleep(5)  # mpv plays 3 s, catches up and waits
feed.add(b"\0" * 48000 * 2)
time.sleep(1)
started = time.monotonic()
feed.add(b"\0" * 48000 * 60)  # never blocks rendering
print("add took", round(time.monotonic() - started, 3))
time.sleep(1)
print("time-pos", speak.mpv_time(sock))
feed.end()
mpv.terminate()
EOF
```

Expected: `add took 0.0`, and `time-pos` about 5.0: 3 s, a 2 s wait while starved, then 2 s more, with nothing lost. Without `--load-scripts=no` it came out near half that, because mpv-mpris read part of the FIFO.

- [ ] **Step 6: Commit**

```bash
git add speak.py tests/test_speak.py
git commit -m "feat(speak): feed a live player through a FIFO

A Feed writes each block's PCM to a FIFO in the state dir from a
thread, and mpv reads it as raw 24 kHz mono audio with a cache, so it
can play and seek back while the rest renders. Scripts are off for it:
mpv-mpris opened the FIFO too and took half the audio."
```

(End the message with the Co-Authored-By line.)

---

### Task 3: Render, show and play from the first two blocks

**Files:**
- Modify: `speak.py`: `Recording.start`/`finish` (around lines 913 and 947), `render` (around line 1131), `worker_plan` (around line 1154), `prepare_selection` (around line 1244), `show_selection` (around line 1612)
- Test: `tests/test_speak.py`: add `RenderLiveTest` and `RecordingTest`, and update `WorkerPlanTest`, `WorkerSelectionTest`, `WorkerAnswerTest` and `PanesTest`

**Interfaces:**
- Consumes: `Feed`, `LIVE_AUDIO` and `FEED_WAIT` from Task 2, and `open_player(path, audio, paused)` from Task 1.
- Produces:
  - `HEAD_START_BLOCKS = 2`
  - `render(text, config, base, prompt=PLAN_PROMPT, timeout=None, keep_source=False, show=None)`. With `show`, it calls `show()` once after the second block, or after the last when there are fewer, and before the recording is saved. Then it feeds every block's PCM to `LIVE_AUDIO` and rewrites `LIVE_AUDIO.with_suffix(".lrc")` after each block. Without `show`, it behaves as now.
  - Inside `render` there is a local flag `playing`, which is true once `show()` has been called. Task 4 uses it.
  - `Recording.start()` writes `<base>.txt` when it has a source.
  - `show_selection(base)` opens the player on `LIVE_AUDIO`.

- [ ] **Step 1: Write the failing tests**

Add after `RenderTest`:

```python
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
```

Update `WorkerPlanTest`:
- In `run_worker`, add `FEED_WAIT=0.1` to the `fakes` dict, so a feed with no real player gives up quickly.
- Replace `test_a_spinner_shows_while_the_plan_prepares_and_closes_before_it_opens` with:

```python
    def test_the_plan_opens_in_place_of_the_spinner_while_it_renders(self):
        order = []
        used = self.run_worker(
            show_preparing=mock.Mock(side_effect=lambda label: order.append(("spinner", label))),
            close_preparing=mock.Mock(side_effect=lambda: order.append(("close",))),
            show_plan=mock.Mock(side_effect=lambda path: order.append(("plan",))),
        )
        # show_plan closes the spinner pane itself; preparing() closes it again, a no-op, on the way out.
        self.assertEqual(order, [("spinner", "the plan"), ("plan",), ("close",)])
        used["open_player"].assert_called_once()
```

- Replace `test_first_play_renders_the_audio_then_shows_the_plan_and_plays_it` with:

```python
    def test_first_play_shows_the_plan_and_plays_it_before_the_audio_is_saved(self):
        def open_player(path, audio, paused):
            self.assertFalse(self.audio.exists(), "the player waited for the whole recording")

        player = mock.Mock(side_effect=open_player)
        used = self.run_worker(open_player=player)
        player.assert_called_once()
        self.assertTrue(self.audio.exists())
        used["play"].assert_not_called()
        used["show_plan"].assert_called_once_with(str(self.source.resolve()))
        self.assertEqual(self.titles(used["notify"]), ["Speak: preparing the plan"])
```

- In `test_the_player_starts_playing`, expect `player.assert_called_once_with(str(self.source.resolve()), speak.LIVE_AUDIO, paused=False)`.
- In `test_a_corrupt_saved_audio_is_reported_and_replaced`, expect `used["open_player"].assert_called_once_with(str(self.source.resolve()), speak.LIVE_AUDIO, paused=False)`.

Update `WorkerSelectionTest`:
- In `run_worker`, add `FEED_WAIT=0.1` to `fakes`.
- Replace `test_shows_the_panes_once_the_audio_is_saved` with:

```python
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
```

- In `test_a_spinner_shows_while_preparing_and_closes_before_the_panes_open`, rename it `test_the_panes_open_in_place_of_the_spinner` and expect `[("spinner", "the selection"), ("panes",), ("close",)]`.

Update `WorkerAnswerTest.run_worker`: add `FEED_WAIT=0.1` to `fakes`.

Update `PanesTest`:
- In `setUp`, add to `patches`: `mock.patch.object(speak, "LIVE_AUDIO", self.tmp / "live.pcm")`. After the patches start, add `(self.tmp / "live.lrc").write_text("[00:00.00]Hi.\n")`.
- In `test_a_selection_opens_its_text_captions_and_player_in_a_column`, the captions and player lines now name the live files:

```python
            "plugin pane open --plugin speak --entrypoint captions --placement split --direction down"
            f" --cwd {folder} --env SPEAK_LYRICS={self.tmp}/live.lrc --env SPEAK_SOCKET=/s/mpv.sock"
            " --no-focus --target-pane p1",
            "plugin pane open --plugin speak --entrypoint plan-player --placement split --direction down"
            f" --cwd {folder} --env SPEAK_AUDIO={self.tmp}/live.pcm --env SPEAK_SOCKET=/s/mpv.sock"
            " --no-focus --target-pane p2",
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python3 -m unittest tests.test_speak`
Expected: failures in `RenderLiveTest` (`render()` has no `show`), `RecordingTest` (no `.txt` until `finish()`), and the updated worker and panes tests.

- [ ] **Step 3: Write the implementation**

In `Recording.start`, write the source first. In `Recording.finish`, delete the two lines that write it (`if self.source is not None:` / `self.raw.write_text(self.source)`). Update the class docstring's second sentence to say "With source, the text that was rewritten is saved too, as <base>.txt, from the start, so the text pane can show it while the rest renders."

```python
    def start(self):
        self.base.parent.mkdir(parents=True, exist_ok=True)
        if self.source is not None:
            self.raw.write_text(self.source)
        self.encoder = subprocess.Popen(
            ...unchanged...
        )
```

Replace `render` with this. `recording.start()` moves inside the `try`, so a failed start still removes the `.txt`:

```python
# Playback waits for this many blocks: a head start, so it doesn't catch up with rendering and stall.
HEAD_START_BLOCKS = 2


def render(text, config, base, prompt=PLAN_PROMPT, timeout=None, keep_source=False, show=None):
    """Rewrite text for listening and save the speech as <base>.md, .lrc and .opus.

    With show, the speech also plays while it renders. Once HEAD_START_BLOCKS
    blocks are ready, or the text ends first, show() opens the panes on
    LIVE_AUDIO. Every block's PCM then goes to the player through that FIFO,
    and the captions so far to the .lrc beside it. With keep_source, text
    itself is saved as <base>.txt from the start. Raises when the rewrite or
    the TTS fails, and then saves nothing.
    """
    speech = kokoro_speech if config["engine"] == "kokoro" else qwen_speech
    recording = Recording(base, source=text if keep_source else None)
    feed = Feed(LIVE_AUDIO) if show else None
    lyrics = LIVE_AUDIO.with_suffix(".lrc")
    playing = False

    def play():
        nonlocal playing
        playing = True
        show()
        feed.start()

    try:
        recording.start()
        for chunk, audio, captions in speech(rewrite_stream(text, config, prompt, timeout), config):
            recording.add_text(chunk, captions)
            recording.write(audio)
            if feed:
                feed.add(audio)
                # Replaced whole, so the captions pane never reads half a file.
                partial = lyrics.with_name(lyrics.name + ".part")
                partial.write_text(lrc_text(recording.captions))
                partial.replace(lyrics)
                if len(recording.parts) == HEAD_START_BLOCKS:
                    play()
        if not recording.parts:
            raise RuntimeError("the rewrite was empty")
        if feed and not playing:
            play()
        recording.finish()
        if not recording.finished:
            raise RuntimeError(f"couldn't save {recording.audio}")
        if feed:
            feed.end()
    finally:
        if not recording.finished:
            recording.abort()
```

In `worker_plan`, from the `try: text = source.read_text(...)` block to the end, the function becomes:

```python
    try:
        text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        notify("Speak: can't read the plan", str(error))
        return

    def show():
        show_plan(str(source))
        open_player(str(source), LIVE_AUDIO, paused=False)

    with preparing("the plan"):
        try:
            ensure_tts(config)
        except (OSError, RuntimeError) as error:
            notify("Speak: couldn't start the speech server", str(error))
            return
        if config["rewrite"]:
            notify("Speak: preparing the plan",
                   f"It starts playing once its first blocks are ready. {cancel_hint('the plan')}")
            try:
                render(text, config, base, timeout=config["planRewriteTimeout"], show=show)
                return
            except (OSError, RuntimeError, http.client.HTTPException) as error:
                if isinstance(error, urllib.error.URLError):
                    notify("Speak: TTS failed", f"{config['baseUrl']}: {error}")
                    return
                print(f"rewrite failed, reading cleaned text instead: {error!r}", file=sys.stderr)
    show_plan(str(source))
    # The cleaned text is a degraded fallback, so it is streamed and never saved.
    say_cleaned(text, config)
```

Change the first docstring line to `"""Prepare a plan's audio, showing the plan with a player that plays it from its first blocks.`.

In `prepare_selection`, change the notification and the render call, and delete the final `show_selection(base)` line after the `with` block:

```python
        notify(f"Speak: preparing {label}", f"It starts playing once its first blocks are ready. {cancel_hint(label)}")
        try:
            render(text, config, base, prompt=PLAN_PROMPT, timeout=config["rewriteTimeout"], keep_source=True,
                   show=lambda: show_selection(base))
        except (OSError, RuntimeError, http.client.HTTPException) as error:
            ...unchanged...
            return
```

Its docstring's first line becomes `"""Rewrite text and save its speech as a selection of cwd's project, shown with captions and a player as it renders.`.

In `show_selection`, play the live FIFO:

```python
    if view:
        open_player(text, LIVE_AUDIO, paused=False)
```

Its docstring's first paragraph becomes: `Show a selection's original text, live captions and player in a column beside the key pane, the player on LIVE_AUDIO as it renders.`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python3 -m unittest tests.test_speak`
Expected: all pass, still in about 7 s. If a worker test takes 10 s, its `run_worker` is missing `FEED_WAIT=0.1`.

- [ ] **Step 5: Commit**

```bash
git add speak.py tests/test_speak.py
git commit -m "feat(speak): play and show speech from its first two blocks

render() opens the text, captions and player panes once two blocks
are ready, then feeds each later block to the player's FIFO and
rewrites a live .lrc while it plays. The saved .md, .lrc and .opus
still appear only when the whole recording is done; a selection's
.txt is now written at the start for the text pane."
```

(End the message with the Co-Authored-By line.)

---

### Task 4: Close the panes of a render cancelled or failed mid-play

Pressing the starting key, `speak.close` or `speak.stop` already SIGTERMs the worker, which `exit_on_sigterm` turns into `SystemExit`, so `render`'s `finally` runs. Here that `finally` also closes the panes once they were shown. Then a cancelled or failed render leaves no player on a recording that won't be saved.

**Files:**
- Modify: `speak.py`: add `close_audio_panes`, have `close_panes` (around line 1562) call it, and extend `render`'s `finally`
- Test: `tests/test_speak.py`: `RenderLiveTest`, `WorkerPlanTest`, `WorkerSelectionTest`

**Interfaces:**
- Consumes: `render`'s `playing` flag from Task 3, and `close_pane`, `load_panes` and `save_panes`.
- Produces: `close_audio_panes()` closes the `preparing`, `plan`, `captions` and `player` panes recorded in `panes.json`, skipping any closed by hand. `close_panes()` is `stop()` then `close_audio_panes()`.

- [ ] **Step 1: Write the failing tests**

Add to `RenderLiveTest`:

```python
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
```

Add to `WorkerPlanTest`:

```python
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
            show_plan=mock.Mock(side_effect=lambda path: order.append("plan")),
            play=mock.Mock(side_effect=lambda chunks, config: order.append("cleaned")),
        )
        self.assertEqual(order, ["plan", "player", "closed", "plan", "cleaned"])
        self.assertFalse(self.audio.exists())
```

Add to `WorkerSelectionTest`:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python3 -m unittest tests.test_speak.RenderLiveTest tests.test_speak.WorkerPlanTest tests.test_speak.WorkerSelectionTest`
Expected: ERROR. `speak` has no attribute `close_audio_panes`.

- [ ] **Step 3: Write the implementation**

Replace `close_panes` with:

```python
def close_audio_panes():
    """Close the spinner, text, captions and player panes this plugin opened, skipping any closed by hand."""
    panes = load_panes()
    for role in ("preparing", "plan", "captions", "player"):
        close_pane(panes, role)
    save_panes(panes)


def close_panes():
    """The speak.close action: stop any speech or preparing, and close every pane this plugin opened.

    Panes already closed by hand are skipped, and no other pane is touched.
    """
    stop()
    close_audio_panes()
```

In `render`, the `finally` becomes:

```python
    finally:
        if not recording.finished:
            recording.abort()
            if playing:
                close_audio_panes()  # its player plays a recording that won't be saved
```

Add one sentence to `render`'s docstring, before "Raises": "A render cancelled or failed once it is playing closes its panes."

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python3 -m unittest tests.test_speak`
Expected: all pass, including `PanesTest.test_close_stops_speech_and_closes_every_audio_pane`, which is unchanged.

- [ ] **Step 5: Commit**

```bash
git add speak.py tests/test_speak.py
git commit -m "feat(speak): close the panes of a render cancelled mid-play

Pressing the starting key, speak.close or speak.stop while blocks are
still rendering, or the rewrite failing then, saves nothing and now
closes the spinner, text, captions and player panes too."
```

(End the message with the Co-Authored-By line.)

---

### Task 5: Document streaming playback

**Files:**
- Modify: `README.md`: "How it works" (lines 19, 21, 25 and 27), "Requirements" (line 43), the key table (around line 100) and the paragraph after the key bindings (line 116)
- Modify: `herdr-plugin.toml`: the comments above `plan`, `selection`, `plan-player` and `preparing`

**Interfaces:** none (docs only).

- [ ] **Step 1: Edit `README.md`**

Replace the paragraph that starts "The plugin then prepares the audio:" (line 19) with:

> The plugin then prepares the audio: it rewrites the plan with `prompt-plan.md`, which keeps every step and decision in order rather than shortening the plan, and turns each block of the rewrite into speech as it streams in. Extended thinking is turned off for the rewrite, because it can delay the first words by a minute. Until the first two blocks are ready, which takes a few seconds, a pane to the right shows a spinner and the seconds so far. Then the plan opens read-only in `nvim` in a pane to the right. Under it, a captions pane shows the spoken rewrite with the current sentence in bold and the ones before it faint, and under that an `mpv` player starts playing while the rest of the plan is still being prepared. Each later block joins the audio and the captions as it is ready. While it prepares you can pause and seek back, but not forward past what is ready, and if playback catches up it waits for the next block. Pressing the key again before the whole plan is prepared cancels it, even while it plays: nothing is saved, and the spinner, text, captions and player panes close. Plans saved before captions existed have no `.lrc`, so they open with just the player until they are prepared again. Focus stays where it was. The player shows the time and a progress bar: space plays and pauses, the left and right arrows seek 5 seconds, up and down seek a minute, and `q` closes it. Quitting `nvim` closes the plan's pane. If the rewrite fails, the plan still opens and its text is read with the markdown removed, but nothing is saved.

In the next paragraph (line 21), change "so players such as sptlrx and mpv can show the text in step with the audio" to "so the captions pane can show the text in step with the audio". Then add, after the sentence that ends "that block is one caption line.":

> The saved files appear only once the whole recording is done, so a replay never picks up a cancelled or half-prepared one.

Replace the paragraph that starts "It rewrites the selection with" (line 25) with:

> It rewrites the selection with `prompt-plan.md` and prepares the audio a block at a time; a pane to the right shows a spinner until the first two blocks are ready, which takes a few seconds. Then three panes open in a column to the right, without taking focus: the text you selected, read-only in `nvim` with markdown highlighting; live captions of the spoken rewrite, the sentence being spoken in bold and the earlier ones faint; and the `mpv` player, already playing while the rest is prepared. Later blocks join the audio and the captions as they are ready. Pause and seek in the player and the captions follow; you can seek back while it prepares, but not forward past what is ready. Pressing the key again before it is all prepared cancels it, even while it plays: nothing is saved and the panes close. Quit `nvim`, and press `q` in the captions and the player, to close their panes. A selection replaces an open plan's panes, and picking a plan replaces the selection's. If nothing is selected, it shows a "Speak: nothing selected" notification, but herdr doesn't pop up notifications for the tab you're in, so you may not see it.

In the paragraph after it (line 27), delete the last sentence: "sptlrx runs with its own settings from the plugin state directory, so your own sptlrx config is left alone." In the "Last answer" paragraph (line 29), change "Pressing the key again while it prepares cancels it." to "Pressing the key again before it is all prepared cancels it."

In "Requirements" (line 43), change "`mpv` for the replay player, `sptlrx` and `mpv-mpris` for live captions (`sudo apt install sptlrx mpv-mpris`), and" to "`mpv` for the player, which the captions follow, and".

In the key table, replace the end of both the `speak.plan` and the `speak.selection` rows, "Invoke again to cancel preparing.", with "Invoke again before it is all prepared, even while it plays, to cancel it."

Replace the paragraph that starts "Any of these keys cancels" (line 116) with:

> Any of these keys cancels a plan, selection or picked answer until it is all prepared, even once it has started playing, whichever key started it; until then pressing one can't start something new. Once it is all prepared, `mpv` plays on by itself, so press `q` in the player to stop it. When you're done, `prefix+shift+b` stops everything and closes every pane the plugin opened in one go; panes you closed yourself are skipped, and your own panes are never touched.

- [ ] **Step 2: Edit the comments in `herdr-plugin.toml`**

Above `id = "plan"`:

```toml
# Press to pick a markdown plan, or paragraphs of the last answer, and hear it;
# press again before it is all prepared, even while it plays, to cancel.
```

Above `id = "selection"`:

```toml
# Select text in a pane, then press to hear it rewritten, shown beside the pane
# with live captions and a player from its first blocks; press again before it
# is all prepared, even while it plays, to cancel.
```

Above `id = "plan-player"`:

```toml
# Opened under the captions once the first blocks are ready: mpv on the speech as
# it is prepared, or on a saved plan's audio, with a progress bar, so it can be
# paused and scrubbed. q closes it.
```

Above `id = "preparing"`:

```toml
# Opened by a worker while it prepares a plan or selection, where its panes will
# appear: a spinner and the seconds so far. The panes take its place once the
# first blocks are ready.
```

- [ ] **Step 3: Check nothing still mentions sptlrx or MPRIS**

Run: `grep -n -i "sptlrx\|mpris" README.md herdr-plugin.toml speak.py`
Expected: only the `LIVE_PLAYER` comment in `speak.py` that names mpv-mpris.

Run: `python3 -m unittest tests.test_speak`
Expected: all pass (`ManifestTest` reads the manifest).

- [ ] **Step 4: Commit**

```bash
git add README.md herdr-plugin.toml
git commit -m "docs(readme): describe playing speech from its first blocks

Say that the panes open and play once two blocks are ready, that the
key cancels until the whole recording is saved, and drop sptlrx and
mpv-mpris from the requirements."
```

(End the message with the Co-Authored-By line.)

---

### Final check (after Task 5)

Do this by hand in herdr, with Qwen3-TTS running. It is the spec's "done when".

1. Select a few paragraphs and press `prefix+shift+a`. The spinner shows, then the text, captions and player open and play while `tail -f ~/.local/state/herdr/plugins/speak/speak.log` shows no errors. Captions for later blocks appear as they are added.
2. While it is still rendering, press `←` a few times in the player: it seeks back.
3. Press `prefix+shift+v`, pick **Last answer**, and press Enter. Then pick a plan that has never been spoken. Both stream the same way.
4. Start another selection and press `prefix+shift+a` again mid-render. The panes close and `ls ~/.local/state/herdr/plugins/speak/spoken/<project>/` shows nothing new.
5. Pick the plan from step 3 again. It replays from its saved `.opus` and `.lrc` with the captions following.

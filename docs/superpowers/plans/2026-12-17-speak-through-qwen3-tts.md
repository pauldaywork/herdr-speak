# Speak Through Qwen3-TTS Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Qwen3-TTS, served by talk-back's qwentts.cpp container, herdr-speak's default voice in place of Kokoro, with talk-back's settings, its sigh gate, its sentence blocks and pauses, and Parakeet caption times.

**Architecture:** Everything stays in `speak.py` (one file, as now), ported from talk-back's TypeScript. A new `engine` setting picks `qwen` (default) or `kokoro`. `render()` hands the streamed rewrite to an engine function that yields `(text, PCM, captions)` per chunk: `kokoro_speech` is today's path, and `qwen_speech` groups the text into talk-back's blocks, synthesizes each with one seed per recording through the sigh gate, adds talk-back's pauses, and asks Parakeet for each block's segment start times. `ensure_kokoro` becomes `ensure_service`, which starts any of the three containers, downloading Qwen's model files first, and `ensure_tts`, which starts the ones the engine needs and warms up any it started.

**Tech Stack:** Python 3 standard library only (`urllib`, `wave`, `subprocess`, `unittest`), Docker, qwentts.cpp (OpenAI-style `/v1/audio/speech`), Parakeet (OpenAI-style `/v1/audio/transcriptions`).

**Spec:** Taskwarrior task `4115d8e6-35c8-4fba-b33d-30157c0f335d`: its description and notes (`task rc.json.array=on 4115d8e6-35c8-4fba-b33d-30157c0f335d export`). The TypeScript being ported is in `~/Projects/talk-back`: `helper/speaker.ts`, `helper/sighGate.ts`, `helper/speechText.ts`, `helper/services.ts`, `helper/config.ts`, `shared/voices.ts`, and their `.spec.ts` tests.

## Global Constraints

- Stay in Python inside `speak.py`; do not rewrite herdr-speak in TypeScript. Standard library only, no new dependencies.
- Qwen3-TTS is the default engine. `"engine": "kokoro"` in `config.json` keeps today's Kokoro path, including `/dev/captioned_speech` and the GPU image picker. `~/.pi/speak.json` is read only for the kokoro engine.
- Qwen defaults: baseUrl `http://127.0.0.1:8881/v1`, model `qwen3-tts`, voice `dylan`, instructions = talk-back's warm tone, language `English`, `subtalker_top_k` 20, `response_format` `pcm`, `stream` true.
- Qwen container: name `qwen3-tts`, image `ghcr.io/serveurpersocom/qwentts.cpp:cuda13-2edb35f87b709a070b2d5379f77e5c52a1daa585`, port `127.0.0.1:8881:8080`, GGUF files downloaded to `~/models/qwen3-tts` via `.part`, 300 s health wait, then one warm-up request.
- Parakeet container: name `parakeet`, image `ghcr.io/achetronic/parakeet:0.12.0-cuda`, port `127.0.0.1:5092`, started the same way.
- One random seed per recording, sent with every request. The sigh gate on each chunk's PCM. Blocks of 2 sentences first, then whole paragraphs to at least 4 sentences, capped at 1000 characters. 1000 ms of silence after a paragraph, 300 ms otherwise.
- Captions: each block's audio goes to Parakeet as WAV at `/v1/audio/transcriptions` with `response_format` `verbose_json`; segment starts are the sentence times. If the segment count doesn't match the block's sentences, or Parakeet is down, that block is one caption line at its start.
- Out of scope: changing talk-back or `~/.pi/speak.json`; Qwen3-ForcedAligner; talk-back's beeps, recording, and voice or tone pickers.
- The talk-back containers are shared: never stop, remove or recreate `qwen3-tts` or `parakeet` without asking the user, since talk-back may be using them.
- Commits: Conventional Commits (`feat(speak): …`), ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Run tests with `python3 -m unittest` from the repo root. The suite has 149 passing tests before this plan starts.

## Facts checked against the live containers (2026-12-17)

- `GET http://127.0.0.1:8881/health` and `GET http://127.0.0.1:5092/health` both answer `{"status":"ok"}`. Kokoro answers `{"status":"healthy"}`.
- `POST /v1/audio/speech` with the Qwen body above returns `audio/pcm`, 24 kHz mono s16le.
- Parakeet accepts a 24 kHz mono 16-bit WAV, and `verbose_json` replies `{"text", "duration", "segments": [{"start", "end", "text", …}]}`. It has no word timings (`timestamp_granularities[]=word` is ignored). Segments usually match sentences, but it sometimes merges two ("here, then a second one follows."), which is when the one-line fallback applies.
- `~/models/qwen3-tts` already holds both GGUF files (about 2.3 GB together).

## File structure

- Modify `speak.py`: settings, the ported talk-back code, Parakeet captions, the service starter, and the workers' calls.
- Modify `tests/test_speak.py`: ported talk-back tests, new tests, and Kokoro-specific tests switched to the kokoro engine.
- Modify `README.md` and `herdr-plugin.toml`: describe Qwen setup, Parakeet captions, and the kokoro engine.

---

### Task 1: Engine settings and Qwen defaults

**Files:**
- Modify: `speak.py:44-80` (`DEFAULTS`, `load_config`)
- Test: `tests/test_speak.py`

**Interfaces:**
- Produces: `speak.WARM_TONE` (str); `speak.DEFAULTS` with keys `engine`, `instructions`, `language`, `subtalkerTopK`, `seed`, `parakeetUrl` added and Qwen values for `baseUrl`, `model`, `voice`, `container`, `image`, `startTimeout`; `speak.KOKORO_DEFAULTS` (dict, includes `"engine": "kokoro"`); `load_config() -> dict`. In tests: module-level `KOKORO = dict(speak.DEFAULTS, **speak.KOKORO_DEFAULTS)`.

- [ ] **Step 1: Write the failing tests**

Add after `import speak  # noqa: E402` in `tests/test_speak.py`:

```python
# Settings for the tests of Kokoro's path: captioned speech and word timings.
KOKORO = dict(speak.DEFAULTS, **speak.KOKORO_DEFAULTS)
```

Add this test class (after `RewriteStreamTest`):

```python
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
```

- [ ] **Step 2: Run them to see them fail**

Run: `python3 -m unittest tests.test_speak.LoadConfigTest -v`
Expected: ERROR, `AttributeError: module 'speak' has no attribute 'KOKORO_DEFAULTS'` (at import of the module-level `KOKORO`).

- [ ] **Step 3: Implement**

In `speak.py`, replace `DEFAULTS` and `load_config` (lines 44-80) with:

```python
# talk-back's default tone (shared/voices.ts): an instruction to Qwen3-TTS, not to Claude.
WARM_TONE = (
    "Very calm, soft and low-pitched but don't speak slowly. "
    "Keep the pitch level throughout, and do not rise at the end of questions."
)

DEFAULTS = {
    "engine": "qwen",  # or "kokoro"
    "baseUrl": "http://127.0.0.1:8881/v1",
    "model": "qwen3-tts",
    "voice": "dylan",
    "instructions": WARM_TONE,
    "language": "English",
    "subtalkerTopK": 20,  # talk-back's pick: steadier delivery than the server default
    "seed": None,  # None draws one per recording, so all its blocks sound alike
    "parakeetUrl": "http://127.0.0.1:5092",  # caption times for Qwen's speech
    "speed": 1.0,  # Kokoro only
    "rewrite": True,
    "rewriteModel": "haiku",
    "rewriteTimeout": 60,
    "planRewriteTimeout": 300,  # plans are long, and the rewrite keeps every step
    "spokenDir": None,  # None saves spoken plans under the plugin state dir
    "autoStart": True,
    "container": "qwen3-tts",
    # The cuda13 image needs NVIDIA driver 600 or later; older drivers want a cuda12 tag.
    "image": "ghcr.io/serveurpersocom/qwentts.cpp:cuda13-2edb35f87b709a070b2d5379f77e5c52a1daa585",
    "startTimeout": 300,  # covers the first docker run, which downloads the image
    "player": [
        "ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet",
        "-f", "s16le", "-ar", "24000", "-ch_layout", "mono", "-i", "-",
    ],
}

# What "engine": "kokoro" in config.json changes: the Kokoro-FastAPI server used before Qwen.
KOKORO_DEFAULTS = {
    "engine": "kokoro",
    "baseUrl": "http://127.0.0.1:8880/v1",
    "model": "kokoro",
    "voice": "af_bella",
    "container": "kokoro-tts",
    "image": None,  # None picks the GPU image to match the NVIDIA GPU
    "startTimeout": 120,
}


def load_config():
    """Defaults for config.json's engine, then for Kokoro the shared pi voice settings, then config.json."""
    try:
        own = json.loads((CONFIG_DIR / "config.json").read_text())
    except (OSError, ValueError):
        own = {}
    if not isinstance(own, dict):
        own = {}
    config = dict(DEFAULTS)
    if own.get("engine") == "kokoro":
        config.update(KOKORO_DEFAULTS)
        try:
            pi = json.loads((Path.home() / ".pi" / "speak.json").read_text())
            provider = pi.get("providers", {}).get("openai-compatible", {})
            for src, dst in (("baseUrl", "baseUrl"), ("model", "model"), ("voice", "voice"), ("rate", "speed")):
                if provider.get(src) is not None:
                    config[dst] = provider[src]
        except (OSError, ValueError):
            pass
    config.update(own)
    return config
```

- [ ] **Step 4: Point the Kokoro-specific tests at the kokoro engine**

These tests exercise Kokoro's captioned path, so they keep Kokoro's settings. In `tests/test_speak.py`:

- `WorkerPlanTest.setUp`: in `self.config = dict(speak.DEFAULTS, spokenDir=…, player=…)` replace `speak.DEFAULTS` with `KOKORO`.
- `RenderTest.setUp`: `self.config = dict(speak.DEFAULTS)` → `self.config = dict(KOKORO)`.
- `RenderTest.test_sigterm_mid_render_leaves_no_partial_files`: in the child script, `"speak.render('# Plan', dict(speak.DEFAULTS), Path(sys.argv[1]), keep_source=True)\n"` → `"speak.render('# Plan', dict(speak.DEFAULTS, **speak.KOKORO_DEFAULTS), Path(sys.argv[1]), keep_source=True)\n"`.
- `SynthesizeCaptionedTest.setUp`: `dict(speak.DEFAULTS, baseUrl=…, voice="af_bella")` → `dict(KOKORO, baseUrl=…, voice="af_bella")`.
- `WorkerSelectionTest.setUp` and `WorkerAnswerTest.setUp`: `dict(speak.DEFAULTS, spokenDir=…)` → `dict(KOKORO, spokenDir=…)`.

- [ ] **Step 5: Run the whole suite**

Run: `python3 -m unittest`
Expected: OK, 153 tests.

- [ ] **Step 6: Commit**

```bash
git add speak.py tests/test_speak.py
git commit -m "feat(speak): default to Qwen3-TTS settings, with an engine switch for Kokoro

Qwen3-TTS through talk-back's qwentts.cpp container becomes the default
voice, with talk-back's model, voice, tone, language and subtalker
settings. \"engine\": \"kokoro\" in config.json keeps the Kokoro server,
and only then are ~/.pi/speak.json's voice settings read.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: talk-back's sentence blocks

Port `helper/speechText.ts` (`stripMarkdown`, `splitSentences`, `finishedSentences`, `toSentences`) and `takeBlock` from `helper/speaker.ts`, plus a `blocks()` generator that groups the streamed rewrite into blocks. talk-back takes a later block as soon as text is there because it plays live; `render()` saves the audio before playing, so `blocks()` instead waits until one sentence past a block has arrived. That makes the blocks the same however the text streams.

**Files:**
- Modify: `speak.py` (new section after `synthesize_captioned`, before `AUDIO_FORMAT`)
- Test: `tests/test_speak.py`

**Interfaces:**
- Produces:
  - `strip_inline_markdown(text: str) -> str`
  - `split_sentences(text: str) -> list[str]`
  - `finished_sentences(text: str) -> tuple[str, str]`
  - `to_sentences(text: str, ends_reply: bool) -> list[tuple[str, bool]]` — `(sentence, ends_paragraph)`
  - `take_block(sentences: list[tuple[str, bool]], first: bool) -> int` — how many from the front
  - `blocks(deltas: Iterable[str]) -> Iterator[list[tuple[str, bool]]]`
  - `block_text(block: list[tuple[str, bool]]) -> str` — the sentences joined by spaces
  - constants `FIRST_BLOCK_SENTENCES = 2`, `BLOCK_SENTENCES = 4`, `MAX_BLOCK_CHARS = 1000`

- [ ] **Step 1: Write the failing tests**

Ported from talk-back's `speechText.spec.ts` and the `takeBlock` test in `speaker.spec.ts`, plus tests of `blocks()`:

```python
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


class BlocksTest(unittest.TestCase):
    TEXT = "Hello. How are **you**? Fine. A.\n\nB. C. D.\n\nE. F."

    def texts(self, deltas):
        return [speak.block_text(block) for block in speak.blocks(deltas)]

    def test_two_sentences_then_whole_paragraphs_of_at_least_four(self):
        self.assertEqual(self.texts([self.TEXT]), ["Hello. How are you?", "Fine. A. B. C. D.", "E. F."])

    def test_each_block_knows_whether_it_ends_a_paragraph(self):
        self.assertEqual([block[-1][1] for block in speak.blocks([self.TEXT])], [False, True, True])

    def test_the_blocks_dont_depend_on_how_the_text_streams(self):
        self.assertEqual(self.texts(list(self.TEXT)), self.texts([self.TEXT]))

    def test_a_block_comes_out_before_the_stream_ends(self):
        def deltas():
            yield "One. Two. Three. Four"  # "Three." is finished once "Four" starts
            raise RuntimeError("still streaming")

        self.assertEqual(speak.block_text(next(speak.blocks(deltas()))), "One. Two.")

    def test_nothing_makes_no_blocks(self):
        self.assertEqual(self.texts(["", "  "]), [])
```

- [ ] **Step 2: Run them to see them fail**

Run: `python3 -m unittest tests.test_speak.SpeechTextTest tests.test_speak.TakeBlockTest tests.test_speak.BlocksTest -v`
Expected: ERROR, `AttributeError: module 'speak' has no attribute 'strip_inline_markdown'` (and the like).

- [ ] **Step 3: Implement**

Add to `speak.py`, after `synthesize_captioned` and before `AUDIO_FORMAT = …`:

```python
# --- Grouping text into Qwen blocks (ported from talk-back) ---------------------


# talk-back's stripMarkdown (helper/speechText.ts), itself adapted from strip_markdown above.
# Headings and lists are left to the rewrite prompt: stripping them here lost paragraph breaks.
def strip_inline_markdown(text):
    text = re.sub(r"```.*?(```|$)", " ", text, flags=re.S)
    text = re.sub(r"^\s*\|.*\|\s*$", " ", text, flags=re.M)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[*_`~]+", "", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    return re.sub(r"^\n+", "", re.sub(r"\n{3,}", "\n\n", text))  # a blank line still ends a paragraph


# A sentence ends at . ! or ?, and any closing quote or bracket after it.
SPOKEN_END = re.compile(r"[.!?][\"'”’)\]]*\s+")
# ...and is finished once the next one starts.
FINISHED_END = re.compile(r"[.!?][\"'”’)\]]*\s+(?=\S)")


def split_sentences(text):
    pieces, start = [], 0
    for match in SPOKEN_END.finditer(text):
        pieces.append(text[start:match.end()])
        start = match.end()
    pieces.append(text[start:])
    return [piece.strip() for piece in pieces if piece.strip()]


def finished_sentences(text):
    """(finished sentences, the one still being written), cutting only outside a code block.

    The space after a finished sentence, and whether it is a blank line, comes with it.
    """
    cut = 0
    for match in FINISHED_END.finditer(text):
        if text[:match.start()].count("```") % 2 == 0:
            cut = match.end()
    return text[:cut], text[cut:]


def to_sentences(text, ends_reply):
    """(sentence, ends_paragraph) for finished text: true when a blank line follows it, or the reply ends there."""
    paras = re.split(r"\n\s*\n", strip_inline_markdown(text))
    found = []
    for i, para in enumerate(paras):
        sentences = split_sentences(para)
        for j, sentence in enumerate(sentences):
            found.append((sentence, j == len(sentences) - 1 and (i < len(paras) - 1 or ends_reply)))
    return found


# A short first block starts speech sooner, and one sentence alone comes out livelier than the rest.
FIRST_BLOCK_SENTENCES = 2
# A later block takes whole paragraphs until it has at least this many sentences, up to MAX_BLOCK_CHARS.
BLOCK_SENTENCES = 4
MAX_BLOCK_CHARS = 1000


def take_block(sentences, first):
    """How many of sentences, from the front, make the next block: Qwen drifts less within a block."""
    if first:
        return min(FIRST_BLOCK_SENTENCES, len(sentences))
    n = chars = 0
    while n < len(sentences):
        chars += len(sentences[n][0]) + 1
        if n > 0 and chars > MAX_BLOCK_CHARS:
            break
        n += 1
        if sentences[n - 1][1] and n >= BLOCK_SENTENCES:
            break
    return n


def blocks(deltas):
    """The streamed rewrite as blocks of (sentence, ends_paragraph), as talk-back groups a reply.

    A block comes out once a sentence after it has arrived, so more text can't
    change it, and the blocks are the same however the text streams.
    """
    buffer, pending, first = "", [], True
    for delta in deltas:
        finished, buffer = finished_sentences(buffer + delta)
        pending += to_sentences(finished, False)
        while pending and (n := take_block(pending, first)) < len(pending):
            yield pending[:n]
            del pending[:n]
            first = False
    pending += to_sentences(buffer, True)
    while pending:
        n = take_block(pending, first)
        yield pending[:n]
        del pending[:n]
        first = False


def block_text(block):
    return " ".join(sentence for sentence, _ in block)
```

- [ ] **Step 4: Run the tests**

Run: `python3 -m unittest tests.test_speak.SpeechTextTest tests.test_speak.TakeBlockTest tests.test_speak.BlocksTest -v`
Expected: PASS. Then `python3 -m unittest`: OK.

- [ ] **Step 5: Commit**

```bash
git add speak.py tests/test_speak.py
git commit -m "feat(speak): group spoken text into talk-back's Qwen blocks

Port talk-back's sentence splitting and block taking: two sentences
first, then whole paragraphs to at least four sentences, capped at 1000
characters. Blocks come out once a sentence after them has arrived, so
a saved recording doesn't depend on how the rewrite streamed.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: The sigh gate

Port `helper/sighGate.ts`: it silences the loud breaths Qwen3-TTS sometimes makes in place of a word, as the PCM streams.

**Files:**
- Modify: `speak.py` (new section after the blocks section from Task 2; add `import math`)
- Test: `tests/test_speak.py` (add `import array`)

**Interfaces:**
- Produces: `class SighGate` with `push(chunk: bytes) -> list[bytes]` (audio safe to play now) and `end() -> list[bytes]` (the rest, once the clip has ended; may include `b""`). In tests: module-level `pcm_frame(sample) -> bytes`, `LOUD`, `SOFT`, `HISS` (each one 20 ms frame, 960 bytes).

- [ ] **Step 1: Write the failing tests**

Add `import array` to the imports of `tests/test_speak.py`, then:

```python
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
```

- [ ] **Step 2: Run them to see them fail**

Run: `python3 -m unittest tests.test_speak.SighGateTest -v`
Expected: ERROR, `AttributeError: module 'speak' has no attribute 'SighGate'`.

- [ ] **Step 3: Implement**

Add `import math` to `speak.py`'s imports (alphabetical, after `json`). Then, after `block_text`:

```python
# --- Silencing Qwen's sighs (ported from talk-back's helper/sighGate.ts) ----------

# Qwen3-TTS sometimes breathes out loudly, up to -31 dB, in place of a word. A
# sigh is noise-like for SIGH_FRAMES or more; the longest "s" or "sh" in a word
# measured 280 ms. Up to GAP_FRAMES of other sound may break the noise.
# Ordinary breaths are kept.
FRAME = 960  # 20 ms of 24 kHz s16 PCM
SILENT_DB = -70
NOISY_CROSSINGS = 150
SIGH_FRAMES = 18  # 360 ms
GAP_FRAMES = 2


def frame_level(frame):
    samples = memoryview(frame).cast("h")  # native byte order: little-endian on x86 and ARM
    return 10 * math.log10(sum(x * x for x in samples) / len(samples) / 32768 ** 2 + 1e-12)


def zero_crossings(frame):
    """How often the wave crosses zero in a frame: breath and hiss cross far more than a voice."""
    samples = memoryview(frame).cast("h")
    return sum((a >= 0) != (b >= 0) for a, b in zip(samples, samples[1:]))


class SighGate:
    """Silences sighs in one clip's PCM as it streams."""

    def __init__(self):
        self.rest = b""  # less than a frame
        self.held = []  # a noisy run, held until it is known to be a sigh or not
        self.gap = 0
        self.in_sigh = False

    def push(self, chunk):
        """Audio safe to play now: a noisy run waits up to SIGH_FRAMES."""
        data = self.rest + chunk
        out, at = [], 0
        while at + FRAME <= len(data):
            frame = data[at:at + FRAME]
            at += FRAME
            noisy = frame_level(frame) > SILENT_DB and zero_crossings(frame) > NOISY_CROSSINGS
            if self.in_sigh:
                if noisy:
                    out.append(bytes(FRAME))
                else:
                    self.in_sigh = False
                    out.append(frame)
            elif noisy:
                self.held.append(frame)
                self.gap = 0
                if len(self.held) >= SIGH_FRAMES:
                    out += [bytes(FRAME)] * len(self.held)
                    self.held = []
                    self.in_sigh = True
            elif self.held and self.gap < GAP_FRAMES:
                self.gap += 1
                self.held.append(frame)
            else:
                out += self.held + [frame]
                self.held = []
                self.gap = 0
        self.rest = data[at:]
        return out

    def end(self):
        """The rest, once the clip has ended."""
        out = self.held + [self.rest]
        self.rest, self.held, self.gap, self.in_sigh = b"", [], 0, False
        return out
```

- [ ] **Step 4: Run the tests**

Run: `python3 -m unittest tests.test_speak.SighGateTest -v`
Expected: PASS. Then `python3 -m unittest`: OK.

- [ ] **Step 5: Commit**

```bash
git add speak.py tests/test_speak.py
git commit -m "feat(speak): silence Qwen3-TTS sighs with talk-back's sigh gate

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Qwen requests, one seed per recording

`synthesize()` sends talk-back's Qwen request (or today's Kokoro request for the kokoro engine), with an optional seed, and passes Qwen's audio through the sigh gate. `play()` draws one seed for everything it plays. `say_cleaned()`, the unsaved fallback when a plan's rewrite fails, sends Qwen blocks rather than the whole plan as one request.

**Files:**
- Modify: `speak.py` — `synthesize` (lines ~403-419), `play` (~641-683), `say_cleaned` (~686-691); add `import random`
- Test: `tests/test_speak.py`

**Interfaces:**
- Consumes: `SighGate` (Task 3); `blocks`, `block_text` (Task 2); `DEFAULTS["engine"]`, `["instructions"]`, `["language"]`, `["subtalkerTopK"]`, `["seed"]` (Task 1).
- Produces: `new_seed(config: dict) -> int`; `synthesize(text: str, config: dict, seed: int | None = None) -> Iterator[bytes]`. In tests: `fake_server(test, reply: bytes) -> (base_url: str, requests: list[(path, headers: dict, body: bytes)])`; `fake_synthesize(text, config, seed=None)`.

- [ ] **Step 1: Write the failing tests**

Change the test helper `fake_synthesize` to take the seed:

```python
def fake_synthesize(text, config, seed=None):
    yield b"\0" * 4800  # 0.1 s of silence
```

and in `WorkerPlanTest.test_a_failed_rewrite_shows_the_plan_and_speaks_the_fallback_unsaved`, change `def record(text, config):` to `def record(text, config, seed=None):`.

Add a local server helper next to `fake_command`:

```python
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
```

Add these tests (after `SighGateTest`):

```python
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
```

And in `PlayTest`:

```python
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
```

- [ ] **Step 2: Run them to see them fail**

Run: `python3 -m unittest tests.test_speak.SynthesizeTest tests.test_speak.PlayTest -v`
Expected: FAIL/ERROR — the Qwen body lacks `instructions`, `speak.new_seed` is missing, and the seeds are `None`.

- [ ] **Step 3: Implement**

Add `import random` to `speak.py`'s imports (after `queue`). Replace `synthesize` with:

```python
def new_seed(config):
    """One recording's seed: config's, else a random one. Qwen's blocks with one seed sound alike."""
    return config["seed"] if config.get("seed") is not None else random.randrange(2 ** 31)


def synthesize(text, config, seed=None):
    """Yield raw 24 kHz mono s16le PCM for text from the TTS server.

    Qwen's audio passes through the sigh gate, and seed makes its sampling
    repeatable. Kokoro takes no seed.
    """
    if config["engine"] == "kokoro":
        body = {
            "model": config["model"], "voice": config["voice"], "input": text, "speed": config["speed"],
            "response_format": "pcm", "stream": True,
        }
        gate = None
    else:
        body = {
            "model": config["model"], "voice": config["voice"], "instructions": config["instructions"],
            "language": config["language"], "input": text, "response_format": "pcm", "stream": True,
            "subtalker_top_k": config["subtalkerTopK"],
        }
        if seed is not None:
            body["seed"] = seed
        gate = SighGate()
    request = urllib.request.Request(
        config["baseUrl"].rstrip("/") + "/audio/speech",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        while chunk := response.read(16384):
            yield from gate.push(chunk) if gate else (chunk,)
    if gate:
        yield from (audio for audio in gate.end() if audio)
```

`SighGate` is defined later in the file than `synthesize`; that is fine, since it is looked up when `synthesize` runs.

In `play()`, draw the seed once, before `threading.Thread(target=produce, …)`:

```python
    seed = new_seed(config)
```

and change `for audio in synthesize(item, config):` to `for audio in synthesize(item, config, seed):`.

Replace `say_cleaned` with:

```python
def say_cleaned(text, config):
    """Read text aloud with its markdown and code removed, unsaved: the fallback when a plan's rewrite fails.

    Qwen reads it in blocks, as it does a rewrite.
    """
    cleaned = strip_markdown(text)
    chunks = [cleaned] if config["engine"] == "kokoro" else [block_text(block) for block in blocks([cleaned])]
    try:
        play(chunks, config)
    except Exception as error:  # noqa: BLE001
        notify("Speak: TTS failed", f"{config['baseUrl']}: {error}")
```

- [ ] **Step 4: Run the tests**

Run: `python3 -m unittest tests.test_speak.SynthesizeTest tests.test_speak.PlayTest -v`
Expected: PASS. Then `python3 -m unittest`: OK.

- [ ] **Step 5: Commit**

```bash
git add speak.py tests/test_speak.py
git commit -m "feat(speak): send talk-back's Qwen3-TTS request with one seed per recording

Qwen requests carry talk-back's tone, language and subtalker settings and
the recording's seed, and their audio goes through the sigh gate. The
unsaved fallback for a failed plan rewrite is read in blocks.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Qwen rendering with pauses and Parakeet captions

`render()` picks the engine's speech function. `qwen_speech()` synthesizes each block with the recording's seed, puts talk-back's pause before every block after the first, and times its captions from Parakeet's segment starts. `kokoro_speech()` is today's loop, moved out of `render()`. `Recording.add_text()` now takes the captions, in seconds from the chunk's start, rather than Kokoro's words.

**Files:**
- Modify: `speak.py` — `Recording.add_text` (~528-531), `render` (~694-720); new functions after `caption_lines`; add `import io` and `import wave`
- Test: `tests/test_speak.py`

**Interfaces:**
- Consumes: `blocks`, `block_text` (Task 2); `synthesize`, `new_seed` (Task 4); `caption_lines`, `sentences`, `synthesize_captioned` (existing).
- Produces:
  - `wav_bytes(pcm: bytes) -> bytes`
  - `segment_starts(pcm: bytes, config: dict) -> list[float] | None` — never raises
  - `segment_captions(sentences: list[str], starts: list[float] | None) -> list[tuple[float, str]]`
  - `kokoro_speech(deltas, config) -> Iterator[(text, pcm, captions)]`
  - `qwen_speech(deltas, config) -> Iterator[(text, pcm, captions)]`
  - `Recording.add_text(text: str, captions: list[tuple[float, str]])`
  - constants `PARAGRAPH_PAUSE_MS = 1000`, `SENTENCE_PAUSE_MS = 300`

- [ ] **Step 1: Write the failing tests**

Add `import wave` to the test imports, then:

```python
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
                                 rewrite_stream=lambda text, config, prompt, timeout: iter([rewrite])):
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
```

- [ ] **Step 2: Run them to see them fail**

Run: `python3 -m unittest tests.test_speak.ParakeetTest tests.test_speak.RenderQwenTest -v`
Expected: ERROR, `AttributeError: module 'speak' has no attribute 'wav_bytes'`, and the render tests fail because `render` still calls `synthesize_captioned`.

- [ ] **Step 3: Implement**

Add `import io` (after `glob`) and `import wave` (after `urllib.request`) to `speak.py`'s imports.

After `caption_lines`, add:

```python
def wav_bytes(pcm):
    """24 kHz mono s16le PCM as a WAV file."""
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(pcm)
    return out.getvalue()


def segment_starts(pcm, config):
    """Seconds into pcm where Parakeet hears each segment start, or None when it can't tell.

    Qwen3-TTS gives no word timings, so its speech is transcribed again for them.
    """
    boundary = "speak-" + os.urandom(8).hex()
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="response_format"\r\n\r\nverbose_json\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="block.wav"\r\n'
        "Content-Type: audio/wav\r\n\r\n"
    ).encode() + wav_bytes(pcm) + f"\r\n--{boundary}--\r\n".encode()
    request = urllib.request.Request(
        config["parakeetUrl"].rstrip("/") + "/v1/audio/transcriptions",
        data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return [float(segment["start"]) for segment in json.load(response)["segments"]]
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"no caption times from Parakeet: {error!r}", file=sys.stderr)
        return None


def segment_captions(sentences, starts):
    """(seconds, sentence) captions for a block: Parakeet's segment starts when there is one a sentence.

    Otherwise, or without starts, the block is one line at its start.
    """
    lines = [" ".join(sentence.split()) for sentence in sentences]
    if starts is None or len(starts) != len(lines):
        return [(0.0, " ".join(lines))]
    return [(0.0, lines[0])] + [(max(0.0, start), line) for start, line in zip(starts[1:], lines[1:])]
```

Replace `Recording.add_text` with:

```python
    def add_text(self, text, captions):
        """Note the chunk whose audio is written next; captions are (seconds into its audio, line)."""
        self.parts.append(text)
        start = self.written / BYTES_PER_SECOND
        self.captions += [(start + seconds, line) for seconds, line in captions]
```

After `say_cleaned`, add:

```python
# Silence before each block after the first. Qwen3-TTS adds about 0.2 s of its own at a
# clip's edges, so these make about 1.2 s after a paragraph, 0.5 s mid-paragraph.
PARAGRAPH_PAUSE_MS = 1000
SENTENCE_PAUSE_MS = 300


def kokoro_speech(deltas, config):
    """(text, PCM, captions) for each sentence chunk of the streamed rewrite, from Kokoro."""
    for chunk in sentences(deltas):
        try:
            audio, words = synthesize_captioned(chunk, config)
        except urllib.error.HTTPError as error:
            if error.code not in (404, 405):
                raise
            # No captioned endpoint on this server: one caption line per chunk.
            audio, words = b"".join(synthesize(chunk, config)), ()
        yield chunk, audio, caption_lines(0.0, chunk, list(words))


def qwen_speech(deltas, config):
    """(text, PCM, captions) for each block of the streamed rewrite, from Qwen with one seed.

    Each block's PCM starts with the pause after the block before it, and its
    captions take their times from Parakeet.
    """
    seed, pause = new_seed(config), 0
    for block in blocks(deltas):
        text = block_text(block)
        pcm = b"".join(synthesize(text, config, seed))
        captions = segment_captions([sentence for sentence, _ in block], segment_starts(pcm, config))
        silence = bytes(pause * BYTES_PER_SECOND // 1000)
        yield text, silence + pcm, [(pause / 1000 + seconds, line) for seconds, line in captions]
        pause = PARAGRAPH_PAUSE_MS if block[-1][1] else SENTENCE_PAUSE_MS
```

Replace `render` with:

```python
def render(text, config, base, prompt=PLAN_PROMPT, timeout=None, keep_source=False):
    """Rewrite text for listening and save the speech as <base>.md, .lrc and .opus, unplayed.

    With keep_source, text itself is saved as <base>.txt. Raises when the
    rewrite or the TTS fails, and then saves nothing.
    """
    speech = kokoro_speech if config["engine"] == "kokoro" else qwen_speech
    recording = Recording(base, source=text if keep_source else None)
    recording.start()
    try:
        for chunk, audio, captions in speech(rewrite_stream(text, config, prompt, timeout), config):
            recording.add_text(chunk, captions)
            recording.write(audio)
        if not recording.parts:
            raise RuntimeError("the rewrite was empty")
        recording.finish()
        if not recording.finished:
            raise RuntimeError(f"couldn't save {recording.audio}")
    finally:
        if not recording.finished:
            recording.abort()
```

- [ ] **Step 4: Run the tests**

Run: `python3 -m unittest tests.test_speak.ParakeetTest tests.test_speak.RenderQwenTest tests.test_speak.RenderTest -v`
Expected: PASS (`RenderTest` is the Kokoro path and must still pass unchanged). Then `python3 -m unittest`: OK.

- [ ] **Step 5: Commit**

```bash
git add speak.py tests/test_speak.py
git commit -m "feat(speak): render Qwen3-TTS blocks with pauses and Parakeet captions

Qwen speaks the rewrite in talk-back's blocks with one seed, with 1 s of
silence after a paragraph and 0.3 s otherwise. Qwen3-TTS has no word
timings, so each block's audio is transcribed by Parakeet and its segment
starts time the captions; when they don't match the block's sentences,
or Parakeet is down, the block is one caption line.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: Start Qwen, Parakeet or Kokoro when they're down

Port `helper/services.ts`: `ensure_kokoro` becomes `ensure_service`, which downloads missing model files through `.part` files, starts or runs the container, and waits for it to report healthy. `ensure_tts` starts the services the engine needs and, for any it started, sends one warm-up request in the background while the rewrite starts. Parakeet failing to start doesn't stop the speech; its captions fall back.

**Files:**
- Modify: `speak.py:254-317` (the "Starting Kokoro" section), `worker_plan` (~744-749), `prepare_selection` (~820-825)
- Test: `tests/test_speak.py`

**Interfaces:**
- Consumes: `synthesize` (Task 4), `segment_starts` (Task 5), `gpu_image`, `notify` (existing).
- Produces: `healthy(url: str) -> bool`; `kokoro_service(config)`, `qwen_service(config)`, `parakeet_service(config)` each `-> dict` with keys `name`, `url`, `image` (str or None), `args` (list), `files` (list of `(Path, url)`), `warm_up` (callable or None); `ensure_service(service: dict, config: dict) -> bool` (True when it started it); `warm_up(service: dict) -> None`; `ensure_tts(config: dict) -> None`. Removes `kokoro_healthy` and `ensure_kokoro`.

- [ ] **Step 1: Write the failing tests**

In `WorkerPlanTest.run_worker`, `WorkerSelectionTest.run_worker` and `WorkerAnswerTest.run_worker`, rename the fake `ensure_kokoro=lambda config: None` to `ensure_tts=lambda config: None`. Replace `WorkerSelectionTest.test_kokoro_not_starting_is_reported` with:

```python
    def test_a_speech_server_not_starting_is_reported(self):
        def fails(config):
            raise RuntimeError("docker start failed")

        used = self.run_worker(ensure_tts=fails)
        self.assertEqual(used["notify"].call_args.args,
                         ("Speak: couldn't start the speech server", "docker start failed"))
        self.assertEqual(self.rewrites, [])
```

Add these classes (ported from talk-back's `services.spec.ts`, plus the service definitions and `ensure_tts`):

```python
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
    def ensure(self, outcomes, config):
        """ensure_tts with each service's start giving outcomes[name] (True, False, or an exception
        to raise); return the services tried and the services warmed up."""
        tried, warmed = [], []

        def ensure_service(service, config):
            tried.append(service["name"])
            if isinstance(outcomes[service["name"]], Exception):
                raise outcomes[service["name"]]
            return outcomes[service["name"]]

        def thread(target, args, daemon):
            return mock.Mock(start=lambda: target(*args))

        with mock.patch.object(speak, "ensure_service", ensure_service), \
                mock.patch.object(speak, "warm_up", lambda service: warmed.append(service["name"])), \
                mock.patch.object(speak.threading, "Thread", thread), contextlib.redirect_stderr(io.StringIO()):
            speak.ensure_tts(config)
        return tried, warmed

    def test_qwen_and_parakeet_start_and_only_those_started_warm_up(self):
        self.assertEqual(self.ensure({"qwen3-tts": True, "parakeet": False}, dict(speak.DEFAULTS)),
                         (["qwen3-tts", "parakeet"], ["qwen3-tts"]))

    def test_parakeet_failing_to_start_doesnt_stop_the_speech(self):
        tried, _ = self.ensure({"qwen3-tts": False, "parakeet": RuntimeError("no GPU")}, dict(speak.DEFAULTS))
        self.assertEqual(tried, ["qwen3-tts", "parakeet"])

    def test_qwen_failing_to_start_raises(self):
        with self.assertRaises(RuntimeError):
            self.ensure({"qwen3-tts": RuntimeError("docker start failed"), "parakeet": True}, dict(speak.DEFAULTS))

    def test_kokoro_starts_only_kokoro_without_a_warm_up(self):
        self.assertEqual(self.ensure({"kokoro-tts": True}, dict(KOKORO)), (["kokoro-tts"], []))
```

- [ ] **Step 2: Run them to see them fail**

Run: `python3 -m unittest tests.test_speak.EnsureServiceTest tests.test_speak.ServicesTest tests.test_speak.EnsureTtsTest tests.test_speak.WorkerSelectionTest -v`
Expected: ERROR, `AttributeError: … has no attribute 'ensure_tts'` / `'ensure_service'`.

- [ ] **Step 3: Implement**

In the "Starting Kokoro" section: rename its heading to `# --- Starting the speech servers ---…`, replace `kokoro_healthy` with `healthy` below, keep `gpu_image` exactly as it is, and replace `ensure_kokoro` with everything after `healthy` below:

```python
def healthy(url):
    """Whether the server at url's origin answers /health: Kokoro says "healthy", Qwen and Parakeet "ok"."""
    parts = urllib.parse.urlsplit(url)
    try:
        with urllib.request.urlopen(f"{parts.scheme}://{parts.netloc}/health", timeout=3) as response:
            return json.load(response).get("status") in ("healthy", "ok")
    except (OSError, ValueError, AttributeError):
        return False
```

```python
QWEN_HF = "https://huggingface.co/Serveurperso/Qwen3-TTS-GGUF/resolve/main"
QWEN_MODEL = "qwen-talker-1.7b-customvoice-Q8_0.gguf"
QWEN_CODEC = "qwen-tokenizer-12hz-Q8_0.gguf"
PARAKEET_IMAGE = "ghcr.io/achetronic/parakeet:0.12.0-cuda"


def port(url, default):
    return urllib.parse.urlsplit(url).port or default


def kokoro_service(config):
    """The Kokoro-FastAPI container; with no image set, the one for this machine's GPU."""
    return {
        "name": config["container"], "url": config["baseUrl"], "image": config["image"],
        "args": ["--gpus", "all", "-p", f"127.0.0.1:{port(config['baseUrl'], 8880)}:8880"],
        "files": [], "warm_up": None,
    }


def qwen_service(config):
    """talk-back's qwentts.cpp container, its models in ~/models/qwen3-tts, shared with talk-back."""
    folder = Path.home() / "models" / "qwen3-tts"
    return {
        "name": config["container"], "url": config["baseUrl"], "image": config["image"],
        "args": [
            "--gpus", "all", "-p", f"127.0.0.1:{port(config['baseUrl'], 8881)}:8080",
            "-v", f"{folder}:/models:ro",
            "-e", f"MODEL_PATH=/models/{QWEN_MODEL}", "-e", f"CODEC_PATH=/models/{QWEN_CODEC}",
            "-e", "TTS_LANG=English", "-e", "MODEL_ALIAS=qwen3-tts",
        ],
        "files": [(folder / name, f"{QWEN_HF}/{name}") for name in (QWEN_MODEL, QWEN_CODEC)],
        "warm_up": lambda: b"".join(synthesize("Hi.", config)),
    }


def parakeet_service(config):
    """talk-back's Parakeet container, which times Qwen's captions."""
    return {
        "name": "parakeet", "url": config["parakeetUrl"], "image": PARAKEET_IMAGE,
        # 30 s windows cap ONNX Runtime's arena near 3.7 GB; whole long segments grew it past 6 GB.
        "args": [
            "--gpus", "all", "-p", f"127.0.0.1:{port(config['parakeetUrl'], 5092)}:5092",
            "-e", "PARAKEET_WORKERS=1", "-e", "PARAKEET_LONG_AUDIO=true",
            "-e", "PARAKEET_CHUNK_SECONDS=30", "-e", "PARAKEET_CHUNK_OVERLAP_SECONDS=5",
        ],
        "files": [],
        "warm_up": lambda: segment_starts(bytes(24000), config),  # half a second of silence
    }


def ensure_service(service, config):
    """Start service's container when its server isn't answering; True when this started it.

    Only a local server is started, and only with autoStart. Missing model files
    are downloaded first. Then the existing container is started, or a new one
    run, and it has startTimeout seconds to report healthy.
    """
    if healthy(service["url"]):
        return False
    if not config["autoStart"] or urllib.parse.urlsplit(service["url"]).hostname not in ("127.0.0.1", "localhost"):
        return False
    name = service["name"]
    for path, url in service["files"]:
        if path.is_file() and path.stat().st_size:
            continue
        notify("Speak: downloading a model", f"{path.name} for {name}; this can take several minutes.")
        # To a .part first, so a cut-off download is never taken for the model.
        part = path.with_name(path.name + ".part")
        result = subprocess.run(
            ["curl", "-fsSL", "--create-dirs", "-o", str(part), url], capture_output=True, text=True, check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(f"Downloading {url} failed: {result.stderr.strip()[-300:]}")
        part.replace(path)
    exists = subprocess.run(
        ["docker", "container", "inspect", name], capture_output=True, check=False,
    ).returncode == 0
    if exists:
        command = ["docker", "start", name]
    else:
        command = [
            "docker", "run", "-d", "--name", name, "--restart", "unless-stopped",
            *service["args"], service["image"] or gpu_image(),
        ]
    notify(f"Speak: starting {name}", f"{name} isn't running; this can take a minute.")
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(command[:2])} {name} failed: {result.stderr.strip()[-300:]}")
    deadline = time.monotonic() + config["startTimeout"]
    while time.monotonic() < deadline:
        if healthy(service["url"]):
            return True
        time.sleep(1)
    raise RuntimeError(f"{name} didn't become healthy within {config['startTimeout']} seconds.")


def warm_up(service):
    """Pay a server's slow first request now, while the rewrite starts."""
    try:
        service["warm_up"]()
    except Exception as error:  # noqa: BLE001 - a failed warm-up only costs time
        print(f"warm-up of {service['name']} failed: {error!r}", file=sys.stderr)


def ensure_tts(config):
    """Start the servers config's engine speaks through, warming up any this started.

    Parakeet only times Qwen's captions: if it won't start, they fall back to a line a block.
    """
    if config["engine"] == "kokoro":
        ensure_service(kokoro_service(config), config)
        return
    for service, required in ((qwen_service(config), True), (parakeet_service(config), False)):
        try:
            started = ensure_service(service, config)
        except (OSError, RuntimeError) as error:
            if required:
                raise
            print(f"captions fall back to a line a block: {error!r}", file=sys.stderr)
            continue
        if started:
            threading.Thread(target=warm_up, args=(service,), daemon=True).start()
```

(`gpu_image` stays exactly as it is now, between `healthy` and the constants; don't copy the placeholder comment above into the file.)

In `worker_plan` and `prepare_selection`, replace

```python
            ensure_kokoro(config)
        except (OSError, RuntimeError) as error:
            notify("Speak: couldn't start Kokoro", str(error))
```

with

```python
            ensure_tts(config)
        except (OSError, RuntimeError) as error:
            notify("Speak: couldn't start the speech server", str(error))
```

Then check nothing still names the old functions: `grep -n "ensure_kokoro\|kokoro_healthy" speak.py tests/test_speak.py` prints nothing.

- [ ] **Step 4: Run the tests**

Run: `python3 -m unittest`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add speak.py tests/test_speak.py
git commit -m "feat(speak): start Qwen3-TTS and Parakeet like talk-back when they're down

ensure_kokoro becomes ensure_service, ported from talk-back: it downloads
Qwen's GGUF files through .part files, starts or runs the container, and
waits for /health. ensure_tts starts what the engine needs and warms up
what it started while the rewrite begins. Parakeet failing to start only
costs caption times.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: Docs, manifest, and a live check

**Files:**
- Modify: `speak.py:2` (module docstring), `herdr-plugin.toml:5` (description), `README.md`

- [ ] **Step 1: Update the module docstring and manifest**

`speak.py` line 2: `…selected text aloud via Kokoro.` → `…selected text aloud via a local Qwen3-TTS server (or Kokoro).`

`herdr-plugin.toml` `description`: `"Read a plan, a selection or paragraphs of the last agent answer aloud through a local Qwen3-TTS or Kokoro TTS server"`.

- [ ] **Step 2: Update the README**

Make these replacements in `README.md`:

1. In the paragraph starting "A [herdr](https://herdr.dev/) plugin that reads aloud", replace `through a local [Kokoro-FastAPI](https://github.com/remsky/Kokoro-FastAPI) text-to-speech server,` with `through a local [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS) text-to-speech server ([qwentts.cpp](https://github.com/ServeurpersoCom/qwentts.cpp)),`.

2. Replace the sentence `The `.lrc` has one line per spoken sentence, stamped with the time Kokoro started saying it (from Kokoro-FastAPI's `/dev/captioned_speech` word timings), so players such as sptlrx and mpv can show the text in step with the audio.` with:

   ```markdown
   The `.lrc` has one line per spoken sentence, stamped with the time it starts, so players such as sptlrx and mpv can show the text in step with the audio. Qwen3-TTS gives no word timings, so the plugin sends each block of speech to a local [Parakeet](https://github.com/achetronic/parakeet) speech-to-text server and uses the times its segments start. When Parakeet hears a different number of sentences than the block has, or isn't running, that block is one caption line.
   ```

3. In **Requirements**, replace the Kokoro-FastAPI bullet with:

   ```markdown
   - An NVIDIA GPU with Docker and the NVIDIA Container Toolkit, for the Qwen3-TTS and Parakeet containers the plugin starts (see below).
   ```

4. Replace the whole `## Start Kokoro on an NVIDIA GPU` section (up to `## Install`) with:

   ````markdown
   ## Start Qwen3-TTS and Parakeet on an NVIDIA GPU

   Speech comes from Qwen3-TTS, served by qwentts.cpp, with the `dylan` voice and a calm, level tone. Captions are timed by Parakeet. Both run in Docker. The host needs an NVIDIA driver, Docker Engine, and the NVIDIA Container Toolkit: follow the official [Docker installation guide](https://docs.docker.com/engine/install/ubuntu/) and [NVIDIA Container Toolkit guide](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html), then confirm `nvidia-smi` works and Docker accepts `--gpus all`. The `cuda13` qwentts.cpp image needs NVIDIA driver 600 or newer.

   The plugin starts both for you. When a server doesn't answer `/health`, it runs `docker start` on its container, or, when there is no container yet, the `docker run` command below. Before the first Qwen start it downloads the model files to `~/models/qwen3-tts` (about 2.3 GB). It waits up to five minutes for each server, because the first `docker run` also downloads the image, and then sends one short request so the first real one isn't slow. A notification tells you it is starting. If Parakeet won't start, speech still plays, with one caption line per block.

   To start them yourself:

   ```bash
   mkdir -p ~/models/qwen3-tts
   for f in qwen-talker-1.7b-customvoice-Q8_0.gguf qwen-tokenizer-12hz-Q8_0.gguf; do
     curl -fL -o ~/models/qwen3-tts/$f https://huggingface.co/Serveurperso/Qwen3-TTS-GGUF/resolve/main/$f
   done
   docker run -d --name qwen3-tts --restart unless-stopped --gpus all \
     -p 127.0.0.1:8881:8080 -v ~/models/qwen3-tts:/models:ro \
     -e MODEL_PATH=/models/qwen-talker-1.7b-customvoice-Q8_0.gguf \
     -e CODEC_PATH=/models/qwen-tokenizer-12hz-Q8_0.gguf \
     -e TTS_LANG=English -e MODEL_ALIAS=qwen3-tts \
     ghcr.io/serveurpersocom/qwentts.cpp:cuda13-2edb35f87b709a070b2d5379f77e5c52a1daa585
   docker run -d --name parakeet --restart unless-stopped --gpus all \
     -p 127.0.0.1:5092:5092 -e PARAKEET_WORKERS=1 -e PARAKEET_LONG_AUDIO=true \
     -e PARAKEET_CHUNK_SECONDS=30 -e PARAKEET_CHUNK_OVERLAP_SECONDS=5 \
     ghcr.io/achetronic/parakeet:0.12.0-cuda
   ```

   The `127.0.0.1` port bindings keep both APIs on this computer. Confirm they are ready: `curl -s http://127.0.0.1:8881/health` and `curl -s http://127.0.0.1:5092/health` each answer `{"status":"ok"}`.

   ### Use Kokoro instead

   Set `"engine": "kokoro"` in `config.json` (see Configure) to speak through a [Kokoro-FastAPI](https://github.com/remsky/Kokoro-FastAPI) server at `http://127.0.0.1:8880/v1`, as the plugin did before. Captions then come from Kokoro's `/dev/captioned_speech` word timings, and the plugin starts the `kokoro-tts` container, waiting up to two minutes. When it creates the container, it picks the image from the GPU's compute capability: `ghcr.io/remsky/kokoro-fastapi-gpu:latest-cu128` for an RTX 50-series or other Blackwell GPU, `ghcr.io/remsky/kokoro-fastapi-gpu:latest` for an RTX 30 or 40 series. To start it yourself:

   ```bash
   docker run -d --name kokoro-tts --restart unless-stopped \
     --gpus all -p 127.0.0.1:8880:8880 \
     ghcr.io/remsky/kokoro-fastapi-gpu:latest-cu128
   ```
   ````

5. Replace the `## Configure` section, from its heading down to (not including) the paragraph starting "`player` can also be set", with:

   ````markdown
   ## Configure

   To change the defaults, put a `config.json` in the directory printed by `herdr plugin config-dir speak`. These are the defaults:

   ```json
   {
     "engine": "qwen",
     "baseUrl": "http://127.0.0.1:8881/v1",
     "voice": "dylan",
     "instructions": "Very calm, soft and low-pitched but don't speak slowly. Keep the pitch level throughout, and do not rise at the end of questions.",
     "seed": null,
     "parakeetUrl": "http://127.0.0.1:5092",
     "rewrite": true,
     "rewriteModel": "haiku",
     "rewriteTimeout": 60,
     "planRewriteTimeout": 300,
     "spokenDir": "~/.local/state/herdr/plugins/speak/spoken",
     "autoStart": true,
     "container": "qwen3-tts",
     "startTimeout": 300
   }
   ```

   `voice` is any speaker the server lists at `/v1/audio/voices`, such as `dylan`, `ryan`, `sohee` or `eric`. `instructions` tells Qwen3-TTS how to speak. Each recording draws one random seed and sends it with every block, so its blocks sound alike; set `seed` to a number to make every recording use the same one. Speech is made a block at a time: two sentences first, then whole paragraphs of at least four sentences, up to 1000 characters, with a second of silence after a paragraph and 0.3 seconds otherwise.

   `planRewriteTimeout` is how many seconds a plan's rewrite may take, which is longer than for selections because plans are long. `spokenDir` is where spoken plans and selections are saved. Keep it outside your projects and `~/.claude`. A selection's or picked answer's rewrite uses `rewriteTimeout` and always happens, even with `"rewrite": false`, which only makes plans read as written.

   Set `autoStart` to `false` to stop the plugin from starting Docker. Set `"image"` to run a different image when the plugin creates the container.

   With `"engine": "kokoro"`, the defaults are Kokoro's (`baseUrl` `http://127.0.0.1:8880/v1`, `voice` `af_bella`, `container` `kokoro-tts`, `startTimeout` 120), and the voice, speed and server come from `~/.pi/speak.json` when it exists, so Pi's [privateer-speak](https://pi.dev/packages/privateer-speak) and this plugin sound the same. `config.json` still overrides them. `speed` applies only to Kokoro.
   ````

6. In **Privacy**, replace `The audio is made by the Kokoro server at `baseUrl`, which by default runs locally on `127.0.0.1`. If you point `baseUrl` at another host, the spoken text goes there too.` with:

   ```markdown
   The audio is made by the Qwen3-TTS server at `baseUrl` (or Kokoro's, with `"engine": "kokoro"`), and each block of audio is sent to the Parakeet server at `parakeetUrl` to time the captions. Both run locally on `127.0.0.1` by default. If you point either at another host, the spoken text or its audio goes there too. The Qwen model files are kept in `~/models/qwen3-tts`.
   ```

Then `grep -n -i kokoro README.md` and read each hit: every remaining mention must be about the kokoro engine.

- [ ] **Step 3: Run the suite**

Run: `python3 -m unittest`
Expected: OK.

- [ ] **Step 4: Check it against the live servers**

This calls the real Qwen and Parakeet containers but skips `claude -p`, so nothing leaves the machine:

```bash
out=$(mktemp -d)
python3 - "$out" <<'EOF'
import sys, pathlib
sys.path.insert(0, ".")
import speak
config = speak.load_config()
assert config["engine"] == "qwen", config["engine"]
speak.ensure_tts(config)
speak.rewrite_stream = lambda text, config, prompt, timeout: iter([text])
base = pathlib.Path(sys.argv[1]) / "smoke"
speak.render(
    "The plan has three parts. First, we move the settings into one place. Then we start the speech server.\n\n"
    "Finally, the captions take their times from the transcript. Each step has its own tests. That is all.",
    config, base)
print(speak.spoken_file(base, ".lrc").read_text())
EOF
ls -l "$out"
```

Expected: no error; `smoke.md`, `smoke.lrc` and `smoke.opus` exist; the `.lrc` has increasing times and, for most blocks, one line per sentence. Play it with `mpv "$out/smoke.opus"` and ask the user whether it sounds like talk-back's dylan voice, with no sighs and a longer pause before "Finally".

The auto-start path was proven by the unit tests. Don't stop the shared `qwen3-tts` or `parakeet` containers to try it live unless the user says so, since talk-back may be using them.

- [ ] **Step 5: Commit**

```bash
git add speak.py herdr-plugin.toml README.md
git commit -m "docs(readme): describe Qwen3-TTS setup, Parakeet captions and the kokoro engine

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

- [ ] **Step 6: Hand the in-herdr check to the user**

Ask the user to check, with no `config.json`, in herdr (`herdr plugin link` already points at the repo; switch it to this worktree if needed): a plan (`prefix+shift+v` → Files), a selection (`prefix+shift+a`), and last-answer paragraphs (`prefix+shift+v` → Last answer) are each spoken in the dylan voice, with captions in step. Then with `{"engine": "kokoro"}` in `config.json`, one selection still speaks through Kokoro as before (only if the Kokoro container is available).

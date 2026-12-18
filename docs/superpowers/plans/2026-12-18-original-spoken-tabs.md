# Original/Spoken Tabs in the Text Pane Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The text pane beside the captions and player shows the text the user picked and its spoken rewrite as two nvim tabs, Original and Spoken, with Tab switching between them. The Spoken tab fills in as the speech renders.

**Architecture:** Speech now plays from its first two blocks while the rest renders (`render(..., show=...)`), and the saved `<base>.md` appears only once the whole recording is done. So `render` keeps a live copy of the spoken text so far beside the live captions, `live.md` next to `live.pcm` and `live.lrc`, and rewrites it after each block. Live panes pass that file to the text pane as `SPEAK_SPOKEN`, and a replay of saved audio passes `<base>.md`. The pane runs `speak.py view`, which execs nvim from `view_command(plan, spoken)`, and nvim re-checks the files every half second, so the Spoken tab grows as blocks arrive.

**Tech Stack:** Python 3 stdlib, `unittest`, nvim ≥ 0.11, herdr plugin manifest (`herdr-plugin.toml`).

**Spec:** Taskwarrior task `76d1d78b-6356-48b4-bc37-6a46a38d45bf` (its description and notes; read with `task rc.json.array=on 76d1d78b-6356-48b4-bc37-6a46a38d45bf export`). The user's later decision, 2026-12-19: since speech now plays as it renders, the Spoken tab shows the rewrite live, from a file written as it renders.

## Already on the branch

Commit `f72bb8e feat(speak): open the text pane through speak.py view, with a spoken tab` added `VIEW_TABLINE`, `view_command(plan, spoken)`, `run_view()` (reads `SPEAK_PLAN`, optional `SPEAK_SPOKEN`), the `view` CLI branch, `ViewCommandTest`, and the `plan-view` pane running `speak.py view` with title `Speak: text · tab original/spoken`. Without `spoken`, `view_command` returns exactly the old command. Don't redo it.

## Global Constraints

- Use nvim tab pages, not a new pane or tool: `nvim -R -p`, tabline always shown when both files are open, tabs labelled `Original` and `Spoken`, `Tab` toggles between them; `gt`/`gT` still work. Both tabs read-only.
- Applies to selections, last answers and plans (they share the `plan-view` pane). Last answers reach the panes through `prepare_selection` → `show_selection`.
- When no spoken text exists (`rewrite: false`, or a failed rewrite whose fallback reads the cleaned text), the pane opens with just the one file, as before.
- Out of scope: highlighting the current sentence in the Spoken tab; changing the captions or player panes.
- With two tabs, `:q` closes only one: docs say to quit the text pane with `:qa`.
- Run the suite with `python3 -m unittest discover -s tests` (251 tests pass at the start). The output already has a few pre-existing warning lines.
- Commits: Conventional Commits, scope `speak` or `readme` as in `git log`, ending with a `Co-Authored-By:` line.

## File Structure

- `speak.py` — `view_command` (reload), `render` (write `live.md`), `worker_plan`, `pick_plan`, `show_plan`, `show_selection`.
- `herdr-plugin.toml` — the `plan-view` pane's comment.
- `tests/test_speak.py` — `ViewCommandTest`, `RenderLiveTest`, the worker_plan tests, the show-pane tests, the pick tests.
- `README.md` — lines 11, 19, 25.

---

### Task 1: The Spoken tab reloads as its file grows

**Files:**
- Modify: `speak.py` — `view_command` (~line 1664)
- Modify: `herdr-plugin.toml` — the `plan-view` pane comment (~line 66-69)
- Test: `tests/test_speak.py` — `ViewCommandTest` (~line 1655)

**Interfaces:**
- Consumes: `view_command(plan, spoken)` from commit `f72bb8e`.
- Produces: the same signature; with `spoken`, the command also sets `autoread` and starts a repeating timer that runs `checktime`.

nvim's `-c` takes at most 10 commands, so `autoread` and the timer share one `-c`.

- [ ] **Step 1: Write the failing test**

Add to `ViewCommandTest`, after `test_nvim_opens_both_read_only_as_markdown`:

```python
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
```

- [ ] **Step 2: Run it to verify it fails**

Run: `python3 -m unittest tests.test_speak.ViewCommandTest -v`
Expected: `test_nvim_shows_the_spoken_text_as_it_grows` FAILS. The output holds `Block 1. 0`, because nvim never reloads the file.

- [ ] **Step 3: Implement**

In `view_command`, add one `-c` after the `nnoremap` one, and extend the docstring:

```python
def view_command(plan, spoken):
    """nvim showing plan read-only as markdown, with spoken as a second tab when given.

    A selection's plan is a .txt, so filetype is set; the spoken .md is detected as markdown.
    spoken grows while its speech renders, so nvim checks for changes every half second.
    """
    command = ["nvim", "-R", "-c", "set filetype=markdown"]
    if not spoken:
        return command + [plan]
    return command + [
        "-c", "set showtabline=2",
        "-c", f'let &tabline = "{VIEW_TABLINE}"',
        "-c", "nnoremap <Tab> gt",
        "-c", "set autoread | call timer_start(500, {-> execute('silent! checktime')}, {'repeat': -1})",
        "-p", plan, spoken,
    ]
```

In `herdr-plugin.toml`, make the `plan-view` comment read:

```toml
# Opened to the right of the pane the key was pressed in, showing the picked plan,
# or the text a selection started from, read-only while it is spoken. Both are
# markdown, even a selection saved as .txt. When there is a spoken rewrite, it
# opens as a second tab that fills in as the speech renders: Original | Spoken,
# and Tab switches. Quit nvim with :qa to close it.
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s tests`
Expected: OK. `test_a_plan_alone_opens_read_only_as_markdown_as_before` still passes, so the one-file command is unchanged.

- [ ] **Step 5: Commit**

```bash
git add speak.py herdr-plugin.toml tests/test_speak.py
git commit -m "feat(speak): reload the spoken tab as its text grows"
```

---

### Task 2: render keeps the spoken text so far in live.md

**Files:**
- Modify: `speak.py` — `render` (~line 1202)
- Test: `tests/test_speak.py` — `RenderLiveTest` (~line 754)

**Interfaces:**
- Produces: while `render(..., show=...)` plays, `LIVE_AUDIO.with_suffix(".md")` holds the spoken blocks so far, joined as `Recording.finish` joins them (`"\n\n".join(parts) + "\n"`). It is written before `show()` and after each later block, always replaced whole. Task 3 passes this path to the panes. The path is computed from `LIVE_AUDIO` at call time, as `lyrics` already is, so tests that patch `LIVE_AUDIO` move it too.

- [ ] **Step 1: Write the failing tests**

In `RenderLiveTest.show`, record the live text too. Change the `self.at_show = {...}` line to:

```python
        self.at_show = {
            "lyrics": (self.tmp / "live.lrc").read_text(),
            "text": (self.tmp / "live.md").read_text(),
            "saved": sorted(p.name for p in self.base.parent.iterdir()),
        }
```

Add after `test_the_live_captions_grow_with_each_block_and_end_as_the_saved_ones`:

```python
    def test_the_live_text_grows_with_each_block_and_ends_as_the_saved_text(self):
        self.render(3)
        self.assertEqual(self.at_show["text"], "Block 1.\n\nBlock 2.\n")
        saved = speak.spoken_file(self.base, ".md").read_text()
        self.assertEqual(saved, "Block 1.\n\nBlock 2.\n\nBlock 3.\n")
        self.assertEqual((self.tmp / "live.md").read_text(), saved)
```

and after `test_a_render_that_fails_before_playing_leaves_the_old_live_captions_alone`:

```python
    def test_a_render_that_fails_before_playing_leaves_the_old_live_text_alone(self):
        (self.tmp / "live.md").write_text("Old.\n")
        with mock.patch.multiple(speak, kokoro_speech=self.failing_speech(1),
                                 rewrite_stream=lambda text, config, prompt, timeout: iter([])), \
                self.assertRaises(RuntimeError):
            speak.render("# Plan", dict(KOKORO), self.base, timeout=5, show=mock.Mock())
        self.assertEqual((self.tmp / "live.md").read_text(), "Old.\n")
```

- [ ] **Step 2: Run them to verify they fail**

Run: `python3 -m unittest tests.test_speak.RenderLiveTest -v`
Expected: the tests that call `self.render(...)` with `show` ERROR with `FileNotFoundError: .../live.md`.

- [ ] **Step 3: Implement**

In `render`, replace

```python
    lyrics = LIVE_AUDIO.with_suffix(".lrc")
    playing = False

    def write_lyrics():
        # Replaced whole, so the captions pane never reads half a file.
        partial = lyrics.with_name(lyrics.name + ".part")
        partial.write_text(lrc_text(recording.captions))
        partial.replace(lyrics)

    def play():
        nonlocal playing
        playing = True
        write_lyrics()  # not earlier: the previous run's captions pane still reads this file
        show()
        feed.start()
```

with

```python
    lyrics = LIVE_AUDIO.with_suffix(".lrc")
    spoken = LIVE_AUDIO.with_suffix(".md")
    playing = False

    def write_live():
        # Each replaced whole, so the captions and text panes never read half a file.
        for path, text in ((lyrics, lrc_text(recording.captions)), (spoken, "\n\n".join(recording.parts) + "\n")):
            partial = path.with_name(path.name + ".part")
            partial.write_text(text)
            partial.replace(path)

    def play():
        nonlocal playing
        playing = True
        write_live()  # not earlier: the previous run's panes still read these files
        show()
        feed.start()
```

and in the loop below, replace `write_lyrics()` with `write_live()`. Check that no `write_lyrics` is left: `grep -n write_lyrics speak.py` prints nothing. Add one sentence to `render`'s docstring after "...and the captions so far to the .lrc beside it.": `The spoken text so far goes to the .md beside it, for the text pane's Spoken tab.`

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s tests`
Expected: OK.

- [ ] **Step 5: Commit**

```bash
git add speak.py tests/test_speak.py
git commit -m "feat(speak): keep the spoken text so far beside the live captions"
```

---

### Task 3: Pass the spoken text to the text pane for selections, answers and plans; document it

**Files:**
- Modify: `speak.py` — `show_plan` (~line 1565), `show_selection` (~line 1776), `worker_plan`'s inner `show()` (~line 1281), `pick_plan` (~line 1500)
- Modify: `README.md` lines 11, 19, 25
- Test: `tests/test_speak.py` — worker_plan tests (~lines 504, 527, 599), show-pane tests (~lines 1343, 1494), the pick test (~line 1850)

**Interfaces:**
- Consumes: `LIVE_AUDIO.with_suffix(".md")` written by `render` before `show()` (Task 2); `SPEAK_SPOKEN` read by `run_view` (commit `f72bb8e`), reloading as it grows (Task 1).
- Produces: `speak.show_plan(path: str, spoken: str | None = None)`. `spoken` is the spoken text's path, dropped when the file doesn't exist. The panes entry for the text pane gains a `"spoken"` key (`None` when there is none), and an open pane is reused only when both its plan and its spoken path match. `show_selection(base)` keeps its signature.

Why reuse is safe: the Spoken tab reloads whenever its file changes (Task 1), so a reused pane showing the same path always shows the current text, and keeps its scroll position.

- [ ] **Step 1: Write the failing tests**

In the show-pane test class (whose `setUp` patches `LIVE_AUDIO` to `self.tmp / "live.pcm"`), add after `test_a_plan_opens_read_only_beside_the_pane_the_key_was_pressed_in`:

```python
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
```

In `test_a_selection_opens_its_text_captions_and_player_in_a_column`, change the first expected line to:

```python
            "plugin pane open --plugin speak --entrypoint plan-view --placement split --direction right"
            f" --cwd {folder} --env SPEAK_PLAN={folder}/selection-1.txt"
            f" --env SPEAK_SPOKEN={self.tmp}/live.md --no-focus --target-pane w2",
```

In `test_a_plan_with_captions_opens_them_between_the_plan_and_the_player`, the text pane's saved entry now has `"spoken": None`. Change `"plan": dict(entry, pane="p1"),` there to `"plan": dict(entry, pane="p1", spoken=None),`. The selection tests' entries are unchanged.

In the worker_plan tests:

- In both `show_plan=mock.Mock(side_effect=lambda path: ...)` (one in the spinner-order test, one in `test_a_rewrite_that_fails_once_playing_closes_the_panes_and_reads_the_cleaned_text`), change the lambda's parameters to `lambda path, spoken=None:`.
- In `test_first_play_shows_the_plan_and_plays_it_before_the_audio_is_saved`, change the assertion to:
  ```python
          used["show_plan"].assert_called_once_with(
              str(self.source.resolve()), str(speak.LIVE_AUDIO.with_suffix(".md")))
  ```
- Leave the failed-rewrite test (`used["show_plan"].assert_called_once_with(str(self.source.resolve()))`, ~line 564) as it is. The cleaned-text fallback still opens the plan alone.

In the pick test `test_a_plan_with_saved_audio_plays_in_the_player`, change the `show` assertion to:

```python
        self.show.assert_called_once_with(
            str(self.plan), str(speak.spoken_file(speak.spoken_base(self.plan, self.config), ".md")))
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s tests`
Expected: FAIL. You should see `show_plan() takes 1 positional argument but 2 were given`, the selection line without `SPEAK_SPOKEN`, and the worker and pick assertions seeing one argument.

- [ ] **Step 3: Implement**

Replace `show_plan`:

```python
def show_plan(path, spoken=None):
    """Show the plan read-only beside the pane the key was pressed in, its spoken text as a second tab.

    spoken is the spoken rewrite's .md, left out when it doesn't exist. A pane
    already showing this plan and this spoken file is kept, since its Spoken
    tab reloads as the file changes; any other is replaced, along with its
    captions and player.
    """
    panes = load_panes()
    close_pane(panes, "preparing")
    if spoken and not Path(spoken).exists():
        spoken = None
    shown = live_pane(panes, "plan")
    if shown and shown["plan"] == path and shown.get("spoken") == spoken:
        save_panes(panes)
        return
    close_pane(panes, "plan")
    close_pane(panes, "captions")
    close_pane(panes, "player")
    env = {"SPEAK_PLAN": path}
    if spoken:
        env["SPEAK_SPOKEN"] = spoken
    pane = open_pane("plan-view", "right", os.environ.get("SPEAK_TARGET_PANE"), Path(path).parent, env)
    if pane:
        panes["plan"] = {"pane": pane, "plan": path, "spoken": spoken}
    save_panes(panes)
```

`show_selection` closes the plan pane every time, so it needs no `"spoken"` key. In `show_selection`, replace the `open_pane("plan-view", ...)` line with:

```python
    view = open_pane("plan-view", "right", key_pane(), base.parent,
                     {"SPEAK_PLAN": text, "SPEAK_SPOKEN": str(LIVE_AUDIO.with_suffix(".md"))})
```

and its docstring's first line with:
`"""Show a selection's original and spoken text as tabs, live captions and player in a column beside the key pane, the player on LIVE_AUDIO as it renders.`

In `worker_plan`, change the inner `show()` to:

```python
    def show():
        show_plan(str(source), str(LIVE_AUDIO.with_suffix(".md")))
        open_player(str(source), LIVE_AUDIO, paused=False)
```

Leave the fallback `show_plan(str(source))` before `say_cleaned` as it is.

In `pick_plan`, replace

```python
    audio = saved_audio(source, spoken_base(source, config))
    if audio:
        show_plan(path)
```

with

```python
    base = spoken_base(source, config)
    audio = saved_audio(source, base)
    if audio:
        show_plan(path, str(spoken_file(base, ".md")))
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s tests`
Expected: OK.

- [ ] **Step 5: Update the README**

Line 11: replace it with

```markdown
*While it speaks, the text opens in `nvim` with the live captions under it, the current sentence highlighted, and an `mpv` player under that. Tab switches the text between what you picked and the rewrite being spoken.*
```

Line 19:
- Replace `Then the plan opens read-only in \`nvim\` in a pane to the right.` with
  ```markdown
  Then the plan opens read-only in `nvim` in a pane to the right, with two tabs: Original, the plan itself, and Spoken, the rewrite being read aloud, which fills in as each block is ready. Tab switches between them, as do `gt` and `gT`.
  ```
- Replace `Quitting \`nvim\` closes the plan's pane.` with ``Quitting `nvim` with `:qa` closes the plan's pane.``
- Replace `If the rewrite fails, the plan still opens and its text is read with the markdown removed, but nothing is saved.` with
  ```markdown
  If the rewrite fails, or `rewrite` is off, the plan opens alone, without the tabs, and its text is read with the markdown removed, but nothing is saved.
  ```

Line 25:
- Replace `the text you selected, read-only in \`nvim\` with markdown highlighting;` with
  ```markdown
  the text you selected, read-only in `nvim` with markdown highlighting, and a Spoken tab beside it that fills in with the rewrite as it is prepared (Tab switches);
  ```
- Replace `Quit \`nvim\`, and press` with ``Quit `nvim` with `:qa`, and press``.

Check it with `sed -n '11p;19p;25p' README.md`. Line 21 ("Picking the same plan again reuses its text pane…") stays true: leave it.

- [ ] **Step 6: Run the suite and commit**

Run: `python3 -m unittest discover -s tests`. Expected: OK.

```bash
git add speak.py tests/test_speak.py README.md
git commit -m "feat(speak): show the spoken rewrite as a tab beside the original text"
```

- [ ] **Step 7: Manual check in herdr (for the user)**

Reload the plugin.
- Select text and press the selection key. The text pane shows `Original | Spoken`, the Spoken tab grows as blocks arrive, Tab toggles between the tabs, and `:qa` closes the pane.
- Do the same with Last answer.
- Pick a new plan: it plays live, with the same tabs. Pick it again once it's saved: it replays with the saved Spoken text.
- With `"rewrite": false`, the plan opens alone, with no tabline.

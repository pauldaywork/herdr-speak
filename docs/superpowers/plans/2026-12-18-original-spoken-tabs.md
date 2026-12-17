# Original/Spoken Tabs in the Text Pane Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The text pane beside the captions and player shows the text the user picked and its spoken rewrite as two nvim tabs, Original and Spoken, with Tab switching between them.

**Architecture:** The `plan-view` pane stops building its nvim command in `sh -c` and runs `speak.py view` instead, which execs nvim from a pure `view_command(plan, spoken)` list (the same pattern as `player_command`/`run_player`), so the tabline expression needs no shell quoting. `show_plan` and `show_selection` pass the spoken `<base>.md` as a new `SPEAK_SPOKEN` env var when it exists; without it the pane opens exactly as today.

**Tech Stack:** Python 3 stdlib, `unittest`, nvim ≥ 0.11, herdr plugin manifest (`herdr-plugin.toml`).

**Spec:** Taskwarrior task `76d1d78b-6356-48b4-bc37-6a46a38d45bf` (its description and notes; read with `task rc.json.array=on 76d1d78b-6356-48b4-bc37-6a46a38d45bf export`).

## Global Constraints

- Use nvim tab pages, not a new pane or tool: `nvim -R -p`, tabline always shown when both files are open, tabs labelled `Original` and `Spoken`, `Tab` toggles between them; `gt`/`gT` still work.
- Applies to selections, last answers and plans (they share the `plan-view` pane).
- When no spoken `.md` exists (`rewrite: false` or a failed rewrite), the pane opens with just the one file, as today: `nvim -R -c "set filetype=markdown" <file>`.
- Both tabs read-only.
- Mention Tab in the pane title.
- Out of scope: highlighting the current sentence in the Spoken tab; changing the captions or player panes.
- Run the suite with `python3 -m unittest discover -s tests` (213 tests pass before this plan).
- Commits: Conventional Commits, scope `speak` or `readme` as in `git log`.

## File Structure

- `speak.py` — add `VIEW_TABLINE`, `view_command`, `run_view`, the `view` CLI branch; change `show_plan`, `show_selection`, `pick_plan`, `worker_plan`.
- `herdr-plugin.toml` — `plan-view` pane runs `speak.py view`; title mentions Tab.
- `tests/test_speak.py` — new `ViewCommandTest`; update show-pane, worker and pick tests and `ManifestTest`.
- `README.md` — describe the tabs where the text pane is described (lines 11, 19, 25).

---

### Task 1: The text pane runs `speak.py view`, which opens Original and Spoken tabs

**Files:**
- Modify: `speak.py` (add after `run_player`, around line 1526; `main` around line 1858)
- Modify: `herdr-plugin.toml` (the `plan-view` pane)
- Test: `tests/test_speak.py` (new `ViewCommandTest` after `PlayerCommandTest` ~line 1361; `ManifestTest` ~line 1634)

**Interfaces:**
- Produces: `speak.view_command(plan: str, spoken: str | None) -> list[str]`; `speak.run_view()` reads env `SPEAK_PLAN` (required) and `SPEAK_SPOKEN` (optional, may be absent); CLI `python3 speak.py view`. Task 2 sets `SPEAK_SPOKEN`.

- [ ] **Step 1: Write the failing tests**

Add `import shutil` to the imports at the top of `tests/test_speak.py`, between `import os` and `import subprocess`.

Add this class after `PlayerCommandTest`:

```python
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
```

In `ManifestTest`, replace `test_the_text_pane_is_nvim_highlighting_markdown` with:

```python
    def test_the_text_pane_runs_speak_view_and_names_tab(self):
        # Plans and a selection's original text (a .txt of an agent's markdown) share it.
        self.assertNotIn("text-view", [p["id"] for p in self.manifest["panes"]])
        [pane] = [p for p in self.manifest["panes"] if p["id"] == "plan-view"]
        self.assertTrue(pane["command"][-1].endswith('speak.py" view'))
        self.assertIn("tab", pane["title"])
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest tests.test_speak.ViewCommandTest tests.test_speak.ManifestTest -v`
Expected: FAIL/ERROR — `module 'speak' has no attribute 'view_command'` / `run_view`, and the manifest test fails on the command.

- [ ] **Step 3: Implement**

In `speak.py`, after `run_player`:

```python
# Highlights the label of the tab being shown.
VIEW_TABLINE = (
    "%!tabpagenr() == 1"
    " ? '%#TabLineSel# Original %#TabLine# Spoken %#TabLineFill#'"
    " : '%#TabLine# Original %#TabLineSel# Spoken %#TabLineFill#'"
)


def view_command(plan, spoken):
    """nvim showing plan read-only as markdown, with spoken as a second tab when given.

    A selection's plan is a .txt, so filetype is set; the spoken .md is detected as markdown.
    """
    command = ["nvim", "-R", "-c", "set filetype=markdown"]
    if not spoken:
        return command + [plan]
    return command + [
        "-c", "set showtabline=2",
        "-c", f'let &tabline = "{VIEW_TABLINE}"',
        "-c", "nnoremap <Tab> gt",
        "-p", plan, spoken,
    ]


def run_view():
    """Run in the text pane: become nvim on the text the pane was opened with."""
    command = view_command(os.environ["SPEAK_PLAN"], os.environ.get("SPEAK_SPOKEN"))
    try:
        os.execvp(command[0], command)
    except OSError:
        notify("Speak: nvim not found", "Install nvim to show the plan or selected text.")
```

In `main`, after the `player` branch:

```python
    elif command == "view":
        run_view()
```

and add `| view` to the usage line after `player`:

```python
        print(f"usage: {argv[0]} stop | close | shutdown | stop-servers | plan | selection | pick | paragraphs"
              " | player | view | captions | preparing", file=sys.stderr)
```

In `herdr-plugin.toml`, replace the `plan-view` pane's comment, title and command:

```toml
# Opened to the right of the pane the key was pressed in, showing the picked plan,
# or the text a selection started from, read-only while it is spoken. Both are
# markdown, even a selection saved as .txt. When a spoken rewrite was saved, it
# opens as a second tab: Original | Spoken, and Tab switches. Quit nvim to close it.
[[panes]]
id = "plan-view"
title = "Speak: text · tab original/spoken"
placement = "split"
command = ["sh", "-c", "exec python3 \"$HERDR_PLUGIN_ROOT/speak.py\" view"]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s tests`
Expected: OK (all tests, including the headless nvim one).

- [ ] **Step 5: Commit**

```bash
git add speak.py herdr-plugin.toml tests/test_speak.py
git commit -m "feat(speak): open the text pane through speak.py view, with a spoken tab"
```

---

### Task 2: Pass the spoken rewrite to the text pane for selections, answers and plans; document it

**Files:**
- Modify: `speak.py` — `show_plan` (~line 1457), `show_selection` (~line 1612), `pick_plan` (~line 1393), `worker_plan` (~line 1190)
- Modify: `README.md` lines 11, 19, 25
- Test: `tests/test_speak.py` — show-pane tests (~1145–1330), worker_plan tests (~500, 521, 558), pick test (~1462)

**Interfaces:**
- Consumes: `SPEAK_SPOKEN` env read by `run_view` (Task 1); existing `spoken_file(base, suffix)`, `spoken_base(source, config)`, `saved_audio(source, base)`.
- Produces: `speak.show_plan(path: str, spoken: str | None = None)` — `spoken` is the rewrite's `.md` path; it is ignored when the file does not exist. `show_plan` callers always pass it positionally.

Last answers go through `worker_answer` → `show_selection`, so changing `show_selection` covers them.

- [ ] **Step 1: Write the failing tests**

In the show-pane test class (the one with `saved()` and `test_a_plan_opens_read_only_beside_the_pane_the_key_was_pressed_in`), add after that test:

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

    def test_a_rewritten_plan_reopens_its_pane_so_the_spoken_tab_is_fresh(self):
        spoken = self.tmp / "plan.md"
        spoken.write_text("Spoken.\n")
        speak.show_plan("/work/plan.md", str(spoken))
        speak.show_plan("/work/plan.md", str(spoken))
        self.assertEqual(len(self.calls("plugin")), 2)
        self.assertEqual(self.calls("pane close"), ["pane close p1"])
```

In `test_a_selection_opens_its_text_captions_and_player_in_a_column`, change the first expected line to:

```python
            "plugin pane open --plugin speak --entrypoint plan-view --placement split --direction right"
            f" --cwd {folder} --env SPEAK_PLAN={folder}/selection-1.txt"
            f" --env SPEAK_SPOKEN={folder}/selection-1.md --no-focus --target-pane w2",
```

In the `worker_plan` tests:

- `test_a_spinner_shows_while_the_plan_prepares_and_closes_before_it_opens`: change the lambda to `show_plan=mock.Mock(side_effect=lambda path, spoken: order.append(("plan",))),`
- `test_first_play_renders_the_audio_then_shows_the_plan_and_plays_it`: change the assertion to
  ```python
          used["show_plan"].assert_called_once_with(
              str(self.source.resolve()), str(self.tmp / "spoken" / "proj" / "plan.md"))
  ```
- `test_a_failed_rewrite_shows_the_plan_and_speaks_the_fallback_unsaved`: change the assertion to
  ```python
          used["show_plan"].assert_called_once_with(str(self.source.resolve()), None)
  ```

In the pick test `test_a_plan_with_saved_audio_plays_in_the_player`, change the `show` assertion to:

```python
        self.show.assert_called_once_with(
            str(self.plan), str(speak.spoken_file(speak.spoken_base(self.plan, self.config), ".md")))
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s tests`
Expected: FAIL — `show_plan() takes 1 positional argument but 2 were given`, the selection line lacks `SPEAK_SPOKEN`, the worker/pick assertions see one argument.

- [ ] **Step 3: Implement**

Replace `show_plan` in `speak.py`:

```python
def show_plan(path, spoken=None):
    """Show the plan read-only beside the pane the key was pressed in, its spoken rewrite as a second tab.

    spoken is the rewrite's .md, left out when it doesn't exist. A pane already
    showing this plan with no rewrite is kept; any other is replaced, along with
    its captions and player.
    """
    panes = load_panes()
    close_pane(panes, "preparing")
    if spoken and not Path(spoken).exists():
        spoken = None
    shown = live_pane(panes, "plan")
    # A rewrite may be new since the pane opened, and nvim -R won't reload it.
    if shown and shown["plan"] == path and not spoken:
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
        panes["plan"] = {"pane": pane, "plan": path}
    save_panes(panes)
```

In `show_selection`, replace the `open_pane` line with:

```python
    spoken = str(spoken_file(base, ".md"))
    view = open_pane("plan-view", "right", key_pane(), base.parent, {"SPEAK_PLAN": text, "SPEAK_SPOKEN": spoken})
```

and update its docstring's first line to: `"""Show a selection's original and spoken text as tabs, live captions and player in a column beside the key pane.`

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

In `worker_plan`, replace the tail

```python
    show_plan(str(source))
    audio = saved_audio(source, base)
    if audio:
```

with

```python
    audio = saved_audio(source, base)
    show_plan(str(source), str(spoken_file(base, ".md")) if audio else None)
    if audio:
```

(A failed rewrite saves nothing, so `audio` is `None` and the pane shows the plan alone; an older `.md` from before the plan was edited is not shown.)

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s tests`
Expected: OK.

- [ ] **Step 5: Update the README**

`README.md` line 11, replace with:

```markdown
*While it speaks, the text opens in `nvim` with the live captions under it, the current sentence highlighted, and an `mpv` player under that. Tab switches the text between what you picked and the rewrite being spoken.*
```

Line 19: replace the sentence `When the audio is ready, the plan opens read-only in \`nvim\` in a pane to the right.` with:

```markdown
When the audio is ready, the plan opens read-only in `nvim` in a pane to the right, with two tabs: Original, the plan itself, and Spoken, the rewrite being read aloud. Tab switches between them, as do `gt` and `gT`.
```

and replace `If the rewrite fails, the plan still opens and its text is read with the markdown removed, but nothing is saved.` with:

```markdown
If the rewrite fails, or `rewrite` is off, the plan opens alone, without the tabs, and its text is read with the markdown removed, but nothing is saved.
```

Line 25: replace `the text you selected, read-only in \`nvim\` with markdown highlighting,` with:

```markdown
the text you selected, read-only in `nvim` with markdown highlighting and a Spoken tab beside it holding the rewrite (Tab switches),
```

Check the result reads correctly: `sed -n '11p;19p;25p' README.md`. (`rewrite` is read only by `worker_plan`; selections and answers always rewrite, so only the plan paragraph mentions it.)

- [ ] **Step 6: Manual check in herdr**

Reload the plugin, then: select text and press the selection key → the text pane shows `Original | Spoken` tabs, Tab toggles, `:set readonly?` is on in both, `q`/`:qa` closes the pane. Pick "Last answer" and speak paragraphs → same. Pick a plan with saved audio → same tabs. Set `"rewrite": false` in the config and pick an edited plan → the plan opens alone, no tabline.

- [ ] **Step 7: Commit**

```bash
git add speak.py tests/test_speak.py README.md
git commit -m "feat(speak): show the spoken rewrite as a tab beside the original text"
```

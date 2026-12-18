# herdr-speak (work in progress)

herdr-speak reads your coding agent's answers and plans aloud inside herdr, so you can listen instead of reading. It shows live captions and a player beside the pane. It's a work in progress and isn't ready for other people to use yet.

![The paragraph picker open beside a Claude Code pane](docs/readme/pick-paragraphs.png)

*Pick the paragraphs of the agent's last answer you want to hear. Space ticks or unticks a paragraph, and Enter speaks the ticked ones.*

![The spoken text, live captions and player beside a Claude Code pane](docs/readme/captions-and-player.png)

*While it speaks, the text opens in `nvim` with the live captions under it, the current sentence highlighted, and an `mpv` player under that. Tab switches the text between what you picked and the rewrite being spoken.*

A [herdr](https://herdr.dev/) plugin that reads aloud, through a local [Qwen3-TTS](https://github.com/QwenLM/Qwen3-TTS) text-to-speech server ([qwentts.cpp](https://github.com/ServeurpersoCom/qwentts.cpp)), the parts of a Claude Code or Pi answer you pick, a markdown plan, or text you select. Press `prefix+shift+v` and pick **Last answer** to tick the paragraphs of the focused pane's last answer you want to hear, or **Files** to pick a plan. Select text in copy mode (`prefix+[`) and press `prefix+shift+a` to hear just that part. Each is shown beside the pane with live captions and a player. Press `prefix+shift+b` when you're done to close those panes.

## How it works

`speak.plan` opens an fzf picker over the focused pane that asks for **Files** or **Last answer**. Files lists the markdown files under the pane's working directory and in `~/.claude/plans`, newest first, with a preview. The picker skips hidden and dependency folders (such as `node_modules`) and looks at most six levels deep.

The plugin then prepares the audio: it rewrites the plan with `prompt-plan.md`, which keeps every step and decision in order rather than shortening the plan, and turns each block of the rewrite into speech as it streams in. Extended thinking is turned off for the rewrite, because it can delay the first words by a minute. Until the first two blocks are ready, which takes a few seconds, a pane to the right shows a spinner and the seconds so far. Then the plan opens read-only in `nvim` in a pane to the right, with two tabs: Original, the plan itself, and Spoken, the rewrite being read aloud, which fills in as each block is ready. Tab switches between them, as do `gt` and `gT`. Under it, a captions pane shows the spoken rewrite with the current sentence in bold and the ones before it faint, and under that an `mpv` player starts playing while the rest of the plan is still being prepared. Each later block joins the audio and the captions as it is ready. While it prepares you can pause and seek back, but not forward past what is ready, and if playback catches up it waits for the next block. Pressing the key again before the whole plan is prepared cancels it, even while it plays: nothing is saved, and the spinner, text, captions and player panes close. Plans saved before captions existed have no `.lrc`, so they open with just the player until they are prepared again. Focus stays where it was. The player shows the time and a progress bar: space plays and pauses, the left and right arrows seek 5 seconds, up and down seek a minute, and `q` closes it. Quitting `nvim` with `:qa` closes the plan's pane. If the rewrite fails, or `rewrite` is off, the plan opens alone, without the tabs, and its text is read with the markdown removed, but nothing is saved.

The spoken text, its captions and the audio are saved as `spoken/<project>/<name>.md`, `.lrc` and `.opus` in the plugin state directory. That is outside every project and outside `~/.claude`, so an agent never mistakes them for a new plan. The `.lrc` has one line per spoken sentence, stamped with the time it starts, so the captions pane can show the text in step with the audio. Qwen3-TTS gives no word timings, so the plugin sends each block of speech to a local [Parakeet](https://github.com/achetronic/parakeet) speech-to-text server and uses the times its segments start. When Parakeet hears a different number of sentences than the block has, or its request fails, that block is one caption line. The saved files appear only once the whole recording is done, so a replay never picks up a cancelled or half-prepared one. The project is the repository name, the same for every worktree of that repository, or the folder name for a file outside git (so files in `~/.claude/plans` land in `spoken/plans/`). The name is the file's path within the repository, with `--` between folders, so `docs/README.md` is saved as `docs--README` and doesn't collide with `README.md`. Picking a plan whose saved audio is newer than the file skips the preparation and plays it straight away. Picking the same plan again reopens the captions and player, and keeps its text pane when it already shows that recording; picking another plan replaces them.

`speak.selection` reads the text selected in the focused pane. Select it in copy mode: press `prefix+[`, move to the start with the arrows or `h/j/k/l`, press `v`, move to the end, then press `prefix+shift+a`. Copy mode matters because outside it herdr clears a selection on any key press, including the prefix, so the action would get nothing. A mouse drag in copy mode works too, but only with `copy_on_select = false` under `[ui]` in herdr's config; otherwise releasing the mouse copies and clears the selection.

It rewrites the selection with `prompt-plan.md` and prepares the audio a block at a time; a pane to the right shows a spinner until the first two blocks are ready, which takes a few seconds. Then three panes open in a column to the right, without taking focus: the text you selected, read-only in `nvim` with markdown highlighting, and a Spoken tab beside it that fills in with the rewrite as it is prepared (Tab switches); live captions of the spoken rewrite, the sentence being spoken in bold and the earlier ones faint; and the `mpv` player, already playing while the rest is prepared. Later blocks join the audio and the captions as they are ready. Pause and seek in the player and the captions follow; you can seek back while it prepares, but not forward past what is ready. Pressing the key again before it is all prepared cancels it, even while it plays: nothing is saved and the panes close. Quit `nvim` with `:qa`, and press `q` in the captions and the player, to close their panes. A selection replaces an open plan's panes, and picking a plan replaces the selection's. If nothing is selected, it shows a "Speak: nothing selected" notification, but herdr doesn't pop up notifications for the tab you're in, so you may not see it.

Each selection is saved as `spoken/<project>/selection-<date>-<time>` with four files: `.txt` (the text you selected), `.md` (the spoken rewrite), `.lrc` (its captions) and `.opus`. The project is named the same way as for plans, from the focused pane's folder. A run that is cancelled or fails saves nothing.

Last answer reads the focused pane's last answer from the session herdr records for it, and lets you leave out what you don't want to hear, such as the agent's interim notes between tool calls. A pane opens to the right of the agent's pane, where the audio panes go, replacing any that are open, and takes focus. It shows the answer split into paragraphs at blank lines, with each fenced code block kept whole, and every paragraph ticked. Move with the arrow keys, press Space to untick or tick a paragraph, and press Enter to hear the ticked ones in their original order. Esc closes the pane and does nothing. Enter does nothing while nothing is ticked. While the agent is working, the paragraphs come from its last finished answer, not the one in progress. After Enter, the spinner takes the pane's place, and the picked text is spoken exactly like a selection: it is rewritten with `prompt-plan.md`, saved as `spoken/<project>/selection-<date>-<time>`, and shown with live captions and a player. Pressing the key again before it is all prepared cancels it.

| Action | Suggested key | What it does |
| --- | --- | --- |
| `speak.plan` | `prefix+shift+v` | Pick a markdown plan, or paragraphs of the last answer, prepare the audio, then show it beside the pane with live captions and a player. Invoke again before it is all prepared, even while it plays, to cancel it. |
| `speak.selection` | `prefix+shift+a` | Speak the selected text, rewritten for listening, and show it beside the pane with live captions and a player. Invoke again before it is all prepared, even while it plays, to cancel it. |
| `speak.close` | `prefix+shift+b` | Stop any speech or preparing, and close the spinner, text, captions and player panes the plugin opened, leaving the layout as it was. |
| `speak.shutdown` | `prefix+shift+q` | Stop any speech, then the Qwen3-TTS and Parakeet containers, to free their VRAM. The next thing you speak starts them again. Nothing else stops them, since other tools may use them. |
| `speak.stop` | | Stop playback. |

## Requirements

- herdr 0.9.1 or newer, with the Claude integration installed (`herdr integration install claude`).
- An NVIDIA GPU with Docker and the NVIDIA Container Toolkit, for the Qwen3-TTS and Parakeet containers the plugin starts (see below).
- `python3`, `ffplay` and `ffmpeg` (with libopus) from FFmpeg, `fzf` 0.60 or newer for the plan picker, the chooser and the paragraph picker, `nvim` to show the plan or selected text, `mpv` for the player, which the captions follow, and the `claude` CLI signed in.

## Start Qwen3-TTS and Parakeet on an NVIDIA GPU

Speech comes from Qwen3-TTS, served by qwentts.cpp, with the `dylan` voice and a calm, level tone. Captions are timed by Parakeet. Both run in Docker. The host needs an NVIDIA driver, Docker Engine, and the NVIDIA Container Toolkit: follow the official [Docker installation guide](https://docs.docker.com/engine/install/ubuntu/) and [NVIDIA Container Toolkit guide](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html), then confirm `nvidia-smi` works and Docker accepts `--gpus all`. The `cuda13` qwentts.cpp image needs NVIDIA driver 600 or newer.

The plugin starts both for you. When a server doesn't answer `/health`, it runs `docker start` on its container, or, when there is no container yet, the `docker run` command below. Before the first Qwen start it downloads the model files to `~/models/qwen3-tts` (about 2.3 GB). Nothing starts until you ask for something to be spoken. Then it starts both at once and waits up to five minutes for them, because the first `docker run` also downloads the image. A notification tells you it is starting. If either won't start, a notification says so and nothing is spoken. Each time you ask, it also sends each server one short request in the background, so the first real one isn't slow. The plugin never stops them, since other tools may use them too; `speak.shutdown` does, when you want the VRAM back.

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

Set `"engine": "kokoro"` in `config.json` (see Configure) to speak through a [Kokoro-FastAPI](https://github.com/remsky/Kokoro-FastAPI) server at `http://127.0.0.1:8880/v1`, as the plugin did before. A `config.json` that points `baseUrl` at Kokoro must also set `"engine": "kokoro"`, since the engine alone decides the request. Captions then come from Kokoro's `/dev/captioned_speech` word timings, and the plugin starts the `kokoro-tts` container, waiting up to two minutes. When it creates the container, it picks the image from the GPU's compute capability: `ghcr.io/remsky/kokoro-fastapi-gpu:latest-cu128` for an RTX 50-series or other Blackwell GPU, `ghcr.io/remsky/kokoro-fastapi-gpu:latest` for an RTX 30 or 40 series. To start it yourself:

```bash
docker run -d --name kokoro-tts --restart unless-stopped \
  --gpus all -p 127.0.0.1:8880:8880 \
  ghcr.io/remsky/kokoro-fastapi-gpu:latest-cu128
```

## Install

```bash
herdr plugin link ~/Projects/herdr-speak
```

Then add this to `~/.config/herdr/config.toml` and run `herdr server reload-config`:

```toml
[[keys.command]]
key = "prefix+shift+v"
type = "plugin_action"
command = "speak.plan"
description = "speak: pick a plan file or last-answer paragraphs and read them aloud (again to cancel)"

[[keys.command]]
key = "prefix+shift+a"
type = "plugin_action"
command = "speak.selection"
description = "speak: read the selected text aloud (again to cancel)"

[[keys.command]]
key = "prefix+shift+b"
type = "plugin_action"
command = "speak.close"
description = "speak: stop and close the text, captions and player panes"

[[keys.command]]
key = "prefix+shift+q"
type = "plugin_action"
command = "speak.shutdown"
description = "speak: stop the speech servers to free their VRAM"
```

Any of these keys cancels a plan, selection or picked answer until it is all prepared, even once it has started playing, whichever key started it; until then pressing one can't start something new. Once it is all prepared, `mpv` plays on by itself, so press `q` in the player to stop it. When you're done, `prefix+shift+b` stops everything and closes every pane the plugin opened in one go; panes you closed yourself are skipped, and your own panes are never touched.

The plugin's keys avoid herdr's own bindings: `prefix+shift+p` renames a pane, `prefix+shift+r` reloads the config and `prefix+shift+x` closes a tab.

For Pi panes, run `herdr integration install pi` so herdr records Pi's session. Without it, the plugin falls back to the newest Pi session in the pane's working directory.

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

`player` can also be set to another command that plays raw 24 kHz mono 16-bit PCM from standard input, such as `["pw-play", "--rate", "24000", "--channels", "1", "--format", "s16", "-"]`.

Errors appear as herdr notifications. The worker log is at `~/.local/state/herdr/plugins/speak/speak.log`.

## Privacy

The plan files, selections and last-answer paragraphs you pick are rewritten for listening by `claude -p`, so their text goes to Anthropic through your own Claude Code login. With `"rewrite": false`, plans are read as written and are not sent; selections and last-answer paragraphs are always rewritten. The audio is made by the Qwen3-TTS server at `baseUrl` (or Kokoro's, with `"engine": "kokoro"`), and each block of audio is sent to the Parakeet server at `parakeetUrl` to time the captions. Both run locally on `127.0.0.1` by default. If you point either at another host, the spoken text or its audio goes there too. The Qwen model files are kept in `~/models/qwen3-tts`. The spoken text, captions and audio are saved in the plugin state directory (`~/.local/state/herdr/plugins/speak/`), or under `spokenDir` if you set it. The last answer and the paragraphs you picked from it are kept in the state directory as `answer.md` and `chosen.md`.

## License

MIT. See [LICENSE](LICENSE).

The markdown stripping in `speak.py` is adapted from [privateer-speak](https://pi.dev/packages/privateer-speak) by Patrick (zahnno), also MIT licensed.

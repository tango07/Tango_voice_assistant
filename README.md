# Tango

**A voice-first, Jarvis-style assistant for your Mac.** Say *"Tango, open Teams and tell me my recent messages"* and it does it, then talks back to you in a natural back-and-forth conversation.

Speech recognition runs **locally** on your Mac (Whisper). Claude decides what to do and calls Mac tools (apps, volume, music, clipboard, screen reading, clicks and keys). macOS speaks the answer, in your own **Personal Voice** if you have one.

> Status: working on a real MacBook (Apple Silicon) with a real microphone, but young. See [Known limitations](#known-limitations).

---

## What it feels like

```
You:    Tango, what's the weather like?
Tango:  Sunny and warm, around 28. Anything else?        <- starts talking while Claude is still writing
You:    And tomorrow?                                    <- no need to say "Tango" again
Tango:  One moment.                                      <- covers slow actions
        Rain tomorrow, so take an umbrella.
You:    Thanks.                                          <- ends the conversation quietly
```

- **Streams its answer.** It speaks sentence by sentence as Claude writes, so the first words arrive within a couple of seconds.
- **Keeps the conversation going.** After each reply the microphone stays open for a few seconds, so you can answer without the wake word. A short window follows a statement and a longer one follows a question.
- **Can be interrupted.** Say "Tango" or "stop" while it talks. This is safe on laptop speakers, because Tango recognizes its own voice and ignores it. With headphones you can also just talk over it.
- **Handles real speech.** It adapts to how long you pause, waits if you trail off ("open the..."), and filters Whisper's usual hallucinations ("thank you", "you") on room noise.
- **Sounds good.** It uses the Enhanced or Premium version of a voice when installed, or your own macOS Personal Voice.

## What it can do

| Area | Tools |
|---|---|
| Apps and files | open and quit apps, open URLs and paths, Spotlight file search |
| Media and system | volume, Music/Spotify control, clipboard, notifications, timers, battery/disk/uptime |
| Any app, by sight | `screenshot`, `ui_click`, `ui_type`, `ui_key`: Tango looks at the screen and operates apps like Teams, Mail or a browser |
| Shell | `run_shell`, always confirmed, with dangerous commands blocked |

Adding a tool takes one function and one `Tool(...)` line, see [Adding a tool](#adding-a-tool).

## Quick start (no Terminal needed)

You need a Mac with Apple Silicon, a recent macOS (Personal Voice needs macOS 14 or later), **Python 3.10+** ([python.org](https://www.python.org/downloads/macos/)) and an [Anthropic API key](https://console.anthropic.com/).

1. Download or clone this repository somewhere on your Mac (for example `~/Desktop/AI Applications/project_tango`).
2. Double-click **`Tango.app`**. A splash window shows progress. The first start installs everything and downloads the speech model (a few hundred MB), so it takes a few minutes.
3. Click **Allow** when macOS asks about the Desktop folder and the **microphone**.
4. In the menu-bar icon, choose **Set API key...** and paste your key. It is stored in your macOS Keychain, never in a file.
5. When the Tango window says *Listening*, say **"Tango, what time is it?"**

To stop it at any time, use the window's **Quit Tango** button or double-click **Stop Tango.app**.

> `Tango.app` must stay in this folder, because it finds everything next to itself. If you move the folder, open it again from the new place. If the app is ever damaged, run `bash make_app.sh` to rebuild it.

Prefer the command line?
```bash
bash setup.sh
export ANTHROPIC_API_KEY=sk-ant-...        # optional ANTHROPIC_BASE_URL for a proxy
source .venv/bin/activate
python -m tango --text     # typed, to check the brain and tools
python -m tango --voice    # press Enter, then speak
python -m tango --wake     # hands-free: say "Tango"
python -m tango --doctor   # test speaker, mic, speech recognition and permissions
```

## Using your own voice (Personal Voice)

`say` cannot use a macOS Personal Voice, so Tango speaks through Apple's speech system when you ask for one.

1. Create your voice in **System Settings > Accessibility > Personal Voice** and wait for it to finish processing (it can take a while, often overnight while charging).
2. Switch on **Allow applications to use your Personal Voice** in the same pane.
3. Put your voice's name in `tango_settings.json` (copy `tango_settings.example.json`): `{"voice": "Akshay"}`.
4. Restart Tango and click **Allow** on the macOS prompt.

If anything is wrong, Tango says why in `logs/listener.log` (lines starting with `[voice]`) and falls back to the normal voice rather than going silent. For a more natural normal voice, download an *Enhanced* or *Premium* one under Accessibility > Spoken Content > System Voice > Manage Voices. Tango picks it up automatically.

## Permissions macOS will ask for

| Permission | Why | When |
|---|---|---|
| Desktop folder | Tango runs from this folder | first launch |
| Microphone | hearing you | first launch |
| Automation | controlling Music, System Events | first time a tool needs it |
| Accessibility | clicks and key presses in other apps | first screen-control use |
| Screen Recording | reading the screen | first screenshot |
| Personal Voice | speaking in your voice (optional) | first launch with a Personal Voice |

## Privacy

- Your **voice audio never leaves your Mac**. Whisper runs locally.
- What leaves your Mac: the **text** of what you said, and **screenshots** when you ask Tango to look at your screen. Both go to the Anthropic API. Do not ask it to look at things you do not want sent.
- Screenshots are saved in `screenshots/`, deleted after 24 hours and capped at 50 files.
- `logs/` records what the microphone heard, so it is excluded from git. Do not commit it.

## Safety

- `quit_app` and `run_shell` always ask for confirmation. Say "yes" or answer on the keyboard. If nothing is heard, Tango asks once more and then declines.
- The spoken confirmation never reads a raw shell command aloud. Claude first explains in plain words what it is about to do.
- `sudo`, `rm -rf /` or `~`, `dd if=`, `mkfs` and fork bombs are blocked outright.
- Pressing **Return** (send / submit) always needs confirmation, and Tango will not send, post or delete anything unless you asked for exactly that.
- `open_url` allows http(s) only. Music app names are whitelisted.

## Configuration

Settings come from environment variables, or from `tango_settings.json` in the project folder (key = variable name without `TANGO_`, lower case). The environment wins.

| Variable | Default | Meaning |
|---|---|---|
| `TANGO_MODEL` | `claude-sonnet-5-5` | Claude model |
| `TANGO_USER` | `sir` | what it calls you |
| `TANGO_VOICE` | `Daniel` | `say` voice, or the name of your Personal Voice |
| `TANGO_RATE` | `185` | speaking speed (words per minute) |
| `TANGO_WHISPER` | `small.en` | speech model (`base.en` is faster but less accurate) |
| `TANGO_WAKE_WORD` | `tango` | wake word ("Hey Tango" also works) |
| `TANGO_FOLLOWUP` | `8` | seconds the mic stays open after a question, `0` turns it off (a plain statement uses at most 4) |
| `TANGO_BARGE` | `wake` | interruption: `wake` (say "Tango"/"stop"), `free` (talk over it, headphones only), `off` |
| `TANGO_SHOT_KEEP_HOURS`, `TANGO_SHOT_MAX_FILES`, `TANGO_SHOTS_DIR` | 24, 50, `screenshots/` | screenshot cleanup |
| `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` | | key (the Keychain wins) and optional proxy |

## How it works

```
Tango.app            double-click launcher: splash window, runs bootstrap.sh
bootstrap.sh         first-run setup (venv + pip), builds runtime/TangoRuntime.app, launches it
TangoRuntime.app     a copy of Python.app, re-signed on your Mac and named "Tango"
  tango.menubar        menu-bar icon + Tango window; owns the listener
    python -m tango --wake      the listener
      wake loop     Whisper hears speech bursts, match_wake("tango")
      agent.ask()   Claude streams its answer and calls tools
      Speaker       speaks each sentence as it arrives; Watcher listens for "Tango"/"stop"
      follow_up()   keeps the mic open for your reply
```

**Why a `runtime/` folder?** macOS only shows the microphone prompt to a properly signed app, and the python.org Python is not allowed to ask. So Tango builds a re-signed copy of Python.app on first start (same Python, same packages) and runs from it. It is rebuilt automatically when Python changes and is not committed to git.

### Project layout

```
tango/
  main.py          listener loop: conversation, follow-ups, interruptions
  agent.py         Claude tool-use loop (streaming, rollback on errors)
  tools.py         Mac tools and their confirmations
  voice.py         ears (Whisper), mouth (say), Speaker, Watcher, pause detection
  personal_voice.py   Personal Voice via AVSpeechSynthesizer
  config.py        settings and the system prompt
  menubar.py, window.py, runner.py, livestatus.py   the app UI and listener process
  mcp_server.py, install_agentdesk.py   expose the tools to AgentDesk over MCP
  keystore.py, micperm.py, autostart.py, doctor.py
tests/             unit tests with fakes for the mic, speaker, Claude and macOS tools
Tango.app, Stop Tango.app, bootstrap.sh, make_app.sh, setup.sh, splash.js
CLAUDE.md          detailed engineering notes for contributors and AI assistants
```

## Use Tango inside AgentDesk

Click **Connect to AgentDesk** in the Tango menu and restart AgentDesk. The same tools then appear there as an MCP server. AgentDesk asks before each call, and Return (sending) is a separate tool so approving normal typing never covers it. (Terminal alternative: `python -m tango.install_agentdesk`, undo with `--remove`.)

## Adding a tool

Write a function that returns a string and add a `Tool(...)` entry in `tango/tools.py` (`default_tools`). Pass `confirm=` for anything risky.

## Development

```bash
pip install numpy pytest "mcp<2"
python -m pytest -q -p no:cacheprovider tests
```

The tests run on any OS. They fake the microphone, `say`, Claude, Whisper, AVFoundation and `plutil`/`codesign`, and they cover the agent loop, streaming, follow-ups, interruption, confirmations, the Personal Voice flow, settings and the launcher logic. The macOS-only parts (`window.py`, `menubar.py`, `splash.js`, real audio) can only be checked on a Mac. When something misbehaves, read the files in `logs/` first: `launch.log`, `setup.log`, `Tango.log`, `listener.log` (what it heard, replies, `[timing]` lines).

## Troubleshooting

| Symptom | What to do |
|---|---|
| Not in System Settings > Microphone, or the level meter is flat | quit Tango and reopen `Tango.app`; read `logs/Tango.log` for `[mic-permission]` |
| First launch says "Operation not permitted" | click **Allow** on the Desktop-folder prompt; it retries |
| Changes do not show up | click **Quit Tango** first; reopening only re-activates the running copy |
| Speaks in the wrong voice | read the `[voice]` lines in `logs/listener.log`, and see `logs/voices.txt` for the voices macOS offers |
| It hears a TV or video as a command | lower `TANGO_FOLLOWUP`, or set it to `0` |
| Stuck or still talking | double-click **Stop Tango.app** |

## Known limitations

- macOS only (Apple Silicon tested). Real-microphone behaviour, interrupting on laptop speakers and the Personal Voice path depend on your hardware and macOS version.
- Screen control is vision-based, so it is slower and less exact than an API.
- Room noise or media playing during the follow-up window can be mistaken for a reply.
- The English-only Whisper models are the default. The wake word is detected by transcription, not a dedicated wake-word model.

## Roadmap

Window toggles for interrupt and follow-up, calendar and mail tools, AgentDesk approval cards for screen tools, a proper app icon, a dedicated wake-word model, and a signed and notarized build.

## License

No license has been chosen yet. Add one (for example MIT) before others reuse the code.

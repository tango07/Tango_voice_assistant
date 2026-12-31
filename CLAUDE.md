# Tango: project guide for Claude (read this first)

Tango is a voice-first, Jarvis-style assistant for the owner's MacBook (Apple Silicon, recent macOS). You say "Tango, ..."; local Whisper transcribes; Claude (Anthropic API, tool use) decides what to do; Mac tools act (open apps, volume, music, clipboard, screenshots, clicks/keys...); macOS `say` answers. It is also usable from AgentDesk (the user's Electron app, `~/agentdesk`) as an MCP connector.

Folder: `~/Desktop/AI Applications/project_tango` (was `jarvis`, then `tango`; renamed twice, so old notes may use those names). Python package inside is `tango`. Created 2026-12-25.

## How the user works (important)
- **Hates the terminal.** Never ask them to run commands. Everything must work by double-clicking `Tango.app`. If something needs a command, build it into `bootstrap.sh`, the app menu, or a double-clickable `.app`.
- Iterates by sending screenshots of problems. Wants visible feedback for everything (loading screens, status, errors).
- Prefers short answers that say what changed and what to try next.

## What you can and cannot do from the sandbox
- The sandbox is **Linux**. You cannot run macOS things (osascript, AppKit, screencapture, codesign, TCC prompts, real mic). Anything touching those is **untested until the user runs it**. Say so honestly.
- You CAN read the user's logs: they are written into `logs/` in this folder (mounted). **When something misbehaves, read `logs/*.log` first**; that has been the reliable debugging loop. Mount the folder with `request_cowork_directory` (`~/Desktop/AI Applications`, and `~/agentdesk` for AgentDesk work).
- You cannot kill processes on the user's Mac. Tell them: window button **Quit Tango**, or double-click **Stop Tango.app**, or Activity Monitor.
- Some files created earlier cannot be deleted from the sandbox (permission denied), e.g. old `Tango.app` bits and `__pycache__`. `make_app.sh` therefore overwrites in place and never `rm -rf`s the app.
- Tests: `python3 -m pytest -q -p no:cacheprovider tests` (131 pass; needs `numpy`, `pytest`, `mcp<2`). Fakes stand in for sounddevice, subprocess, plutil/codesign/open. UI code (`window.py`, `menubar.py`, `splash.js`) can only be syntax-checked here.

## Architecture
```
Tango.app (script bundle, double-click)   -> shows splash.js window, runs bootstrap.sh
bootstrap.sh                              -> first-run setup (venv + pip), builds runtime/TangoRuntime.app, launches it via `open`
runtime/TangoRuntime.app                  -> COPY of python.org Python.app, plutil-edited + ad-hoc codesigned (bundle id local.tango.runtime, name "Tango")
  python -m tango.menubar                 -> menu-bar icon + Tango window (tango/window.py); owns a Runner
    Runner -> subprocess: python -m tango --wake   (the listener; logs/listener.log)
        wake loop (voice.wait_for_wake) -> Whisper transcribes speech bursts; match_wake("tango") -> agent.ask(text) -> tools -> say
Stop Tango.app                            -> touches logs/STOP + pkill everything
```
Key files (`tango/`):
- `main.py` CLI/listener loop (`--text`, `--voice`, `--wake`, `--doctor`); watchdog thread exits when parent app is gone or `logs/STOP` exists; interruption guards.
- `agent.py` Claude tool-use loop (client injected; screenshot images attached as tool_result content and stripped from history afterwards).
- `tools.py` Mac tools (open_app, quit_app, open_url, volume, music, search_files, clipboard, notify, system_status, set_timer, run_shell (confirm + blocklist), screenshot (saved in `screenshots/`, pruned 24 h / 50 files), ui_click/ui_type/ui_key (Return needs confirm), wait).
- `voice.py` `Mouth` (say), `Ears` (record, Whisper via faster-whisper, `warm()`, `wait_for_wake`, `speak_interruptible`), `match_wake`, `model_cached`.
- `mcp_server.py` + `install_agentdesk.py` expose the tools to AgentDesk over MCP (`mcp<2`: mcp 2.x renamed FastMCP). Return key is a SEPARATE tool (`ui_send_return`) so "always allow ui_key" never covers sending.
- `menubar.py` (rumps menu + window + timers), `window.py` (PyObjC window: state, mic meter, last heard, buttons), `runner.py` (listener subprocess, `listener_state`, `stop_reason`), `livestatus.py` (`logs/listener_status.json`: level, last heard), `micperm.py` (AVCaptureDevice status/request), `keystore.py` (API key in Keychain), `autostart.py` (LaunchAgent), `config.py` (env vars), `doctor.py`.
- `bootstrap.sh` testable via `--check` (ready/setup/rebuild/nopython), env overrides `TANGO_PLUTIL/CODESIGN/OPEN/PKILL/PY_CANDIDATES/LOG_DIR` exist for tests.

## Hard-won facts (don't rediscover these)
1. **Mic permission:** the python.org Python is hardened-runtime and macOS silently refused to prompt for it (mic = all zeros, `AVCaptureDevice.requestAccess` returned "not allowed" instantly, no Tango entry in Privacy > Microphone). Fix = run from our own re-signed copy of Python.app (`runtime/TangoRuntime.app`). It is rebuilt when Python/paths change (stamp file). Keep this design.
2. **Desktop-folder permission:** the first launch fails with "Operation not permitted" until the user clicks Allow on macOS's Desktop-folder prompt; the launcher and bootstrap retry/wait for it. The runtime app is a second TCC client and may prompt again.
3. **Interrupting Tango:** default `TANGO_BARGE=wake`: only "Tango ..." or a stop word cuts in (the burst is transcribed while Tango keeps talking, so its own voice can't trigger it; speaker-safe). `free` (=`1`, headphones only) cuts in on any louder speech; on speakers that made Tango hear itself and loop, so it keeps guards (fragments ignored, >2 in a row disables). `0`/`off` disables. Implemented by `voice.Watcher`.
4. **Orphaned listener:** the listener once outlived the app (mic indicator on, no window). Now it watches `TANGO_PARENT_PID` and `logs/STOP`.
5. **JXA splash quirks:** `win.center()` and `win.close()` do not exist in the JXA bridge; use `setFrameOrigin` / `orderOut`; every cosmetic call is wrapped in `tryDo`.
6. Apps launched from Finder have no shell env: the API key comes from the **Keychain** (menu: Set API key...), not `~/.zshrc` (the launcher no longer sources it; a slow .zshrc once delayed startup).
7. Whisper hallucinates "You", "Thank you", "Boop" on room noise; harmless because only utterances starting with the wake word act.
8. Startup takes ~8 s to load the cached model (it does NOT re-download; the window says which).
9. `mcp` and `pyobjc-framework-AVFoundation` are installed on demand by `bootstrap.sh` for older venvs. Needs Python 3.10+ (user has python.org 3.12 at `/Library/Frameworks/Python.framework`).
10. Wake word is configurable: `TANGO_WAKE_WORD` (default `tango`; "Hey Tango" also works). Fuzzy matching accepts mishearings like "tengo".

## Conversation flow (added 2026-12-25, UNTESTED by voice on the Mac; logic is unit-tested with fakes)
- `agent.ask(text, on_text, on_tool, should_stop)` streams (`client.messages.stream`); `on_text("\n")` marks each round end. A failed turn is rolled back out of history.
- `voice.Speaker` speaks `SentenceSplitter` sentences on a thread while Claude is still writing; `stop()` also drops late text. `main.respond()` plays "One moment." (ACKS) before slow tools if nothing was said yet.
- `main.follow_up()`: after a reply the mic stays open `TANGO_FOLLOWUP` s, no wake word needed; "thanks"/"that's all"/stop words end the chat without a model call. Risk: room chatter/TV in that window gets sent to Claude; set `TANGO_FOLLOWUP=0` to disable.
- Pause detection is adaptive (`endpoint_silence`), and `looks_unfinished()` ("open the...") waits ~2 s for the rest. Whisper: small.en + VAD + `initial_prompt` "Hey Tango." + hallucination/no-speech filter (`is_noise`).
- Voice: `pick_voice` uses `<voice> (Premium|Enhanced)` if installed (user must download it in System Settings > Accessibility > Spoken Content > Manage Voices); logs `[voice] using ...`.
- First real run (log 2026-12-25 17:09): the loop WORKED end to end (follow-ups, tools, confirmations, sleep). Fixed from it: Tango's own "I'm Tango..." tripped the wake-word interrupt (`Speaker.is_own_voice` + prompt says never say "Tango"); shell commands were read aloud (`spoken_confirm`; model explains in words first); a missed "yes" declined an action (one retry); a YouTube video was heard as a follow-up (window is 8 s only after a question, else 4 s); `[timing]` lines in listener.log show time to first words. User's Mac has NO "Daniel" voice (falls back to system default; log prints a download tip).
- Tests that run `main.main` must patch `runner.stop_reason` (the real `logs/STOP` file makes the watchdog `os._exit` the test run).

## Logs (all in `logs/`)
`launch.log` (launcher + bootstrap steps), `setup.log` (pip, runtime build), `splash.log`, `Tango.log` (menu-bar app, `[mic-permission]` lines), `listener.log` (`[mic]` levels every 5 s, `[wake] heard:` every utterance, conversation), `listener_status.json`, `status`, `STOP`.

## Config (env vars; read by the listener, set via LSEnvironment/bootstrap or shell)
`TANGO_MODEL` (default `claude-sonnet-5-5`), `TANGO_USER` ("sir"), `TANGO_VOICE` (Daniel), `TANGO_RATE`, `TANGO_WHISPER` (small.en; base.en is the fast/low-accuracy option), `TANGO_FOLLOWUP` (seconds the mic stays open after a reply, default 8, 0=off), `TANGO_WAKE_WORD`, `TANGO_BARGE` (wake|free|off), `TANGO_BARGE_FACTOR`, `TANGO_SHOT_KEEP_HOURS`, `TANGO_SHOT_MAX_FILES`, `TANGO_SHOTS_DIR`, `TANGO_DEBUG`, `TANGO_LOG_DIR`. API key: Keychain first, then `ANTHROPIC_API_KEY`; `ANTHROPIC_BASE_URL` for a proxy.

## Status at handoff (2026-12-25 ~15:40)
Working on the user's Mac per logs: signed runtime, mic allowed, Tango in the mic list, menu-bar icon + window, wake loop hears speech, Claude replies work (API key valid). **Not yet confirmed by the user:** a full "Tango, <request>" round trip after the latest fixes (self-interrupt loop fix, orphan watchdog), real tool actions (open app, volume), screen reading of Teams, AgentDesk connector via `Connect to AgentDesk`, Start at login.

## Ideas / next steps
- Verify end-to-end by asking the user for a fresh run, then read `logs/listener.log`.
- Window toggle for interrupt mode / follow-up; `tiny.en` for wake detection + `small.en` for commands if CPU load is a problem; speaker-safe verification of `Watcher` wake mode on real speakers.
- Run commands/tools through AgentDesk's approval cards for the screen tools; show screenshots in AgentDesk's tool card.
- Calendar/Mail tools, a proper icon for Tango.app, custom wake word model, signed/notarized build, port wake/voice into AgentDesk.
- Replace the Python.app copy with a small compiled signed helper if the copy approach ever breaks (e.g. macOS updates).

## Related
AgentDesk (`~/agentdesk`, see its `HANDOFF.md` section "Tango connector"): MCP image pass-through (`src/mcp.js`, `src/agent.js` `stripToolImages`), `test/images.js`. Memory note: `project_jarvis.md` in the user's auto-memory.

#!/bin/bash
# Started by Tango.app. Sets Tango up the first time (no Terminal needed), then launches the menu-bar app.
#   bootstrap.sh            set up if needed, then run
#   bootstrap.sh --check    print what it would do: ready | setup | rebuild | nopython   (used by the tests)
#   bootstrap.sh --which-python   print the python it would use
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE" || exit 1
VENV="$HERE/.venv"
LOGDIR="${TANGO_LOG_DIR:-$HERE/logs}"
SETUP_LOG="$LOGDIR/setup.log"
STATUS_FILE="$LOGDIR/status"
mkdir -p "$LOGDIR"

status() {   # shown in the "Starting Tango" window and kept in the log
  echo "$1" > "$STATUS_FILE"
  echo "[$(date +%H:%M:%S)] $1" >> "$LOGDIR/launch.log"
}

PY_CANDIDATES="${TANGO_PY_CANDIDATES:-/opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 /opt/homebrew/bin/python3 /usr/local/bin/python3.13 /usr/local/bin/python3.12 /usr/local/bin/python3.11 /usr/local/bin/python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3 python3.13 python3.12 python3.11 python3.10 /usr/bin/python3 python3}"

pick_python() {   # first Python 3.10+ found
  local c p
  for c in $PY_CANDIDATES; do
    p="$(command -v "$c" 2>/dev/null)" || continue
    "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null && { echo "$p"; return 0; }
  done
  return 1
}

venv_python_ok() { [ -x "$VENV/bin/python" ] && "$VENV/bin/python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; }
deps_ok() { [ -x "$VENV/bin/python" ] && "$VENV/bin/python" -c 'import rumps, anthropic, numpy, sounddevice, faster_whisper' 2>/dev/null; }

state() {
  if deps_ok && venv_python_ok; then echo ready; return; fi
  # An old venv on Python 3.9 works for voice but can't run the AgentDesk connector: rebuild it if a newer Python exists.
  if deps_ok && ! venv_python_ok; then pick_python >/dev/null && { echo rebuild; return; }; echo ready; return; fi
  pick_python >/dev/null && echo setup || echo nopython
}

say_dialog() {   # say_dialog "text" -> small info dialog that closes itself after 20 s
  /usr/bin/osascript -e "display dialog \"$1\" with title \"Tango\" buttons {\"OK\"} default button 1 giving up after 20" >/dev/null 2>&1
}

case "${1:-}" in
  --check) state; exit 0 ;;
  --which-python) pick_python; exit $? ;;
esac

rm -f "$LOGDIR/STOP"   # left by Stop Tango.app; a fresh start must not obey it
status "Checking your setup…"
S="$(state)"
if [ "$S" = "nopython" ]; then
  status "CLOSE"
  if /usr/bin/osascript -e 'button returned of (display dialog "Tango needs Python 3.10 or newer, which this Mac does not have yet. Install it from python.org, then open Tango again." with title "Tango" buttons {"Cancel", "Open python.org"} default button 2)' 2>/dev/null | grep -q "Open python.org"; then
    open "https://www.python.org/downloads/macos/"
  fi
  exit 1
fi

if [ "$S" != "ready" ]; then
  PY="$(pick_python)"
  echo "=== $(date) setup with $PY ($S) ===" >>"$SETUP_LOG"
  status "First-time setup (1 of 3): creating Tango's environment…"
  [ "$S" = "rebuild" ] && mv "$VENV" "$VENV.old.$(date +%s)" 2>/dev/null
  "$PY" -m venv "$VENV" >>"$SETUP_LOG" 2>&1
  status "First-time setup (2 of 3): installing components. This takes a few minutes…"
  "$VENV/bin/pip" install --upgrade pip >>"$SETUP_LOG" 2>&1
  "$VENV/bin/pip" install -r requirements.txt >>"$SETUP_LOG" 2>&1
  if ! deps_ok; then
    status "CLOSE"
    if /usr/bin/osascript -e 'button returned of (display dialog "Tango could not finish setting up. Check your internet connection and open Tango again. If it keeps failing, the details are in the logs folder inside the project_tango folder (setup.log)." with title "Tango" buttons {"OK", "Show setup log"} default button 1)' 2>/dev/null | grep -q "Show setup log"; then
      open -a Console "$SETUP_LOG"
    fi
    exit 1
  fi
  status "First-time setup (3 of 3): almost ready…"
fi

# The AgentDesk connector needs the `mcp` package; add it to an existing setup that predates it.
if venv_python_ok && ! "$VENV/bin/python" -c 'import mcp' 2>/dev/null; then
  status "Adding AgentDesk connector support…"
  "$VENV/bin/pip" install "mcp>=1.2,<2" >>"$SETUP_LOG" 2>&1 || echo "mcp install failed (AgentDesk connector unavailable)" >>"$SETUP_LOG"
fi

# ---- Tango's own signed copy of Python -------------------------------------------------------------------
# macOS only shows the microphone prompt to a properly signed app, and the python.org Python is not allowed to
# ask (that is why the microphone stayed silent and Tango was not in the Microphone list). So Tango runs on a
# copy of Python.app, re-signed on this Mac and named "Tango". The copy still uses the same Python and packages.
PLUTIL="${TANGO_PLUTIL:-/usr/bin/plutil}"
CODESIGN="${TANGO_CODESIGN:-/usr/bin/codesign}"
OPEN="${TANGO_OPEN:-/usr/bin/open}"
PKILL="${TANGO_PKILL:-/usr/bin/pkill}"
RT_DIR="$HERE/runtime"
RT_APP="$RT_DIR/TangoRuntime.app"

build_runtime() {   # 0 = RT_APP is ready to launch
  local home pyhome pyapp site want P
  home="$(sed -n 's/^home *= *//p' "$VENV/pyvenv.cfg" 2>/dev/null | head -1)"
  pyhome="${home%/bin}"
  pyapp="$pyhome/Resources/Python.app"
  [ -d "$pyapp" ] || { echo "runtime: no Python.app at $pyapp" >>"$SETUP_LOG"; return 1; }
  site="$("$VENV/bin/python" -c 'import site; print(site.getsitepackages()[0])' 2>/dev/null)"
  [ -n "$site" ] || { echo "runtime: could not find site-packages" >>"$SETUP_LOG"; return 1; }
  want="pv1|$pyapp|$site|$HERE|${TANGO_APP:-}|$("$VENV/bin/python" -c 'import sys; print(sys.version)' 2>/dev/null)"
  if [ -d "$RT_APP" ] && [ "$(cat "$RT_DIR/.stamp" 2>/dev/null)" = "$want" ]; then return 0; fi

  status "Preparing Tango's microphone access (one time)…"
  echo "=== $(date) building runtime from $pyapp ===" >>"$SETUP_LOG"
  rm -rf "$RT_APP"; mkdir -p "$RT_DIR"
  cp -R "$pyapp" "$RT_APP" >>"$SETUP_LOG" 2>&1 || return 1
  P="$RT_APP/Contents/Info.plist"
  setkey() { "$PLUTIL" -replace "$1" "-$2" "$3" "$P" 2>/dev/null || "$PLUTIL" -insert "$1" "-$2" "$3" "$P"; }
  {
    setkey CFBundleIdentifier string local.tango.runtime &&
    setkey CFBundleName string Tango &&
    setkey CFBundleDisplayName string Tango &&
    setkey NSMicrophoneUsageDescription string "Tango listens for your voice commands." &&
    setkey NSAppleEventsUsageDescription string "Tango controls apps on your behalf." &&
    setkey NSPersonalVoiceUsageDescription string "Tango can speak with your own Personal Voice." &&
    setkey LSEnvironment json "{\"PYTHONHOME\":\"$pyhome\",\"PYTHONPATH\":\"$HERE:$site\",\"TANGO_APP\":\"${TANGO_APP:-}\",\"TANGO_STATUS_FILE\":\"$STATUS_FILE\",\"TANGO_LOG_DIR\":\"$LOGDIR\",\"TANGO_LOG_TO_FILE\":\"1\"}"
  } >>"$SETUP_LOG" 2>&1 || return 1
  cat > "$RT_DIR/entitlements.plist" <<'ENT'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>com.apple.security.device.audio-input</key><true/>
  <key>com.apple.security.automation.apple-events</key><true/>
</dict></plist>
ENT
  "$CODESIGN" --force --deep --sign - --entitlements "$RT_DIR/entitlements.plist" "$RT_APP" >>"$SETUP_LOG" 2>&1 || return 1
  printf '%s' "$want" > "$RT_DIR/.stamp"
  return 0
}

# Clear out leftovers of an earlier run so two never listen at once.
"$PKILL" -f "tango --wake" 2>/dev/null
"$PKILL" -f "tango.menubar" 2>/dev/null

if build_runtime; then
  # Launch it through macOS (so it is its own app with its own permissions). The very first launch may be refused
  # while macOS asks "allow Tango to access your Desktop folder?", so retry for a while.
  for attempt in 1 2 3 4 5 6 7 8; do
    status "Starting Tango…"
    "$OPEN" -a "$RT_APP" --args -u -m tango.menubar
    for i in $(seq 1 15); do
      sleep 1
      [ "$(cat "$STATUS_FILE" 2>/dev/null)" = "DONE" ] && exit 0
    done
    status "Waiting for macOS permission to open Tango's files. Click Allow if it asks…"
  done
  status "CLOSE"
  /usr/bin/osascript -e 'display dialog "Tango did not start. If macOS asked for permission to access files, choose Allow and open Tango again. Details are in the logs folder inside project_tango." with title "Tango" buttons {"OK"} default button 1' >/dev/null 2>&1
  exit 1
fi

# Fallback: run on the plain venv Python (works, but macOS may keep the microphone silent).
status "Starting Tango (basic mode)…"
echo "runtime build failed; starting without it (microphone may stay silent)" >>"$LOGDIR/launch.log"
export TANGO_STATUS_FILE="$STATUS_FILE"
exec "$VENV/bin/python" -u -m tango.menubar >>"$LOGDIR/Tango.log" 2>&1

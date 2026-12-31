#!/bin/bash
# (Re)builds Tango.app next to this script. The app needs no Terminal afterwards: double-click it and it sets itself up.
# Tango.app is a thin launcher; keep it in this folder (it finds bootstrap.sh and .venv beside itself).
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$HERE/Tango.app"

mkdir -p "$APP/Contents/MacOS"

cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Tango</string>
  <key>CFBundleDisplayName</key><string>Tango</string>
  <key>CFBundleIdentifier</key><string>local.tango.assistant</string>
  <key>CFBundleExecutable</key><string>Tango</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>NSMicrophoneUsageDescription</key><string>Tango listens for your voice commands.</string>
  <key>NSAppleEventsUsageDescription</key><string>Tango controls apps on your behalf.</string>
</dict></plist>
PLIST

# Shows the "Starting Tango" window immediately, then hands over to bootstrap.sh (first-run setup, then the
# menu-bar app). Everything is logged in the logs/ folder next to this app.
cat > "$APP/Contents/MacOS/Tango" <<'LAUNCH'
#!/bin/zsh
APP="$(cd "$(dirname "$0")/../.." && pwd)"
HERE="$(dirname "$APP")"
export TANGO_APP="$APP"
# First launch: macOS asks "Tango would like to access files in your Desktop folder". Until you click Allow,
# reading bootstrap.sh fails, so wait here (up to 2 minutes) instead of dying.
for i in {1..120}; do
  /bin/cat "$HERE/bootstrap.sh" >/dev/null 2>&1 && break
  [ $i -eq 120 ] && { /usr/bin/osascript -e 'display dialog "Tango needs permission to use the folder it is in (macOS asks the first time). Open Tango again and click Allow, or move the project_tango folder to Documents." with title "Tango" buttons {"OK"} default button 1'; exit 1; }
  sleep 1
done
LOGDIR="$HERE/logs"
mkdir -p "$LOGDIR"
exec >>"$LOGDIR/launch.log" 2>&1
echo "=== $(date) opened $APP ==="
echo "Starting Tango…" > "$LOGDIR/status"
/usr/bin/osascript -l JavaScript "$HERE/splash.js" "$LOGDIR/status" >>"$LOGDIR/splash.log" 2>&1 &
exec /bin/bash "$HERE/bootstrap.sh"
LAUNCH
chmod +x "$APP/Contents/MacOS/Tango" "$HERE/bootstrap.sh" "$HERE/splash.js"

xattr -cr "$APP" 2>/dev/null || true
codesign --force --deep --sign - "$APP" 2>/dev/null || true   # ad-hoc signature (macOS only; harmless to skip)
# ---- Stop Tango.app: double-click to stop Tango and its voice, no matter what state it is in ----
STOP="$HERE/Stop Tango.app"
mkdir -p "$STOP/Contents/MacOS"
cat > "$STOP/Contents/Info.plist" <<'PLIST2'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Stop Tango</string>
  <key>CFBundleIdentifier</key><string>local.tango.stop</string>
  <key>CFBundleExecutable</key><string>StopTango</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>LSUIElement</key><true/>
</dict></plist>
PLIST2
cat > "$STOP/Contents/MacOS/StopTango" <<'STOPSH'
#!/bin/bash
HERE_APP="$(cd "$(dirname "$0")/../../.." && pwd)"
mkdir -p "$HERE_APP/logs" && touch "$HERE_APP/logs/STOP"
/usr/bin/pkill -x say
/usr/bin/pkill -f "tango.menubar"
/usr/bin/pkill -f "tango --wake"
/usr/bin/pkill -f "TangoRuntime.app"
/usr/bin/osascript -e 'display notification "Tango and its voice have been stopped." with title "Stop Tango"' >/dev/null 2>&1
exit 0
STOPSH
chmod +x "$STOP/Contents/MacOS/StopTango"
xattr -cr "$STOP" 2>/dev/null || true
codesign --force --deep --sign - "$STOP" 2>/dev/null || true
echo "Built $APP and $STOP"

"""A small always-visible Tango window (status + buttons), so Tango never depends on the menu-bar icon.

Built with PyObjC (already installed as a dependency of rumps). Every call is guarded: if the window can't be
built, Tango still works from the menu bar, and the reason goes to the log.
"""
from __future__ import annotations

import traceback

try:
    import objc
    from AppKit import (NSBackingStoreBuffered, NSButton, NSColor, NSFont, NSMakeRect, NSObject, NSProgressIndicator,
                        NSTextField, NSWindow)
    _OK = True
except Exception:  # noqa: BLE001  (not on a Mac, or PyObjC missing)
    _OK = False

# NSWindowStyleMask values (stable numbers): titled=1, miniaturizable=4
_TITLED, _MINIATURIZABLE = 1, 4
# NSBezelStyleRounded = 1; NSButtonTypeSwitch = 3; NSProgressIndicatorStyleBar = 0


def _guard(what, fn):
    try:
        return fn()
    except Exception:  # noqa: BLE001
        print(f"[window] {what} failed:\n{traceback.format_exc()}", flush=True)
        return None


if _OK:
    class _Target(NSObject):
        def initWithActions_(self, actions):
            self = objc.super(_Target, self).init()
            if self is None:
                return None
            self.actions = actions
            return self

        def act_(self, sender):
            fn = self.actions.get(sender.tag())
            if fn:
                _guard("button action", fn)


class TangoWindow:
    """actions: {"toggle", "key", "agentdesk", "login", "log", "quit"} -> callables."""

    def __init__(self, actions: dict):
        self.ok = False
        if not _OK:
            return
        try:
            self._build(actions)
            self.ok = True
        except Exception:  # noqa: BLE001
            print(f"[window] could not build:\n{traceback.format_exc()}", flush=True)

    def _label(self, text, rect, size=13, bold=False, secondary=False):
        f = NSTextField.labelWithString_(text)
        f.setFrame_(rect)
        _guard("font", lambda: f.setFont_(NSFont.boldSystemFontOfSize_(size) if bold else NSFont.systemFontOfSize_(size)))
        if secondary:
            _guard("color", lambda: f.setTextColor_(NSColor.secondaryLabelColor()))
        return f

    def _button(self, title, rect, tag, switch=False):
        b = NSButton.alloc().initWithFrame_(rect)
        b.setTitle_(title)
        b.setTag_(tag)
        if switch:
            b.setButtonType_(3)
        else:
            b.setBezelStyle_(1)
        b.setTarget_(self._target)
        b.setAction_("act:")
        self.content.addSubview_(b)
        return b

    def _build(self, actions):
        keys = ["toggle", "key", "agentdesk", "login", "stop", "quit", "mic"]
        self._target = _Target.alloc().initWithActions_({i: actions[k] for i, k in enumerate(keys) if k in actions})
        W, H = 440, 372
        self.win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(300, 360, W, H), _TITLED | _MINIATURIZABLE, NSBackingStoreBuffered, False)
        self.win.setTitle_("Tango")
        self.win.setReleasedWhenClosed_(False)
        self.content = self.win.contentView()

        self.title = self._label("Tango", NSMakeRect(20, 328, 400, 28), size=20, bold=True)
        self.state = self._label("Starting…", NSMakeRect(20, 298, 400, 22), size=14)
        self.detail = self._label("", NSMakeRect(20, 276, 400, 18), size=11, secondary=True)
        self.bar = NSProgressIndicator.alloc().initWithFrame_(NSMakeRect(20, 256, 400, 14))
        _guard("bar", lambda: (self.bar.setStyle_(0), self.bar.setIndeterminate_(True), self.bar.startAnimation_(None)))

        self.mic_label = self._label("Microphone", NSMakeRect(20, 226, 90, 18), size=12, secondary=True)
        self.meter = NSProgressIndicator.alloc().initWithFrame_(NSMakeRect(110, 227, 310, 14))
        _guard("meter", lambda: (self.meter.setStyle_(0), self.meter.setIndeterminate_(False),
                                 self.meter.setMinValue_(0.0), self.meter.setMaxValue_(1.0), self.meter.setDoubleValue_(0.0)))
        self.heard = self._label("", NSMakeRect(20, 198, 400, 18), size=12)
        self.warning = self._label("", NSMakeRect(20, 150, 400, 44), size=12)
        _guard("warning color", lambda: self.warning.setTextColor_(NSColor.systemRedColor()))
        _guard("wrap", lambda: (self.warning.setLineBreakMode_(0), self.warning.setMaximumNumberOfLines_(3)))
        for v in (self.title, self.state, self.detail, self.bar, self.mic_label, self.meter, self.heard, self.warning):
            self.content.addSubview_(v)

        self.b_toggle = self._button("Stop listening", NSMakeRect(20, 108, 195, 30), 0)
        self._button("Set API key…", NSMakeRect(225, 108, 195, 30), 1)
        self._button("Connect to AgentDesk", NSMakeRect(20, 72, 195, 30), 2)
        self._button("Allow microphone…", NSMakeRect(225, 72, 195, 30), 6)
        self.b_login = self._button("Start at login", NSMakeRect(20, 36, 150, 24), 3, switch=True)
        self._button("Stop talking", NSMakeRect(180, 32, 110, 28), 4)
        self._button("Quit Tango", NSMakeRect(310, 32, 110, 28), 5)

    # -- public --------------------------------------------------------
    def show(self) -> None:
        if not self.ok:
            return
        _guard("show", lambda: (self.win.makeKeyAndOrderFront_(None)))

    def update(self, state: str, detail: str = "", busy: bool = False, toggle_title: str = "Stop listening",
               login_on: bool = False) -> None:
        if not self.ok:
            return

        def go():
            self.state.setStringValue_(state)
            self.detail.setStringValue_(detail)
            self.b_toggle.setTitle_(toggle_title)
            self.b_login.setState_(1 if login_on else 0)
            if busy:
                self.bar.setHidden_(False)
                self.bar.startAnimation_(None)
            else:
                self.bar.stopAnimation_(None)
                self.bar.setHidden_(True)
        _guard("update", go)

    def update_live(self, level: float, heard: str, warning: str = "") -> None:
        """Mic level meter (0..1), the last thing Tango heard, and a red warning line."""
        if not self.ok:
            return

        def go():
            self.meter.setDoubleValue_(max(0.0, min(1.0, level)))
            self.heard.setStringValue_(heard)
            self.warning.setStringValue_(warning)
        _guard("update_live", go)

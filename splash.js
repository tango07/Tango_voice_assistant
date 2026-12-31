// "Starting Tango" window with a moving progress bar. Run by Tango.app:  osascript -l JavaScript splash.js <status-file>
// It shows whatever line is in the status file, and closes when the file says DONE or CLOSE
// (written by bootstrap.sh and by the menu-bar app once it is up), or after 25 minutes.
// Every cosmetic call is guarded so one unsupported method can never stop the window from appearing.
ObjC.import('Cocoa');

function tryDo(name, fn) {
  try { return fn(); } catch (e) { console.log('splash: ' + name + ' failed: ' + e); return null; }
}

function run(argv) {
  const statusPath = argv[0];
  const app = $.NSApplication.sharedApplication;
  tryDo('policy', () => app.setActivationPolicy($.NSApplicationActivationPolicyAccessory));

  const W = 440, H = 118;
  const win = $.NSWindow.alloc.initWithContentRectStyleMaskBackingDefer(
    $.NSMakeRect(0, 0, W, H), $.NSWindowStyleMaskTitled, $.NSBackingStoreBuffered, false);
  tryDo('title', () => win.setTitle($('Tango')));
  tryDo('level', () => win.setLevel($.NSFloatingWindowLevel));
  tryDo('position', () => {
    const f = $.NSScreen.mainScreen.frame;
    win.setFrameOrigin($.NSMakePoint(f.origin.x + (f.size.width - W) / 2, f.origin.y + (f.size.height - H) / 2 + 80));
  });

  const label = $.NSTextField.labelWithString($('Starting Tango…'));
  label.setFrame($.NSMakeRect(20, 62, 400, 34));
  tryDo('font', () => label.setFont($.NSFont.systemFontOfSize(14)));
  const hint = $.NSTextField.labelWithString($('The first start takes a few minutes. This window closes by itself.'));
  hint.setFrame($.NSMakeRect(20, 14, 400, 18));
  tryDo('hint style', () => { hint.setFont($.NSFont.systemFontOfSize(11)); hint.setTextColor($.NSColor.secondaryLabelColor); });
  const bar = $.NSProgressIndicator.alloc.initWithFrame($.NSMakeRect(20, 42, 400, 14));
  tryDo('bar style', () => { bar.setStyle($.NSProgressIndicatorStyleBar); bar.setIndeterminate(true); });
  tryDo('bar threaded', () => bar.setUsesThreadedAnimation(true));

  win.contentView.addSubview(label);
  win.contentView.addSubview(hint);
  win.contentView.addSubview(bar);
  tryDo('animate', () => bar.startAnimation(null));
  win.makeKeyAndOrderFront(null);
  tryDo('activate', () => app.activateIgnoringOtherApps(true));
  console.log('splash: window shown');

  const readStatus = () => {
    try {
      const s = $.NSString.stringWithContentsOfFileEncodingError($(statusPath), $.NSUTF8StringEncoding, null);
      const v = ObjC.unwrap(s);
      return v ? String(v).trim() : '';
    } catch (e) { return ''; }
  };

  let last = '';
  const started = Date.now();
  while (Date.now() - started < 25 * 60 * 1000) {
    $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.25));
    const s = readStatus();
    if (s === last) continue;
    last = s;
    if (s.indexOf('DONE') === 0 || s.indexOf('CLOSE') === 0) break;
    if (s) tryDo('label', () => label.setStringValue($(s)));
  }
  tryDo('close', () => win.orderOut(null));
  tryDo('close2', () => win.close());
}

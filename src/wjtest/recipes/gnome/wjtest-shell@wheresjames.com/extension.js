// wjtest: what the checks need from GNOME Shell on Wayland, where no outside tool may
// list windows, take screenshots or send input. Exported on the session bus as
// org.wjtest.Shell; used by wjtest's agent (agent/drivers/gnome.py). Test machines only.

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const NAME = 'org.wjtest.Shell';
const PATH = '/org/wjtest/Shell';
const XML = `<node><interface name="${NAME}">
  <method name="Windows"><arg type="s" direction="out"/></method>
  <method name="Active"><arg type="s" direction="out"/></method>
  <method name="Activate"><arg type="s" direction="in"/></method>
  <method name="SetFullscreen"><arg type="s" direction="in"/><arg type="b" direction="in"/></method>
  <method name="SetMaximized"><arg type="s" direction="in"/><arg type="b" direction="in"/></method>
  <method name="Resize"><arg type="s" direction="in"/><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="Move"><arg type="s" direction="in"/><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="Pointer"><arg type="i" direction="out"/><arg type="i" direction="out"/></method>
  <method name="PointerMove"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
  <method name="Button"><arg type="b" direction="in"/></method>
  <method name="PressButton"><arg type="u" direction="in"/><arg type="b" direction="in"/></method>
  <method name="Screenshot"><arg type="i" direction="in"/><arg type="i" direction="in"/>
    <arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="s" direction="in"/>
    <arg type="b" direction="out"/></method>
  <method name="ClipboardSet"><arg type="s" direction="in"/><arg type="b" direction="out"/></method>
  <method name="ClipboardGet"><arg type="s" direction="in"/><arg type="b" direction="out"/></method>
  <method name="Env"><arg type="s" direction="out"/></method>
  <method name="Actors"><arg type="s" direction="out"/></method>
</interface></node>`;

const NORMAL_TYPES = [Meta.WindowType.NORMAL, Meta.WindowType.DIALOG, Meta.WindowType.MODAL_DIALOG];

function rect(r) {
    return {x: r.x, y: r.y, w: r.width, h: r.height};
}

function info(w) {
    if (!w)
        return null;
    const frame = w.get_frame_rect();
    return {
        id: String(w.get_id()), caption: w.get_title() ?? '', app: w.get_wm_class() ?? '',
        frame: rect(frame), client: rect(w.frame_rect_to_client_rect(frame)),
        fullScreen: w.is_fullscreen(), minimized: w.minimized,
        normal: NORMAL_TYPES.includes(w.get_window_type()),
        maximized: maximized(w),
        // An X11 client's window ("0x1a00003 (xterm)"): its size hints are X's to tell.
        x11: w.get_client_type() === Meta.WindowClientType.X11 ? (w.get_description() ?? '') : '',
    };
}

// Maximized both ways: Mutter 49's is_maximized(), else the two properties before it.
function maximized(w) {
    if (typeof w.is_maximized === 'function')
        return w.is_maximized();
    return Boolean(w.maximized_horizontally && w.maximized_vertically);
}

function windows() {
    return global.display.list_all_windows();
}

function byId(id) {
    return windows().find(w => String(w.get_id()) === id) ?? null;
}

class Service {
    constructor() {
        // Clutter's backend: from the stage's context (Mutter 47+), or the old global getter.
        const backend = global.stage.context?.get_backend?.() ?? Clutter.get_default_backend();
        const seat = backend.get_default_seat();
        this._pointer = seat.create_virtual_device(Clutter.InputDeviceType.POINTER_DEVICE);
    }

    Windows() {
        return JSON.stringify(windows().map(info));
    }

    Active() {
        return JSON.stringify(info(global.display.focus_window));
    }

    Activate(id) {
        byId(id)?.activate(global.get_current_time());
    }

    SetFullscreen(id, on) {
        const w = byId(id);
        if (w && on)
            w.make_fullscreen();
        else if (w)
            w.unmake_fullscreen();
    }

    SetMaximized(id, on) {
        const w = byId(id);
        if (!w)
            return;
        // Mutter up to 48 takes which ways (MaximizeFlags); 49 dropped the flags.
        const both = Meta.MaximizeFlags?.BOTH;
        if (on)
            both === undefined ? w.maximize() : w.maximize(both);
        else
            both === undefined ? w.unmaximize() : w.unmaximize(both);
    }

    Resize(id, width, height) {
        const w = byId(id);
        if (w) {
            const f = w.get_frame_rect();
            w.move_resize_frame(true, f.x, f.y, width, height);
        }
    }

    Move(id, x, y) {
        byId(id)?.move_frame(true, x, y);
    }

    Pointer() {
        const [x, y] = global.get_pointer();
        return [x, y];
    }

    PointerMove(x, y) {
        this._pointer.notify_absolute_motion(GLib.get_monotonic_time(), x, y);
    }

    Button(pressed) {
        this.PressButton(Clutter.BUTTON_PRIMARY, pressed);
    }

    // Any button: Clutter's 1 primary (left), 2 middle, 3 secondary (right).
    PressButton(button, pressed) {
        this._pointer.notify_button(GLib.get_monotonic_time(), button,
            pressed ? Clutter.ButtonState.PRESSED : Clutter.ButtonState.RELEASED);
    }

    ScreenshotAsync([x, y, w, h, path], invocation) {
        try {
            // Clip to the stage (a size of 0 or less: all of it).
            const [sw, sh] = global.stage.get_size();
            if (w <= 0 || h <= 0)
                [x, y, w, h] = [0, 0, sw, sh];
            w = Math.min(w, sw - x);
            h = Math.min(h, sh - y);
            const stream = Gio.File.new_for_path(path).replace(null, false, Gio.FileCreateFlags.NONE, null);
            const shooter = new Shell.Screenshot();
            shooter.screenshot_area(x, y, w, h, stream, (obj, res) => {
                let ok = false;
                try {
                    [ok] = obj.screenshot_area_finish(res);
                } catch (e) {
                    logError(e, 'wjtest: screenshot');
                }
                stream.close(null);
                invocation.return_value(new GLib.Variant('(b)', [ok]));
            });
        } catch (e) {
            invocation.return_gerror(e);
        }
    }

    // The clipboard's text, from and into a file of the caller's (screen/clipboard.py): a
    // command line is too short for it, and others can read one.
    ClipboardSet(path) {
        const [ok, bytes] = GLib.file_get_contents(path);
        if (ok)
            St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, new TextDecoder().decode(bytes));
        return ok;
    }

    ClipboardGetAsync([path], invocation) {
        St.Clipboard.get_default().get_text(St.ClipboardType.CLIPBOARD, (_clipboard, text) => {
            // No text: the caller's file stays empty (GIO takes no empty contents from GJS).
            let ok = !text;
            try {
                if (text)
                    [ok] = Gio.File.new_for_path(path).replace_contents(new TextEncoder().encode(text), null, false,
                        Gio.FileCreateFlags.PRIVATE, null);
            } catch (e) {
                logError(e, 'wjtest: clipboard');
            }
            invocation.return_value(new GLib.Variant('(b)', [ok]));
        });
    }

    /** The window group's children (diagnostics: where things are in the stacking). */
    Actors() {
        return JSON.stringify(global.window_group.get_children().map(a => ({
            type: a.constructor.name, name: a.get_name(), visible: a.visible, mapped: a.mapped,
            x: a.x, y: a.y, w: a.width, h: a.height, opacity: a.opacity,
            content: a.get_content()?.constructor.name ?? null,
            window: a.meta_window?.get_title?.() ?? null,
        })));
    }

    Env() {
        const env = {};
        for (const k of ['DISPLAY', 'XAUTHORITY', 'WAYLAND_DISPLAY'])
            env[k] = GLib.getenv(k);
        return JSON.stringify(env);
    }
}

export default class WjtestExtension extends Extension {
    enable() {
        this._service = new Service();
        this._exported = Gio.DBusExportedObject.wrapJSObject(XML, this._service);
        this._exported.export(Gio.DBus.session, PATH);
        this._owner = Gio.bus_own_name(Gio.BusType.SESSION, NAME, Gio.BusNameOwnerFlags.NONE, null, null, null);
        // GNOME starts in the Overview, where windows are shown as clones (and windows
        // in the window group are hidden): go to the desktop, as a user would.
        if (Main.layoutManager._startingUp)
            this._startup = Main.layoutManager.connect('startup-complete', () => Main.overview.hide());
        else
            Main.overview.hide();
    }

    disable() {
        if (this._startup)
            Main.layoutManager.disconnect(this._startup);
        Gio.bus_unown_name(this._owner);
        this._exported.unexport();
        this._service = null;
    }
}

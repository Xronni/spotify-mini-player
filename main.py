#!/usr/bin/env python3
import sys
import os
import json
import time
import ctypes
import subprocess
import threading
from datetime import timedelta

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('GdkX11', '4.0')
gi.require_version('GdkPixbuf', '2.0')

from gi.repository import Gtk, Adw, Gdk, GdkX11, GdkPixbuf, GLib, Pango, Gio

from mpris_manager import MPRISManager
from visualizer import VisualizerWidget
from transitions import GlassArtwork, PlayerTransitions
from queue_manager import QueueManager, is_valid_name, is_local_key
import i18n
from i18n import t
import themes

ICON_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "icons")
APP_LOGO_PATH = os.path.join(os.path.dirname(ICON_DIR), "icon.png")
CONFIG_DIR = os.path.expanduser("~/.config/spotify-mini-player")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")

APP_VERSION = "1.3.1"
GITHUB_REPO_URL = "https://github.com/Xronni/spotify-mini-player"

DEBUG_LOG_PATH = os.path.expanduser("~/.cache/spotify-mini-player/debug.log")

def dlog(msg):
    """Diagnostic log (queue navigation, window show/hide decisions). Rotates at 1 MB."""
    try:
        os.makedirs(os.path.dirname(DEBUG_LOG_PATH), exist_ok=True)
        if os.path.exists(DEBUG_LOG_PATH) and os.path.getsize(DEBUG_LOG_PATH) > 1_000_000:
            os.replace(DEBUG_LOG_PATH, DEBUG_LOG_PATH + ".1")
        now = time.time()
        with open(DEBUG_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S', time.localtime(now))}.{int(now * 1000) % 1000:03d} {msg}\n")
    except Exception:
        pass

def open_github_repo(widget=None):
    try:
        Gio.AppInfo.launch_default_for_uri(GITHUB_REPO_URL, None)
    except Exception:
        try:
            subprocess.Popen(["xdg-open", GITHUB_REPO_URL])
        except Exception as e:
            print(f"Failed to open repo URL: {e}")

def format_time(seconds):
    if seconds < 0:
        seconds = 0
    td = timedelta(seconds=int(seconds))
    total_secs = int(td.total_seconds())
    mins = total_secs // 60
    secs = total_secs % 60
    return f"{mins:02d}:{secs:02d}"

def is_single_track(title, album):
    if not title or not album:
        return False
    t_clean = title.strip().casefold()
    a_clean = album.strip().casefold()
    return (a_clean == t_clean) or (a_clean in (f"{t_clean} - single", f"{t_clean} (single)"))

def format_artist_and_album(artist, album, title=""):
    artist = (artist or "").strip()
    if artist.casefold() == "spotify":
        artist = ""
    album = (album or "").strip()
    title = (title or "").strip()

    if is_single_track(title, album):
        single_str = t("single")
        return f"{artist} • {single_str}" if artist else single_str

    if artist and album:
        return f"{artist} • {album}"
    return artist or album or ""

def get_active_window():
    try:
        x11 = ctypes.CDLL('libX11.so.6')
        disp = x11.XOpenDisplay(None)
        if not disp:
            return 0
        root = x11.XDefaultRootWindow(disp)
        atom_active = x11.XInternAtom(disp, b'_NET_ACTIVE_WINDOW', False)
        actual_type, actual_format, nitems, bytes_after = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong()
        prop = ctypes.c_void_p()
        res = x11.XGetWindowProperty(disp, root, atom_active, 0, 1, False, 33, ctypes.byref(actual_type), ctypes.byref(actual_format), ctypes.byref(nitems), ctypes.byref(bytes_after), ctypes.byref(prop))
        win = (ctypes.c_ulong * 1).from_address(prop.value)[0] if (res == 0 and prop.value) else 0
        if prop.value:
            x11.XFree(prop)
        x11.XCloseDisplay(disp)
        return win
    except Exception:
        return 0

def find_spotify_window():
    try:
        x11 = ctypes.CDLL('libX11.so.6')
        disp = x11.XOpenDisplay(None)
        if not disp:
            return 0
        root = x11.XDefaultRootWindow(disp)
        atom_client_list = x11.XInternAtom(disp, b'_NET_CLIENT_LIST', False)
        atom_wm_class = x11.XInternAtom(disp, b'WM_CLASS', False)
        actual_type, actual_format, nitems, bytes_after = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong()
        prop = ctypes.c_void_p()
        res = x11.XGetWindowProperty(disp, root, atom_client_list, 0, 1024, False, 33, ctypes.byref(actual_type), ctypes.byref(actual_format), ctypes.byref(nitems), ctypes.byref(bytes_after), ctypes.byref(prop))
        found_win = 0
        if res == 0 and prop.value:
            wins = (ctypes.c_ulong * nitems.value).from_address(prop.value)
            for w in wins:
                class_prop = ctypes.c_void_p()
                s = x11.XGetWindowProperty(disp, w, atom_wm_class, 0, 1024, False, 0, ctypes.byref(actual_type), ctypes.byref(actual_format), ctypes.byref(nitems), ctypes.byref(bytes_after), ctypes.byref(class_prop))
                if s == 0 and class_prop.value:
                    val = ctypes.string_at(class_prop.value).decode('utf-8', errors='ignore')
                    x11.XFree(class_prop)
                    if 'spotify' in val.lower() and 'mini' not in val.lower():
                        found_win = w
                        break
            x11.XFree(prop)
        x11.XCloseDisplay(disp)
        return found_win
    except Exception:
        return 0

def is_window_minimized(w):
    if not w:
        return False
    try:
        x11 = ctypes.CDLL('libX11.so.6')
        disp = x11.XOpenDisplay(None)
        if not disp:
            return False
        atom_wm_state = x11.XInternAtom(disp, b'_NET_WM_STATE', False)
        atom_hidden = x11.XInternAtom(disp, b'_NET_WM_STATE_HIDDEN', False)
        actual_type, actual_format, nitems, bytes_after = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong()
        prop = ctypes.c_void_p()
        res = x11.XGetWindowProperty(disp, w, atom_wm_state, 0, 1024, False, 4, ctypes.byref(actual_type), ctypes.byref(actual_format), ctypes.byref(nitems), ctypes.byref(bytes_after), ctypes.byref(prop))
        is_min = False
        if res == 0 and prop.value:
            states = (ctypes.c_ulong * nitems.value).from_address(prop.value)
            is_min = (atom_hidden in states)
            x11.XFree(prop)
        x11.XCloseDisplay(disp)
        return is_min
    except Exception:
        return False

def activate_window(w):
    if not w:
        return
    try:
        x11 = ctypes.CDLL('libX11.so.6')
        disp = x11.XOpenDisplay(None)
        if not disp:
            return
        root = x11.XDefaultRootWindow(disp)
        class XClientMessageEvent(ctypes.Structure):
            _fields_ = [
                ('type', ctypes.c_int), ('serial', ctypes.c_ulong), ('send_event', ctypes.c_int),
                ('display', ctypes.c_void_p), ('window', ctypes.c_ulong), ('message_type', ctypes.c_ulong),
                ('format', ctypes.c_int), ('data', ctypes.c_long * 5)
            ]
        atom_active = x11.XInternAtom(disp, b'_NET_ACTIVE_WINDOW', False)
        event = XClientMessageEvent(33, 0, 1, disp, w, atom_active, 32, (ctypes.c_long * 5)(2, 0, 0, 0, 0))
        mask = (1 << 19) | (1 << 20)
        x11.XSendEvent(disp, root, False, mask, ctypes.byref(event))
        x11.XFlush(disp)
        x11.XCloseDisplay(disp)
    except Exception:
        pass

def is_spotify_active():
    """Checks if Spotify is currently the focused/active window on X11."""
    try:
        active = get_active_window()
        if not active:
            return False
        sp = find_spotify_window()
        if sp != 0 and active == sp:
            return True
        x11 = ctypes.CDLL('libX11.so.6')
        disp = x11.XOpenDisplay(None)
        if not disp:
            return False
        atom_wm_class = x11.XInternAtom(disp, b'WM_CLASS', False)
        curr = active
        is_sp = False
        for _ in range(5):
            actual_type, actual_format, nitems, bytes_after = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong()
            class_prop = ctypes.c_void_p()
            s = x11.XGetWindowProperty(disp, curr, atom_wm_class, 0, 1024, False, 0, ctypes.byref(actual_type), ctypes.byref(actual_format), ctypes.byref(nitems), ctypes.byref(bytes_after), ctypes.byref(class_prop))
            if s == 0 and class_prop.value:
                val = ctypes.string_at(class_prop.value).decode('utf-8', errors='ignore')
                x11.XFree(class_prop)
                if 'spotify' in val.lower() and 'mini' not in val.lower():
                    is_sp = True
                    break
            root_ret, parent_ret, children_ret, nchildren = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_void_p(), ctypes.c_uint()
            q = x11.XQueryTree(disp, curr, ctypes.byref(root_ret), ctypes.byref(parent_ret), ctypes.byref(children_ret), ctypes.byref(nchildren))
            if children_ret.value:
                x11.XFree(children_ret)
            if q == 0 or parent_ret.value == 0 or parent_ret.value == root_ret.value:
                break
            curr = parent_ret.value
        x11.XCloseDisplay(disp)
        return is_sp
    except Exception:
        return False

def _typed_x11():
    """libX11 handle with explicit prototypes (64-bit safe pointers / window ids)."""
    x11 = ctypes.CDLL('libX11.so.6')
    c_ulong_p, c_int_p, c_uint_p = ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_uint)
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x11.XDefaultRootWindow.restype = ctypes.c_ulong
    x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x11.XInternAtom.restype = ctypes.c_ulong
    x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    x11.XFree.argtypes = [ctypes.c_void_p]
    x11.XGetWindowProperty.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long, ctypes.c_long,
                                       ctypes.c_int, ctypes.c_ulong, c_ulong_p, c_int_p, c_ulong_p, c_ulong_p,
                                       ctypes.POINTER(ctypes.c_void_p)]
    x11.XGetGeometry.argtypes = [ctypes.c_void_p, ctypes.c_ulong, c_ulong_p, c_int_p, c_int_p,
                                 c_uint_p, c_uint_p, c_uint_p, c_uint_p]
    x11.XTranslateCoordinates.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                                          c_int_p, c_int_p, c_ulong_p]
    return x11

def _x11_prop_longs(x11, disp, win, name):
    atom = x11.XInternAtom(disp, name, False)
    a_type, a_fmt, nitems, after = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_ulong(), ctypes.c_ulong()
    prop = ctypes.c_void_p()
    res = x11.XGetWindowProperty(disp, win, atom, 0, 4096, False, 0, ctypes.byref(a_type), ctypes.byref(a_fmt),
                                 ctypes.byref(nitems), ctypes.byref(after), ctypes.byref(prop))
    vals = []
    if res == 0 and prop.value:
        if a_fmt.value == 32 and nitems.value:
            vals = list((ctypes.c_ulong * nitems.value).from_address(prop.value))
        x11.XFree(prop)
    return vals

def _x11_window_rect(x11, disp, root, win):
    r_root, gx, gy = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_int()
    w, h, border, depth = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
    if not x11.XGetGeometry(disp, win, ctypes.byref(r_root), ctypes.byref(gx), ctypes.byref(gy),
                            ctypes.byref(w), ctypes.byref(h), ctypes.byref(border), ctypes.byref(depth)):
        return None
    rx, ry, child = ctypes.c_int(), ctypes.c_int(), ctypes.c_ulong()
    if not x11.XTranslateCoordinates(disp, win, root, 0, 0, ctypes.byref(rx), ctypes.byref(ry), ctypes.byref(child)):
        return None
    return (rx.value, ry.value, w.value, h.value)

def spotify_visible_fraction(exclude_xid=0):
    """Share (0..1) of the Spotify window that is actually visible: not minimized, on the current
    desktop and not covered by other windows stacked above it (the mini player itself is ignored).
    A restored Spotify window buried under other windows counts as hidden."""
    sp = find_spotify_window()
    if not sp or is_window_minimized(sp):
        return 0.0
    try:
        x11 = _typed_x11()
        disp = x11.XOpenDisplay(None)
        if not disp:
            return 0.0
        try:
            root = x11.XDefaultRootWindow(disp)
            cur = _x11_prop_longs(x11, disp, root, b"_NET_CURRENT_DESKTOP")
            cur_desk = cur[0] if cur else 0

            def on_current_desktop(w):
                d = _x11_prop_longs(x11, disp, w, b"_NET_WM_DESKTOP")
                return not d or d[0] in (cur_desk, 0xFFFFFFFF)

            if not on_current_desktop(sp):
                return 0.0
            sp_rect = _x11_window_rect(x11, disp, root, sp)
            if not sp_rect or sp_rect[2] < 2 or sp_rect[3] < 2:
                return 0.0

            stacking = _x11_prop_longs(x11, disp, root, b"_NET_CLIENT_LIST_STACKING")  # bottom -> top
            above = stacking[stacking.index(sp) + 1:] if sp in stacking else []
            atom_hidden = x11.XInternAtom(disp, b"_NET_WM_STATE_HIDDEN", False)
            covers = []
            for w in above:
                if w == exclude_xid:
                    continue
                if atom_hidden in _x11_prop_longs(x11, disp, w, b"_NET_WM_STATE"):
                    continue
                if not on_current_desktop(w):
                    continue
                r = _x11_window_rect(x11, disp, root, w)
                if r and r[2] > 0 and r[3] > 0:
                    covers.append(r)
        finally:
            x11.XCloseDisplay(disp)

        sx, sy, sw, sh = sp_rect
        n = 24
        visible = 0
        for i in range(n):
            px = sx + (i + 0.5) * sw / n
            for j in range(n):
                py = sy + (j + 0.5) * sh / n
                if not any(cx <= px < cx + cw and cy <= py < cy + ch for cx, cy, cw, ch in covers):
                    visible += 1
        return visible / float(n * n)
    except Exception:
        return 0.0

def get_window_pos(xid):
    """Gets absolute root screen coordinates of window."""
    try:
        x11 = ctypes.CDLL('libX11.so.6')
        x11.XOpenDisplay.restype = ctypes.c_void_p
        disp = x11.XOpenDisplay(None)
        if not disp:
            return None
        root = x11.XDefaultRootWindow(disp)
        child = ctypes.c_ulong()
        x = ctypes.c_int()
        y = ctypes.c_int()
        res = x11.XTranslateCoordinates(disp, xid, root, 0, 0, ctypes.byref(x), ctypes.byref(y), ctypes.byref(child))
        x11.XCloseDisplay(disp)
        if res != 0:
            return (x.value, y.value)
    except Exception:
        pass
    return None

def move_window_to(xid, x, y):
    """Positions window at exact screen coordinates."""
    try:
        x11 = ctypes.CDLL('libX11.so.6')
        x11.XOpenDisplay.restype = ctypes.c_void_p
        disp = x11.XOpenDisplay(None)
        if not disp:
            return
        x11.XMoveWindow(disp, xid, int(x), int(y))
        x11.XFlush(disp)
        x11.XCloseDisplay(disp)
    except Exception as e:
        print(f"Error moving window: {e}")

def is_pointer_over_window(xid, width=None, height=None):
    """Checks if mouse cursor is physically inside the window bounding box."""
    if not xid:
        return False
    try:
        x11 = ctypes.CDLL('libX11.so.6')
        x11.XOpenDisplay.restype = ctypes.c_void_p
        disp = x11.XOpenDisplay(None)
        if not disp:
            return False
        root = x11.XDefaultRootWindow(disp)
        r_root, r_child = ctypes.c_ulong(), ctypes.c_ulong()
        rx, ry, wx, wy = ctypes.c_int(), ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
        mask = ctypes.c_uint()
        res = x11.XQueryPointer(disp, xid, ctypes.byref(r_root), ctypes.byref(r_child),
                                ctypes.byref(rx), ctypes.byref(ry),
                                ctypes.byref(wx), ctypes.byref(wy),
                                ctypes.byref(mask))
        if res == 0:
            x11.XCloseDisplay(disp)
            return False

        if width is not None and height is not None:
            w, h = width, height
        else:
            root_ret, x_ret, y_ret = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_int()
            w_ret, h_ret = ctypes.c_uint(), ctypes.c_uint()
            border_ret, depth_ret = ctypes.c_uint(), ctypes.c_uint()
            geom_res = x11.XGetGeometry(disp, xid, ctypes.byref(root_ret),
                                       ctypes.byref(x_ret), ctypes.byref(y_ret),
                                       ctypes.byref(w_ret), ctypes.byref(h_ret),
                                       ctypes.byref(border_ret), ctypes.byref(depth_ret))
            w = w_ret.value if geom_res != 0 else 380
            h = h_ret.value if geom_res != 0 else 450

        x11.XCloseDisplay(disp)
        return (0 <= wx.value < w) and (0 <= wy.value < h)
    except Exception:
        return False

def set_window_always_above(xid, enable=True):
    """Ensures window stays above all other windows using proper EWMH client messages."""
    try:
        x11 = ctypes.CDLL('libX11.so.6')
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XInternAtom.restype = ctypes.c_ulong
        disp = x11.XOpenDisplay(None)
        if not disp:
            return
        root = x11.XDefaultRootWindow(disp)

        atom_state = x11.XInternAtom(disp, b'_NET_WM_STATE', False)
        atom_above = x11.XInternAtom(disp, b'_NET_WM_STATE_ABOVE', False)
        atom_sticky = x11.XInternAtom(disp, b'_NET_WM_STATE_STICKY', False)
        atom_skip_tb = x11.XInternAtom(disp, b'_NET_WM_STATE_SKIP_TASKBAR', False)
        atom_skip_p = x11.XInternAtom(disp, b'_NET_WM_STATE_SKIP_PAGER', False)

        class XClientMessageEvent(ctypes.Structure):
            _fields_ = [
                ('type', ctypes.c_int), ('serial', ctypes.c_ulong), ('send_event', ctypes.c_int),
                ('display', ctypes.c_void_p), ('window', ctypes.c_ulong), ('message_type', ctypes.c_ulong),
                ('format', ctypes.c_int), ('data', ctypes.c_long * 5)
            ]

        action = 1 if enable else 0
        mask = 0x00180000

        e1 = XClientMessageEvent(33, 0, 1, disp, xid, atom_state, 32, (ctypes.c_long * 5)(action, atom_above, atom_sticky, 1, 0))
        x11.XSendEvent(disp, root, False, mask, ctypes.byref(e1))

        e2 = XClientMessageEvent(33, 0, 1, disp, xid, atom_state, 32, (ctypes.c_long * 5)(1, atom_skip_tb, atom_skip_p, 1, 0))
        x11.XSendEvent(disp, root, False, mask, ctypes.byref(e2))

        x11.XFlush(disp)
        x11.XCloseDisplay(disp)
    except Exception as e:
        print(f"Failed to set window always above: {e}")

def set_window_motif_hints(xid):
    """Sets Motif WM hints so window manager allows minimizing undecorated windows."""
    try:
        x11 = ctypes.CDLL('libX11.so.6')
        x11.XOpenDisplay.restype = ctypes.c_void_p
        disp = x11.XOpenDisplay(None)
        if not disp:
            return
        atom_motif = x11.XInternAtom(disp, b"_MOTIF_WM_HINTS", False)
        hints = (ctypes.c_ulong * 5)(3, 1, 0, 0, 0)
        x11.XChangeProperty(disp, xid, atom_motif, atom_motif, 32, 0, ctypes.byref(hints), 5)
        x11.XFlush(disp)
        x11.XCloseDisplay(disp)
    except Exception as e:
        print(f"Failed to set motif hints: {e}")


class _XRectangle(ctypes.Structure):
    _fields_ = [("x", ctypes.c_short), ("y", ctypes.c_short),
                ("width", ctypes.c_ushort), ("height", ctypes.c_ushort)]


def _set_x11_input_rect(surface, width, height):
    """Leave the transparent space below a closed drawer click-through."""
    # XShape works even on installations without PyGObject's cairo.Region bridge.
    try:
        x11 = _typed_x11()
        combine = ctypes.CDLL('libXext.so.6').XShapeCombineRectangles
    except (OSError, AttributeError):
        return False
    combine.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                        ctypes.c_int, ctypes.POINTER(_XRectangle), ctypes.c_int,
                        ctypes.c_int, ctypes.c_int]
    combine.restype = None
    display = surface.get_display()
    display.flush()
    connection = x11.XOpenDisplay(display.get_name().encode())
    if not connection:
        return False
    try:
        scale = surface.get_scale_factor()
        rect = _XRectangle(0, 0, width * scale, height * scale)
        # ShapeInput, ShapeSet, Unsorted. Do not change the backing pixmap.
        combine(connection, surface.get_xid(), 2, 0, 0, ctypes.byref(rect), 1, 0, 0)
        return True
    finally:
        x11.XCloseDisplay(connection)


class SpotifyMiniWindow(Gtk.Window):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.set_title("Spotify Mini")
        self.set_default_size(520, 185)
        self.set_resizable(False)
        self.set_decorated(False)
        self.set_focusable(False)
        self.add_css_class("mini-player-window")

        self.is_pinned = False
        self.is_hovered = False
        self.is_scrubbing = False
        self.is_queue_open = False
        self.duration_sec = 0
        self.last_track_id = ""

        # Precise anchor-based time progression
        self.anchor_pos = 0.0
        self.anchor_time = time.time()
        self.last_sync_pos = 0.0

        # Volume state
        self.current_volume = 0.7
        self.pre_mute_volume = 0.7

        # Window Position Persistence
        self.saved_x = None
        self.saved_y = None
        self.theme_name = themes.DEFAULT_THEME
        self._load_config()
        self.theme_mgr = themes.ThemeManager(self.theme_name)

        self.hide_timer_id = None
        self.fade_timer_id = None
        self.seek_timer_id = None
        self.vol_debounce_id = None
        self._queue_nav = None
        self._queue_nav_timer = None
        self._window_poll_pause_until = 0.0
        self._forced_show_until = 0.0
        self._skip_throttled_until = 0.0
        self._was_pinned_before_spotify = False

        # Queue Manager
        self.queue_mgr = QueueManager(on_queue_changed_cb=self._rebuild_queue_ui)

        # MPRIS Manager
        self.mpris = MPRISManager(
            on_update_cb=self._on_metadata_updated,
            on_status_cb=self._on_status_updated,
            on_avail_cb=self._on_availability_changed,
            on_media_key_cb=self._on_user_media_action,
            on_volume_cb=self._on_spotify_volume_changed,
            on_options_cb=self._on_mpris_options_changed,
            on_seeked_cb=self._on_mpris_seeked
        )

        self._build_ui()
        self._setup_events()
        self._setup_timers()

        # Initial sync
        self._apply_metadata(track_changed=True)
        self._sync_initial_volume()
        self._update_playback_options_ui()
        self._rebuild_queue_ui()

        # Show initially for 4.5s
        self.show_osd(duration_ms=4500, force=True)

    def _load_config(self):
        os.makedirs(CONFIG_DIR, exist_ok=True)
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, "r") as f:
                    data = json.load(f)
                    self.saved_x = data.get("x")
                    self.saved_y = data.get("y")
                    self.theme_name = themes.saved_theme(data.get("theme"))
                    self.is_pinned = False  # Reset pin state on restart as requested
            except Exception as e:
                print(f"Failed to load config: {e}")

    def _save_config(self):
        try:
            data = {
                "x": self.saved_x,
                "y": self.saved_y,
                "pinned": False,  # Always reset pin state across restarts
                "theme": self.theme_name
            }
            with open(CONFIG_FILE, "w") as f:
                json.dump(data, f)
        except Exception as e:
            print(f"Failed to save config: {e}")

    def _icon_name(self, name):
        # All styles share the same shapes; GTK recolours the symbolic icons.
        if self._icons.has_icon(f"smp-{name}"):
            return f"smp-{name}"
        if name == "external-link-symbolic" and not self._icons.has_icon(name):
            if self._icons.has_icon("adw-external-link-symbolic"):
                return "adw-external-link-symbolic"
            return "window-new-symbolic"
        return name

    def _set_button_icon(self, button, name):
        button.set_icon_name(self._icon_name(name))

    def _icon_button(self, name):
        button = Gtk.Button()
        self._set_button_icon(button, name)
        return button

    def _on_cover_changed(self, picture, _pspec):
        if self.motion.moving:
            self.motion.after_motion("art", lambda: self._on_cover_changed(picture, None))
            return
        self.glass_art.set_artwork(picture.get_paintable())

    def _build_version_button(self):
        button = Gtk.Button()
        button.add_css_class("version-link")
        button.set_cursor_from_name("pointer")
        description = f"GitHub: Xronni/spotify-mini-player (v{APP_VERSION})"
        button.set_tooltip_text(description)
        button.update_property([Gtk.AccessibleProperty.LABEL], [description])
        button.connect("clicked", open_github_repo)

        badge = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        # Official project link marks: https://brand.github.com/foundations/logo
        mark = Gtk.Image(pixel_size=16)
        badge.append(mark)
        badge.append(Gtk.Label(label=f"v{APP_VERSION}"))
        button.set_child(badge)
        self._github_marks.append(mark)
        return button

    def _build_ui(self):
        self._icons = Gtk.IconTheme.get_for_display(self.get_display())
        if ICON_DIR not in self._icons.get_search_path():
            self._icons.add_search_path(ICON_DIR)

        self.set_icon_name("spotify-mini-player")
        self._github_marks = []
        self.handle = Gtk.WindowHandle()
        self.set_child(self.handle)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.motion = PlayerTransitions(self.stack)
        live_layers = Gtk.Overlay(child=self.motion)
        self.handle.set_child(live_layers)

        # 1. Player Card (Vertical Box)
        self.player_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.player_card.add_css_class("mini-player-card")
        # Blur only the artwork, never text or controls. Clip it at the card's corners.
        # A compositor can keep the expanded allocation for one more paint
        # after collapse. Never stretch the card into that temporary space.
        surface = Gtk.Overlay(valign=Gtk.Align.START)
        surface.add_css_class("player-surface")
        surface.set_overflow(Gtk.Overflow.HIDDEN)
        # Only the card measures the window. The artwork extends beneath the
        # whole drawer, so opening it reveals more of the same image.
        self.glass_art = GlassArtwork(themes.TRANSITION_MS)
        surface.add_overlay(self.glass_art)
        surface.add_overlay(self.player_card)
        surface.set_measure_overlay(self.player_card, True)
        self.stack.add_named(surface, "player")

        # Top Bar: App Logo + Equalizer + Real Volume Slider on Left, Controls on Right
        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        top_bar.add_css_class("top-bar")
        top_bar.set_size_request(-1, 35)
        top_bar.set_valign(Gtk.Align.CENTER)

        # Left box: Logo + Soundwave visualizer + Real Spotify Volume
        left_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        left_box.set_valign(Gtk.Align.CENTER)
        left_box.add_css_class("audio-toolbar")

        logo_pic = Gtk.Image.new_from_file(APP_LOGO_PATH)
        logo_pic.add_css_class("app-logo")
        logo_pic.set_pixel_size(18)
        logo_pic.set_can_target(False)
        left_box.append(logo_pic)

        self.visualizer = VisualizerWidget(num_bars=5)
        left_box.append(self.visualizer.slot)
        live_layers.add_overlay(self.visualizer)

        # REAL Spotify Volume Control (Directly next to frequency visualizer!)
        vol_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        vol_box.add_css_class("vol-box")
        vol_box.set_valign(Gtk.Align.CENTER)

        self.vol_btn = self._icon_button("audio-volume-high-symbolic")
        self.vol_btn.add_css_class("vol-btn")
        self.vol_btn.set_tooltip_text(t("mute_unmute"))
        self.vol_btn.connect("clicked", self._toggle_mute)
        vol_box.append(self.vol_btn)

        self.vol_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.vol_scale.set_draw_value(False)
        self.vol_scale.add_css_class("vol-scale")
        self.vol_scale.set_size_request(56, 16)
        self.vol_scale.set_hexpand(False)
        self.vol_scale.set_value(70)
        self.vol_scale.set_tooltip_text(t("spotify_volume"))
        self.vol_scale.connect("change-value", self._on_volume_scale_change)
        vol_box.append(self.vol_scale)

        vol_scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        vol_scroll.connect("scroll", self._on_vol_box_scroll)
        vol_box.add_controller(vol_scroll)

        vol_click = Gtk.GestureClick()
        vol_box.add_controller(vol_click)

        left_box.append(vol_box)
        top_bar.append(left_box)

        # Spacers and release version badge (Grabbable drag area)
        spacer1 = Gtk.Box()
        spacer1.set_hexpand(True)
        spacer1.set_size_request(16, -1)
        spacer1.set_valign(Gtk.Align.CENTER)
        top_bar.append(spacer1)

        # Slide within one clipped capsule. Both pages are measured up front;
        # the toolbar stays put even when the version label changes width.
        self.version_btn = self._build_version_button()
        self.center_stack = Gtk.Stack()
        self.center_stack.add_css_class("style-switcher")
        self.center_stack.set_overflow(Gtk.Overflow.HIDDEN)
        self.center_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.center_stack.set_transition_duration(240)
        self.center_stack.set_valign(Gtk.Align.CENTER)
        self.center_stack.set_hhomogeneous(True)
        self.center_stack.set_vhomogeneous(True)
        self.center_stack.add_named(self.version_btn, "version")
        self.center_stack.add_named(self._build_theme_picker(), "themes")
        self.center_stack.set_visible_child_name("version")
        top_bar.append(self.center_stack)

        spacer2 = Gtk.Box()
        spacer2.set_hexpand(True)
        spacer2.set_size_request(16, -1)
        spacer2.set_valign(Gtk.Align.CENTER)
        top_bar.append(spacer2)

        # One toolbar, with window actions separated from player actions.
        right_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        right_box.set_valign(Gtk.Align.CENTER)
        right_box.add_css_class("player-toolbar")
        player_actions = Gtk.Box(spacing=4)
        window_actions = Gtk.Box(spacing=4)
        window_actions.add_css_class("window-actions")
        for group in (player_actions, window_actions):
            group.add_css_class("action-group")
            right_box.append(group)

        # Theme (style) picker toggle
        self.theme_btn = self._icon_button("preferences-desktop-appearance-symbolic")
        self.theme_btn.add_css_class("icon-btn")
        self.theme_btn.connect("clicked", self._toggle_theme_picker)
        player_actions.append(self.theme_btn)

        # Queue Dropdown toggle button
        self.queue_btn = self._icon_button("view-list-symbolic")
        self.queue_btn.add_css_class("icon-btn")
        self.queue_btn.set_tooltip_text(t("queue_tooltip"))
        self.queue_btn.connect("clicked", self._toggle_queue)
        player_actions.append(self.queue_btn)

        # Pin button
        self.pin_btn = self._icon_button("view-pin-symbolic")
        self.pin_btn.add_css_class("icon-btn")
        if self.is_pinned:
            self.pin_btn.add_css_class("pinned-active")
            self.pin_btn.set_tooltip_text(t("pin_on"))
        else:
            self.pin_btn.set_tooltip_text(t("pin_off"))
        self.pin_btn.connect("clicked", self._toggle_pin)
        player_actions.append(self.pin_btn)

        # Raise Spotify
        self.raise_btn = self._icon_button("external-link-symbolic")
        self.raise_btn.add_css_class("icon-btn")
        self.raise_btn.set_tooltip_text(t("open_spotify"))
        self.raise_btn.connect("clicked", lambda b: self.mpris.raise_spotify())
        player_actions.append(self.raise_btn)

        # Minimize button
        self.min_btn = self._icon_button("window-minimize-symbolic")
        self.min_btn.add_css_class("icon-btn")
        self.min_btn.set_tooltip_text(t("minimize_player"))
        self.min_btn.connect("clicked", lambda b: self._on_minimize_clicked())
        window_actions.append(self.min_btn)

        # Close button
        self.close_btn = self._icon_button("window-close-symbolic")
        self.close_btn.add_css_class("icon-btn")
        self.close_btn.add_css_class("close-player")
        self.close_btn.set_tooltip_text(t("close_player"))
        self.close_btn.connect("clicked", lambda b: self._on_close_clicked())
        window_actions.append(self.close_btn)

        top_bar.append(right_box)
        self.player_card.append(top_bar)

        # Keep the playback row anchored while only the drawer changes height.
        main_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12,
                           valign=Gtk.Align.START, vexpand=False)

        # Cover Art Frame - centered vertically
        self.cover_box = Gtk.Overlay()
        self.cover_box.set_overflow(Gtk.Overflow.HIDDEN)
        self.cover_box.add_css_class("cover-art-box")
        self.cover_box.set_halign(Gtk.Align.START)
        self.cover_box.set_valign(Gtk.Align.CENTER)
        self.cover_box.set_hexpand(False)
        self.cover_box.set_vexpand(False)
        self.cover_box.set_tooltip_text(t("focus_spotify"))

        cover_click = Gtk.GestureClick()
        cover_click.connect("released", lambda g, n, x, y: self.mpris.raise_spotify())
        self.cover_box.add_controller(cover_click)

        self.cover_pic = Gtk.Picture()
        self.cover_pic.set_can_shrink(True)
        self.cover_pic.set_content_fit(Gtk.ContentFit.COVER)
        self.cover_pic.add_css_class("cover-picture")
        # Keep high-resolution textures out of GtkBox's natural width calculation.
        self.cover_box.add_overlay(self.cover_pic)
        self.cover_pic.connect("notify::paintable", self._on_cover_changed)

        # Loading veil + spinner shown over the cover while Spotify is moved to a queue entry
        self.cover_loading = Gtk.Box()
        self.cover_loading.add_css_class("cover-loading-veil")
        self.cover_loading.set_halign(Gtk.Align.FILL)
        self.cover_loading.set_valign(Gtk.Align.FILL)
        self.cover_loading_spinner = Gtk.Spinner()
        self.cover_loading_spinner.set_halign(Gtk.Align.CENTER)
        self.cover_loading_spinner.set_valign(Gtk.Align.CENTER)
        self.cover_loading_spinner.set_hexpand(True)
        self.cover_loading_spinner.set_vexpand(True)
        self.cover_loading.append(self.cover_loading_spinner)
        self.cover_loading.set_visible(False)
        self.cover_loading.set_can_target(False)
        self.cover_box.add_overlay(self.cover_loading)
        main_row.append(self.cover_box)

        # Right Column - centered vertically
        right_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        right_col.set_hexpand(True)
        right_col.set_valign(Gtk.Align.CENTER)
        main_row.append(right_col)

        # Track Title & Artist
        self.title_label = Gtk.Label(label="No Track Playing")
        self.title_label.set_xalign(0.0)
        self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.title_label.add_css_class("track-title")
        right_col.append(self.title_label)

        self.artist_label = Gtk.Label(label="")
        self.artist_label.set_xalign(0.0)
        self.artist_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.artist_label.add_css_class("track-artist")
        right_col.append(self.artist_label)

        # Seek Bar & Time
        slider_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        slider_box.set_margin_top(2)

        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.scale.set_draw_value(False)
        self.scale.set_hexpand(True)
        self.scale.add_css_class("seek-bar")
        self.scale.connect("change-value", self._on_scale_change_value)
        slider_box.append(self.scale)

        # Time row
        time_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.pos_label = Gtk.Label(label="00:00")
        self.pos_label.add_css_class("time-label")
        self.pos_label.set_xalign(0.0)

        self.dur_label = Gtk.Label(label="00:00")
        self.dur_label.add_css_class("time-label")
        self.dur_label.set_xalign(1.0)
        self.dur_label.set_hexpand(True)

        time_row.append(self.pos_label)
        time_row.append(self.dur_label)
        slider_box.append(time_row)
        right_col.append(slider_box)

        # Media Control Buttons
        controls_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        controls_box.add_css_class("transport")
        controls_box.set_halign(Gtk.Align.CENTER)
        controls_box.set_margin_top(2)

        # Shuffle
        self.shuffle_btn = self._icon_button("media-playlist-shuffle-symbolic")
        self.shuffle_btn.add_css_class("control-btn")
        self.shuffle_btn.set_tooltip_text(t("shuffle_disabled"))
        self.shuffle_btn.connect("clicked", self._on_shuffle_clicked)
        controls_box.append(self.shuffle_btn)

        # Prev
        self.prev_btn = self._icon_button("media-skip-backward-symbolic")
        self.prev_btn.add_css_class("control-btn")
        self.prev_btn.add_css_class("skip-btn")
        self.prev_btn.set_tooltip_text(t("prev_track"))
        self.prev_btn.connect("clicked", self.on_user_prev_clicked)
        controls_box.append(self.prev_btn)

        # Play / Pause
        self.play_btn = self._icon_button("media-playback-start-symbolic")
        self.play_btn.add_css_class("play-btn")
        self.play_btn.set_tooltip_text(t("play_pause"))
        self.play_btn.connect("clicked", lambda b: self.mpris.play_pause())
        controls_box.append(self.play_btn)

        # Next
        self.next_btn = self._icon_button("media-skip-forward-symbolic")
        self.next_btn.add_css_class("control-btn")
        self.next_btn.add_css_class("skip-btn")
        self.next_btn.set_tooltip_text(t("next_track"))
        self.next_btn.connect("clicked", self.on_user_next_clicked)
        controls_box.append(self.next_btn)

        # Repeat (3 modes)
        self.repeat_btn = self._icon_button("media-playlist-repeat-symbolic")
        self.repeat_btn.add_css_class("control-btn")
        self.repeat_btn.set_tooltip_text(t("repeat_none"))
        self.repeat_btn.connect("clicked", self._on_repeat_clicked)
        controls_box.append(self.repeat_btn)

        right_col.append(controls_box)
        self.player_card.append(main_row)

        # =========================================================================
        # 3. Queue Drawer (Дропбокс очереди с анимацией раскрытия вниз)
        # =========================================================================
        self.queue_revealer = Gtk.Revealer()
        # Allocate the panel once; PlayerTransitions clips it on the frame clock.
        # NONE would reserve the child's full height even when collapsed.
        self.queue_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.queue_revealer.set_transition_duration(0)
        self._compact_height = 0

        queue_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        queue_panel.add_css_class("queue-panel")

        # Queue panel header
        q_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.queue_header_label = Gtk.Label(label=t("queue_title"))
        self.queue_header_label.add_css_class("queue-title")
        self.queue_header_label.set_hexpand(True)
        self.queue_header_label.set_halign(Gtk.Align.START)
        self.queue_header_label.set_xalign(0.0)
        self.queue_header_label.set_ellipsize(Pango.EllipsizeMode.NONE)
        self.queue_header_label.set_wrap(False)
        q_header.append(self.queue_header_label)

        # Queue header spinner indicator
        self.queue_spinner = Gtk.Spinner()
        self.queue_spinner.add_css_class("queue-header-spinner")
        self.queue_spinner.set_size_request(16, 16)
        self.queue_spinner.set_valign(Gtk.Align.CENTER)
        self.queue_spinner.set_visible(False)
        q_header.append(self.queue_spinner)

        queue_actions = Gtk.Box(spacing=6)
        queue_actions.add_css_class("action-group")
        queue_actions.add_css_class("queue-actions")
        q_header.append(queue_actions)

        # Manual queue refresh button
        self.q_refresh_btn = self._icon_button("view-refresh-symbolic")
        self.q_refresh_btn.add_css_class("icon-btn")
        self.q_refresh_btn.set_tooltip_text(t("refresh_queue"))
        self.q_refresh_btn.connect("clicked", self._on_user_refresh_queue_clicked)
        queue_actions.append(self.q_refresh_btn)

        self.q_close_btn = self._icon_button("pan-up-symbolic")
        self.q_close_btn.add_css_class("icon-btn")
        self.q_close_btn.set_tooltip_text(t("collapse_queue"))
        self.q_close_btn.connect("clicked", lambda b: self._toggle_queue(None))
        queue_actions.append(self.q_close_btn)

        queue_panel.append(q_header)

        # Scrollable tracklist
        self.queue_scroll = Gtk.ScrolledWindow()
        self.queue_scroll.add_css_class("queue-scroll")
        self.queue_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.queue_scroll.set_min_content_height(190)
        self.queue_scroll.set_propagate_natural_height(False)

        self.is_queue_hovered = False
        self._user_scrolled_queue = False
        self._ignore_scroll_event = False

        q_motion = Gtk.EventControllerMotion()
        q_motion.connect("enter", lambda c, x, y: setattr(self, "is_queue_hovered", True))
        q_motion.connect("leave", lambda c: setattr(self, "is_queue_hovered", False))
        self.queue_scroll.add_controller(q_motion)

        vadj = self.queue_scroll.get_vadjustment()
        if vadj:
            vadj.connect("value-changed", self._on_queue_scrolled)

        self.queue_list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.queue_scroll.set_child(self.queue_list_box)

        queue_panel.append(self.queue_scroll)
        self._hide_loading_timer = None

        self.queue_revealer.set_child(queue_panel)
        self.player_card.append(self.queue_revealer)

        # 4. Offline Card
        offline_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        offline_box.add_css_class("offline-card")
        offline_box.set_valign(Gtk.Align.CENTER)
        offline_box.set_halign(Gtk.Align.CENTER)

        self.off_title = Gtk.Label(label=t("offline_title"))
        self.off_title.add_css_class("track-title")
        offline_box.append(self.off_title)

        self.launch_btn = Gtk.Button(label=t("launch_spotify"))
        self.launch_btn.add_css_class("launch-btn")
        self.launch_btn.connect("clicked", self._launch_spotify)
        offline_box.append(self.launch_btn)

        self.off_version_btn = self._build_version_button()
        self.off_version_btn.set_halign(Gtk.Align.CENTER)
        offline_box.append(self.off_version_btn)

        self.stack.add_named(offline_box, "offline")
        self.queue_status_label = None
        self._update_theme_ui()
        self._setup_drawer_canvas()

    def _setup_drawer_canvas(self):
        # Mutter can present the new 449px buffer in the previous 206px frame
        # for one refresh. On composited X11 keep the buffer constant instead.
        display = self.get_display()
        self._fixed_canvas = (isinstance(display, GdkX11.X11Display)
                              and display.is_composited() and display.is_rgba()
                              and display.supports_input_shapes())
        if not self._fixed_canvas:
            return
        self.motion.set_valign(Gtk.Align.START)
        width = self.motion.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
        self._compact_height = self.motion.measure(Gtk.Orientation.VERTICAL, width)[0]
        panel = self.queue_revealer.get_child()
        self._drawer_height = panel.measure(Gtk.Orientation.VERTICAL, width)[0]
        self.handle.set_size_request(-1, self._compact_height + self._drawer_height)
        self.connect("realize", self._setup_canvas_surface)

    def _setup_canvas_surface(self, window):
        surface = self.get_surface()
        self._input_rect = None
        surface.connect_after("compute-size", self._canvas_extents)
        surface.connect_after("layout", self._update_canvas_input)

    def _canvas_extents(self, surface, size):
        # Tell the window manager that the unused space isn't part of the HUD.
        if self._fixed_canvas:
            bottom = 0 if self.queue_revealer.get_reveal_child() else self._drawer_height
            size.set_shadow_width(0, 0, 0, bottom)

    def _update_canvas_input(self, surface, width, height):
        if not self._fixed_canvas or width <= 1:
            return
        visible = height if self.queue_revealer.get_reveal_child() else self._compact_height
        rect = (width, visible, surface.get_scale_factor())
        if self._input_rect == rect:
            return
        if _set_x11_input_rect(surface, width, visible):
            self._input_rect = rect
        else:
            # Never keep an invisible input blocker if shape support fails.
            self._fixed_canvas = False
            self.motion.set_valign(Gtk.Align.FILL)
            self.handle.set_size_request(-1, -1)
            self.set_default_size(520, 185)

    def _pointer_inside_player(self, xid):
        scale = self.get_scale_factor()
        height = self.get_height()
        if self._fixed_canvas and not self.queue_revealer.get_reveal_child():
            height = self._compact_height
        return is_pointer_over_window(xid, self.get_width() * scale, height * scale)

    def _build_theme_picker(self):
        picker = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        picker.add_css_class("theme-picker")
        picker.set_valign(Gtk.Align.CENTER)
        picker.set_halign(Gtk.Align.CENTER)
        self.theme_swatches = {}
        for name in themes.THEMES:
            sw = Gtk.Button()
            sw.add_css_class("theme-swatch")
            sw.add_css_class(f"swatch-{name}")
            sw.set_valign(Gtk.Align.CENTER)
            sw.set_cursor_from_name("pointer")
            sw.connect("clicked", lambda b, n=name: self._on_theme_selected(n))
            picker.append(sw)
            self.theme_swatches[name] = sw
        return picker

    def _choosing_theme(self):
        return self.center_stack.get_visible_child_name() == "themes"

    def _toggle_theme_picker(self, button=None):
        if self.motion.moving:
            self.motion.after_motion("picker", self._toggle_theme_picker, toggle=True)
            return
        if self.center_stack.get_visible_child_name() == "themes":
            self._close_theme_picker()
        else:
            self._cancel_hide_timer()
            self._cancel_fade()
            self.set_opacity(1.0)
            self.center_stack.set_visible_child_name("themes")
            self.theme_btn.add_css_class("picker-active")

    def _close_theme_picker(self):
        if not hasattr(self, "center_stack"):
            return
        if self.motion.moving and self.get_visible():
            self.motion.after_motion("picker", self._close_theme_picker)
            return
        self.center_stack.set_visible_child_name("version")
        self.theme_btn.remove_css_class("picker-active")
        if self.get_visible() and not (self.is_pinned or self.is_hovered or self.is_scrubbing):
            self._schedule_hide(3500)

    def _on_theme_selected(self, name):
        if self.motion.moving_drawer:
            self.motion.after_motion("theme", lambda: self._on_theme_selected(name))
            return
        if name != self.theme_name and name in self.theme_swatches:
            self.motion.reveal_theme(self.theme_swatches[name])
            self.visualizer.reveal_theme(self.motion.theme_mix_at)
        if self.theme_mgr.set_theme(name):
            self.theme_name = name
            self._save_config()
        self._update_theme_ui()

    def _update_theme_ui(self):
        glass = self.theme_name == themes.THEME_GLASS
        self.glass_art.set_visible(glass)
        if glass:
            self.add_css_class("liquid-glass")
        else:
            self.remove_css_class("liquid-glass")
        light = self.theme_name == themes.THEME_LIGHT
        colour = "Black" if light else "White"
        path = os.path.join(ICON_DIR, f"GitHub_Invertocat_{colour}.svg")
        for mark in self._github_marks:
            if not os.path.isfile(path):
                mark.set_from_icon_name(self._icon_name("external-link-symbolic"))
            elif mark.props.file != path:
                mark.set_from_file(path)
        self.theme_btn.set_tooltip_text(t("theme_tooltip", name=t(f"theme_{self.theme_name}")))
        for name, sw in self.theme_swatches.items():
            label = t(f"theme_{name}")
            sw.set_tooltip_text(label)
            sw.update_property([Gtk.AccessibleProperty.LABEL], [label])
            sw.update_state([Gtk.AccessibleState.SELECTED], [name == self.theme_name])
            if name == self.theme_name:
                sw.add_css_class("selected")
            else:
                sw.remove_css_class("selected")

    def _setup_events(self):
        self.connect("close-request", self._on_close_request)
        self.connect("notify::visible", lambda w, p: None if w.get_visible() else self._close_theme_picker())
        self.connect("realize", self._on_realize)

        motion = Gtk.EventControllerMotion()
        motion.connect("enter", self._on_mouse_enter)
        motion.connect("leave", self._on_mouse_leave)
        self.add_controller(motion)

        scroll_ctrl = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        scroll_ctrl.connect("scroll", self._on_scroll_volume)
        self.add_controller(scroll_ctrl)

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

    def _on_realize(self, widget):
        surface = self.get_surface()
        if isinstance(surface, GdkX11.X11Surface):
            xid = surface.get_xid()
            set_window_motif_hints(xid)
        if surface and isinstance(surface, Gdk.Toplevel):
            surface.connect("notify::state", self._on_surface_state_changed)

    def _on_surface_state_changed(self, surface, pspec):
        state = surface.get_state()
        if state & Gdk.ToplevelState.MINIMIZED:
            if self.is_pinned:
                self.set_pinned(False)

    def _setup_timers(self):
        GLib.timeout_add(16, self._on_tick)
        GLib.timeout_add(200, self._on_fast_sync)
        GLib.timeout_add(200, self._on_poll_window_state)
        GLib.timeout_add(4000, self._on_periodic_queue_check)

    def _on_periodic_queue_check(self):
        if self.motion.moving or self._is_navigating():
            return True
        if self.mpris.is_available:
            self._check_queue_updates()
        return True

    def _sync_initial_volume(self):
        vol = self.mpris.get_volume()
        self.current_volume = vol
        self.vol_scale.set_value(vol * 100)
        self._update_volume_icon(vol)

    def _update_volume_icon(self, vol):
        if vol <= 0.01:
            icon = "audio-volume-muted-symbolic"
        elif vol < 0.33:
            icon = "audio-volume-low-symbolic"
        elif vol < 0.66:
            icon = "audio-volume-medium-symbolic"
        else:
            icon = "audio-volume-high-symbolic"
        self._set_button_icon(self.vol_btn, icon)
        vol_str = t("volume", vol=int(round(vol * 100)))
        self.vol_btn.set_tooltip_text(vol_str)
        self.vol_scale.set_tooltip_text(vol_str)

    def _on_volume_scale_change(self, scale, scroll, value):
        self.is_scrubbing = True
        val = value / 100.0
        self.current_volume = val
        self._update_volume_icon(val)

        if self.vol_debounce_id:
            GLib.source_remove(self.vol_debounce_id)

        def do_set_vol():
            self.mpris.set_volume(val)
            self.vol_debounce_id = None
            GLib.timeout_add(150, self._clear_scrubbing)
            return False

        self.vol_debounce_id = GLib.timeout_add(40, do_set_vol)
        return False

    def _toggle_mute(self, button):
        if self.current_volume > 0.02:
            self.pre_mute_volume = self.current_volume
            self.current_volume = 0.0
        else:
            self.current_volume = self.pre_mute_volume if self.pre_mute_volume > 0.1 else 0.7

        self.vol_scale.set_value(self.current_volume * 100)
        self.mpris.set_volume(self.current_volume)
        self._update_volume_icon(self.current_volume)

    def _on_spotify_volume_changed(self, new_vol):
        """Called whenever volume is changed in Spotify app in real time."""
        GLib.idle_add(self._apply_spotify_volume, new_vol)

    def _apply_spotify_volume(self, new_vol):
        if self._queue_nav is not None and self._queue_nav.get("restore_volume") is not None:
            return False  # temporary mute while walking to a queue entry
        self.current_volume = new_vol
        self.vol_scale.set_value(new_vol * 100)
        self._update_volume_icon(new_vol)
        return False

    def _on_queue_scrolled(self, adj):
        if getattr(self, "_ignore_scroll_event", False):
            return
        if getattr(self, "is_queue_hovered", False):
            self._user_scrolled_queue = True

    def _animate_queue_scroll(self, target_y, duration=0.32):
        """Smoothly scrolls the queue to target_y (ease-out); a new target retargets the animation."""
        adj = self.queue_scroll.get_vadjustment()
        start = adj.get_value()
        if abs(target_y - start) < 1.0:
            return
        if not self.get_settings().props.gtk_enable_animations:
            adj.set_value(target_y)
            return
        self._scroll_anim = {"start": start, "target": target_y, "t0": GLib.get_monotonic_time(), "dur": duration}
        if not getattr(self, "_scroll_anim_id", None):
            self._scroll_anim_id = self.queue_scroll.add_tick_callback(self._scroll_anim_step)

    def _scroll_anim_step(self, widget, clock):
        anim = getattr(self, "_scroll_anim", None)
        adj = self.queue_scroll.get_vadjustment() if getattr(self, "queue_scroll", None) else None
        if not anim or not adj:
            self._scroll_anim_id = None
            return False
        elapsed = max(0, clock.get_frame_time() - anim["t0"]) / 1_000_000
        p = min(1.0, elapsed / anim["dur"])
        ease = 1.0 - (1.0 - p) ** 3
        self._ignore_scroll_event = True
        try:
            adj.set_value(anim["start"] + (anim["target"] - anim["start"]) * ease)
        finally:
            self._ignore_scroll_event = False
        if p >= 1.0:
            self._scroll_anim_id = None
            self._scroll_anim = None
            return False
        return True

    def _center_after_layout(self, animate=False):
        """Coalesce centering requests; use actual row bounds, never a timer estimate."""
        if not self.is_queue_open:
            return
        if getattr(self, "_center_tick", None):
            self.queue_scroll.remove_tick_callback(self._center_tick)

        def center(widget, clock):
            if self.is_queue_open and not self._user_scrolled_queue:
                row = getattr(self, "curr_row", None)
                if row is not None:
                    ok, rect = row.compute_bounds(self.queue_list_box)
                    adj = widget.get_vadjustment()
                    if not ok or row.get_height() <= 0 or adj.get_page_size() <= 0:
                        return True
                    target = rect.get_y() + (rect.get_height() - adj.get_page_size()) / 2
                    target = max(0, min(target, adj.get_upper() - adj.get_page_size()))
                    if animate and self.get_settings().props.gtk_enable_animations:
                        self._animate_queue_scroll(target)
                    elif not getattr(self, "_scroll_anim_id", None):
                        self._ignore_scroll_event = True
                        try:
                            adj.set_value(target)
                        finally:
                            self._ignore_scroll_event = False
            self._center_tick = None
            return False

        self._center_tick = self.queue_scroll.add_tick_callback(center)

    def _toggle_queue(self, button=None):
        if self.motion.changing_theme:
            self.motion.after_motion("drawer", self._toggle_queue, toggle=True)
            return
        self.is_queue_open = not self.is_queue_open
        if self.is_queue_open:
            self._user_scrolled_queue = False
            self.queue_btn.add_css_class("queue-active")
            self._cancel_hide_timer()
            self._cancel_fade()
            self.set_opacity(1.0)
            if not self.queue_revealer.get_reveal_child():
                self._compact_height = self.motion.measure(Gtk.Orientation.VERTICAL, self.motion.get_width())[0]
                self.queue_revealer.set_reveal_child(True)
            self._center_after_layout()
        else:
            if getattr(self, "_scroll_anim_id", None):
                self.queue_scroll.remove_tick_callback(self._scroll_anim_id)
                self._scroll_anim_id = self._scroll_anim = None
            self.hide_queue_loading()
            self.queue_btn.remove_css_class("queue-active")
        self.queue_revealer.set_can_target(False)
        self.motion.reveal_drawer(self.is_queue_open, self._compact_height, self._drawer_finished,
                                  live=self.glass_art.fading)
        if not self.is_pinned and not self.is_hovered:
            self._schedule_hide(4500 if self.is_queue_open else 3500)

    def _drawer_finished(self):
        self.queue_revealer.set_can_target(True)
        if self.is_queue_open:
            # The list is already populated by QueueManager notifications. Check for
            # external changes after the reveal instead of rebuilding on every click.
            GLib.idle_add(self._check_open_queue)
        else:
            self.queue_revealer.set_reveal_child(False)
            if not self._fixed_canvas:
                self.set_default_size(520, 185)
        if self._fixed_canvas and self.get_realized():
            self._update_canvas_input(self.get_surface(), self.get_width(), self.get_height())

    def _check_open_queue(self):
        if self.is_queue_open and self.get_mapped() and not self.motion.moving and not self._is_navigating():
            self._check_queue_updates()
        return False

    def _check_queue_updates(self):
        # A playlist rename alone doesn't emit a track-list change.
        old_name = self.queue_mgr.context_name
        self.queue_mgr.check_for_updates()
        if self.queue_mgr.context_name != old_name:
            self._set_queue_header(self.queue_mgr.context_name)

    def _on_user_refresh_queue_clicked(self, *args):
        self.show_queue_loading(duration_ms=1500)
        self.show_osd(4500, force=True)

        def _do_refresh():
            try:
                self.queue_mgr.force_refresh_context(
                    title=self.mpris.title,
                    artist=self.mpris.artist,
                    uri=self.mpris.track_uri,
                    album=self.mpris.album
                )
            except Exception as e:
                print(f"Error during manual queue refresh: {e}")
            GLib.idle_add(lambda: self._rebuild_queue_ui(order_changed=True))

        th = threading.Thread(target=_do_refresh, daemon=True)
        th.start()

    # ------------------------------------------------------------------
    # Playback navigation
    #
    # Spotify is the single source of truth for what plays next: the mini
    # player never picks the next track itself. Next/Prev are forwarded to
    # Spotify, natural track ends are left to Spotify, and jumping to a
    # queue entry is done by stepping Next/Previous so the playlist context
    # (order, shuffle, local files, repeat) is preserved.
    # ------------------------------------------------------------------

    SPOTIFY_VISIBLE_THRESHOLD = 0.15  # share of the Spotify window that must be uncovered

    QUEUE_NAV_MAX_STEPS = 150
    QUEUE_NAV_STEP_TIMEOUT = 0.9   # s to wait for Spotify to switch after a step
    QUEUE_NAV_KICK_DELAY = 0.35    # s between a Play "kick" and the retried step
    QUEUE_NAV_MAX_RETRIES = 4      # ignored steps in a row before giving up
    QUEUE_NAV_MAX_TIME = 90.0      # hard limit for one walk
    QUEUE_NAV_SEEK_TIMEOUT = 3.0   # s to wait for a seek-to-end transition
    SKIP_THROTTLE_COOLDOWN = 150.0 # s Spotify keeps refusing Next after ~100 quick skips

    def _reset_progress_ui(self):
        self.anchor_pos = 0.0
        self.anchor_time = time.time()
        self.last_sync_pos = 0.0
        self.scale.set_value(0)
        self.pos_label.set_text("00:00")

    def _set_loading(self, loading, track=None):
        """Loading state while walking Spotify to a queue entry: the target is shown with a
        spinner, and the seek bar / play state / cover are frozen instead of flickering through
        every intermediate track."""
        self._loading = loading
        self.mpris.defer_covers = loading
        if loading:
            track = track or {}
            title = track.get("title") or t("track_default")
            self.title_label.set_text(title)
            self.title_label.set_tooltip_text(title)
            self.artist_label.set_text(t("loading_track"))
            self.artist_label.set_tooltip_text(t("loading_track"))
            self.artist_label.add_css_class("loading")
            self.cover_loading.set_visible(True)
            self.cover_loading_spinner.start()
            self.scale.set_value(0)
            self.scale.set_sensitive(False)
            self.scale.add_css_class("loading")
            self.pos_label.set_text("--:--")
            dur_ms = track.get("duration") or 0
            self.dur_label.set_text(format_time(dur_ms / 1000.0) if dur_ms else "--:--")
            for lbl in (self.pos_label, self.dur_label):
                lbl.add_css_class("loading")
            if hasattr(self, "visualizer"):
                self.visualizer.set_playing(False)
            if getattr(self, "is_queue_open", False):
                self.show_queue_loading(duration_ms=90000)
        else:
            self.artist_label.remove_css_class("loading")
            self.cover_loading_spinner.stop()
            self.cover_loading.set_visible(False)
            self.scale.set_sensitive(True)
            self.scale.remove_css_class("loading")
            for lbl in (self.pos_label, self.dur_label):
                lbl.remove_css_class("loading")
            self.hide_queue_loading(force=True)
            # The cover of the final track was not downloaded during the walk
            self.mpris.art_url = ""
            self.mpris.refresh_metadata()
            # Never leave "Loading track…" behind, even when the walk was aborted
            self._apply_metadata(track_changed=False)

    def _preview_queue_pick(self, uri, t_item, target_idx):
        """Queue feedback for a picked entry: highlight it with a spinner and smoothly scroll it to
        the centre, then rebuild the list with it as the current track (it stays centred)."""
        delay = 0
        entry = getattr(self, "_queue_rows", {}).get(uri) if getattr(self, "is_queue_open", False) else None
        if entry:
            row, hint = entry
            try:
                row.add_css_class("queue-row-picked")
                if hint:
                    hint.set_visible(False)
                spinner = Gtk.Spinner()
                spinner.add_css_class("queue-loading-spinner")
                spinner.start()
                row.append(spinner)
                ok, rect = row.compute_bounds(self.queue_list_box)
                if ok and rect.size.height > 0 and rect.origin.y >= 0:
                    adj = self.queue_scroll.get_vadjustment()
                    page = adj.get_page_size() or 190.0
                    target = rect.origin.y + rect.size.height / 2.0 - page / 2.0
                    target = max(0.0, min(target, max(0.0, adj.get_upper() - page)))
                    self._user_scrolled_queue = False
                    self._animate_queue_scroll(target, duration=0.35)
                    delay = 400
            except Exception as e:
                dlog(f"queue pick preview error: {e!r}")

        def promote():
            nav = self._queue_nav
            if not getattr(self, "_loading", False) or not nav or nav.get("target_uri") != uri:
                return False
            self.queue_mgr.current_track = dict(t_item, track_num=target_idx + 1)
            self.queue_mgr.last_valid_idx = target_idx
            self._force_queue_center = True
            self._rebuild_queue_ui(order_changed=False)
            return False

        if delay:
            GLib.timeout_add(delay, promote)
        else:
            promote()

    def _is_navigating(self):
        return self._queue_nav is not None or time.time() < self._window_poll_pause_until

    def on_user_next_clicked(self, *args):
        dlog(f"next clicked (now '{self.mpris.title}', status={self.mpris.playback_status})")
        self._finish_queue_navigation(reached=False, resync=False)
        if self.mpris.is_available:
            self._reset_progress_ui()
            self.mpris.next()
        self.show_osd(4500, force=True)
        return False

    def on_user_prev_clicked(self, *args):
        dlog(f"prev clicked (now '{self.mpris.title}', status={self.mpris.playback_status})")
        self._finish_queue_navigation(reached=False, resync=False)
        if self.mpris.is_available:
            self._reset_progress_ui()
            self.mpris.previous()
        self.show_osd(4500, force=True)
        return False

    def _fresh_track_key_and_title(self):
        uri, title = self.mpris.get_fresh_track_info()
        return self.queue_mgr._extract_id(uri), (title or "").strip().casefold()

    def _navigate_to_queue_track(self, uri):
        """Moves Spotify to the clicked queue entry by stepping Next/Previous.

        Spotify ignores Next/Previous while the loaded track has not started playing (e.g. paused
        at 0:00, or stalled after many quick skips), so playback is kicked with Play before the
        walk and whenever a step is ignored. After every landing the position is re-derived from
        the track Spotify actually reports, so slow, doubled or skipped steps self-correct."""
        if not uri or not self.mpris.is_available:
            return
        self._finish_queue_navigation(reached=False, resync=False)

        tracks = self.queue_mgr.all_context_tracks
        target_idx = self.queue_mgr._find_track_idx(uri)
        cur_idx = self.queue_mgr._find_track_idx(self.mpris.track_uri, self.mpris.title)
        target_key = self.queue_mgr._extract_id(uri)

        if target_idx < 0 or cur_idx < 0:
            # Track position unknown -> only a direct open is possible
            dlog(f"nav fallback OpenUri: target_idx={target_idx} cur_idx={cur_idx} mpris={self.mpris.track_uri} ({self.mpris.title})")
            self.play_track_silent(uri)
            return

        offset = target_idx - cur_idx
        restore = self.queue_mgr._read_restore_state() or {}
        dlog(f"nav start target_idx={target_idx} ({tracks[target_idx].get('title') if 0 <= target_idx < len(tracks) else '?'}) "
             f"cur_idx={cur_idx} ({self.mpris.title}) offset={offset} status={self.mpris.playback_status} "
             f"shuffle={self.mpris.shuffle} ctx={self.queue_mgr.context_uri} list={len(tracks)} "
             f"restore_ctx={restore.get('context_uri')} restore_sort={restore.get('sorting')!r}")
        if offset == 0:
            # Clicked the current track: play it from the start
            self.mpris.set_position(0)
            if self.mpris.playback_status != "Playing":
                self.mpris.play()
            self._reset_progress_ui()
            return
        if abs(offset) > self.QUEUE_NAV_MAX_STEPS:
            self.play_track_silent(uri)
            return

        # Loading state: show the target with a spinner instead of every intermediate track
        t_item = tracks[target_idx]
        self._reset_progress_ui()
        self._set_loading(True, t_item)
        self._preview_queue_pick(uri, t_item, target_idx)

        now = time.time()
        self._queue_nav = {
            "target_key": target_key,
            "target_uri": uri,
            "target_idx": target_idx,
            "target_title": (t_item.get("title") or "").strip().casefold(),
            "pos_idx": cur_idx,          # where we believe Spotify is in our list
            "direction": 0,              # direction of the last issued step
            "steps": 0,
            "max_steps": abs(offset) * 2 + 10,
            "last_key": self._fresh_track_key_and_title()[0],
            "issued_at": now,
            "kick_at": None,
            "retries": 0,
            "started_at": now,
            "restore_volume": None,
            "restore_shuffle": False,
            "restore_loop": None,
            # "skip": Next/Previous (fast, ~100 per window); "seek": seek to the track end and let
            # Spotify advance by itself (not counted as a skip, forward only)
            "mode": "seek" if (offset > 0 and now < self._skip_throttled_until) else "skip",
        }

        if abs(offset) > 1:
            # Mute while skipping through intermediate tracks
            vol = self.mpris.get_volume()
            if vol > 0.0:
                self._queue_nav["restore_volume"] = vol
                self.mpris.set_volume(0.0)

        if self.mpris.shuffle:
            # With shuffle on, Next follows Spotify's shuffled order; turn it off for the
            # walk so Next/Previous follow the playlist order, then turn it back on.
            self._queue_nav["restore_shuffle"] = True
            self.mpris.set_shuffle(False)

        if offset > 0 and self.mpris.loop_status == "Track":
            # Repeat-one would replay the same track instead of advancing
            self._queue_nav["restore_loop"] = "Track"
            self.mpris.set_loop_status("Playlist")

        if self.mpris.playback_status != "Playing":
            # A paused / not yet started track makes Spotify drop skip commands
            self.mpris.play()
            self._queue_nav["kick_at"] = now + self.QUEUE_NAV_KICK_DELAY
        else:
            if offset < 0:
                # Spotify's Previous restarts the track when it is past ~3s
                self.mpris.set_position(0)
            self._queue_nav_step()
        self._queue_nav_timer = GLib.timeout_add(50, self._on_queue_nav_poll)

    def _queue_nav_step(self):
        nav = self._queue_nav
        if not nav:
            return
        remaining = nav["target_idx"] - nav["pos_idx"]
        direction = 1 if remaining > 0 else -1
        nav["direction"] = direction
        nav["issued_at"] = time.time()
        nav["steps"] += 1
        if direction > 0:
            if nav["mode"] == "seek":
                self.mpris.advance_by_seeking_to_end()
            else:
                self.mpris.next()
        else:
            self.mpris.previous()

    def _queue_nav_matches_target(self, key, title):
        nav = self._queue_nav
        if key and key == nav["target_key"]:
            return True
        # Local files: MPRIS may not expose the same identity as LevelDB, compare titles
        if is_local_key(nav["target_key"]) or not nav["target_key"]:
            return bool(nav["target_title"]) and title == nav["target_title"]
        return False

    def _on_queue_nav_poll(self):
        try:
            return self._queue_nav_tick()
        except Exception as e:
            # Never leave Spotify muted / shuffle-less because of an unexpected error
            dlog(f"nav error: {e!r}")
            self._queue_nav_timer = None
            self._finish_queue_navigation(reached=False)
            return False

    def _queue_nav_tick(self):
        nav = self._queue_nav
        if not nav:
            self._queue_nav_timer = None
            return False
        now = time.time()

        if now - nav["started_at"] > self.QUEUE_NAV_MAX_TIME:
            self._queue_nav_timer = None
            self._finish_queue_navigation(reached=False)
            return False

        if nav["kick_at"] is not None:
            # Waiting for Play to take effect before (re)issuing the step
            if now < nav["kick_at"]:
                return True
            nav["kick_at"] = None
            if nav["steps"] == 0 and nav["target_idx"] < nav["pos_idx"]:
                self.mpris.set_position(0)
            self._queue_nav_step()
            return True

        key, title = self._fresh_track_key_and_title()
        if key != nav["last_key"]:
            nav["last_key"] = key
            nav["retries"] = 0
            if self._queue_nav_matches_target(key, title):
                self._queue_nav_timer = None
                self._finish_queue_navigation(reached=True)
                return False
            # Re-derive our position from what Spotify actually plays (self-correcting walk)
            idx = self.queue_mgr._find_track_idx(key, title)
            nav["pos_idx"] = idx if idx >= 0 else nav["pos_idx"] + nav["direction"]
            dlog(f"nav landed '{title}' idx={idx} pos={nav['pos_idx']} target={nav['target_idx']} steps={nav['steps']}")
            if nav["pos_idx"] == nav["target_idx"] or nav["steps"] >= nav["max_steps"]:
                self._queue_nav_timer = None
                self._finish_queue_navigation(reached=False)
                return False
            self._queue_nav_step()
        elif now - nav["issued_at"] > (self.QUEUE_NAV_SEEK_TIMEOUT if nav["mode"] == "seek" else self.QUEUE_NAV_STEP_TIMEOUT):
            if nav["mode"] == "skip" and nav["direction"] > 0:
                # Spotify refuses Next (it allows ~100 quick skips, then blocks them for a while).
                # Continue forward by seeking to the track end: not counted as a skip.
                self._skip_throttled_until = now + self.SKIP_THROTTLE_COOLDOWN
                nav["mode"] = "seek"
                nav["retries"] = 0
                dlog(f"nav: Next refused, switching to seek-to-end mode; pos={nav['pos_idx']} target={nav['target_idx']}")
                self._queue_nav_step()
                return True
            # Step ignored (track stalled / not started, or Previous only restarted it):
            # kick playback and retry the same step
            nav["retries"] += 1
            if nav["retries"] > self.QUEUE_NAV_MAX_RETRIES:
                # Spotify keeps refusing skips (it throttles many quick skips for a minute or two)
                nav["throttled"] = True
                if nav["mode"] == "skip":
                    self._skip_throttled_until = now + self.SKIP_THROTTLE_COOLDOWN
                self._queue_nav_timer = None
                self._finish_queue_navigation(reached=False)
                return False
            dlog(f"nav step ignored (retry {nav['retries']}), kicking Play; pos={nav['pos_idx']} target={nav['target_idx']}")
            self.mpris.play()
            nav["kick_at"] = now + self.QUEUE_NAV_KICK_DELAY
        return True

    def _finish_queue_navigation(self, reached=False, resync=True):
        nav = self._queue_nav
        if not nav:
            return
        self._queue_nav = None
        if self._queue_nav_timer:
            try:
                GLib.source_remove(self._queue_nav_timer)
            except Exception:
                pass
            self._queue_nav_timer = None

        if nav.get("restore_shuffle"):
            self.mpris.set_shuffle(True)
        if nav.get("restore_loop"):
            self.mpris.set_loop_status(nav["restore_loop"])
        if nav.get("restore_volume") is not None:
            self._restore_volume(nav["restore_volume"])
        if getattr(self, "_loading", False):
            self._force_queue_center = True
            self._set_loading(False)

        dlog(f"nav finish reached={reached} mode={nav.get('mode')} now='{self.mpris.get_fresh_track_info()[1]}' steps={nav['steps']} "
             f"secs={time.time() - nav['started_at']:.1f}")
        if not reached:
            print(f"Queue navigation did not reach {nav.get('target_uri')}", flush=True)
        if resync:
            self._apply_metadata(track_changed=True)
        if nav.get("throttled"):
            self._flash_status(t("skip_limited"))

    def _restore_volume(self, vol, attempts=5):
        """Spotify may drop a volume change issued right around a pause/track change:
        set it, then verify and re-apply a few times."""
        self.mpris.set_volume(vol)
        left = [attempts]

        def verify():
            cur = self.mpris.get_volume()
            if abs(cur - vol) > 0.01 and left[0] > 0:
                left[0] -= 1
                dlog(f"volume restore: Spotify reports {cur:.2f}, re-applying {vol:.2f}")
                self.mpris.set_volume(vol)
                return True
            return False

        GLib.timeout_add(400, verify)

    def _flash_status(self, text, duration_ms=4500):
        """Shows a short notice in place of the artist line."""
        self.artist_label.set_text(text)
        self.artist_label.set_tooltip_text(text)
        self.show_osd(duration_ms, force=True)

        def restore():
            self._apply_metadata(track_changed=False)
            return False

        GLib.timeout_add(duration_ms, restore)

    def play_track_silent(self, uri):
        if not uri:
            return

        # Last-resort direct open (track position in the context is unknown).
        # NOTE: OpenUri with a track URI makes Spotify leave the playlist context.
        # Normalize URI format
        if uri.startswith("/com/spotify/track/"):
            uri = "spotify:track:" + uri.split("/")[-1]
        elif "open.spotify.com/track/" in uri:
            tid = uri.split("track/")[-1].split("?")[0]
            uri = f"spotify:track:{tid}"

        # Reject search or invalid URIs to prevent Spotify's "Песня не найдена" modal dialog
        if not uri.startswith("spotify:track:"):
            print(f"Skipping invalid track URI: {uri}")
            return

        self._window_poll_pause_until = time.time() + 1.5
        self._reset_progress_ui()

        active_win = get_active_window()
        sp_win = find_spotify_window()
        sp_was_active = (sp_win != 0 and active_win == sp_win)
        sp_was_minimized = is_window_minimized(sp_win) if sp_win else True

        # CRITICAL: If Spotify is in the background, make it 100% transparent and lower it BEFORE calling open_uri
        # This completely prevents Spotify's window from flashing on screen.
        if not sp_was_active and sp_win:
            try:
                x11 = ctypes.CDLL('libX11.so.6')
                disp = x11.XOpenDisplay(None)
                if disp:
                    atom_opacity = x11.XInternAtom(disp, b'_NET_WM_WINDOW_OPACITY', False)
                    opacity_zero = ctypes.c_ulong(0)
                    x11.XChangeProperty(disp, sp_win, atom_opacity, 6, 32, 0, ctypes.byref(opacity_zero), 1)
                    x11.XLowerWindow(disp, sp_win)
                    x11.XFlush(disp)
                    x11.XCloseDisplay(disp)
            except Exception as e:
                print(f"Error making Spotify transparent: {e}")

        # Open track via MPRIS
        self.mpris.open_uri(uri)

        # Ensure mini player stays strictly above and visible
        surface = self.get_surface()
        if isinstance(surface, GdkX11.X11Surface):
            my_xid = surface.get_xid()
            set_window_always_above(my_xid, True)

        # Streamlined Spotify window suppression
        if not sp_was_active and sp_win:
            def _suppress():
                try:
                    x11 = ctypes.CDLL('libX11.so.6')
                    disp = x11.XOpenDisplay(None)
                    if disp:
                        if sp_was_minimized:
                            x11.XIconifyWindow(disp, sp_win, 0)
                        else:
                            x11.XLowerWindow(disp, sp_win)
                        if isinstance(surface, GdkX11.X11Surface):
                            x11.XRaiseWindow(disp, surface.get_xid())
                        if active_win and active_win != sp_win:
                            root = x11.XDefaultRootWindow(disp)
                            class XClientMessageEvent(ctypes.Structure):
                                _fields_ = [
                                    ('type', ctypes.c_int), ('serial', ctypes.c_ulong), ('send_event', ctypes.c_int),
                                    ('display', ctypes.c_void_p), ('window', ctypes.c_ulong), ('message_type', ctypes.c_ulong),
                                    ('format', ctypes.c_int), ('data', ctypes.c_long * 5)
                                ]
                            atom_active = x11.XInternAtom(disp, b'_NET_ACTIVE_WINDOW', False)
                            event = XClientMessageEvent(33, 0, 1, disp, active_win, atom_active, 32, (ctypes.c_long * 5)(2, 0, 0, 0, 0))
                            mask = (1 << 19) | (1 << 20)
                            x11.XSendEvent(disp, root, False, mask, ctypes.byref(event))
                        x11.XFlush(disp)
                        x11.XCloseDisplay(disp)
                except Exception as e:
                    print(f"Error suppressing Spotify: {e}")
                return False

            def _restore_opacity():
                try:
                    x11 = ctypes.CDLL('libX11.so.6')
                    disp = x11.XOpenDisplay(None)
                    if disp:
                        if sp_was_minimized:
                            x11.XIconifyWindow(disp, sp_win, 0)
                        atom_opacity = x11.XInternAtom(disp, b'_NET_WM_WINDOW_OPACITY', False)
                        opacity_full = ctypes.c_ulong(0xffffffff)
                        x11.XChangeProperty(disp, sp_win, atom_opacity, 6, 32, 0, ctypes.byref(opacity_full), 1)
                        x11.XFlush(disp)
                        x11.XCloseDisplay(disp)
                except Exception as e:
                    print(f"Error restoring Spotify opacity: {e}")
                return False

            GLib.timeout_add(20, _suppress)
            GLib.timeout_add(120, _suppress)
            GLib.timeout_add(300, _restore_opacity)

    def show_queue_loading(self, duration_ms=1500):
        if not hasattr(self, "queue_spinner") or not self.queue_spinner:
            return
        self._queue_loading_shown_at = time.time()
        self.queue_spinner.set_visible(True)
        self.queue_spinner.start()
        if getattr(self, "_hide_loading_timer", None):
            try:
                GLib.source_remove(self._hide_loading_timer)
            except Exception:
                pass
            self._hide_loading_timer = None

        def _hide():
            self.hide_queue_loading(force=True)
            return False

        # Safety fallback only; spinner is normally hidden explicitly when UI rebuild finishes
        self._hide_loading_timer = GLib.timeout_add(duration_ms, _hide)

    def hide_queue_loading(self, force=False):
        if not force and hasattr(self, "_queue_loading_shown_at"):
            elapsed = (time.time() - self._queue_loading_shown_at) * 1000
            min_duration = 350
            if elapsed < min_duration:
                remaining = int(min_duration - elapsed)
                GLib.timeout_add(remaining, lambda: self.hide_queue_loading(force=True) and False)
                return
        if getattr(self, "_hide_loading_timer", None):
            try:
                GLib.source_remove(self._hide_loading_timer)
            except Exception:
                pass
            self._hide_loading_timer = None
        if hasattr(self, "queue_spinner") and self.queue_spinner:
            self.queue_spinner.stop()
            self.queue_spinner.set_visible(False)

    def _rebuild_queue_ui(self, order_changed=False):
        """Debounced entry point: coalesces rapid back-to-back calls into one rebuild."""
        self._rebuild_order_changed = getattr(self, "_rebuild_order_changed", False) or order_changed

        if order_changed and getattr(self, "is_queue_open", False):
            self.show_queue_loading(duration_ms=1500)

        # Cancel any previously scheduled rebuild
        if getattr(self, "_rebuild_pending_id", None):
            try:
                GLib.source_remove(self._rebuild_pending_id)
            except Exception:
                pass
            self._rebuild_pending_id = None

        # Schedule actual rebuild after 60ms (coalesces rapid clicks so UI stays responsive)
        self._rebuild_pending_id = GLib.timeout_add(60, self._fire_rebuild)

    def _on_queue_track_clicked(self, uri):
        if not uri:
            return
        dlog(f"queue click uri={uri}")

        # Cancel any pending queue click debounce
        if getattr(self, "_queue_click_debounce_id", None):
            try:
                GLib.source_remove(self._queue_click_debounce_id)
            except Exception:
                pass
            self._queue_click_debounce_id = None

        def do_play_queue_track():
            self._queue_click_debounce_id = None
            self._navigate_to_queue_track(uri)
            return False

        # Debounce by 180ms to coalesce rapid clicks
        self._queue_click_debounce_id = GLib.timeout_add(180, do_play_queue_track)

    def _fire_rebuild(self):
        """Called by debounce timer — runs the actual rebuild with accumulated flags."""
        if self.motion.moving:
            return True  # Coalesce metadata arriving during a transition.
        self._rebuild_pending_id = None
        oc = getattr(self, "_rebuild_order_changed", False)
        self._rebuild_order_changed = False
        self._do_rebuild_queue_ui(order_changed=oc)
        return False

    def _set_queue_header(self, ctx_name):
        if ctx_name and is_valid_name(ctx_name):
            clean = ctx_name.strip()
            display_name = clean[:33] + "..." if len(clean) > 36 else clean
            prefix = t("queue_prefix")
            header_text = f"{prefix}{display_name}"
            full_tooltip = f"{prefix}{clean}"
        else:
            header_text = t("queue_title")
            full_tooltip = t("queue_title")

        self.queue_header_label.set_text(header_text)
        self.queue_header_label.set_tooltip_text(full_tooltip)

    def _queue_icon(self, name):
        return Gtk.Image.new_from_icon_name(self._icon_name(name))

    def _do_rebuild_queue_ui(self, order_changed=False):
        """Actual queue rebuild logic — always called via idle_add after spinner is shown."""
        vadj = self.queue_scroll.get_vadjustment() if hasattr(self, "queue_scroll") and self.queue_scroll else None
        saved_scroll_y = vadj.get_value() if vadj else 0.0

        # Clear existing children
        while True:
            child = self.queue_list_box.get_first_child()
            if not child:
                break
            self.queue_list_box.remove(child)

        self.curr_row = None
        self._queue_rows = {}  # uri -> (row, hint icon), used to animate a picked entry
        is_loop = getattr(self.mpris, "loop_status", "Playlist") != "None"
        past_tracks = self.queue_mgr.get_past_tracks(limit=40, loop=is_loop)
        upcoming_tracks = self.queue_mgr.get_upcoming_tracks(limit=60, loop=is_loop)
        curr_track = self.queue_mgr.current_track or {}
        curr_uri = curr_track.get("uri") or self.mpris.track_uri or ""

        # CRITICAL: Prioritize curr_track metadata so rapid skipping updates title immediately
        curr_title = curr_track.get("title")
        if not curr_title or curr_title in ("Трек", "Track"):
            tid = self.queue_mgr._extract_id(curr_uri)
            if tid and tid in self.queue_mgr.track_meta_cache:
                meta = self.queue_mgr.track_meta_cache[tid]
                if meta.get("title"):
                    curr_title = meta["title"]
        if not curr_title or curr_title in ("Трек", "Track"):
            curr_title = self.mpris.title or t("no_track")

        curr_artist = (curr_track.get("artist") or "").strip()
        if not curr_artist or curr_artist.casefold() == "spotify":
            tid = self.queue_mgr._extract_id(curr_uri)
            if tid and tid in self.queue_mgr.track_meta_cache:
                meta = self.queue_mgr.track_meta_cache[tid]
                if meta.get("artist") and meta["artist"].casefold() != "spotify":
                    curr_artist = meta["artist"]
        if not curr_artist or curr_artist.casefold() == "spotify":
            curr_artist = (self.mpris.artist or "").strip()
        if curr_artist.casefold() == "spotify":
            curr_artist = ""

        ctx_name = self.queue_mgr.get_context_name(current_album=self.mpris.album)
        self._set_queue_header(ctx_name)

        # 1. Past Tracks - At the TOP
        if past_tracks:
            sec_hist = Gtk.Label(label=t("recently_played"))
            sec_hist.set_xalign(0.0)
            sec_hist.add_css_class("queue-section-title")
            sec_hist.set_margin_top(4)
            self.queue_list_box.append(sec_hist)

            for idx, track in enumerate(past_tracks):
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                row.add_css_class("queue-history-row")
                row.set_cursor_from_name("pointer")

                num_val = track.get("track_num", idx + 1)
                num_lbl = Gtk.Label(label=f"{num_val}")
                num_lbl.set_xalign(1.0)
                num_lbl.add_css_class("queue-num")
                row.append(num_lbl)

                info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                info_box.set_hexpand(True)

                t_lbl = Gtk.Label(label=track.get("title", t("track_default")))
                t_lbl.set_xalign(0.0)
                t_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                t_lbl.add_css_class("queue-history-title")
                info_box.append(t_lbl)

                artist_val = (track.get("artist") or "").strip()
                if not artist_val or artist_val.casefold() == "spotify":
                    # Enrich from track_meta_cache (fetched artist data)
                    tid = (track.get("uri") or "").split(":")[-1]
                    if tid:
                        meta = self.queue_mgr.track_meta_cache.get(tid) or {}
                        artist_val = (meta.get("artist") or "").strip()
                        if artist_val.casefold() == "spotify":
                            artist_val = ""
                if artist_val:
                    a_lbl = Gtk.Label(label=artist_val)
                    a_lbl.set_xalign(0.0)
                    a_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                    a_lbl.add_css_class("queue-history-artist")
                    info_box.append(a_lbl)

                row.append(info_box)

                h_icon = self._queue_icon("media-playlist-repeat-symbolic")
                h_icon.add_css_class("queue-history-icon")
                h_icon.set_tooltip_text(t("play_again"))
                row.append(h_icon)

                uri = track.get("uri", "")
                click = Gtk.GestureClick()
                click.connect("released", lambda g, n, x, y, u=uri: self._on_queue_track_clicked(u))
                row.add_controller(click)
                self._queue_rows[uri] = (row, h_icon)

                self.queue_list_box.append(row)

        # 2. Currently Playing Track - IN THE CENTER
        self.curr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.curr_row.add_css_class("queue-current-row")

        curr_num = curr_track.get("track_num")
        num_lbl = Gtk.Label(label=f"{curr_num}" if curr_num else "")
        num_lbl.set_xalign(1.0)
        num_lbl.add_css_class("queue-num")
        num_lbl.add_css_class("queue-current-num")
        self.curr_row.append(num_lbl)

        info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        info_box.set_hexpand(True)

        t_lbl = Gtk.Label(label=curr_title)
        t_lbl.set_xalign(0.0)
        t_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        t_lbl.add_css_class("queue-current-title")
        info_box.append(t_lbl)

        if curr_artist:
            a_lbl = Gtk.Label(label=curr_artist)
            a_lbl.set_xalign(0.0)
            a_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            a_lbl.add_css_class("queue-current-artist")
            info_box.append(a_lbl)

        self.curr_row.append(info_box)

        status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.queue_status_label = None
        if getattr(self, "_loading", False):
            row_spinner = Gtk.Spinner()
            row_spinner.add_css_class("queue-loading-spinner")
            row_spinner.start()
            status_box.append(row_spinner)
        else:
            self.queue_status_icon = Gtk.Image()
            self.queue_status_icon.add_css_class("queue-current-icon")
            status_box.append(self.queue_status_icon)
            self.queue_status_label = Gtk.Label()
            self.queue_status_label.add_css_class("queue-playing-badge")
            status_box.append(self.queue_status_label)
            self._sync_queue_status()

        self.curr_row.append(status_box)

        self.queue_list_box.append(self.curr_row)

        # 3. Upcoming Tracks Section - BELOW
        sec_next = Gtk.Label(label=t("next_in_queue"))
        sec_next.set_xalign(0.0)
        sec_next.add_css_class("queue-section-title")
        sec_next.set_margin_top(6)
        self.queue_list_box.append(sec_next)

        if not upcoming_tracks:
            empty_lbl = Gtk.Label(label=t("queue_empty"))
            empty_lbl.add_css_class("queue-item-artist")
            empty_lbl.set_margin_top(4)
            empty_lbl.set_margin_bottom(4)
            self.queue_list_box.append(empty_lbl)
        else:
            for idx, track in enumerate(upcoming_tracks):
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                row.add_css_class("queue-row")
                row.set_cursor_from_name("pointer")

                num_val = track.get("track_num", idx + 1)
                num_lbl = Gtk.Label(label=f"{num_val}")
                num_lbl.set_xalign(1.0)
                num_lbl.add_css_class("queue-num")
                row.append(num_lbl)

                info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                info_box.set_hexpand(True)

                t_lbl = Gtk.Label(label=track.get("title", t("track_default")))
                t_lbl.set_xalign(0.0)
                t_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                t_lbl.add_css_class("queue-item-title")
                info_box.append(t_lbl)

                artist_val = (track.get("artist") or "").strip()
                if not artist_val or artist_val.casefold() == "spotify":
                    # Enrich from track_meta_cache (fetched artist data)
                    tid = (track.get("uri") or "").split(":")[-1]
                    if tid:
                        meta = self.queue_mgr.track_meta_cache.get(tid) or {}
                        artist_val = (meta.get("artist") or "").strip()
                        if artist_val.casefold() == "spotify":
                            artist_val = ""
                if artist_val:
                    a_lbl = Gtk.Label(label=artist_val)
                    a_lbl.set_xalign(0.0)
                    a_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                    a_lbl.add_css_class("queue-item-artist")
                    info_box.append(a_lbl)

                row.append(info_box)

                play_hint = self._queue_icon("media-playback-start-symbolic")
                play_hint.add_css_class("queue-play-hint")
                play_hint.set_tooltip_text(t("play_pause"))
                row.append(play_hint)

                uri = track.get("uri", "")
                click = Gtk.GestureClick()
                click.connect("released", lambda g, n, x, y, u=uri: self._on_queue_track_clicked(u))
                row.add_controller(click)
                self._queue_rows[uri] = (row, play_hint)

                self.queue_list_box.append(row)

        # A picked track wins over hover. Otherwise preserve any manual scrolling.
        force_center = getattr(self, "_force_queue_center", False)
        self._force_queue_center = False
        if force_center or not (self.is_queue_hovered or self._user_scrolled_queue):
            self._user_scrolled_queue = False
            self._center_after_layout(animate=force_center)
        elif vadj and saved_scroll_y > 0:
            def _restore_scroll():
                self._ignore_scroll_event = True
                try:
                    vadj.set_value(saved_scroll_y)
                finally:
                    self._ignore_scroll_event = False
                return False
            GLib.idle_add(_restore_scroll)

        # Cleanly hide spinner when queue list rebuild finishes
        def _show_list_and_hide_spinner():
            self.hide_queue_loading()
            return False
        GLib.idle_add(_show_list_and_hide_spinner)

    def _on_poll_window_state(self):
        if self.motion.moving or self._choosing_theme() or time.time() < self._window_poll_pause_until:
            return True

        surface = self.get_surface()
        own_xid = surface.get_xid() if isinstance(surface, GdkX11.X11Surface) else 0
        # Spotify counts as "on screen" only when it is focused or really visible, not when it is
        # merely restored but buried under other windows.
        sp_active = is_spotify_active()
        sp_on_screen = sp_active or spotify_visible_fraction(own_xid) >= self.SPOTIFY_VISIBLE_THRESHOLD
        # An explicit show keeps the HUD up while Spotify is merely visible somewhere on screen,
        # but never once the user is actually working in the Spotify window.
        forced_show = time.time() < self._forced_show_until and not sp_active
        if sp_on_screen and self.get_visible():
            reasons = (self.is_hovered, self.is_scrubbing, forced_show)
            if reasons != getattr(self, "_last_hide_reasons", None):
                self._last_hide_reasons = reasons
                dlog(f"poll: spotify on screen (active={sp_active}) while HUD visible; "
                     f"hovered={reasons[0]} scrubbing={reasons[1]} forced={reasons[2]} pinned={self.is_pinned}")
        else:
            self._last_hide_reasons = None

        if sp_on_screen:
            # If Spotify desktop is open on screen, hide the mini player (unless user is actively scrubbing or hovering it,
            # or the HUD was just explicitly shown by a user action such as a media key)
            if self.get_visible() and not self.is_hovered and not self.is_scrubbing and not forced_show:
                self._cancel_hide_timer()
                self._cancel_fade()
                self._was_pinned_before_spotify = self.is_pinned
                self._hidden_due_to_spotify = True
                dlog("poll: hiding HUD because Spotify is on screen")
                self.set_visible(False)
        else:
            # Spotify desktop is minimized or closed
            if getattr(self, "_hidden_due_to_spotify", False):
                self._hidden_due_to_spotify = False
                was_pinned = getattr(self, "_was_pinned_before_spotify", False)
                self._was_pinned_before_spotify = False
                # Reopen ONLY if the mini player was pinned! If not pinned, do not reopen.
                if self.is_pinned or was_pinned:
                    if was_pinned and not self.is_pinned:
                        self.set_pinned(True)
                    self.show_osd(force=True)

        # If mini player is minimized by window manager or system, unpin it
        surface = self.get_surface()
        if surface and isinstance(surface, Gdk.Toplevel):
            if surface.get_state() & Gdk.ToplevelState.MINIMIZED:
                if self.is_pinned:
                    self.set_pinned(False)
        if isinstance(surface, GdkX11.X11Surface):
            my_xid = surface.get_xid()
            if is_window_minimized(my_xid):
                if self.is_pinned:
                    self.set_pinned(False)

            # Check if pointer physically left the window to fix stuck is_hovered
            if self.get_visible() and not self.is_pinned:
                pointer_inside = self._pointer_inside_player(my_xid)
                if not pointer_inside:
                    if self.is_hovered:
                        self.is_hovered = False
                    if not self.hide_timer_id and not self.is_scrubbing and self.get_opacity() > 0.9:
                        self._schedule_hide(3500)

        # Track window position for saving when visible
        if self.get_visible():
            surface = self.get_surface()
            if isinstance(surface, GdkX11.X11Surface):
                xid = surface.get_xid()
                pos = get_window_pos(xid)
                if pos:
                    cur_x, cur_y = pos
                    if cur_x > 0 and cur_y > 0 and (cur_x != self.saved_x or cur_y != self.saved_y):
                        self.saved_x = cur_x
                        self.saved_y = cur_y
                        self._save_config()

        # Check for Spotify language changes every 1 second (5 * 200ms)
        self._lang_poll_counter = getattr(self, "_lang_poll_counter", 0) + 1
        if self._lang_poll_counter >= 5:
            self._lang_poll_counter = 0
            new_lang = i18n.detect_spotify_language()
            if new_lang != i18n.get_current_language():
                print(f"[i18n] Spotify language changed from {i18n.get_current_language()} to {new_lang}. Auto-restarting...")
                i18n.set_language(new_lang)
                self._restart_app()

        return True

    def _restart_app(self):
        try:
            self._save_config()
            self.set_visible(False)
            python = sys.executable
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")
            os.execv(python, [python, script] + sys.argv[1:])
        except Exception as e:
            print(f"Failed to auto-restart: {e}")

    def _on_shuffle_clicked(self, button=None):
        self.mpris.toggle_shuffle()
        self._update_playback_options_ui()
        if getattr(self, "is_queue_open", False):
            self.show_queue_loading(duration_ms=1500)
        self._rebuild_queue_ui(order_changed=True)

    def _on_repeat_clicked(self, button=None):
        old_loop = getattr(self.mpris, "loop_status", "None")
        self.mpris.cycle_loop_status()
        new_loop = getattr(self.mpris, "loop_status", "None")
        self._last_loop_status = new_loop
        self._update_playback_options_ui()
        if old_loop != new_loop:
            if getattr(self, "is_queue_open", False):
                self.show_queue_loading(duration_ms=1500)
            self._rebuild_queue_ui(order_changed=True)

    def _on_mpris_options_changed(self, shuffle, loop_status):
        old_loop = getattr(self, "_last_loop_status", None)
        old_shuffle = getattr(self, "_last_shuffle_status", None)
        self._last_loop_status = loop_status

        if self._queue_nav is not None:
            # Shuffle is toggled temporarily while walking to a queue entry
            return

        self._last_shuffle_status = shuffle
        GLib.idle_add(self._update_playback_options_ui)
        mode_changed = (old_loop is not None and old_loop != loop_status) or (old_shuffle is not None and old_shuffle != shuffle)
        if mode_changed:
            def _refresh():
                if getattr(self, "is_queue_open", False):
                    self.show_queue_loading(duration_ms=1500)
                self._rebuild_queue_ui(order_changed=True)
                return False
            GLib.idle_add(_refresh)

    def _update_playback_options_ui(self):
        if not hasattr(self, "shuffle_btn") or not hasattr(self, "repeat_btn"):
            return

        # 1. Shuffle state
        is_shuffled = bool(self.mpris.shuffle)
        if is_shuffled:
            self.shuffle_btn.add_css_class("active-control")
            self.shuffle_btn.set_tooltip_text(t("shuffle_enabled"))
        else:
            self.shuffle_btn.remove_css_class("active-control")
            self.shuffle_btn.set_tooltip_text(t("shuffle_disabled"))

        # 2. Repeat state (3 modes: None, Playlist, Track)
        loop = getattr(self.mpris, "loop_status", "None")
        if loop == "Track":
            self._set_button_icon(self.repeat_btn, "media-playlist-repeat-song-symbolic")
            self.repeat_btn.add_css_class("active-control")
            self.repeat_btn.set_tooltip_text(t("repeat_track"))
        elif loop == "Playlist":
            self._set_button_icon(self.repeat_btn, "media-playlist-repeat-symbolic")
            self.repeat_btn.add_css_class("active-control")
            self.repeat_btn.set_tooltip_text(t("repeat_playlist"))
        else:
            self._set_button_icon(self.repeat_btn, "media-playlist-repeat-symbolic")
            self.repeat_btn.remove_css_class("active-control")
            self.repeat_btn.set_tooltip_text(t("repeat_none"))

    def _update_ui_strings(self):
        self.vol_btn.set_tooltip_text(t("mute_unmute"))
        self.vol_scale.set_tooltip_text(t("spotify_volume"))
        self.cover_box.set_tooltip_text(t("focus_spotify"))
        self.queue_btn.set_tooltip_text(t("queue_tooltip"))
        self.pin_btn.set_tooltip_text(t("pin_on") if self.is_pinned else t("pin_off"))
        self.raise_btn.set_tooltip_text(t("open_spotify"))
        if hasattr(self, "min_btn"):
            self.min_btn.set_tooltip_text(t("minimize_player"))
        self.close_btn.set_tooltip_text(t("close_player"))
        self.prev_btn.set_tooltip_text(t("prev_track"))
        self.play_btn.set_tooltip_text(t("play_pause"))
        self.next_btn.set_tooltip_text(t("next_track"))
        if hasattr(self, "q_refresh_btn"):
            self.q_refresh_btn.set_tooltip_text(t("refresh_queue"))
        if hasattr(self, "q_close_btn"):
            self.q_close_btn.set_tooltip_text(t("collapse_queue"))
        if hasattr(self, "off_title"):
            self.off_title.set_text(t("offline_title"))
        if hasattr(self, "launch_btn"):
            self.launch_btn.set_label(t("launch_spotify"))
        self._update_volume_icon(self.current_volume)
        self._update_playback_options_ui()
        self._update_theme_ui()
        self._rebuild_queue_ui()

    def _on_mouse_enter(self, controller, x, y):
        if not self.get_visible() or self.get_opacity() < 0.1:
            return
        self.is_hovered = True
        self._cancel_hide_timer()
        self._cancel_fade()
        self.set_opacity(1.0)

    def _on_mouse_leave(self, controller):
        self.is_hovered = False
        if not self.is_pinned and not self.is_scrubbing:
            self._schedule_hide(3500)

    def _on_scroll_volume(self, controller, dx, dy):
        if self.is_queue_open:
            return False
        return self._do_volume_scroll(dy)

    def _on_vol_box_scroll(self, controller, dx, dy):
        return self._do_volume_scroll(dy)

    def _do_volume_scroll(self, dy):
        delta = -0.04 if dy > 0 else 0.04
        new_vol = max(0.0, min(1.0, self.current_volume + delta))
        self.current_volume = new_vol
        self.vol_scale.set_value(new_vol * 100)
        self.mpris.set_volume(new_vol)
        self._update_volume_icon(new_vol)
        self.show_osd(2500)
        return True

    def _on_scale_change_value(self, scale, scroll, value):
        self.is_scrubbing = True
        self.anchor_pos = value
        self.anchor_time = time.time()
        self.scale.set_value(value)
        self.pos_label.set_text(format_time(value))

        if self.seek_timer_id:
            GLib.source_remove(self.seek_timer_id)

        def do_seek():
            self.mpris.set_position(value * 1_000_000)
            self.seek_timer_id = None
            GLib.timeout_add(150, self._clear_scrubbing)
            return False

        self.seek_timer_id = GLib.timeout_add(50, do_seek)
        return False

    def _clear_scrubbing(self):
        self.is_scrubbing = False
        if not self.is_pinned and not self.is_hovered:
            self._schedule_hide(3500)
        return False

    def _on_tick(self):
        if not self.mpris.is_available or getattr(self, "_loading", False):
            return True

        if self.mpris.playback_status == "Playing" and not self.is_scrubbing:
            elapsed = time.time() - self.anchor_time
            curr = min(self.duration_sec, self.anchor_pos + elapsed)
            self.scale.set_value(curr)
            self.pos_label.set_text(format_time(curr))
        # Track ends are handled by Spotify itself; the UI only follows MPRIS.
        return True

    def _on_fast_sync(self):
        if self.motion.moving or not self.mpris.is_available or self.is_scrubbing or self._queue_nav is not None:
            return True

        fresh_us = self.mpris.get_fresh_position()
        if fresh_us >= 0:
            fresh_sec = fresh_us / 1_000_000.0
            predicted = self.anchor_pos + (time.time() - self.anchor_time) if self.mpris.playback_status == "Playing" else self.anchor_pos
            if abs(fresh_sec - predicted) > 1.2:
                self.anchor_pos = fresh_sec
                self.anchor_time = time.time()
                self.scale.set_value(fresh_sec)
                self.pos_label.set_text(format_time(fresh_sec))
            self.last_sync_pos = fresh_sec
        return True

    def _on_mpris_seeked(self, pos_us):
        if not self.mpris.is_available or self.is_scrubbing or getattr(self, "_loading", False):
            return
        fresh_sec = pos_us / 1_000_000.0
        self.anchor_pos = fresh_sec
        self.anchor_time = time.time()
        self.last_sync_pos = fresh_sec
        self.scale.set_value(fresh_sec)
        self.pos_label.set_text(format_time(fresh_sec))

    def _on_user_media_action(self, key="", handled=False):
        """handled=True: Spotify already executed the command (Next/Previous seen on the bus),
        so only the UI reacts. handled=False: the key was delivered to us and must be forwarded."""
        now = time.time()
        if now - getattr(self, "_last_media_key_time", 0.0) < 0.18:
            return
        self._last_media_key_time = now

        key_str = str(key).strip().lower()
        dlog(f"media action key={key_str} handled={handled}")
        if key_str in ("next", "nexttrack", "previous", "prev", "prevtrack"):
            if handled:
                # Someone else skipped (media key, playerctl, ...): abort our own walk, follow Spotify
                self._finish_queue_navigation(reached=False, resync=False)
                self._reset_progress_ui()
                self.show_osd(4500, force=True)
                return
            if key_str in ("next", "nexttrack"):
                self.on_user_next_clicked()
            else:
                self.on_user_prev_clicked()
            return
        elif key_str in ("play", "pause", "playpause"):
            if self.mpris.is_available:
                self.mpris.play_pause()
        elif key_str in ("stop",):
            if self.mpris.is_available:
                self.mpris.pause()

        if self.mpris.is_available:
            fresh_us = self.mpris.get_fresh_position()
            if fresh_us >= 0:
                fresh_sec = fresh_us / 1_000_000.0
                self.anchor_pos = fresh_sec
                self.anchor_time = time.time()
                self.scale.set_value(fresh_sec)
                self.pos_label.set_text(format_time(fresh_sec))

        self.show_osd(4500, force=True)

    def show_osd(self, duration_ms=4500, force=False):
        # If user is working actively in Spotify, do NOT pop up unless forced
        try:
            caller = sys._getframe(1).f_code.co_name
        except Exception:
            caller = "?"
        if not force and is_spotify_active():
            dlog(f"show_osd skipped (spotify active) caller={caller}")
            return
        dlog(f"show_osd force={force} dur={duration_ms} caller={caller} pinned={self.is_pinned}")
        if force:
            # Explicit user action: keep the HUD up for its display time even if Spotify is on screen
            self._forced_show_until = time.time() + duration_ms / 1000.0

        self._cancel_fade()
        self.set_opacity(1.0)
        self.set_visible(True)
        surface = self.get_surface()
        if surface and isinstance(surface, Gdk.Toplevel) and (surface.get_state() & Gdk.ToplevelState.MINIMIZED):
            self.unminimize()
        elif isinstance(surface, GdkX11.X11Surface) and is_window_minimized(surface.get_xid()):
            self.unminimize()
        self.present()

        surface = self.get_surface()
        if isinstance(surface, GdkX11.X11Surface):
            xid = surface.get_xid()
            set_window_motif_hints(xid)
            set_window_always_above(xid, True)
            if self.saved_x is not None and self.saved_y is not None:
                move_window_to(xid, self.saved_x, self.saved_y)
            if not self._pointer_inside_player(xid):
                self.is_hovered = False

        if not self.is_pinned:
            if not self.is_hovered and not self.is_scrubbing:
                self._schedule_hide(duration_ms)

        if self.is_queue_open:
            self._user_scrolled_queue = False
            self._center_after_layout()

    def _schedule_hide(self, duration_ms):
        self._cancel_hide_timer()
        if not self._choosing_theme():
            self.hide_timer_id = GLib.timeout_add(duration_ms, self._on_autohide_timer)

    def _cancel_hide_timer(self):
        if self.hide_timer_id:
            GLib.source_remove(self.hide_timer_id)
            self.hide_timer_id = None

    def _cancel_fade(self):
        if self.fade_timer_id:
            GLib.source_remove(self.fade_timer_id)
            self.fade_timer_id = None

    def _on_autohide_timer(self):
        self.hide_timer_id = None
        if self.is_pinned or self.is_hovered or self.is_scrubbing or self._choosing_theme():
            return False

        self._start_fade_out()
        return False

    def _start_fade_out(self):
        self._cancel_fade()
        step = 0
        total_steps = 10

        def fade_step():
            nonlocal step
            if self.is_pinned or self.is_hovered or self.is_scrubbing or self._choosing_theme():
                self.set_opacity(1.0)
                self.fade_timer_id = None
                return False

            step += 1
            t = step / float(total_steps)
            if t >= 1.0:
                dlog("autohide: faded out")
                self.set_opacity(0.0)
                self.set_visible(False)
                self.fade_timer_id = None
                self.is_hovered = False
                self.is_scrubbing = False
                return False

            ease = t * t * (3.0 - 2.0 * t)
            opacity = max(0.0, 1.0 - ease)
            self.set_opacity(opacity)
            return True

        self.fade_timer_id = GLib.timeout_add(20, fade_step)

    def hide_osd_immediate(self):
        self._cancel_hide_timer()
        self._cancel_fade()
        self.is_hovered = False
        self.is_scrubbing = False
        self.set_visible(False)

    def _on_key_pressed(self, controller, keyval, keycode, state):
        if keyval == Gdk.KEY_Escape and self.center_stack.get_visible_child_name() == "themes":
            self._close_theme_picker()
            return True
        if (state & Gdk.ModifierType.CONTROL_MASK) and (keyval in (Gdk.KEY_q, Gdk.KEY_Q)):
            self._on_quit_app()
            return True
        return False

    def _on_close_request(self, window):
        self._on_quit_app()
        return False

    def _on_minimize_clicked(self, button=None):
        if self.is_pinned:
            self.set_pinned(False)
        self.hide_osd_immediate()

    def _on_close_clicked(self, button=None):
        self._on_quit_app()

    def _on_quit_app(self):
        if hasattr(self, "queue_mgr") and self.queue_mgr:
            self.queue_mgr.save_cache()
        if hasattr(self, "mpris") and self.mpris:
            self.mpris.close()
        app = self.get_application()
        if app:
            app.quit()
        else:
            self.close()
            sys.exit(0)

    def set_pinned(self, pinned: bool):
        self.is_pinned = bool(pinned)
        if not self.is_pinned:
            self._was_pinned_before_spotify = False
        self._save_config()
        self._cancel_hide_timer()
        self._cancel_fade()
        self.set_opacity(1.0)

        surface = self.get_surface()
        if isinstance(surface, GdkX11.X11Surface):
            xid = surface.get_xid()
            set_window_always_above(xid, True)

        if self.is_pinned:
            self.pin_btn.add_css_class("pinned-active")
            self.pin_btn.set_tooltip_text(t("pin_on"))
        else:
            self.pin_btn.remove_css_class("pinned-active")
            self.pin_btn.set_tooltip_text(t("pin_off"))
            self._schedule_hide(3500)

    def _toggle_pin(self, button=None):
        new_state = not self.is_pinned
        self.set_pinned(new_state)

    def _launch_spotify(self, button):
        try:
            subprocess.Popen(["spotify"])
        except Exception as e:
            print(f"Error launching spotify: {e}")

    def _on_availability_changed(self, available):
        GLib.idle_add(self._update_availability_ui, available)

    def _update_availability_ui(self, available):
        if available:
            self.stack.set_visible_child_name("player")
            self._apply_metadata(track_changed=True)
            if self.is_pinned or self.get_visible():
                self.show_osd(4500)
        else:
            self.stack.set_visible_child_name("offline")
            self.visualizer.set_playing(False)
        return False

    def _on_metadata_updated(self, track_changed=False, is_user_action=False):
        GLib.idle_add(lambda: self._apply_metadata(track_changed=track_changed, is_user_action=is_user_action))

    def _apply_metadata(self, track_changed=False, is_user_action=False):
        if not self.mpris.is_available:
            self.stack.set_visible_child_name("offline")
            return False

        if self._queue_nav is not None:
            # Walking through intermediate tracks to a queue entry: keep the target on screen,
            # the final state is applied when the walk finishes.
            return False

        self.stack.set_visible_child_name("player")
        self.title_label.set_text(self.mpris.title)
        self.title_label.set_tooltip_text(self.mpris.title)

        artist_text = format_artist_and_album(self.mpris.artist, self.mpris.album, self.mpris.title)
        self.artist_label.set_text(artist_text)
        self.artist_label.set_tooltip_text(artist_text)

        new_duration = self.mpris.length_us / 1_000_000.0
        self.duration_sec = new_duration
        self.scale.set_range(0, max(1, self.duration_sec))
        self.dur_label.set_text(format_time(self.duration_sec))

        if track_changed or self.mpris.track_id != self.last_track_id:
            if getattr(self, "is_queue_open", False):
                self.show_queue_loading(duration_ms=1500)
            self._user_scrolled_queue = False
            self.curr_track_duration = new_duration
            self.last_track_id = self.mpris.track_id
            self.anchor_pos = 0.0
            self.anchor_time = time.time()
            self.last_sync_pos = 0.0
            self.scale.set_value(0)
            self.pos_label.set_text("00:00")

            # Update current track in queue (notify inside will trigger debounced _rebuild_queue_ui)
            self.queue_mgr.update_current_track(self.mpris.title, self.mpris.artist, self.mpris.track_uri, album=self.mpris.album)
        else:
            fresh_us = self.mpris.get_fresh_position()
            self.anchor_pos = fresh_us / 1_000_000.0
            self.anchor_time = time.time()
            self.last_sync_pos = self.anchor_pos
            self.scale.set_value(self.anchor_pos)
            self.pos_label.set_text(format_time(self.anchor_pos))

        path = self.mpris.local_art_path
        if path and not os.path.isfile(path):
            path = None
        if path != getattr(self, "_displayed_art_path", None):
            self._displayed_art_path = path
            self.theme_mgr.set_cover(path)
            if path:
                try:
                    pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, 256, 256, True)
                    self.cover_pic.set_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))
                except Exception:
                    self.cover_pic.set_filename(path)
            else:
                self.cover_pic.set_paintable(None)

        self._apply_status(self.mpris.playback_status)

        if is_user_action:
            self.show_osd(4500)

        return False

    def _on_status_updated(self, status, is_user_action=False):
        GLib.idle_add(lambda: self._apply_status_and_osd(status, is_user_action))

    def _apply_status_and_osd(self, status, is_user_action):
        if getattr(self, "_loading", False):
            return False
        self._apply_status(status)
        if status == "Playing":
            fresh_us = self.mpris.get_fresh_position()
            self.anchor_pos = fresh_us / 1_000_000.0
            self.anchor_time = time.time()
            self.last_sync_pos = self.anchor_pos
        elif status in ("Paused", "Stopped"):
            self.anchor_pos = self.scale.get_value()

        if is_user_action:
            self.show_osd(4500)
        return False

    def _sync_queue_status(self):
        if self.queue_status_label is not None:
            playing = self.play_btn.has_css_class("playing")
            icon = "audio-speakers-symbolic" if playing else "media-playback-pause-symbolic"
            self.queue_status_icon.set_from_icon_name(self._icon_name(icon))
            self.queue_status_label.set_text(t("playing" if playing else "paused"))

    def _apply_status(self, status):
        is_playing = (status == "Playing")

        if is_playing:
            self._set_button_icon(self.play_btn, "media-playback-pause-symbolic")
            self.play_btn.set_tooltip_text(t("pause"))
            self.play_btn.add_css_class("playing")
            if hasattr(self, "visualizer"):
                self.visualizer.set_playing(True)
        else:
            self._set_button_icon(self.play_btn, "media-playback-start-symbolic")
            self.play_btn.set_tooltip_text(t("play"))
            self.play_btn.remove_css_class("playing")
            if hasattr(self, "visualizer"):
                self.visualizer.set_playing(False)

        self._sync_queue_status()
        return False

class SpotifyMiniApp(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id="com.github.vibe.spotifymini",
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE
        )
        self.win = None
        self.add_main_option("next", ord("n"), GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Skip to next track", None)
        self.add_main_option("prev", ord("p"), GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Skip to previous track", None)
        self.add_main_option("play-pause", ord("t"), GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Toggle play/pause", None)
        self.add_main_option("show", ord("s"), GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Show mini player HUD", None)
        self.add_main_option("hide", ord("h"), GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Hide mini player HUD", None)
        self.add_main_option("toggle-visible", ord("v"), GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Toggle window visibility", None)

    def do_command_line(self, command_line):
        options = command_line.get_options_dict()
        self.activate()
        if not self.win:
            command_line.set_exit_status(1)
            command_line.done()
            return 1

        if options.contains("next"):
            GLib.idle_add(self.win.on_user_next_clicked)
            GLib.idle_add(lambda: self.win.show_osd(4500, force=True))
        elif options.contains("prev"):
            GLib.idle_add(self.win.on_user_prev_clicked)
            GLib.idle_add(lambda: self.win.show_osd(4500, force=True))
        elif options.contains("play-pause"):
            GLib.idle_add(self.win.mpris.play_pause)
            GLib.idle_add(lambda: self.win.show_osd(4500, force=True))
        elif options.contains("show"):
            GLib.idle_add(lambda: self.win.show_osd(4500, force=True))
        elif options.contains("hide"):
            GLib.idle_add(self.win.hide_osd_immediate)
        elif options.contains("toggle-visible"):
            GLib.idle_add(lambda: self.win.hide_osd_immediate() if (self.win.get_visible() and self.win.get_opacity() > 0.1) else self.win.show_osd(4500, force=True))
        else:
            GLib.idle_add(lambda: self.win.show_osd(4500, force=True))
        command_line.set_exit_status(0)
        command_line.done()
        return 0

    def do_activate(self):
        if not self.win:
            # Runs once: every CLI call (--next, --show, ...) activates the app again, and re-adding
            # the stylesheet or forcing dark here would stack providers and undo the light theme.
            style_mgr = Adw.StyleManager.get_default()
            style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)

            css_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "style.css")
            if os.path.exists(css_path):
                provider = Gtk.CssProvider()
                provider.load_from_path(css_path)
                Gtk.StyleContext.add_provider_for_display(
                    Gdk.Display.get_default(),
                    provider,
                    Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                )

            self.hold()
            self.win = SpotifyMiniWindow(application=self)
        else:
            self.win.show_osd(4500, force=True)

if __name__ == "__main__":
    GLib.set_prgname("com.github.vibe.spotifymini")
    GLib.set_application_name("Spotify Mini Player")
    app = SpotifyMiniApp()
    app.run(sys.argv)

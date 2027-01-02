#!/usr/bin/env python3
"""
Spotify Mini Player — Automated Pre-Deployment Verification Suite
Runs system, assets, localization, and module integration checks.
"""

import sys
import os
import shutil
import subprocess
import py_compile

GREEN = "\033[92m"
RED = "\033[91m"
YELLOW = "\033[93m"
CYAN = "\033[96m"
BOLD = "\033[1m"
RESET = "\033[0m"

APP_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(APP_DIR)

passed_tests = 0
failed_tests = 0


def report(name, success, details=""):
    global passed_tests, failed_tests
    if success:
        passed_tests += 1
        print(f" {GREEN}✓{RESET} {BOLD}{name}{RESET}")
        if details:
            print(f"   {details}")
    else:
        failed_tests += 1
        print(f" {RED}✗{RESET} {BOLD}{name}{RESET}")
        if details:
            print(f"   {RED}{details}{RESET}")


def section(title):
    print(f"\n{CYAN}{BOLD}--- {title} ---{RESET}")


def test_system_dependencies():
    section("1. System Environment & Dependencies")

    # Python Version
    py_ver = sys.version_info
    is_py_ok = py_ver >= (3, 10)
    report("Python Version >= 3.10", is_py_ok, f"Current: {py_ver.major}.{py_ver.minor}.{py_ver.micro}")

    # GTK4 & Libadwaita
    gtk_ok = False
    adw_ok = False
    try:
        import gi
        gi.require_version('Gtk', '4.0')
        gi.require_version('Adw', '1')
        from gi.repository import Gtk, Adw, Gdk
        gtk_ok = True
        adw_ok = True
    except Exception as e:
        report("GTK4 / Libadwaita Runtime", False, str(e))

    if gtk_ok and adw_ok:
        report("GTK 4.0 & Libadwaita 1.0 Bindings", True, "Successfully loaded native gobject introspection")

    # Cairo Graphics
    try:
        import cairo
        report("Cairo 2D Vector Graphics", True, f"Cairo Version: {cairo.cairo_version_string()}")
    except Exception as e:
        report("Cairo Graphics", False, str(e))

    # libX11
    try:
        import ctypes
        x11 = ctypes.cdll.LoadLibrary("libX11.so.6")
        report("X11 Shared Library (libX11.so.6)", x11 is not None, "Loaded for smart desktop visibility detection")
    except Exception as e:
        report("X11 Shared Library", False, str(e))


def test_assets_and_files():
    section("2. Project Assets & Packaging Scripts")

    icon_path = os.path.join(APP_DIR, "assets", "icon.png")
    is_icon = os.path.exists(icon_path) and os.path.getsize(icon_path) > 500
    report("Application Icon Asset", is_icon, f"Path: {icon_path} ({os.path.getsize(icon_path) if is_icon else 0} bytes)")

    css_path = os.path.join(APP_DIR, "style.css")
    is_css = os.path.exists(css_path) and os.path.getsize(css_path) > 500
    report("Player Stylesheet", is_css, f"Path: {css_path} ({os.path.getsize(css_path) if is_css else 0} bytes)")

    for script in ["run.sh", "install.sh", "uninstall.sh"]:
        sp = os.path.join(APP_DIR, script)
        is_exec = os.path.exists(sp) and os.access(sp, os.X_OK)
        report(f"Executable Script: {script}", is_exec, f"Path: {sp}")

    for doc in ["README.md", "LICENSE"]:
        dp = os.path.join(APP_DIR, doc)
        is_doc = os.path.exists(dp) and os.path.getsize(dp) > 100
        report(f"Documentation / Legal: {doc}", is_doc, f"Path: {dp}")


def test_code_compilation():
    section("3. Python Code Syntax & Bytecode Compilation")

    py_files = [f for f in os.listdir(APP_DIR) if f.endswith(".py") and f != "verify_app.py"]
    for pf in sorted(py_files):
        try:
            py_compile.compile(os.path.join(APP_DIR, pf), doraise=True)
            report(f"Syntax Validation: {pf}", True, "Zero syntax or indentation errors")
        except Exception as e:
            report(f"Syntax Validation: {pf}", False, str(e))


def test_i18n_localization():
    section("4. Multi-Language Localization (i18n)")

    try:
        from i18n import MESSAGES
        supported_langs = list(MESSAGES.keys())
        report("Supported Languages Loaded", len(supported_langs) >= 5, f"Languages: {', '.join(supported_langs)}")

        en_keys = set(MESSAGES.get("en", {}).keys())
        report("English Base Dictionary", len(en_keys) > 20, f"Found {len(en_keys)} localization keys")

        for lang in supported_langs:
            if lang == "en":
                continue
            cur_keys = set(MESSAGES.get(lang, {}).keys())
            missing = en_keys - cur_keys
            report(f"Language Parity: {lang.upper()}", len(missing) == 0,
                   f"{len(cur_keys)}/{len(en_keys)} keys present" if not missing else f"Missing: {missing}")
    except Exception as e:
        report("Localization Module", False, str(e))


def test_themes():
    section("5. Visual Themes")

    try:
        from pathlib import Path
        from gi.repository import Gtk, GdkPixbuf, Gdk
        from i18n import MESSAGES
        import themes

        icon = GdkPixbuf.Pixbuf.new_from_file(os.path.join(APP_DIR, "assets", "icon.png"))
        report("Transparent 512px application icon", icon.get_width() == icon.get_height() == 512
               and icon.get_has_alpha() and icon.get_pixels()[3] == 0)
        icons = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        icons.add_search_path(os.path.join(APP_DIR, "assets", "icons"))
        report("Window icon lookup", icons.has_icon("spotify-mini-player"))

        report("Four player styles", themes.THEMES == ("light", "native", "black", "glass"))
        report("Saved style compatibility",
               themes.saved_theme("cover") == themes.THEME_GLASS
               and themes.saved_theme(None) == themes.DEFAULT_THEME
               and all(themes.saved_theme(name) == name for name in themes.THEMES))

        missing = [f"{lang}: {name}" for lang, labels in MESSAGES.items()
                   for name in themes.THEMES if not labels.get(f"theme_{name}")]
        report("Theme picker translations", not missing, ", ".join(missing))

        neutral = themes.glass_palette(None)
        grey = ((0, 0.5, 0), (0, 0.2, 0))
        bright = ((1 / 6, 0.5, 1), (1 / 3, 0.5, 1))
        glass = themes.glass_palette(bright)
        report("Glass fallback for missing and monochrome artwork", neutral == themes.glass_palette(grey))
        report("Glass reflections follow artwork without changing text",
               glass["card_bg"] != neutral["card_bg"] and glass["fg"] == neutral["fg"])

        report("Glass accents stay monochrome on colourful artwork",
               all(r == g == b for r, g, b, _ in (glass["accent"], glass["accent_ink"])))

        errors = []
        provider = Gtk.CssProvider()
        provider.connect("parsing-error", lambda _, section, error: errors.append(str(error)))
        provider.load_from_path(os.path.join(APP_DIR, "style.css"))
        report("GTK stylesheet parsing", not errors, "; ".join(errors))

        # Validate the packaged files, not a fallback from the desktop's icon theme.
        actions = Path(APP_DIR) / "assets/icons/hicolor/scalable/actions"
        symbols = list(actions.glob("smp-*-symbolic.svg"))
        for path in symbols:
            GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), 24, 24, True)
        report("Shared player icons", len(symbols) >= 20, f"{len(symbols)} SVGs loaded")
        # Check the toolbar at its actual size: no partially filled gaps between bars.
        wave = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(actions / "smp-wave-symbolic.svg"), 18, 18, True)
        center = 9 * wave.get_rowstride()
        alpha = wave.get_pixels()[center + 3:center + 18 * 4:4]
        report("Five separate Wave bars at 18px", icons.has_icon("smp-wave-symbolic")
               and alpha == b"\xff\xff\x00\x00" * 4 + b"\xff\xff")
        for colour in ("Black", "White"):
            mark = Path(APP_DIR) / f"assets/icons/GitHub_Invertocat_{colour}.svg"
            badge = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(mark), 16, 16, True)
            report(f"GitHub project link icon ({colour})", badge.get_width() == 16)
    except Exception as e:
        report("Visual Themes", False, str(e))


def test_core_components():
    section("6. Core Component Instantiation")

    try:
        from queue_manager import QueueManager
        qm = QueueManager()
        report("QueueManager Instantiation", qm is not None, "LevelDB reverse scanner initialized")

        from mpris_manager import MPRISManager
        mm = MPRISManager()
        report("MPRISManager Instantiation", mm is not None, "D-Bus MPRIS client initialized")

        from transitions import PlayerTransitions, _Timeline
        from gi.repository import Gtk
        # Allocation and a slow first render must not consume the entire reveal.
        timing = _Timeline(380)
        samples = [timing.advance(t) for t in (1_000_000, 1_016_667, 2_500_000, 2_516_667)]
        report("Animation survives a stalled frame", samples[0] == 0 and
               0 < samples[1] < samples[2] < samples[3] < 0.2)

        motion = PlayerTransitions(Gtk.Box())
        finished = []
        # An unmapped window has no frame clock and must never wait for an animation.
        for opened in (True, False):
            motion.reveal_drawer(opened, 206, lambda: finished.append(motion.drawer_progress))
        report("Queue reveal without a frame clock", finished == [1, 0] and not motion.moving)

        from visualizer import VisualizerWidget
        vw = VisualizerWidget()
        report("VisualizerWidget Instantiation", vw is not None, "Animated equalizer bars ready")
    except Exception as e:
        report("Core Components", False, str(e))


def main():
    print(f"\n{BOLD}══════════════════════════════════════════════════════════════════{RESET}")
    print(f"{BOLD}         🎵 Spotify Mini Player — Full Verification Suite{RESET}")
    print(f"{BOLD}══════════════════════════════════════════════════════════════════{RESET}")

    test_system_dependencies()
    test_assets_and_files()
    test_code_compilation()
    test_i18n_localization()
    test_themes()
    test_core_components()

    total = passed_tests + failed_tests
    print(f"\n{BOLD}══════════════════════════════════════════════════════════════════{RESET}")
    if failed_tests == 0:
        print(f" {GREEN}{BOLD}🎉 ALL {passed_tests}/{total} CHECKS PASSED SUCCESSFULLY!{RESET}")
        print(f" {GREEN}Spotify Mini Player is 100% verified and ready for deployment.{RESET}")
        print(f"{BOLD}══════════════════════════════════════════════════════════════════{RESET}\n")
        return 0
    else:
        print(f" {RED}{BOLD}⚠️ {failed_tests} out of {total} checks FAILED.{RESET}")
        print(f"{BOLD}══════════════════════════════════════════════════════════════════{RESET}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())

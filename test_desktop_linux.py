"""Tests for the Linux desktop layer (pure helpers; no compositor needed).

Run: python test_desktop_linux.py
"""
import os
import subprocess
import sys

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

import pygame

import desktop_linux as linux
from desktop import WindowInfo, perch_spots

MONITOR = {"id": 0, "x": 0, "y": 0, "width": 2240, "height": 1400, "scale": 1.4583334, "transform": 0,
           "reserved": [0, 48, 0, 0], "activeWorkspace": {"id": 4}, "specialWorkspace": {"id": 0}}


def client(address, at, size, **kw):
    return {"address": hex(address), "pid": 1, "mapped": True, "hidden": False, "pinned": False, "fullscreen": 0,
            "floating": False, "focusHistoryID": 0, "workspace": {"id": 4}, "at": at, "size": size, **kw}


def test_monitor_uses_scaled_pixels_and_bar():
    m = linux.parse_monitors([MONITOR])[0]
    assert m["rect"] == (0, 0, 1536, 960) and m["work"] == (0, 48, 1536, 960)


def test_rotated_monitor_swaps_sides():
    m = linux.parse_monitors([{**MONITOR, "transform": 1, "scale": 1}])[0]
    assert m["rect"] == (0, 0, 1400, 2240)


def test_only_windows_on_screen_floating_first():
    rows = linux.visible_clients([
        client(1, [0, 50], [800, 800]),
        client(2, [100, 300], [400, 400], floating=True, focusHistoryID=5),
        client(3, [0, 50], [800, 800], workspace={"id": 2}),
        client(4, [0, 0], [1536, 960], pid=99, pinned=True, floating=True),   # the cat itself
    ], [MONITOR], own_pid=99)
    assert [a for a, _ in rows] == [2, 1]


def test_no_perch_hidden_behind_the_top_bar():
    bar = linux.bar_strips(linux.parse_monitors([MONITOR]))[0]
    windows = [WindowInfo(0, bar, 0), WindowInfo(1, (22, 70, 1514, 938), 1), WindowInfo(2, (200, 400, 800, 900), 2)]
    assert perch_spots(windows[:2], (0, 0, 1536, 960)) == []
    assert perch_spots([windows[0], windows[2]], (0, 0, 1536, 960))[0]["hwnd"] == 2


def test_mouse_only_where_something_is_drawn():
    screen = pygame.Surface((800, 600), pygame.SRCALPHA)
    assert linux.drawn_box(screen).width == 0
    pygame.draw.rect(screen, (255, 165, 0), (100, 100, 90, 90))
    pygame.draw.rect(screen, (255, 250, 244), (500, 400, 60, 40))
    box = linux.drawn_box(screen)
    assert tuple(box) == (100, 100, 460, 340)
    rects = linux.drawn_rects(screen, box)
    assert linux.point_in_rects(145, 145, rects) and linux.point_in_rects(530, 420, rects)
    assert not linux.point_in_rects(350, 300, rects)


def test_windows_never_loads_the_linux_module():
    # Pretend to be Windows with a fake user32: desktop.py must not import desktop_linux
    code = ("import sys, ctypes; from unittest.mock import MagicMock; ctypes.windll = MagicMock(); "
            "ctypes.WINFUNCTYPE = getattr(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE); sys.platform = 'win32'; "
            "import desktop; assert desktop.available() and 'desktop_linux' not in sys.modules; "
            "assert desktop.list_windows.__module__ == 'desktop'")
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "src")
    done = subprocess.run([sys.executable, "-c", code], cwd=src, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)

"""
desktop_linux.py - Linux counterpart of the Windows calls in desktop.py and game.py.

Never imported on Windows. Standard library + pygame only:
  * Overlay: per-pixel transparent X11/XWayland window that only takes the mouse
    where something is drawn (what the color key does on Windows)
  * Hyprland IPC: windows, monitors, cursor, "always on top on every workspace"
  * IdleWatcher: Wayland's ext-idle-notify (WHEN there was input, never WHAT)

Other compositors get the transparent overlay but no window perching or cursor
chasing, because Wayland does not expose that information to applications.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import socket
import struct
import threading
import time
from typing import List, Optional, Tuple

Rect = Tuple[int, int, int, int]

WM_CLASS = "littlecat-overlay"
MIN_WINDOW_SIZE = (200, 100)


# --------------------------------------------------------------------------
# Hyprland IPC
# --------------------------------------------------------------------------

def _socket_path() -> Optional[str]:
    sig, run = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"), os.environ.get("XDG_RUNTIME_DIR")
    return os.path.join(run, "hypr", sig, ".socket.sock") if sig and run else None


def hypr(request: str) -> str:
    """One request to Hyprland; '' if it is not running or does not answer."""
    path = _socket_path()
    if not path:
        return ""
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(0.25)
            s.connect(path)
            s.sendall(request.encode())
            chunks = []
            while True:
                data = s.recv(65536)
                if not data:
                    return b"".join(chunks).decode("utf-8", "replace")
                chunks.append(data)
    except OSError:
        return ""


def _query(what: str, default):
    try:
        return json.loads(hypr("j/" + what))
    except ValueError:
        return default


def available() -> bool:
    return bool(_query("monitors", []))


# --------------------------------------------------------------------------
# Pure helpers (no OS calls - unit tested)
# --------------------------------------------------------------------------

def parse_monitors(data: list) -> List[dict]:
    """Hyprland monitors -> desktop.monitors() format, in layout (scaled) pixels."""
    out = []
    for m in data:
        w, h = m["width"], m["height"]
        if m.get("transform", 0) % 2:      # rotated 90/270 degrees
            w, h = h, w
        x, y = m["x"], m["y"]
        r, b = x + round(w / m["scale"]), y + round(h / m["scale"])
        left, top, right, bottom = m.get("reserved", (0, 0, 0, 0))
        out.append({"rect": (x, y, r, b), "work": (x + left, y + top, r - right, b - bottom),
                    "primary": m.get("id", 0) == 0})
    return out


def visible_clients(clients: list, monitor_data: list, own_pid: int) -> List[Tuple[int, Rect]]:
    """[(address, rect)] of the windows on screen right now, topmost first."""
    shown = set()
    for m in monitor_data:
        shown.add(m["activeWorkspace"]["id"])
        shown.add((m.get("specialWorkspace") or {}).get("id") or None)
    rows = []
    for c in clients:
        if c["pid"] == own_pid or not c["mapped"] or c["hidden"]:
            continue
        if c["workspace"]["id"] not in shown and not c["pinned"]:
            continue
        (x, y), (w, h) = c["at"], c["size"]
        order = (not c["fullscreen"], not c["floating"], c["focusHistoryID"])
        rows.append((order, int(c["address"], 16), (x, y, x + w, y + h)))
    rows.sort()
    return [(address, rect) for _order, address, rect in rows]


def point_in_rects(x, y, rects) -> bool:
    return any(rx <= x < rx + w and ry <= y < ry + h for rx, ry, w, h in rects)


def bar_strips(monitor_list: List[dict]) -> List[Rect]:
    """Top bars (waybar...) are drawn over the cat, so they count as covering windows."""
    return [(m["rect"][0], m["rect"][1], m["rect"][2], m["work"][1])
            for m in monitor_list if m["work"][1] > m["rect"][1]]


# --------------------------------------------------------------------------
# Same functions as desktop.py
# --------------------------------------------------------------------------

_clients_cache: Tuple[float, list] = (-1.0, [])


def _visible() -> List[Tuple[int, Rect]]:
    """Visible windows; cached briefly because a perched cat asks every frame."""
    global _clients_cache
    now = time.monotonic()
    if now - _clients_cache[0] > 0.05:
        _clients_cache = (now, visible_clients(_query("clients", []), _query("monitors", []), os.getpid()))
    return _clients_cache[1]


def cursor_pos() -> Optional[Tuple[int, int]]:
    pos = _query("cursorpos", None)
    return (int(pos["x"]), int(pos["y"])) if pos else None


def left_button_down() -> bool:
    # A drag starts on the cat, and the compositor keeps sending us that drag until the release
    import pygame
    return bool(pygame.display.get_init() and pygame.mouse.get_pressed()[0])


def monitors() -> List[dict]:
    return parse_monitors(_query("monitors", []))


def virtual_screen() -> Optional[Rect]:
    rects = [m["rect"] for m in monitors()]
    if not rects:
        return None
    return (min(r[0] for r in rects), min(r[1] for r in rects),
            max(r[2] for r in rects), max(r[3] for r in rects))


def window_rect(hwnd: int) -> Optional[Rect]:
    return next((rect for address, rect in _visible() if address == hwnd), None)


def client_origin(hwnd: int) -> Tuple[int, int]:
    """Screen position of our own overlay (the only window the game asks about)."""
    for c in _query("clients", []):
        if c["pid"] == os.getpid():
            return tuple(c["at"])
    return 0, 0


def list_windows(exclude=()) -> list:
    from desktop import WindowInfo
    rows = [(0, strip) for strip in bar_strips(monitors())]
    rows += [(a, r) for a, r in _visible() if a not in exclude
             and r[2] - r[0] >= MIN_WINDOW_SIZE[0] and r[3] - r[1] >= MIN_WINDOW_SIZE[1]]
    return [WindowInfo(address, rect, z) for z, (address, rect) in enumerate(rows)]


# --------------------------------------------------------------------------
# Idle time
# --------------------------------------------------------------------------

class IdleWatcher(threading.Thread):
    """Minimal Wayland client for ext_idle_notifier_v1.

    The compositor says "idled" after THRESHOLD_MS without input and "resumed"
    on the next one. No keyboard or pointer object is ever requested, so keys
    and clicks cannot be seen from here.
    """
    THRESHOLD_MS = 50

    def __init__(self):
        super().__init__(daemon=True, name="idle-watcher")
        self.idle_since: Optional[float] = None
        self.tick: Optional[int] = None     # None until the compositor accepted us

    def idle_seconds(self) -> float:
        since = self.idle_since
        return max(0.0, time.monotonic() - since) if since is not None else 0.0

    def run(self):
        try:
            self._listen()
        except (OSError, ValueError, struct.error, KeyError):
            pass
        self.idle_since = self.tick = None  # unknown: never treat the user as away

    @staticmethod
    def _message(obj: int, opcode: int, payload: bytes = b"") -> bytes:
        return struct.pack("=II", obj, ((8 + len(payload)) << 16) | opcode) + payload

    @staticmethod
    def _bind(name: int, interface: str, new_id: int, version: int = 1) -> bytes:
        raw = interface.encode() + b"\0"
        padded = raw + b"\0" * (-len(raw) % 4)
        return IdleWatcher._message(2, 0, struct.pack("=II", name, len(raw)) + padded
                                    + struct.pack("=II", version, new_id))

    def _listen(self):
        path = os.path.join(os.environ["XDG_RUNTIME_DIR"], os.environ["WAYLAND_DISPLAY"])
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(path)
            # ids: 1 display, 2 registry, 3 sync callback, 4 seat, 5 notifier, 6 notification
            s.sendall(self._message(1, 1, struct.pack("=I", 2)) + self._message(1, 0, struct.pack("=I", 3)))
            found, buf = {}, b""
            while True:
                data = s.recv(65536)
                if not data:
                    return
                buf += data
                while len(buf) >= 8:
                    obj, head = struct.unpack_from("=II", buf)
                    size, opcode = head >> 16, head & 0xFFFF
                    if size < 8:
                        return
                    if len(buf) < size:
                        break
                    body, buf = buf[8:size], buf[size:]
                    if obj == 1 and opcode == 0:            # protocol error
                        return
                    if obj == 2 and opcode == 0:            # registry: global
                        name, length = struct.unpack_from("=II", body)
                        version = struct.unpack_from("=I", body, len(body) - 4)[0]
                        found.setdefault(body[8:8 + length - 1].decode(), (name, version))
                    elif obj == 3:                          # every global announced
                        if not {"wl_seat", "ext_idle_notifier_v1"} <= found.keys():
                            return
                        seat, notifier = found["wl_seat"], found["ext_idle_notifier_v1"]
                        # Version 2 can ignore idle inhibitors: a playing video is not user input
                        version = min(2, notifier[1])
                        s.sendall(self._bind(seat[0], "wl_seat", 4)
                                  + self._bind(notifier[0], "ext_idle_notifier_v1", 5, version)
                                  + self._message(5, version, struct.pack("=III", 6, self.THRESHOLD_MS, 4)))
                        self.tick = 0
                    elif obj == 6 and opcode == 0:          # idled
                        self.idle_since = time.monotonic() - self.THRESHOLD_MS / 1000
                    elif obj == 6 and opcode == 1:          # resumed
                        self.idle_since = None
                        self.tick += 1


_watcher: Optional[IdleWatcher] = None


def _idle() -> IdleWatcher:
    global _watcher
    if _watcher is None:
        _watcher = IdleWatcher()
        _watcher.start()
    return _watcher


def idle_seconds() -> float:
    return _idle().idle_seconds()


def last_input_tick() -> Optional[int]:
    return _idle().tick


# --------------------------------------------------------------------------
# Transparent overlay window
# --------------------------------------------------------------------------

class _XVisualInfo(ctypes.Structure):
    _fields_ = [("visual", ctypes.c_void_p), ("visualid", ctypes.c_ulong), ("screen", ctypes.c_int),
                ("depth", ctypes.c_int), ("klass", ctypes.c_int), ("red", ctypes.c_ulong),
                ("green", ctypes.c_ulong), ("blue", ctypes.c_ulong), ("colormap_size", ctypes.c_int),
                ("bits_per_rgb", ctypes.c_int)]


class _XRectangle(ctypes.Structure):
    _fields_ = [("x", ctypes.c_short), ("y", ctypes.c_short),
                ("width", ctypes.c_ushort), ("height", ctypes.c_ushort)]


class Overlay:
    """Create it before pygame.init() (SDL reads its settings there); see create_overlay()."""
    SHAPE_INPUT = 2
    TRUE_COLOR = 4

    def __init__(self):
        self.x11 = ctypes.CDLL("libX11.so.6")
        self.xext = ctypes.CDLL("libXext.so.6")
        self.x11.XOpenDisplay.restype = ctypes.c_void_p
        self.x11.XDefaultScreen.argtypes = [ctypes.c_void_p]
        self.x11.XFlush.argtypes = [ctypes.c_void_p]
        self.x11.XMatchVisualInfo.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                              ctypes.POINTER(_XVisualInfo)]
        self.xext.XShapeCombineRectangles.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.POINTER(_XRectangle), ctypes.c_int, ctypes.c_int, ctypes.c_int]
        self.display = self.x11.XOpenDisplay(None)
        if not self.display:
            raise OSError("no X display")
        info = _XVisualInfo()
        if not self.x11.XMatchVisualInfo(self.display, self.x11.XDefaultScreen(self.display), 32,
                                         self.TRUE_COLOR, ctypes.byref(info)):
            raise OSError("no 32-bit visual")
        os.environ["SDL_VIDEODRIVER"] = "x11"
        os.environ["SDL_VIDEO_X11_WINDOW_VISUALID"] = hex(info.visualid)
        os.environ["SDL_FRAMEBUFFER_ACCELERATION"] = "0"   # the accelerated path drops alpha
        os.environ["SDL_VIDEO_X11_WMCLASS"] = WM_CLASS
        self.window = 0
        self.click_through = False
        self._hypr_target = ""      # our window, once Hyprland knows it
        self._interactive = True
        self._region = None
        self._last_box = None

    # ---- window manager ----
    PROPS = {"border_size": "0", "rounding": "0", "no_blur": "1", "no_shadow": "1", "no_anim": "1", "no_dim": "1"}

    def before_window(self):
        """Register the rules first so the window never flashes, blurs or steals the keyboard."""
        fields = ", ".join(f"{k} = {'0' if v == '0' else 'true'}" for k, v in self.PROPS.items())
        hypr(f'eval hl.window_rule({{ name = "{WM_CLASS}", match = {{ class = "^{WM_CLASS}$" }}, '
             f'float = true, pin = true, no_initial_focus = true, {fields} }})')

    def after_window(self):
        import pygame
        self.window = int(pygame.display.get_wm_info().get("window") or 0)
        self._region = None
        self.set_region([])
        try:
            pygame.Window.from_display_module().always_on_top = True
        except Exception:
            pass   # classic pygame: Hyprland's pin below is enough there
        if not _socket_path():
            return
        for _ in range(20):                      # wait until Hyprland knows the window
            pygame.event.pump()
            mine = [c for c in _query("clients", []) if c["pid"] == os.getpid() and c["class"] == WM_CLASS]
            if mine:
                break
            time.sleep(0.05)
        else:
            return
        self.origin = tuple(mine[0]["at"])
        self._hypr_target = f"window = 'address:{mine[0]['address']}'"
        if not mine[0]["pinned"]:
            hypr(f"dispatch hl.dsp.window.pin({{ {self._hypr_target} }})")
        for prop, value in self.PROPS.items():   # unlike the rule, these survive a config reload
            self._set_prop(prop, value)
        self._interactive = True
        self._set_interactive(False)

    def _set_prop(self, prop, value):
        hypr(f"dispatch hl.dsp.window.set_prop({{ {self._hypr_target}, prop = '{prop}', value = '{value}' }})")

    def _set_interactive(self, on: bool):
        """Hyprland focuses by window box and ignores the X11 input region, so a
        fullscreen overlay would block the desktop: refuse focus unless the
        cursor is over something drawn."""
        if self._hypr_target and on != self._interactive:
            self._interactive = on
            self._set_prop("no_focus", "0" if on else "1")

    def _track_cursor(self):
        if not self._hypr_target or left_button_down():   # never let go in the middle of a drag
            return
        pos = cursor_pos()
        if pos:
            x, y = pos[0] - self.origin[0], pos[1] - self.origin[1]
            self._set_interactive(point_in_rects(x, y, self._region or ()))

    # ---- per frame ----
    def set_region(self, rects):
        """Only these rects receive the mouse; everywhere else it reaches the window below."""
        key = tuple(tuple(r) for r in rects)
        if key == self._region or not self.window:
            return
        self._region = key
        array = (_XRectangle * max(1, len(key)))(*[_XRectangle(*r) for r in key])
        self.xext.XShapeCombineRectangles(self.display, self.window, self.SHAPE_INPUT, 0, 0,
                                          array, len(key), 0, 0)
        self.x11.XFlush(self.display)

    def present(self, screen):
        """Show the frame, sending only the part that changed."""
        import pygame
        box = drawn_box(screen)
        if self.click_through or not box.width:
            self.set_region([])
        else:
            self.set_region(drawn_rects(screen, box))
        self._track_cursor()
        dirty = box.union(self._last_box) if self._last_box and self._last_box.width else box
        if self._last_box is None:
            pygame.display.flip()
        elif dirty.width:
            pygame.display.update(dirty)
        self._last_box = box


def drawn_box(screen):
    """Bounding rect of the non-transparent pixels (numpy: Surface.get_bounding_rect takes ~15 ms here)."""
    import pygame
    rows = pygame.surfarray.pixels2d(screen).T
    ys = rows.any(axis=1).nonzero()[0]
    if not len(ys):
        return pygame.Rect(0, 0, 0, 0)
    top, bottom = int(ys[0]), int(ys[-1]) + 1
    xs = rows[top:bottom].any(axis=0).nonzero()[0]
    return pygame.Rect(int(xs[0]), top, int(xs[-1]) + 1 - int(xs[0]), bottom - top)


def drawn_rects(screen, box, cell: int = 8) -> list:
    """Rects covering everything drawn inside `box`, on a coarse grid (cheap, few rects)."""
    import pygame
    sub = screen.subsurface(box)
    small = pygame.transform.scale(sub, (max(1, box.width // cell), max(1, box.height // cell)))
    sx, sy = box.width / small.get_width(), box.height / small.get_height()
    out = []
    for r in pygame.mask.from_surface(small, 0).get_bounding_rects():
        left, top = int(r.left * sx), int(r.top * sy)
        right, bottom = min(box.width, int(r.right * sx) + 1), min(box.height, int(r.bottom * sy) + 1)
        out.append((box.left + left, box.top + top, right - left, bottom - top))
    return out


def create_overlay() -> Optional[Overlay]:
    """The overlay, or None when there is no X11/XWayland (or SDL's driver was chosen by hand)."""
    if os.environ.get("SDL_VIDEODRIVER"):
        return None
    try:
        return Overlay()
    except (OSError, AttributeError):
        return None


# --------------------------------------------------------------------------
# Text with emoji
# --------------------------------------------------------------------------

_EMOJI = re.compile("([\U0001F000-\U0001FAFF☀-➿⬀-⯿⌚-⏿]"
                    "[️‍\U0001F3FB-\U0001F3FF]*)")


class EmojiFont:
    """Segoe UI Emoji has letters and emoji in one font; Linux needs two.

    Noto Color Emoji only exists at 109 px and has no letters, so emoji are
    scaled down and placed between runs of a normal font.
    """

    def __init__(self, text_path, emoji_path, size):
        import pygame
        self.pygame = pygame
        self.text = pygame.font.Font(text_path, size)
        self.emoji = pygame.font.Font(emoji_path, 109)
        self.side = self.text.get_ascent() + 2
        self.glyphs = {}

    def _glyph(self, char):
        if char not in self.glyphs:
            big = self.emoji.render(char, True, (255, 255, 255)).convert_alpha()
            big = big.subsurface(big.get_bounding_rect())
            if not big.get_width():
                self.glyphs[char] = None
            else:
                k = self.side / max(big.get_size())
                self.glyphs[char] = self.pygame.transform.smoothscale(
                    big, (max(1, round(big.get_width() * k)), max(1, round(big.get_height() * k))))
        return self.glyphs[char]

    def render(self, text, antialias, color, *_):
        parts = []
        for piece in _EMOJI.split(text):
            glyph = self._glyph(piece[0]) if _EMOJI.fullmatch(piece) else None
            if glyph is None and piece:
                glyph = self.text.render(piece.replace("️", ""), antialias, color)
            if glyph is not None:
                parts.append(glyph)
        height = self.text.get_height()
        out = self.pygame.Surface((max(1, sum(p.get_width() for p in parts)), height), self.pygame.SRCALPHA)
        x = 0
        for p in parts:
            out.blit(p, (x, (height - p.get_height()) // 2))
            x += p.get_width()
        return out

    def size(self, text):
        return self.render(text, True, (0, 0, 0)).get_size()

    def get_height(self):
        return self.text.get_height()

    def get_linesize(self):
        return self.text.get_linesize()


def speech_font(size):
    """Font for the cat's voice, or None to keep the game's default."""
    import pygame
    emoji = pygame.font.match_font("notocoloremoji")
    text = next(filter(None, map(pygame.font.match_font,
                                 ("notosans", "dejavusans", "liberationsans", "cantarell"))), None)
    if not emoji:
        return pygame.font.Font(text, size) if text else None
    try:
        return EmojiFont(text, emoji, size)
    except (pygame.error, OSError):
        return pygame.font.Font(text, size)

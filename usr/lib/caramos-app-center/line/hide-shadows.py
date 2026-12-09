#!/usr/bin/env python3
"""Stop LINE's drop-shadow windows from floating over other apps under Wine.

LINE draws each window's shadow (which also acts as its resize border) as
eight thin, untitled, 32-bit popup windows around it. Under Wine/X11 they are
override-redirect, so the window manager can't stack them, and they stay on
top of whatever app you switch to: a "ghost" frame.

This helper unmaps those windows whenever their LINE window is not the active
window, and maps them again while it is, so the border still resizes LINE.
(Making them transparent with an empty X shape is not enough: the compositor
keeps drawing a shadowed ghost box for them.) It exits by itself once LINE has
quit. Pure ctypes against libX11; no dependencies.
"""
import ctypes as C
import ctypes.util
import fcntl
import os
import select
import sys
import time

MAX_THICKNESS = 40      # main windows use ~12 px shadows, dialogs ~20 px
MIN_THICKNESS = 4       # skip LINE's 1x1 helper windows
START_GRACE = 90        # seconds to wait for LINE to start before giving up
EXIT_CHECK = 10         # seconds between "is LINE still running?" checks

x11 = C.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")

Window = C.c_ulong
Atom = C.c_ulong
dpy_t = C.c_void_p

XA_CARDINAL, XA_STRING, XA_WINDOW, XA_WM_NAME, XA_WM_CLASS, XA_WM_TRANSIENT_FOR = 6, 31, 33, 39, 67, 68
SubstructureNotifyMask, PropertyChangeMask = 1 << 19, 1 << 22
IsViewable = 2


class XWindowAttributes(C.Structure):
    _fields_ = [
        ("x", C.c_int), ("y", C.c_int), ("width", C.c_int), ("height", C.c_int),
        ("border_width", C.c_int), ("depth", C.c_int), ("visual", C.c_void_p),
        ("root", Window), ("class_", C.c_int), ("bit_gravity", C.c_int),
        ("win_gravity", C.c_int), ("backing_store", C.c_int),
        ("backing_planes", C.c_ulong), ("backing_pixel", C.c_ulong),
        ("save_under", C.c_int), ("colormap", C.c_ulong), ("map_installed", C.c_int),
        ("map_state", C.c_int), ("all_event_masks", C.c_long),
        ("your_event_mask", C.c_long), ("do_not_propagate_mask", C.c_long),
        ("override_redirect", C.c_int), ("screen", C.c_void_p),
    ]


class XEvent(C.Structure):  # only the type and window fields are read
    _fields_ = [("type", C.c_int), ("pad", C.c_long * 24)]


x11.XOpenDisplay.restype = dpy_t
x11.XOpenDisplay.argtypes = [C.c_char_p]
x11.XDefaultRootWindow.restype = Window
x11.XDefaultRootWindow.argtypes = [dpy_t]
x11.XInternAtom.restype = Atom
x11.XInternAtom.argtypes = [dpy_t, C.c_char_p, C.c_int]
x11.XQueryTree.argtypes = [dpy_t, Window, C.POINTER(Window), C.POINTER(Window),
                           C.POINTER(C.POINTER(Window)), C.POINTER(C.c_uint)]
x11.XGetWindowAttributes.argtypes = [dpy_t, Window, C.POINTER(XWindowAttributes)]
x11.XGetWindowProperty.argtypes = [dpy_t, Window, Atom, C.c_long, C.c_long, C.c_int, Atom,
                                   C.POINTER(Atom), C.POINTER(C.c_int), C.POINTER(C.c_ulong),
                                   C.POINTER(C.c_ulong), C.POINTER(C.c_void_p)]
x11.XFree.argtypes = [C.c_void_p]
x11.XSelectInput.argtypes = [dpy_t, Window, C.c_long]
x11.XPending.argtypes = [dpy_t]
x11.XNextEvent.argtypes = [dpy_t, C.POINTER(XEvent)]
x11.XConnectionNumber.argtypes = [dpy_t]
x11.XFlush.argtypes = [dpy_t]
x11.XSync.argtypes = [dpy_t, C.c_int]
x11.XMapWindow.argtypes = [dpy_t, Window]
x11.XUnmapWindow.argtypes = [dpy_t, Window]

# Windows vanish all the time; never let a BadWindow kill us.
ERRHANDLER = C.CFUNCTYPE(C.c_int, C.c_void_p, C.c_void_p)(lambda d, e: 0)
x11.XSetErrorHandler(ERRHANDLER)


def get_prop(dpy, win, atom, req_type=0, length=1024):
    """Return (format, raw bytes, item count) or None."""
    atype, fmt = Atom(), C.c_int()
    n, after, data = C.c_ulong(), C.c_ulong(), C.c_void_p()
    if x11.XGetWindowProperty(dpy, win, atom, 0, length, 0, req_type, C.byref(atype),
                              C.byref(fmt), C.byref(n), C.byref(after), C.byref(data)) != 0:
        return None
    if not data.value:
        return None
    try:
        if atype.value == 0:
            return None
        size = {8: 1, 16: C.sizeof(C.c_short), 32: C.sizeof(C.c_long)}[fmt.value] * n.value
        return fmt.value, C.string_at(data.value, size), n.value
    finally:
        x11.XFree(data)


def get_window_prop(dpy, win, atom):
    p = get_prop(dpy, win, atom, XA_WINDOW, 1)
    if not p or p[2] < 1:
        return 0
    return C.c_ulong.from_buffer_copy(p[1][:C.sizeof(C.c_ulong)]).value


def children(dpy, win):
    root, parent, kids, n = Window(), Window(), C.POINTER(Window)(), C.c_uint()
    if not x11.XQueryTree(dpy, win, C.byref(root), C.byref(parent), C.byref(kids), C.byref(n)):
        return []
    try:
        return [kids[i] for i in range(n.value)]
    finally:
        if kids:
            x11.XFree(kids)


def line_running():
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read(4096).split(b"\0", 1)[0].lower()
        except OSError:
            continue
        if cmd.endswith(b"\\line.exe") or cmd.endswith(b"/line.exe"):
            return True
    return False


class Watcher:
    def __init__(self):
        self.dpy = x11.XOpenDisplay(None)
        if not self.dpy:
            sys.exit("hide-shadows: cannot open X display")
        self.root = x11.XDefaultRootWindow(self.dpy)
        self.a_active = x11.XInternAtom(self.dpy, b"_NET_ACTIVE_WINDOW", 0)
        self.a_netname = x11.XInternAtom(self.dpy, b"_NET_WM_NAME", 0)
        self.class_cache = {}     # root child -> WM_CLASS bytes
        self.hidden = set()       # shadow windows we unmapped (and may re-map)
        x11.XSelectInput(self.dpy, self.root, SubstructureNotifyMask | PropertyChangeMask)
        x11.XFlush(self.dpy)

    def wm_class(self, win):
        cls = self.class_cache.get(win)
        if cls is None:
            p = get_prop(self.dpy, win, XA_WM_CLASS, XA_STRING)
            cls = p[1].split(b"\0")[0].lower() if p else b""
            self.class_cache[win] = cls
        return cls

    def title(self, win):
        for atom in (XA_WM_NAME, self.a_netname):
            p = get_prop(self.dpy, win, atom)
            if p and p[1].strip(b"\0"):
                return p[1]
        return b""

    def viewable(self, win):
        attrs = XWindowAttributes()
        return bool(x11.XGetWindowAttributes(self.dpy, win, C.byref(attrs))) and attrs.map_state == IsViewable

    def scan(self):
        active = get_window_prop(self.dpy, self.root, self.a_active)
        live = set()
        for win in children(self.dpy, self.root):
            live.add(win)
            if self.wm_class(win) != b"line.exe":
                continue
            attrs = XWindowAttributes()
            if not x11.XGetWindowAttributes(self.dpy, win, C.byref(attrs)):
                continue
            if attrs.depth != 32 or not MIN_THICKNESS <= min(attrs.width, attrs.height) <= MAX_THICKNESS:
                continue
            if self.title(win):
                continue  # titled: a real window, not a shadow
            owner = get_window_prop(self.dpy, win, XA_WM_TRANSIENT_FOR)
            if not owner:
                continue
            shown = attrs.map_state == IsViewable
            if owner != active:
                if shown:
                    x11.XUnmapWindow(self.dpy, win)
                    self.hidden.add(win)
            elif not shown and win in self.hidden and self.viewable(owner):
                # Only re-show what we hid, never what LINE/Wine hid itself.
                x11.XMapWindow(self.dpy, win)
                self.hidden.discard(win)
        for gone in set(self.class_cache) - live:
            del self.class_cache[gone]
        self.hidden &= live
        x11.XFlush(self.dpy)

    def run(self):
        fd = x11.XConnectionNumber(self.dpy)
        ev = XEvent()
        started = time.monotonic()
        seen_line = False
        next_check = 0.0
        self.scan()
        while True:
            now = time.monotonic()
            if now >= next_check:
                next_check = now + EXIT_CHECK
                if line_running():
                    seen_line = True
                elif seen_line or now - started > START_GRACE:
                    return
            if not x11.XPending(self.dpy):
                select.select([fd], [], [], EXIT_CHECK)
            if not x11.XPending(self.dpy):
                continue
            while x11.XPending(self.dpy):
                x11.XNextEvent(self.dpy, C.byref(ev))
            time.sleep(0.03)  # let a burst of events settle, then rescan once
            while x11.XPending(self.dpy):
                x11.XNextEvent(self.dpy, C.byref(ev))
            self.scan()


def main():
    lock_path = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "line-desktop-shadows.lock")
    lock = open(lock_path, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return  # already running
    Watcher().run()


if __name__ == "__main__":
    main()

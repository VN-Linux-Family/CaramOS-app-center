"""The apps the App Center opens get the session's environment, not the App Center's own drawing settings.

renderer.apply() sets GSK_RENDERER=cairo for the App Center where OpenGL would run on the CPU or memory is 8 GB or less, and
gl_off.py adds its flags to GDK_DEBUG and GDK_DISABLE while GTK opens the display. Before this, an app opened with Open (or with the
notification's Open) inherited them: on a computer with 4 GiB of memory and a graphics card, a GTK 4 video player
started with cairo, which copies each OpenGL frame back to memory. Where the session itself draws GTK 4 with cairo
(CaramOS's /etc/X11/Xsession.d/90caramos-gtk4-renderer on a computer without a graphics card driver), the apps get
that, as from the menu, and Flatpak's overrides of the video players still apply.

remember() keeps the session's values of these variables before the App Center changes them; launch_context() and
environ() give them back to what the App Center starts.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, MutableMapping

# The variables the App Center sets for itself (renderer.py, gl_off.py).
OWN = ("GSK_RENDERER", "GDK_DEBUG", "GDK_DISABLE")

_session: dict[str, str | None] | None = None


def remember(environ: Mapping[str, str] | None = None) -> None:
    """Call first, before renderer.apply(); later calls change nothing."""

    global _session
    if _session is None:
        environ = os.environ if environ is None else environ
        _session = {name: environ.get(name) for name in OWN}


def forget() -> None:
    """For tests."""

    global _session
    _session = None


def changes(environ: Mapping[str, str] | None = None) -> dict[str, str | None]:
    """What differs from the session: the session's value, None where the session did not have the variable."""

    if _session is None:
        return {}
    environ = os.environ if environ is None else environ
    return {name: value for name, value in _session.items() if environ.get(name) != value}


def environ(current: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment for a program the App Center starts with subprocess."""

    result: MutableMapping[str, str] = dict(os.environ if current is None else current)
    for name, value in changes(result).items():
        if value is None:
            result.pop(name, None)
        else:
            result[name] = value
    return dict(result)


def launch_context(context):
    """context (a Gio.AppLaunchContext) with the session's values; GIO starts the app with them."""

    for name, value in changes().items():
        if value is None:
            context.unsetenv(name)
        else:
            context.setenv(name, value)
    return context

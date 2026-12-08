"""Centralised `QSettings` factory.

Every GUI module that persists a user preference (theme, hidden columns,
…) goes through `make_settings()`. The preferences live in one INI file per
user, never in the Windows registry: `%APPDATA%\\mellon\\mellon.ini` on
Windows, `~/.config/mellon/mellon.ini` on Linux. Tests monkey-patch `ORG` /
`APP` to a per-test unique suffix and redirect the INI folder, so Qt's
internal settings cache can't leak state across tests.

Earlier versions used Qt's native store (the registry on Windows);
`migrate_native_settings()` moves what they left there into the INI file.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QSettings


ORG = "mellon"
APP = "mellon"


# Requirements: MELLON-EDIT-SRS-318, MELLON-GUI-SRS-134
def make_settings() -> QSettings:
    return QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, ORG, APP)


def _registry_path(*parts: str) -> str:
    return "\\".join(("Software", *parts))


def _native_settings() -> QSettings | None:
    """The native store an earlier version wrote to, or None when it's empty."""
    if sys.platform == "win32":
        # Opening a registry-backed QSettings creates its key, so look first.
        import winreg

        try:
            winreg.OpenKey(winreg.HKEY_CURRENT_USER, _registry_path(ORG, APP)).Close()
        except OSError:
            return None
    native = QSettings(QSettings.Format.NativeFormat, QSettings.Scope.UserScope, ORG, APP)
    return native if native.allKeys() else None


def delete_registry_tree(path: str) -> None:
    """Delete `HKEY_CURRENT_USER\\<path>` and every key under it."""
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_ALL_ACCESS) as key:
        while True:
            try:
                child = winreg.EnumKey(key, 0)
            except OSError:
                break
            delete_registry_tree(f"{path}\\{child}")
    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)


def _delete_registry_keys() -> None:
    """Delete `Software\\<org>\\<app>`, then `Software\\<org>` if nothing else is in it."""
    import winreg

    try:
        delete_registry_tree(_registry_path(ORG, APP))
    except OSError:
        pass  # Qt deletes it itself when a cleared QSettings is destroyed
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, _registry_path(ORG))
    except OSError:
        pass  # already gone, or another app's keys share the org


def migrate_native_settings(target: QSettings | None = None) -> int:
    """Move preferences an earlier version left in the native store.

    Copies every key the INI file doesn't already hold, then empties the
    native store (and, on Windows, deletes its registry keys). When the INI
    file can't be written, the native store is left as it is. Returns the
    number of keys moved.
    """
    native = _native_settings()
    if native is None:
        return 0
    target = target or make_settings()
    keys = native.allKeys()
    for key in keys:
        if not target.contains(key):
            target.setValue(key, native.value(key))
    target.sync()
    if target.status() != QSettings.Status.NoError or not Path(target.fileName()).is_file():
        return 0
    native.clear()
    native.sync()
    del native  # release the registry handle before deleting the key
    if sys.platform == "win32":
        _delete_registry_keys()
    return len(keys)

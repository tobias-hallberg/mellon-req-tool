"""Tests for the `QSettings` factory (`gui/settings.py`)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _native():
    from PySide6.QtCore import QSettings

    from mellon.gui import settings as gui_settings

    return QSettings(
        QSettings.Format.NativeFormat,
        QSettings.Scope.UserScope,
        gui_settings.ORG,
        gui_settings.APP,
    )


def _registry_key_exists(*parts: str) -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    from mellon.gui import settings as gui_settings

    path = "\\".join(("Software", *(parts or (gui_settings.ORG,))))
    try:
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, path).Close()
    except OSError:
        return False
    return True


def test_preferences_are_an_ini_file(qtbot):
    """Preferences go to one INI file per user, never the native store (the
    registry on Windows), even when Qt's default format is native."""
    from PySide6.QtCore import QSettings

    from mellon.gui import settings as gui_settings

    QSettings.setDefaultFormat(QSettings.Format.NativeFormat)
    s = gui_settings.make_settings()

    assert s.format() == QSettings.Format.IniFormat
    assert s.scope() == QSettings.Scope.UserScope
    assert (s.organizationName(), s.applicationName()) == (
        gui_settings.ORG,
        gui_settings.APP,
    )
    s.setValue("probe", "x")
    s.sync()
    assert s.status() == QSettings.Status.NoError
    path = Path(s.fileName())
    assert path.is_file()
    assert path.name == f"{gui_settings.APP}.ini"
    assert path.parent.name == gui_settings.ORG
    assert not _registry_key_exists()
    if sys.platform != "win32":
        assert _native().allKeys() == []


@pytest.mark.skipif(sys.platform == "win32", reason="the native store is the registry")
def test_earlier_native_preferences_move_to_the_ini_file(qtbot):
    from mellon.gui import settings as gui_settings

    native = _native()
    native.setValue("ui/theme", "light")
    native.setValue("grid/widths/DOC/__default/type", 120)
    native.sync()
    target = gui_settings.make_settings()
    target.setValue("ui/theme", "dark")  # a newer value wins
    target.sync()

    assert gui_settings.migrate_native_settings() == 2

    s = gui_settings.make_settings()
    assert s.value("ui/theme") == "dark"
    assert int(s.value("grid/widths/DOC/__default/type")) == 120
    native = _native()
    native.sync()
    assert native.allKeys() == []
    # Nothing left to move the second time.
    assert gui_settings.migrate_native_settings() == 0


def test_no_native_preferences_leaves_no_ini_file(qtbot):
    from mellon.gui import settings as gui_settings

    assert gui_settings.migrate_native_settings() == 0
    assert not Path(gui_settings.make_settings().fileName()).exists()


@pytest.mark.skipif(sys.platform == "win32", reason="the native store is the registry")
def test_native_preferences_stay_when_the_ini_file_cannot_be_written(qtbot, tmp_path):
    from PySide6.QtCore import QSettings

    from mellon.gui import settings as gui_settings

    native = _native()
    native.setValue("ui/theme", "light")
    native.sync()
    # A folder where the INI file should be: it can't be written.
    blocked = tmp_path / "blocked.ini"
    blocked.mkdir()
    target = QSettings(str(blocked), QSettings.Format.IniFormat)

    assert gui_settings.migrate_native_settings(target) == 0

    native = _native()
    native.sync()
    assert native.value("ui/theme") == "light"


@pytest.mark.skipif(sys.platform != "win32", reason="the registry is Windows-only")
def test_earlier_registry_preferences_move_and_the_key_is_deleted(qtbot):
    from mellon.gui import settings as gui_settings

    org = gui_settings.ORG  # unique to this test
    native = _native()
    native.setValue("ui/theme", "light")
    native.setValue("grid/widths/DOC/__default/type", 120)
    native.sync()
    del native
    try:
        assert _registry_key_exists(org)

        assert gui_settings.migrate_native_settings() == 2

        s = gui_settings.make_settings()
        assert s.value("ui/theme") == "light"
        assert int(s.value("grid/widths/DOC/__default/type")) == 120
        assert not _registry_key_exists(org, gui_settings.APP)
        assert not _registry_key_exists(org)
    finally:
        # Never leave a test key behind, even when the test fails.
        if _registry_key_exists(org):
            gui_settings.delete_registry_tree(f"Software\\{org}")


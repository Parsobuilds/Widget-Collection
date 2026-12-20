"""Canonical right-click and system-tray menu builder for all desktop widgets."""

from __future__ import annotations

from dataclasses import dataclass, field
import ctypes
import sys
from typing import Callable, Iterable, Sequence

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import QPoint

from .config import is_linux
from .layout_lock import LayoutLockClient

MENU_STYLE = """
QMenu {
    background-color: #101218;
    color: #F4F7FB;
    border: 1px solid #E0662B;
    border-radius: 6px;
    padding: 4px;
}
QMenu::item {
    padding: 6px 24px 6px 12px;
    border-radius: 4px;
}
QMenu::item:selected {
    background-color: rgba(224, 102, 43, 0.25);
    color: #FFFFFF;
}
QMenu::item:disabled {
    color: #6B7280;
}
QMenu::separator {
    height: 1px;
    background: rgba(245, 154, 99, 0.2);
    margin: 4px 6px;
}
"""

BLUR_PRESETS: tuple[tuple[str, float], ...] = (
    ("No Blur (0px · Crisp)", 0.0),
    ("Light Blur (3px)", 3.0),
    ("Soft Blur (6px)", 6.0),
    ("Medium Blur (12px)", 12.0),
    ("Heavy Frosted Glass (22px)", 22.0),
)

# Canonical relative order of common items verified by widget_core.contract.
CANONICAL_COMMON_ORDER: tuple[str, ...] = (
    "Settings...",
    "Lock Position",
    "Move Widget",
    "Rearrange Desktop Layout (Ctrl+Alt+L)",
    "Global Layout Lock",
    "Opacity",
    "Background & Blur",
    # Platform-specific label: "Start with Windows" or "Start when I sign in"
    "__AUTOSTART__",
    "Quit",
)


def autostart_label() -> str:
    """Platform-appropriate autostart action label."""
    return "Start when I sign in" if is_linux() else "Start with Windows"


def canonical_order_labels() -> tuple[str, ...]:
    """Return CANONICAL_COMMON_ORDER with the platform autostart label resolved."""
    label = autostart_label()
    return tuple(label if item == "__AUTOSTART__" else item for item in CANONICAL_COMMON_ORDER)


@dataclass
class MenuActionDef:
    """Custom widget-specific action slotted into the canonical menu."""

    text: str
    callback: Callable[[], None] | Callable[[bool], None]
    checkable: bool = False
    is_checked: Callable[[], bool] | None = None
    is_visible: Callable[[], bool] | None = None
    is_enabled: Callable[[], bool] | None = None
    tag: str = ""


@dataclass
class MenuSpec:
    """Callbacks and widget-specific items used to build a unified widget menu."""

    is_locked: Callable[[], bool]
    set_locked: Callable[[bool], None]
    on_quit: Callable[[], None]
    on_settings: Callable[[], None] | None = None
    opacity_presets: Sequence[int] = (20, 35, 50, 65, 80, 100)
    get_opacity_percent: Callable[[], int] | None = None
    set_opacity_percent: Callable[[int], None] | None = None
    on_set_blur: Callable[[float], None] | None = None
    on_choose_bg: Callable[[], None] | None = None
    on_reset_bg: Callable[[], None] | None = None
    get_autostart: Callable[[], bool] | None = None
    set_autostart: Callable[[bool], None] | None = None
    layout_lock: LayoutLockClient | None = None
    top_actions: Sequence[MenuActionDef] = field(default_factory=tuple)
    placement_actions: Sequence[MenuActionDef] = field(default_factory=tuple)
    extra_actions: Sequence[MenuActionDef] = field(default_factory=tuple)


@dataclass
class MenuHandles:
    """References to built QMenu and its standard actions."""

    menu: QtWidgets.QMenu
    settings: QtGui.QAction | None
    lock: QtGui.QAction
    move: QtGui.QAction
    rearrange: QtGui.QAction
    global_lock_menu: QtWidgets.QMenu
    global_status: QtGui.QAction
    global_save_lock: QtGui.QAction
    global_unlock: QtGui.QAction
    opacity_menu: QtWidgets.QMenu | None
    bg_menu: QtWidgets.QMenu | None
    autostart: QtGui.QAction | None
    quit: QtGui.QAction
    custom: dict[str, QtGui.QAction]
    sync: Callable[[], None]


def _add_custom_actions(
    menu: QtWidgets.QMenu,
    defs: Iterable[MenuActionDef],
    custom_map: dict[str, QtGui.QAction],
    syncers: list[Callable[[], None]],
) -> None:
    for adef in defs:
        act = menu.addAction(adef.text)
        act.setCheckable(adef.checkable)

        def _make_handler(d: MenuActionDef, a: QtGui.QAction):
            def _handle(*_args) -> None:
                if d.checkable:
                    d.callback(bool(a.isChecked()))  # type: ignore[misc]
                else:
                    d.callback()  # type: ignore[misc]
            return _handle

        if adef.checkable:
            act.triggered.connect(_make_handler(adef, act))
        else:
            act.triggered.connect(_make_handler(adef, act))

        def _make_sync(d: MenuActionDef, a: QtGui.QAction):
            def _sync() -> None:
                if d.is_visible is not None:
                    a.setVisible(bool(d.is_visible()))
                if d.is_enabled is not None:
                    a.setEnabled(bool(d.is_enabled()))
                if d.checkable and d.is_checked is not None:
                    a.blockSignals(True)
                    a.setChecked(bool(d.is_checked()))
                    a.blockSignals(False)
            return _sync

        syncers.append(_make_sync(adef, act))
        key = adef.tag or adef.text
        custom_map[key] = act


def build_widget_menu(spec: MenuSpec, parent: QtWidgets.QWidget | None = None) -> MenuHandles:
    """Construct the canonical dark frosted context/tray menu for a widget."""
    menu = QtWidgets.QMenu(parent)
    menu.setStyleSheet(MENU_STYLE)
    custom_map: dict[str, QtGui.QAction] = {}
    syncers: list[Callable[[], None]] = []
    lock_client = spec.layout_lock or LayoutLockClient()

    # 1. Optional widget-specific primary actions
    if spec.top_actions:
        _add_custom_actions(menu, spec.top_actions, custom_map, syncers)

    # 2. Settings...
    act_settings: QtGui.QAction | None = None
    if spec.on_settings is not None:
        act_settings = menu.addAction("Settings...")
        act_settings.triggered.connect(lambda _c=False: spec.on_settings())  # type: ignore[misc]

    menu.addSeparator()

    # 3. Local position lock / move mode
    act_lock = menu.addAction("Lock Position")
    act_lock.setCheckable(True)
    act_move = menu.addAction("Move Widget")
    act_move.setCheckable(True)

    def _apply_locked(locked: bool) -> None:
        spec.set_locked(bool(locked))
        _sync_lock()

    def _sync_lock() -> None:
        locked = bool(spec.is_locked())
        act_lock.blockSignals(True)
        act_lock.setChecked(locked)
        act_lock.blockSignals(False)
        act_move.blockSignals(True)
        act_move.setChecked(not locked)
        act_move.blockSignals(False)

    act_lock.triggered.connect(lambda checked: _apply_locked(bool(checked)))
    act_move.triggered.connect(lambda checked: _apply_locked(not bool(checked)))
    syncers.append(_sync_lock)

    # 4. Optional placement actions (Always On Top, Snap, Drag on Desktop)
    if spec.placement_actions:
        _add_custom_actions(menu, spec.placement_actions, custom_map, syncers)

    menu.addSeparator()

    # 5. Global desktop layout lock & move mode (distinct from local lock)
    act_rearrange = menu.addAction("Rearrange Desktop Layout (Ctrl+Alt+L)")
    act_rearrange.triggered.connect(lambda _c=False: lock_client.open_rearrange())

    global_menu = menu.addMenu("Global Layout Lock")
    global_menu.setStyleSheet(MENU_STYLE)
    act_g_status = global_menu.addAction("Global layout lock: Checking...")
    act_g_status.setEnabled(False)
    global_menu.addSeparator()
    act_g_lock = global_menu.addAction("Save && Lock Desktop Layout")
    act_g_lock.triggered.connect(lambda _c=False: lock_client.set_global_locked(True))
    act_g_unlock = global_menu.addAction("Unlock Desktop Layout")
    act_g_unlock.triggered.connect(lambda _c=False: lock_client.set_global_locked(False))

    def _sync_global() -> None:
        st = lock_client.status()
        act_rearrange.setEnabled(st.available)
        act_rearrange.setToolTip("" if st.available else f"Unavailable: {st.reason}")
        act_g_status.setText(st.summary_text())
        act_g_lock.setEnabled(st.available)
        act_g_unlock.setEnabled(st.available and st.profile_exists and bool(st.saved_locked or st.locked))

    syncers.append(_sync_global)

    menu.addSeparator()

    # 6. Opacity submenu (preserving each widget's own presets/scale)
    opacity_menu: QtWidgets.QMenu | None = None
    opacity_actions: list[tuple[int, QtGui.QAction]] = []
    if spec.set_opacity_percent is not None and spec.opacity_presets:
        opacity_menu = menu.addMenu("Opacity")
        opacity_menu.setStyleSheet(MENU_STYLE)
        group = QtGui.QActionGroup(opacity_menu)
        group.setExclusive(True)
        for pct in spec.opacity_presets:
            act_op = opacity_menu.addAction(f"{pct}%")
            act_op.setCheckable(True)
            act_op.triggered.connect(lambda _c=False, p=int(pct): spec.set_opacity_percent(p))  # type: ignore[misc]
            group.addAction(act_op)
            opacity_actions.append((int(pct), act_op))

        def _sync_opacity() -> None:
            if spec.get_opacity_percent is None or not opacity_actions:
                return
            current = int(spec.get_opacity_percent())
            nearest = min(opacity_actions, key=lambda pair: abs(pair[0] - current))[0]
            for pct_val, act_op in opacity_actions:
                act_op.blockSignals(True)
                act_op.setChecked(pct_val == nearest)
                act_op.blockSignals(False)

        syncers.append(_sync_opacity)

    # 7. Background & Blur submenu
    bg_menu: QtWidgets.QMenu | None = None
    if any((spec.on_set_blur, spec.on_choose_bg, spec.on_reset_bg)):
        bg_menu = menu.addMenu("Background && Blur")
        bg_menu.setStyleSheet(MENU_STYLE)
        if spec.on_set_blur is not None:
            for label, radius in BLUR_PRESETS:
                act_blur = bg_menu.addAction(label)
                act_blur.triggered.connect(lambda _c=False, r=radius: spec.on_set_blur(r))  # type: ignore[misc]
            if spec.on_choose_bg is not None or spec.on_reset_bg is not None:
                bg_menu.addSeparator()
        if spec.on_choose_bg is not None:
            act_choose = bg_menu.addAction("Choose Background Image...")
            act_choose.triggered.connect(lambda _c=False: spec.on_choose_bg())  # type: ignore[misc]
        if spec.on_reset_bg is not None:
            act_reset = bg_menu.addAction("Reset to Desktop Wallpaper")
            act_reset.triggered.connect(lambda _c=False: spec.on_reset_bg())  # type: ignore[misc]

    # 8. Optional widget-specific extra actions
    if spec.extra_actions:
        menu.addSeparator()
        _add_custom_actions(menu, spec.extra_actions, custom_map, syncers)

    menu.addSeparator()

    # 9. Autostart toggle
    act_autostart: QtGui.QAction | None = None
    if spec.set_autostart is not None:
        act_autostart = menu.addAction(autostart_label())
        act_autostart.setCheckable(True)

        def _toggle_auto(checked: bool) -> None:
            spec.set_autostart(bool(checked))  # type: ignore[misc]
            _sync_auto()

        def _sync_auto() -> None:
            if spec.get_autostart is not None:
                act_autostart.blockSignals(True)
                act_autostart.setChecked(bool(spec.get_autostart()))
                act_autostart.blockSignals(False)

        act_autostart.triggered.connect(_toggle_auto)
        syncers.append(_sync_auto)

    menu.addSeparator()

    # 10. Quit
    act_quit = menu.addAction("Quit")
    act_quit.triggered.connect(lambda _c=False: spec.on_quit())

    def sync_all() -> None:
        for fn in syncers:
            try:
                fn()
            except Exception:
                pass

    menu.aboutToShow.connect(sync_all)
    sync_all()

    return MenuHandles(
        menu=menu,
        settings=act_settings,
        lock=act_lock,
        move=act_move,
        rearrange=act_rearrange,
        global_lock_menu=global_menu,
        global_status=act_g_status,
        global_save_lock=act_g_lock,
        global_unlock=act_g_unlock,
        opacity_menu=opacity_menu,
        bg_menu=bg_menu,
        autostart=act_autostart,
        quit=act_quit,
        custom=custom_map,
        sync=sync_all,
    )


def _activate_popup_foreground(menu: QtWidgets.QMenu) -> None:
    """Bring a popup menu to the foreground so outside clicks dismiss it on Windows."""
    try:
        menu.raise_()
        menu.activateWindow()
        if sys.platform != "win32":
            return
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = int(menu.winId())
        if not hwnd:
            return
        if user32.SetForegroundWindow(hwnd):
            return
        fg_hwnd = int(user32.GetForegroundWindow() or 0)
        if not fg_hwnd or fg_hwnd == hwnd:
            return
        fg_tid = int(user32.GetWindowThreadProcessId(fg_hwnd, None) or 0)
        my_tid = int(kernel32.GetCurrentThreadId() or 0)
        if fg_tid and my_tid and fg_tid != my_tid:
            attached = bool(user32.AttachThreadInput(my_tid, fg_tid, True))
            try:
                user32.SetForegroundWindow(hwnd)
            finally:
                if attached:
                    user32.AttachThreadInput(my_tid, fg_tid, False)
    except Exception:
        pass


def popup_card_menu(menu: QtWidgets.QMenu | None, global_pos: QPoint | None = None) -> None:
    """Popup a widget menu reliably (including from WorkerW-pinned cards)."""
    if menu is None:
        return
    target = global_pos if global_pos is not None else QtGui.QCursor.pos()
    menu.popup(target)
    _activate_popup_foreground(menu)

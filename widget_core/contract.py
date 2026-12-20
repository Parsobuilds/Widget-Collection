"""Contract validators for existing and future desktop widgets."""

from __future__ import annotations

from typing import Sequence

from PySide6 import QtCore, QtGui, QtWidgets

from .config import load_json_config, save_json_config
from .menu import canonical_order_labels
from .registry import WidgetSpec, validate_widget_spec


def extract_menu_labels(menu: QtWidgets.QMenu) -> list[str]:
    """Return visible non-separator action labels in order."""
    return [a.text().replace("&&", "&") for a in menu.actions() if not a.isSeparator() and a.text()]


def validate_menu_contract(menu: QtWidgets.QMenu) -> list[str]:
    """Check that all canonical common labels exist in canonical relative order.

    Returns a list of error strings (empty list means compliant).
    """
    errors: list[str] = []
    labels = extract_menu_labels(menu)
    required = canonical_order_labels()
    last_idx = -1
    for item in required:
        if item not in labels:
            errors.append(f"Missing required menu item: '{item}'")
            continue
        idx = labels.index(item)
        if idx < last_idx:
            errors.append(f"Menu item out of canonical order: '{item}'")
        last_idx = idx
    return errors


def validate_widget_registration(spec: WidgetSpec, lock_module: object | None = None) -> list[str]:
    """Validate spec structure and optional compatibility with ``desktop_layout_lock``."""
    errors: list[str] = []
    try:
        validate_widget_spec(spec)
    except ValueError as exc:
        errors.append(str(exc))
        return errors
    if lock_module is not None and hasattr(lock_module, "widget_key"):
        for proc in spec.process_names:
            got = lock_module.widget_key(proc, spec.window_title)  # type: ignore[attr-defined]
            expected = spec.lock_key(proc)
            if got != expected:
                errors.append(
                    f"desktop_layout_lock.widget_key({proc!r}, {spec.window_title!r}) "
                    f"returned {got!r}, expected {expected!r}"
                )
    return errors


def validate_unknown_key_survival(config_path, save_fn, sentinel_key: str = "_unknown_contract_key") -> list[str]:
    """Confirm saving a widget's config preserves an unknown key."""
    sentinel_val = {"preserved": True, "version": 99}
    initial = load_json_config(config_path)
    initial[sentinel_key] = sentinel_val
    save_json_config(config_path, initial)
    save_fn()
    after = load_json_config(config_path)
    if after.get(sentinel_key) != sentinel_val:
        return [f"Unknown config key '{sentinel_key}' was lost or mutated: {after.get(sentinel_key)!r}"]
    return []


def validate_resize_bounds(
    widget: QtWidgets.QWidget,
    min_size: tuple[int, int],
    max_size: tuple[int, int],
    edges_fn,
) -> list[str]:
    """Ensure ``edges_fn`` recognizes all 8 edge/corner directions and size bounds hold."""
    errors: list[str] = []
    w, h = widget.width(), widget.height()
    probes = {
        "L": (2, h // 2),
        "R": (w - 2, h // 2),
        "T": (w // 2, 2),
        "B": (w // 2, h - 2),
        "LT": (2, 2),
        "RT": (w - 2, 2),
        "LB": (2, h - 2),
        "RB": (w - 2, h - 2),
    }
    for expected, (px, py) in probes.items():
        got = set(edges_fn(px, py))
        if set(expected) != got:
            errors.append(f"Edge probe {expected} at ({px}, {py}) returned {''.join(sorted(got))!r}")
    if widget.width() < min_size[0] or widget.height() < min_size[1]:
        errors.append(f"Widget size {widget.width()}x{widget.height()} below min {min_size}")
    if widget.width() > max_size[0] or widget.height() > max_size[1]:
        errors.append(f"Widget size {widget.width()}x{widget.height()} above max {max_size}")
    return errors


def simulate_mouse_drag(
    widget: QtWidgets.QWidget,
    start: QtCore.QPoint,
    end: QtCore.QPoint,
    button: QtCore.Qt.MouseButton = QtCore.Qt.MouseButton.LeftButton,
) -> None:
    """Deliver synthetic press -> move -> release mouse events to ``widget``."""
    sg = widget.mapToGlobal(start)
    eg = widget.mapToGlobal(end)
    widget.mousePressEvent(
        QtGui.QMouseEvent(
            QtCore.QEvent.Type.MouseButtonPress,
            QtCore.QPointF(start),
            QtCore.QPointF(sg),
            button,
            button,
            QtCore.Qt.KeyboardModifier.NoModifier,
        )
    )
    widget.mouseMoveEvent(
        QtGui.QMouseEvent(
            QtCore.QEvent.Type.MouseMove,
            QtCore.QPointF(end),
            QtCore.QPointF(eg),
            button,
            button,
            QtCore.Qt.KeyboardModifier.NoModifier,
        )
    )
    widget.mouseReleaseEvent(
        QtGui.QMouseEvent(
            QtCore.QEvent.Type.MouseButtonRelease,
            QtCore.QPointF(end),
            QtCore.QPointF(eg),
            button,
            QtCore.Qt.MouseButton.NoButton,
            QtCore.Qt.KeyboardModifier.NoModifier,
        )
    )


def trigger_context_menu(widget: QtWidgets.QWidget, local_pos: QtCore.QPoint) -> QtGui.QContextMenuEvent:
    """Deliver a QContextMenuEvent at ``local_pos`` and return it."""
    event = QtGui.QContextMenuEvent(
        QtGui.QContextMenuEvent.Reason.Mouse,
        local_pos,
        widget.mapToGlobal(local_pos),
    )
    widget.contextMenuEvent(event)
    return event

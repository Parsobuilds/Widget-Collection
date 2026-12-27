from __future__ import annotations

import datetime
from typing import Any, Optional

STALE_AFTER_DAYS = 5

_PRIORITY_LABELS: dict[str, int] = {
    "high": 1,
    "medium": 3,
    "med": 3,
    "normal": 3,
    "low": 5,
}


def _coerce_priority(raw: Any, default: int = 3) -> int:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise ValueError("Invalid priority")
    if isinstance(raw, str):
        s = raw.strip().lower()
        if not s:
            return default
        if s in _PRIORITY_LABELS:
            return _PRIORITY_LABELS[s]
        val = int(s)
    else:
        val = int(raw)
    if not 1 <= val <= 5:
        raise ValueError("Priority must be between 1 and 5")
    return val


def _parse_iso_date(value: Any) -> Optional[datetime.date]:
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        return None


def _is_goal_stale(goal: Any, today: Optional[datetime.date] = None, days: int = STALE_AFTER_DAYS) -> bool:
    ref = today or datetime.date.today()
    touched = _parse_iso_date(getattr(goal, "last_touched", None)) or _parse_iso_date(getattr(goal, "created", None))
    if touched is None:
        return False
    return (ref - touched).days >= days


def _serialize_step_note(note: Any) -> dict[str, Any]:
    if hasattr(note, "to_dict"):
        return dict(note.to_dict())
    if isinstance(note, dict):
        return {"date": str(note.get("date") or ""), "text": str(note.get("text") or "")}
    return {"date": str(getattr(note, "date", "") or ""), "text": str(getattr(note, "text", "") or "")}


def _serialize_time_bound(goal: Any) -> dict[str, Any]:
    tb = getattr(goal, "time_bound", None)
    if tb is None:
        return {"start": "", "end": "", "review_dates": [], "note": ""}
    if hasattr(tb, "to_dict"):
        data = dict(tb.to_dict())
        return {
            "start": str(data.get("start") or ""),
            "end": str(data.get("end") or ""),
            "review_dates": list(data.get("review_dates") or []),
            "note": str(data.get("note") or ""),
        }
    if isinstance(tb, dict):
        return {
            "start": str(tb.get("start") or ""),
            "end": str(tb.get("end") or ""),
            "review_dates": list(tb.get("review_dates") or []),
            "note": str(tb.get("note") or ""),
        }
    return {
        "start": str(getattr(tb, "start", "") or ""),
        "end": str(getattr(tb, "end", "") or ""),
        "review_dates": list(getattr(tb, "review_dates", None) or []),
        "note": str(getattr(tb, "note", "") or ""),
    }


def serialize_goal(g: Any, today: Optional[datetime.date] = None) -> dict[str, Any]:
    tb = _serialize_time_bound(g)
    steps_raw = list(getattr(g, "steps", None) or [])
    steps_out: list[dict[str, Any]] = []
    done_count = 0
    for idx, step in enumerate(steps_raw, start=1):
        is_done = bool(getattr(step, "done", False))
        if is_done:
            done_count += 1
        notes_raw = getattr(step, "notes", None) or []
        steps_out.append({
            "number": idx,
            "text": str(getattr(step, "text", "") or ""),
            "done": is_done,
            "done_date": getattr(step, "done_date", None),
            "stuck": bool(getattr(step, "stuck", False)),
            "learned": str(getattr(step, "learned", "") or ""),
            "notes": [_serialize_step_note(n) for n in notes_raw],
        })

    progress_pct = round(100 * done_count / len(steps_raw)) if steps_raw else 0
    targets_out = [
        dict(t.to_dict()) if hasattr(t, "to_dict") else dict(t)
        for t in (getattr(g, "targets", None) or [])
    ]
    log_out = [
        dict(entry.to_dict()) if hasattr(entry, "to_dict") else dict(entry)
        for entry in (getattr(g, "log", None) or [])
    ]
    measurable = str(getattr(g, "measurable", "") or "")
    status = str(getattr(g, "status", "active") or "active")

    return {
        "id": str(getattr(g, "id", "")),
        "title": str(getattr(g, "title", "")),
        "status": status,
        "priority": int(getattr(g, "priority", 3)),
        "created": str(getattr(g, "created", "") or ""),
        "last_touched": str(getattr(g, "last_touched", "") or ""),
        "is_stale": False if status == "done" else _is_goal_stale(g, today=today),
        "why": str(getattr(g, "why", "") or ""),
        "specific": str(getattr(g, "specific", "") or ""),
        "measurable": measurable,
        "achievable": str(getattr(g, "achievable", "") or ""),
        "relevant": str(getattr(g, "relevant", "") or ""),
        "time_bound": tb,
        "deadline": tb["end"],
        "target": measurable,
        "targets": targets_out,
        "log": log_out,
        "progress_pct": progress_pct,
        "steps": steps_out,
    }


def _compute_todays_focus(gmgr: Any, all_goals: list[Any]) -> Optional[dict[str, Any]]:
    focus_tuple = None
    fn = getattr(gmgr, "todays_focus", None)
    if callable(fn):
        try:
            focus_tuple = fn()
        except TypeError:
            focus_tuple = fn(all_goals)
    else:
        active = [g for g in all_goals if getattr(g, "status", "active") == "active"]
        active.sort(key=lambda g: (int(getattr(g, "priority", 3)), str(getattr(g, "created", ""))))
        for g in active:
            for num, step in enumerate(getattr(g, "steps", None) or [], start=1):
                if not getattr(step, "done", False):
                    focus_tuple = (g, num, step)
                    break
            if focus_tuple is not None:
                break

    if focus_tuple is None:
        return None
    if isinstance(focus_tuple, dict):
        return focus_tuple
    goal, step_num, step = focus_tuple
    return {
        "goal_id": str(getattr(goal, "id", "")),
        "goal_title": str(getattr(goal, "title", "")),
        "step_number": int(step_num),
        "step_text": str(getattr(step, "text", "") or ""),
        "stuck": bool(getattr(step, "stuck", False)),
    }


def serialize_goals_payload(gmgr: Any, include_done: bool = False) -> dict[str, Any]:
    if gmgr is None:
        return {"goals": [], "count": 0, "todays_focus": None}
    all_goals = list(gmgr.load_goals())
    today = gmgr.today_func() if callable(getattr(gmgr, "today_func", None)) else datetime.date.today()
    visible = [g for g in all_goals if include_done or getattr(g, "status", "active") != "done"]
    visible.sort(
        key=lambda g: (
            getattr(g, "status", "active") == "done",
            int(getattr(g, "priority", 3)),
            str(getattr(g, "created", "")),
            str(getattr(g, "id", "")),
        )
    )
    out = [serialize_goal(g, today=today) for g in visible]
    focus = _compute_todays_focus(gmgr, all_goals)
    return {
        "goals": out,
        "count": len(out),
        "todays_focus": focus,
        "today_focus": (
            {
                "title": focus["goal_title"],
                "text": f"{focus['goal_title']} \u00b7 {focus['step_text']}",
            }
            if focus
            else None
        ),
    }


def _today_of(gmgr: Any) -> datetime.date:
    return gmgr.today_func() if callable(getattr(gmgr, "today_func", None)) else datetime.date.today()


def toggle_step(
    gmgr: Any,
    goal_id: str,
    step_number: int,
    done: Optional[bool] = None,
    learned: Optional[str] = None,
) -> tuple[int, dict[str, Any]]:
    if gmgr is None:
        return 503, {"error": "Goals manager unavailable"}
    gid = str(goal_id or "").strip()
    if not gid:
        return 400, {"error": "Missing goal_id"}
    try:
        num = int(step_number)
    except (TypeError, ValueError):
        return 400, {"error": "Invalid step_number"}

    try:
        if done is None:
            goal = gmgr.get_goal(gid)
            if goal is None:
                return 404, {"error": f"No goal with id '{gid}'"}
            if not 1 <= num <= len(goal.steps):
                return 404, {"error": f"Step {num} not found"}
            target_done = not bool(goal.steps[num - 1].done)
        else:
            target_done = bool(done)

        step = gmgr.set_step_done(gid, num, done=target_done, learned=learned)
        updated = gmgr.get_goal(gid)
        return 200, {
            "success": True,
            "done": bool(step.done),
            "done_date": step.done_date,
            "goal": serialize_goal(updated, today=_today_of(gmgr)) if updated else None,
        }
    except KeyError as exc:
        return 404, {"error": str(exc.args[0] if exc.args else exc)}
    except (IndexError, ValueError) as exc:
        return 400, {"error": str(exc)}


def add_goal(gmgr: Any, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    if gmgr is None:
        return 503, {"error": "Goals manager unavailable"}
    if not isinstance(data, dict):
        return 400, {"error": "Invalid goal payload"}

    title = str(data.get("title") or "").strip()
    if not title:
        return 400, {"error": "A goal needs a title."}

    review_dates_raw = data.get("review_dates")
    if isinstance(review_dates_raw, str):
        review_dates = [p.strip() for p in review_dates_raw.split(",") if p.strip()]
    elif isinstance(review_dates_raw, list):
        review_dates = [str(p).strip() for p in review_dates_raw if str(p).strip()]
    else:
        review_dates = None

    try:
        priority = _coerce_priority(data.get("priority", 3))
    except (TypeError, ValueError):
        return 400, {"error": "Invalid priority"}

    end_date = data.get("end") or data.get("deadline") or None
    measurable = str(data.get("measurable") or data.get("target") or "")

    try:
        goal = gmgr.add_goal(
            title=title,
            goal_id=data.get("goal_id") or data.get("id") or None,
            why=str(data.get("why") or ""),
            specific=str(data.get("specific") or ""),
            measurable=measurable,
            achievable=str(data.get("achievable") or ""),
            relevant=str(data.get("relevant") or ""),
            start=data.get("start") or None,
            end=end_date,
            review_dates=review_dates,
            time_note=str(data.get("time_note") or ""),
            priority=priority,
        )
        return 201, {"success": True, "goal": serialize_goal(goal, today=_today_of(gmgr))}
    except ValueError as exc:
        return 400, {"error": str(exc)}


def update_goal_fields(gmgr: Any, goal_id: str, fields: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    if gmgr is None:
        return 503, {"error": "Goals manager unavailable"}
    gid = str(goal_id or "").strip()
    if not gid:
        return 400, {"error": "Missing goal_id"}
    if not isinstance(fields, dict) or not fields:
        return 400, {"error": "No fields provided"}

    try:
        updated = None
        for key, raw_val in fields.items():
            field_name = str(key).strip()
            if field_name == "deadline":
                field_name = "end"
            elif field_name == "target":
                field_name = "measurable"
            elif field_name == "priority":
                val = str(_coerce_priority(raw_val))
                updated = gmgr.set_field(gid, field_name, val)
                continue
            if field_name.lower().replace("_", "-") == "review-dates" and isinstance(raw_val, list):
                val = ", ".join(str(v).strip() for v in raw_val if str(v).strip())
            else:
                val = str(raw_val)
            updated = gmgr.set_field(gid, field_name, val)
        return 200, {
            "success": True,
            "goal": serialize_goal(updated, today=_today_of(gmgr)) if updated else None,
        }
    except KeyError as exc:
        return 404, {"error": str(exc.args[0] if exc.args else exc)}
    except ValueError as exc:
        return 400, {"error": str(exc)}


def add_step(
    gmgr: Any,
    goal_id: str,
    text: str,
    position: Optional[int] = None,
) -> tuple[int, dict[str, Any]]:
    if gmgr is None:
        return 503, {"error": "Goals manager unavailable"}
    gid = str(goal_id or "").strip()
    if not gid:
        return 400, {"error": "Missing goal_id"}
    pos: Optional[int] = None
    if position is not None:
        try:
            pos = int(position)
        except (TypeError, ValueError):
            return 400, {"error": "Invalid position"}
    try:
        step = gmgr.add_step(gid, str(text or ""), position=pos)
        updated = gmgr.get_goal(gid)
        return 201, {
            "success": True,
            "step": step.to_dict(),
            "goal": serialize_goal(updated, today=_today_of(gmgr)) if updated else None,
        }
    except KeyError as exc:
        return 404, {"error": str(exc.args[0] if exc.args else exc)}
    except (IndexError, ValueError) as exc:
        return 400, {"error": str(exc)}


def set_step_stuck(
    gmgr: Any,
    goal_id: str,
    step_number: int,
    stuck: bool = True,
) -> tuple[int, dict[str, Any]]:
    if gmgr is None:
        return 503, {"error": "Goals manager unavailable"}
    gid = str(goal_id or "").strip()
    try:
        num = int(step_number)
    except (TypeError, ValueError):
        return 400, {"error": "Invalid step_number"}
    try:
        step = gmgr.set_step_stuck(gid, num, stuck=bool(stuck))
        updated = gmgr.get_goal(gid)
        return 200, {
            "success": True,
            "stuck": bool(step.stuck),
            "goal": serialize_goal(updated, today=_today_of(gmgr)) if updated else None,
        }
    except KeyError as exc:
        return 404, {"error": str(exc.args[0] if exc.args else exc)}
    except (IndexError, ValueError) as exc:
        return 400, {"error": str(exc)}


def add_step_note(
    gmgr: Any,
    goal_id: str,
    step_number: int,
    text: str,
) -> tuple[int, dict[str, Any]]:
    if gmgr is None:
        return 503, {"error": "Goals manager unavailable"}
    gid = str(goal_id or "").strip()
    try:
        num = int(step_number)
    except (TypeError, ValueError):
        return 400, {"error": "Invalid step_number"}
    try:
        note = gmgr.add_step_note(gid, num, str(text or ""))
        updated = gmgr.get_goal(gid)
        return 200, {
            "success": True,
            "note": _serialize_step_note(note),
            "goal": serialize_goal(updated, today=_today_of(gmgr)) if updated else None,
        }
    except KeyError as exc:
        return 404, {"error": str(exc.args[0] if exc.args else exc)}
    except (IndexError, ValueError) as exc:
        return 400, {"error": str(exc)}


def update_step_log(
    gmgr: Any,
    goal_id: str,
    step_number: int,
    note_text: str = "",
    done: Optional[bool] = None,
) -> tuple[int, dict[str, Any]]:
    if gmgr is None:
        return 503, {"error": "Goals manager unavailable"}
    gid = str(goal_id or "").strip()
    try:
        num = int(step_number)
    except (TypeError, ValueError):
        return 400, {"error": "Invalid step_number"}
    try:
        step = gmgr.update_step_log(gid, num, note_text=str(note_text or ""), done=done)
        updated = gmgr.get_goal(gid)
        return 200, {
            "success": True,
            "step": step.to_dict(),
            "goal": serialize_goal(updated, today=_today_of(gmgr)) if updated else None,
        }
    except KeyError as exc:
        return 404, {"error": str(exc.args[0] if exc.args else exc)}
    except (IndexError, ValueError) as exc:
        return 400, {"error": str(exc)}


def send_step_to_tasks(
    gmgr: Any,
    goal_id: str,
    step_number: Optional[int] = None,
    todo_manager: Optional[Any] = None,
) -> tuple[int, dict[str, Any]]:
    if gmgr is None:
        return 503, {"error": "Goals manager unavailable"}
    gid = str(goal_id or "").strip()
    num: Optional[int] = None
    if step_number is not None:
        try:
            num = int(step_number)
        except (TypeError, ValueError):
            return 400, {"error": "Invalid step_number"}
    try:
        item = gmgr.send_step_to_tasks(gid, step_number=num, todo_manager=todo_manager)
        return 200, {
            "success": True,
            "added": {
                "id": getattr(item, "index", None),
                "text": getattr(item, "text", ""),
                "done": bool(getattr(item, "is_done", False)),
                "date": getattr(item, "added_date", ""),
            },
        }
    except KeyError as exc:
        return 404, {"error": str(exc.args[0] if exc.args else exc)}
    except (IndexError, ValueError) as exc:
        return 400, {"error": str(exc)}


def reorder_goals(gmgr: Any, goal_ids: list[str]) -> tuple[int, dict[str, Any]]:
    if gmgr is None:
        return 503, {"error": "Goals manager unavailable"}
    try:
        ordered = gmgr.reorder_goals(goal_ids)
        today = _today_of(gmgr)
        return 200, {
            "success": True,
            "goals": [serialize_goal(g, today=today) for g in ordered],
        }
    except ValueError as exc:
        return 400, {"error": str(exc)}


def finish_goal(gmgr: Any, goal_id: str) -> tuple[int, dict[str, Any]]:
    if gmgr is None:
        return 503, {"error": "Goals manager unavailable"}
    gid = str(goal_id or "").strip()
    if not gid:
        return 400, {"error": "Missing goal_id"}
    try:
        goal = gmgr.finish_goal(gid)
        return 200, {
            "success": True,
            "goal": serialize_goal(goal, today=_today_of(gmgr)),
        }
    except KeyError as exc:
        return 404, {"error": str(exc.args[0] if exc.args else exc)}
    except ValueError as exc:
        return 400, {"error": str(exc)}


def log_target_entry(
    gmgr: Any,
    goal_id: str,
    target_name: str,
    value: Any,
    date: Optional[str] = None,
    note: str = "",
) -> tuple[int, dict[str, Any]]:
    if gmgr is None:
        return 503, {"error": "Goals manager unavailable"}
    gid = str(goal_id or "").strip()
    tname = str(target_name or "").strip()
    if not gid or not tname:
        return 400, {"error": "Missing goal_id or target_name"}
    try:
        num_val = float(value)
    except (TypeError, ValueError):
        return 400, {"error": "Invalid target value"}
    try:
        entry = gmgr.log_entry(gid, tname, num_val, date=date or None, note=str(note or ""))
        updated = gmgr.get_goal(gid)
        return 200, {
            "success": True,
            "entry": entry.to_dict(),
            "goal": serialize_goal(updated, today=_today_of(gmgr)) if updated else None,
        }
    except KeyError as exc:
        return 404, {"error": str(exc.args[0] if exc.args else exc)}
    except ValueError as exc:
        return 400, {"error": str(exc)}


def undo_goals(gmgr: Any) -> tuple[int, dict[str, Any]]:
    if gmgr is None:
        return 503, {"error": "Goals manager unavailable"}
    undone = bool(gmgr.undo_last_change())
    if not undone:
        return 404, {"success": False, "error": "No backup file found to undo from."}
    return 200, {"success": True, "undone": True}


def reorder_todo(tmgr: Any, item_index: Any, to_position: Any) -> tuple[int, dict[str, Any]]:
    if tmgr is None:
        return 503, {"error": "To-Do manager unavailable"}
    try:
        idx = int(item_index)
        pos = int(to_position)
    except (TypeError, ValueError):
        return 400, {"error": "Invalid item_index or to_position"}
    moved = bool(tmgr.move_item(idx, pos))
    return 200, {"success": True, "moved": moved}


def clear_done_todo(tmgr: Any) -> tuple[int, dict[str, Any]]:
    if tmgr is None:
        return 503, {"error": "To-Do manager unavailable"}
    cleared = int(tmgr.clear_done())
    return 200, {"success": True, "cleared_count": cleared}


def undo_todo(tmgr: Any) -> tuple[int, dict[str, Any]]:
    if tmgr is None:
        return 503, {"error": "To-Do manager unavailable"}
    undone = bool(tmgr.undo_last_change())
    if not undone:
        return 404, {"success": False, "error": "No backup file found to undo from."}
    return 200, {"success": True, "undone": True}


def convert_notes_todo(tmgr: Any) -> tuple[int, dict[str, Any]]:
    if tmgr is None:
        return 503, {"error": "To-Do manager unavailable"}
    converted = int(tmgr.convert_trailing_notes())
    return 200, {"success": True, "converted_count": converted}

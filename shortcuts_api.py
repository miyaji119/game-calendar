"""A read-only import feed for a user-configured Apple Shortcuts workflow.

Calendar names are hints, not identifiers: only the workflow on the user's phone
can select and write to an existing, writable calendar. This server never does.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta

from calendar_core import DataError, Event, GAME_NAMES, SCOPE_NAMES, TYPE_NAMES, UTC, event_display_title


def shortcut_payload(events: list[Event], mode: str = "full", demo: bool = False, title: str | None = None,
                     calendar_name: str | None = None) -> dict:
    if mode not in ("full", "start", "end"):
        raise DataError("mode 必须是 full、start 或 end")
    rows = []
    for event in sorted(events, key=lambda e: (e.start, e.uid)):
        display_title = event_display_title(event, mode, title)
        if event.all_day:
            start = date.fromisoformat(event.start)
            end = date.fromisoformat(event.end)
            if mode == "start":
                end = start + timedelta(days=1)
            elif mode == "end":
                start = end - timedelta(days=1)
            # Floating local midnight preserves the civil date on the iPhone.
            start_value, end_value = start.isoformat() + "T00:00:00", end.isoformat() + "T00:00:00"
            last_day = (end - timedelta(days=1)).isoformat()
        else:
            start, end = event.start_at(), event.end_at()
            if mode != "full":
                start = start if mode == "start" else end
                end = start + timedelta(minutes=15)
            start_value = start.astimezone(UTC).isoformat()
            end_value = end.astimezone(UTC).isoformat()
            last_day = ""
        identity = f"{event.game}:{event.uid}:{mode}"
        # Legacy protocol identifiers must survive project renames for deduplication.
        marker = f"[youqi:v1:{identity}]"
        description = "\n".join(filter(None, [event.description,
            f"参与场景：{SCOPE_NAMES[event.scope]} · 类型：{TYPE_NAMES.get(event.category, event.category)}",
            f"数据源：{event.source}", event.url]))
        content = {"game": event.game, "title": display_title, "start": start_value,
                   "end": end_value, "all_day": event.all_day, "description": description}
        # Content hashes survive cache loss/restarts; modified/sequence do not.
        revision = hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        revision_marker = f"[youqi-revision:{revision}]"
        rows.append({
            "id": identity, "game": event.game,
            "calendar_name": calendar_name or GAME_NAMES.get(event.game, event.game_name),
            "scope": event.scope, "category": event.category,
            "title": display_title, "start": start_value, "end": end_value, "all_day": event.all_day,
            "end_date_inclusive": last_day, "marker": marker, "revision_marker": revision_marker,
            "notes": "\n".join([marker, revision_marker, description]),
        })
    return {"ok": True, "schema_version": 1, "demo": demo, "mode": mode,
            "policy": "upsert_no_delete", "count": len(rows), "events": rows}

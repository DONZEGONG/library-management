"""Librarian edits and deletions of activity log and correction log entries.

The log rows are never changed (the correction log is locked by the
database). Each edit or deletion is saved in log_changes, and the pages show
the logs with those changes applied: edited entries show the new text,
deleted entries are hidden. The original text is always kept.
"""
import json

from .db import now

LOGS = {
    "activity": {"table": "activity_log", "id": "activity_id", "fields": {"details": "Details"}},
    "correction": {"table": "correction_log", "id": "correction_id",
                   "fields": {"original_decision": "Original decision", "human_correction": "Human correction",
                              "reason": "Reason"}},
}


class LogEditError(ValueError):
    pass


def _changes(conn, log: str) -> tuple[dict, set]:
    """Latest edited values and the edit info for each entry, and the deleted entry IDs."""
    edits: dict[int, dict] = {}
    deleted: set[int] = set()
    for c in conn.execute("SELECT * FROM log_changes WHERE log = ? ORDER BY change_id", (log,)):
        if c["action"] == "delete":
            deleted.add(c["entry_id"])
        else:
            e = edits.setdefault(c["entry_id"], {"values": {}})
            e["values"].update(json.loads(c["new_values"] or "{}"))
            e["edited_by"], e["edited_at"] = c["changed_by"], c["changed_at"]
    return edits, deleted


def apply(conn, log: str, rows) -> list[dict]:
    """The log rows as the pages show them."""
    key = LOGS[log]["id"]
    edits, deleted = _changes(conn, log)
    out = []
    for r in rows:
        d = dict(r)
        if d[key] in deleted:
            continue
        e = edits.get(d[key])
        if e:
            d.update(e["values"])
            d["edited_by"], d["edited_at"] = e["edited_by"], e["edited_at"]
        out.append(d)
    return out


def get(conn, log: str, entry_id: int) -> dict:
    spec = LOGS[log]
    row = conn.execute(f"SELECT * FROM {spec['table']} WHERE {spec['id']} = ?", (entry_id,)).fetchone()
    shown = apply(conn, log, [row]) if row is not None else []
    if not shown:
        raise LogEditError(f"No {log} log entry #{entry_id}.")
    return shown[0]


def edit(conn, log: str, entry_id: int, data: dict, user: str) -> bool:
    entry = get(conn, log, entry_id)
    fields = LOGS[log]["fields"]
    new = {f: " ".join(str(data.get(f) or "").split())[:4000] for f in fields}
    if not any(new.values()):
        raise LogEditError("The entry can't be empty. Use Delete to remove it.")
    changed = {f: v for f, v in new.items() if v != (entry.get(f) or "")}
    if not changed:
        return False
    conn.execute(
        "INSERT INTO log_changes (log, entry_id, action, new_values, old_values, changed_by, changed_at)"
        " VALUES (?, ?, 'edit', ?, ?, ?, ?)",
        (log, entry_id, json.dumps(changed), json.dumps({f: entry.get(f) or "" for f in changed}), user, now()),
    )
    conn.commit()
    return True


def delete(conn, log: str, entry_id: int, user: str) -> None:
    entry = get(conn, log, entry_id)
    conn.execute(
        "INSERT INTO log_changes (log, entry_id, action, old_values, changed_by, changed_at)"
        " VALUES (?, ?, 'delete', ?, ?, ?)",
        (log, entry_id, json.dumps({f: entry.get(f) or "" for f in LOGS[log]["fields"]}), user, now()),
    )
    conn.commit()

"""History of desk work: borrowings, returns, renewals, reservations and
referrals, each listed by date with the student's name.

Loans, returns and reservations keep plain dates. Renewals and referrals keep
a UTC timestamp, which is shown and filtered on the school's local date.
"""
import json
from datetime import date, datetime, timedelta, timezone

from . import register

# The school is in India. Timestamps are stored in UTC; a referral made at
# 8:00 in the morning is still on today's date here.
LOCAL = timezone(timedelta(hours=5, minutes=30))

KINDS = {
    "borrow": "Borrowed",
    "return": "Returned",
    "renew": "Renewed",
    "reserve": "Reserved",
    "refer": "Referred",
}


def local_date(stamp: str) -> str:
    """'2026-12-02T03:10:00+00:00' -> '2026-12-02' in school time. Plain dates pass through."""
    if not stamp:
        return ""
    if len(stamp) <= 10:
        return stamp
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return stamp[:10]
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(LOCAL).date().isoformat()


def local_time(stamp: str) -> str:
    if not stamp or len(stamp) <= 10:
        return ""
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(LOCAL).strftime("%H:%M")


def _stamp_range(start: str, end: str) -> tuple[str, str]:
    """A UTC text range wide enough to hold every timestamp whose local date is in start..end."""
    lo = (date.fromisoformat(start) - timedelta(days=1)).isoformat()
    hi = (date.fromisoformat(end) + timedelta(days=1)).isoformat() + "T99"
    return lo, hi


def borrowed(conn, start: str, end: str, today: str) -> list[dict]:
    rows = []
    for r in register.borrowed_between(conn, start, end):
        if r["return_date"]:
            state = "Returned"
        elif r["due_date"] < today:
            state = "Overdue"
        else:
            state = "Out"
        rows.append({**dict(r), "date": r["take_date"][:10], "state": state})
    return rows


def returned(conn, start: str, end: str) -> list[dict]:
    rows = conn.execute(
        "SELECT l.loan_id, l.take_date, l.due_date, l.return_date, l.return_condition, l.renewals,"
        " b.book_id, b.name AS book_name, b.category, b.status,"
        " s.student_id, s.name AS student_name, s.grade"
        " FROM loans l JOIN books b ON b.book_id = l.book_id"
        " JOIN students s ON s.student_id = l.student_id"
        " WHERE l.deleted_at IS NULL AND l.return_date IS NOT NULL"
        " AND l.return_date >= ? AND l.return_date <= ?"
        " ORDER BY l.return_date, b.name, b.book_id",
        (start, end + "T99"),
    ).fetchall()
    out = []
    for r in rows:
        late = r["return_date"][:10] > r["due_date"]
        state = "Damaged" if r["return_condition"] == "damaged" else ("Late" if late else "On time")
        out.append({**dict(r), "date": r["return_date"][:10], "state": state})
    return out


def renewed(conn, start: str, end: str) -> list[dict]:
    lo, hi = _stamp_range(start, end)
    rows = conn.execute(
        "SELECT d.decided_at, d.summary, d.decided_by, d.loan_id, l.due_date, l.renewals, l.return_date,"
        " b.book_id, b.name AS book_name, b.category, b.status,"
        " s.student_id, s.name AS student_name, s.grade"
        " FROM human_decisions d"
        " LEFT JOIN loans l ON l.loan_id = d.loan_id"
        " LEFT JOIN books b ON b.book_id = d.book_id"
        " LEFT JOIN students s ON s.student_id = d.student_id"
        " WHERE d.kind = 'renewal_approval' AND d.decided_at >= ? AND d.decided_at <= ?"
        " ORDER BY d.decided_at",
        (lo, hi),
    ).fetchall()
    out = []
    for r in rows:
        day = local_date(r["decided_at"])
        if not start <= day <= end:
            continue
        # The summary reads "Renewed <book>: <old due> -> <new due>".
        old_due = new_due = ""
        if "->" in r["summary"]:
            left, new_due = r["summary"].rsplit("->", 1)
            old_due = left.rsplit(":", 1)[-1].strip()
            new_due = new_due.strip()
        out.append({**dict(r), "date": day, "time": local_time(r["decided_at"]),
                    "old_due": old_due, "new_due": new_due,
                    "state": "Returned" if r["return_date"] else "Out"})
    return out


def reserved(conn, start: str, end: str, today: str) -> list[dict]:
    rows = conn.execute(
        "SELECT r.reservation_id, r.reserved_on, r.expires_on, r.active,"
        " b.book_id, b.name AS book_name, b.category, b.status,"
        " s.student_id, s.name AS student_name, s.grade,"
        " (SELECT MIN(l.take_date) FROM loans l WHERE l.book_id = r.book_id AND l.student_id = r.student_id"
        "   AND l.deleted_at IS NULL AND l.take_date >= r.reserved_on) AS collected_on"
        " FROM reservations r JOIN books b ON b.book_id = r.book_id"
        " JOIN students s ON s.student_id = r.student_id"
        " WHERE r.reserved_on >= ? AND r.reserved_on <= ?"
        " ORDER BY r.reserved_on, r.reservation_id",
        (start, end + "T99"),
    ).fetchall()
    out = []
    for r in rows:
        if r["collected_on"]:
            state = "Collected"
        elif r["active"] and r["expires_on"] is None:
            state = "In queue"
        elif r["active"] and r["expires_on"] >= today:
            state = "Held"
        else:
            state = "Ended"
        out.append({**dict(r), "date": r["reserved_on"][:10], "state": state})
    return out


def referred(conn, start: str, end: str) -> list[dict]:
    lo, hi = _stamp_range(start, end)
    rows = conn.execute(
        "SELECT action_id, details, suggested_by, status, decided_by, decided_at, decision_reason, created_at"
        " FROM pending_actions WHERE tool = 'escalate_to_librarian' AND created_at >= ? AND created_at <= ?"
        " ORDER BY created_at, action_id",
        (lo, hi),
    ).fetchall()
    out = []
    for r in rows:
        day = local_date(r["created_at"])
        if not start <= day <= end:
            continue
        details = json.loads(r["details"] or "{}")
        book_id = (details.get("book_id") or "").strip().upper()
        student_text = (details.get("student_id") or "").strip()
        book = register.get_book(conn, book_id) if book_id else None
        student = None
        if student_text:
            student = conn.execute("SELECT student_id, name, grade FROM students WHERE UPPER(student_id) = ?",
                                   (student_text.upper(),)).fetchone()
        state = {"pending": "Waiting", "approved": "Handled", "rejected": "Closed"}.get(r["status"], r["status"])
        out.append({
            "action_id": r["action_id"], "date": day, "time": local_time(r["created_at"]),
            "summary": details.get("summary", ""), "sent_by": r["suggested_by"],
            "book_id": book_id, "book_name": book["name"] if book else "",
            "student_id": student["student_id"] if student else student_text,
            "student_name": student["name"] if student else "", "grade": student["grade"] if student else "",
            "state": state, "decided_by": r["decided_by"] or "", "decision_reason": r["decision_reason"] or "",
        })
    return out


def rows_for(conn, kind: str, start: str, end: str, today: str) -> list[dict]:
    if kind == "return":
        return returned(conn, start, end)
    if kind == "renew":
        return renewed(conn, start, end)
    if kind == "reserve":
        return reserved(conn, start, end, today)
    if kind == "refer":
        return referred(conn, start, end)
    return borrowed(conn, start, end, today)


# Spreadsheet columns for each kind: (heading, row key).
CSV_COLUMNS = {
    "borrow": [("taken_on", "date"), ("book_id", "book_id"), ("book", "book_name"), ("category", "category"),
               ("student_id", "student_id"), ("student", "student_name"), ("grade", "grade"),
               ("due_date", "due_date"), ("returned_on", "return_date"), ("state", "state")],
    "return": [("returned_on", "date"), ("book_id", "book_id"), ("book", "book_name"), ("category", "category"),
               ("student_id", "student_id"), ("student", "student_name"), ("grade", "grade"),
               ("taken_on", "take_date"), ("due_date", "due_date"), ("condition", "return_condition"),
               ("state", "state")],
    "renew": [("renewed_on", "date"), ("book_id", "book_id"), ("book", "book_name"),
              ("student_id", "student_id"), ("student", "student_name"), ("grade", "grade"),
              ("old_due", "old_due"), ("new_due", "new_due"), ("approved_by", "decided_by"), ("state", "state")],
    "reserve": [("reserved_on", "date"), ("book_id", "book_id"), ("book", "book_name"), ("category", "category"),
                ("student_id", "student_id"), ("student", "student_name"), ("grade", "grade"),
                ("held_until", "expires_on"), ("collected_on", "collected_on"), ("state", "state")],
    "refer": [("referred_on", "date"), ("time", "time"), ("what_happened", "summary"), ("book_id", "book_id"),
              ("book", "book_name"), ("student_id", "student_id"), ("student", "student_name"),
              ("grade", "grade"), ("sent_by", "sent_by"), ("state", "state"), ("handled_by", "decided_by")],
}

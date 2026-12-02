"""Edit and delete single books from the register (librarian only).

The Book ID never changes, because loans and history are linked to it.
Deleting is a soft delete: the book disappears from the register and the
desk, but its row and history stay for the audit (PLAN 2.10).
"""
import re

from . import activity, librarian, register, states
from .catalogue import isbn_digits, isbn_valid
from .db import now

EDITABLE = ("name", "author", "category", "copy_number", "isbn", "publisher", "year")
LABELS = {"name": "Name", "author": "Author", "category": "Category", "copy_number": "Copy number",
          "isbn": "ISBN", "publisher": "Publisher", "year": "Year"}
OUT = (states.BORROWED, states.OVERDUE, states.RESERVED)


class BookError(ValueError):
    pass


def _text(value, limit: int = 300) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def current(book) -> dict:
    return {f: ("" if book[f] is None else str(book[f])) for f in EDITABLE}


def edit_book(conn, book_id: str, data: dict, user: str) -> dict:
    book = register.get_book(conn, book_id.strip().upper())
    if book is None:
        raise BookError(f"No book {book_id}.")
    row = {f: _text(data.get(f)) for f in EDITABLE}
    errors = []
    if not row["name"]:
        errors.append("Name is missing.")
    if not row["copy_number"].isdigit() or int(row["copy_number"]) < 1:
        errors.append("Copy number must be a whole number, 1 or more.")
    if row["isbn"]:
        if not isbn_valid(isbn_digits(row["isbn"])):
            errors.append(f"ISBN {row['isbn']} does not look right.")
        else:
            row["isbn"] = isbn_digits(row["isbn"])
    if row["year"] and not re.fullmatch(r"\d{4}", row["year"]):
        errors.append("Year must be 4 digits, like 2019.")
    if errors:
        raise BookError(" ".join(errors))
    old = current(book)
    changed = [f for f in EDITABLE if old[f] != row[f]]
    if not changed:
        return {"changed": []}
    conn.execute(
        "UPDATE books SET name = ?, author = ?, category = ?, copy_number = ?, isbn = ?, publisher = ?,"
        " year = ?, updated_at = ? WHERE book_id = ?",
        (row["name"], row["author"], row["category"], int(row["copy_number"]), row["isbn"], row["publisher"],
         row["year"], now(), book["book_id"]),
    )
    details = "; ".join(f"{LABELS[f].lower()}: '{old[f]}' -> '{row[f]}'" for f in changed)
    activity.log(conn, user, "EDIT_BOOK", f"{book['book_id']} {details}"[:4000], "manual")
    conn.commit()
    return {"changed": changed}


def blockers(conn, book) -> str:
    """Why this book can't be deleted right now, or '' if it can."""
    if book["status"] in OUT:
        return (f"{book['book_id']} is {book['status']}. Record its return (or end the reservation) "
                "before deleting it.")
    if conn.execute("SELECT 1 FROM reservations WHERE book_id = ? AND active = 1", (book["book_id"],)).fetchone():
        return f"Someone is waiting in the reservation queue for {book['book_id']}."
    from .tools import _pending_for_book
    pending = _pending_for_book(conn, book["book_id"])
    if pending:
        return (f"{book['book_id']} has entry #{pending['action_id']} waiting in Approvals. "
                "Approve or reject it first.")
    return ""


def delete_book(conn, book_id: str, reason: str, user: str) -> str:
    book = register.get_book(conn, book_id.strip().upper())
    if book is None:
        raise BookError(f"No book {book_id}.")
    if not reason.strip():
        raise BookError("Please write why the book is being deleted.")
    problem = blockers(conn, book)
    if problem:
        raise BookError(problem)
    try:
        librarian.delete_record(conn, "books", book["book_id"], reason.strip(), user)
    except librarian.LibrarianError as e:
        raise BookError(str(e)) from None
    activity.log(conn, user, "DELETE_BOOK", f"{book['book_id']} {book['name']} deleted: {reason.strip()}"[:4000],
                 "manual")
    conn.commit()
    return f"{book['book_id']} ({book['name']}) deleted. Its history is kept."

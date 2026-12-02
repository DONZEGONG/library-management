"""Phase 5: register a borrowing through the chat, approve it, see the
register update."""
import pytest
from fastapi.testclient import TestClient

from conftest import ROOT, FakeClient, text_block, tool_block
from library_agent import importer
from library_agent.agent import LibraryAgent
from library_agent.config import settings
from library_agent.db import connect


@pytest.fixture
def web(tmp_path, db_target, monkeypatch):
    members = tmp_path / "members.csv"
    members.write_text("name,email,role\nLib Rarian,lib@s.example,librarian\nMem Ber,mem@s.example,committee\n")
    monkeypatch.setattr(settings, "members_file", str(members))
    monkeypatch.setattr(settings, "auth_mode", "dev")
    db = db_target
    fake = FakeClient([
        [tool_block("save_borrowing_details", {"book_id": "B-101", "student": "S-001"})],
        [text_block("Action #1 is waiting for approval.")],
        [text_block("Approved.")],
    ])
    from library_agent.web.app import create_app
    app = create_app(db, agent_factory=lambda conn: LibraryAgent(conn, client=fake), ai_enabled=True)
    c = connect(db)
    importer.import_books(c, str(ROOT / "sample_data" / "books.csv"))
    importer.import_students(c, str(ROOT / "sample_data" / "students.csv"))
    c.close()
    return TestClient(app)


def test_borrow_approve_register_flow(web):
    assert web.get("/register", follow_redirects=False).status_code == 303  # must sign in
    web.post("/login", data={"email": "mem@s.example"})
    r = web.post("/chat", data={"message": "Asha Rao is borrowing B-101"})
    assert "waiting for approval" in r.text
    r = web.get("/approvals")
    assert "Asha Rao" in r.text and "Charlotte" in r.text and "2026" in r.text
    r = web.post("/approvals/1/approve")
    assert "Loan saved" in r.text
    r = web.get("/register")
    assert "Borrowed" in r.text and "Asha Rao" in r.text


def test_librarian_page_restricted(web):
    web.post("/login", data={"email": "mem@s.example"})
    assert web.get("/librarian").status_code == 403
    web.get("/logout")
    web.post("/login", data={"email": "lib@s.example"})
    assert web.get("/librarian").status_code == 200
    r = web.post("/librarian/delete", data={"table": "books", "record_id": "B-401", "reason": ""})
    assert r.status_code == 422 or "reason is required" in r.text


def test_reject_needs_reason(web):
    web.post("/login", data={"email": "mem@s.example"})
    web.post("/chat", data={"message": "Asha Rao is borrowing B-101"})
    r = web.post("/approvals/1/reject", data={"reason": ""})
    assert "reason is required" in r.text
    r = web.post("/approvals/1/reject", data={"reason": "wrong student"})
    assert "rejected" in r.text
    assert "wrong student" in web.get("/corrections").text


# ---------------------------------------------------------------- Desk (no AI)

@pytest.fixture
def desk(tmp_path, db_target, monkeypatch):
    members = tmp_path / "members.csv"
    members.write_text("name,email,role\nLib Rarian,lib@s.example,librarian\nMem Ber,mem@s.example,committee\n")
    monkeypatch.setattr(settings, "members_file", str(members))
    monkeypatch.setattr(settings, "auth_mode", "dev")
    db = db_target

    def no_ai(conn):
        raise AssertionError("the AI must not be used when it is switched off")

    from library_agent.web.app import create_app
    app = create_app(db, agent_factory=no_ai, ai_enabled=False)
    c = connect(db)
    importer.import_books(c, str(ROOT / "sample_data" / "books.csv"))
    importer.import_students(c, str(ROOT / "sample_data" / "students.csv"))
    c.close()
    client = TestClient(app)
    client.post("/login", data={"email": "mem@s.example"})
    return client


def test_ai_off_home_goes_to_desk_and_chat_hidden(desk):
    r = desk.get("/")
    assert r.url.path == "/desk" and "Library desk" in r.text
    assert 'href="/">Chat' not in r.text
    assert desk.post("/chat", data={"message": "hi"}).status_code == 404


def test_desk_borrow_waits_for_approval_then_saves(desk):
    r = desk.post("/desk/borrow", data={"book_id": "b-101", "student": "S-001"})
    assert "waiting for a committee member" in r.text
    r = desk.get("/approvals")
    assert "Asha Rao" in r.text and "Desk entry by Mem Ber" in r.text
    assert "Borrowed" not in desk.get("/register").text.split("Asha Rao")[0][-200:]
    assert "Loan saved" in desk.post("/approvals/1/approve").text
    r = desk.get("/register")
    assert "Borrowed" in r.text and "Asha Rao" in r.text


def test_desk_return_and_renew_go_through_checks(desk):
    desk.post("/desk/borrow", data={"book_id": "B-101", "student": "S-001"})
    # the loan is not saved until approved, so it cannot be renewed yet
    r = desk.post("/desk/renew", data={"book_id": "B-101"})
    assert "Not saved" in r.text and "no open loan" in r.text
    desk.post("/approvals/1/approve")
    assert "waiting for a committee member" in desk.post("/desk/renew", data={"book_id": "B-101"}).text
    desk.post("/approvals/2/approve")
    r = desk.post("/desk/return", data={"book_id": "B-101", "condition": "damaged", "notes": "torn cover"})
    assert "waiting for a committee member" in r.text
    assert "torn cover" in desk.get("/approvals").text


def test_desk_errors_and_lookup(desk):
    assert "Please fill in: student" in desk.post("/desk/borrow", data={"book_id": "B-101"}).text
    assert "No book with ID" in desk.post("/desk/borrow", data={"book_id": "X-999", "student": "S-001"}).text
    r = desk.get("/desk", params={"q": "Asha"})
    assert "S-001" in r.text
    assert "Reserved for" in desk.post("/desk/reserve", data={"book_id": "B-101", "student": "S-001"}).text
    r = desk.post("/desk/refer", data={"notes": "Fine question for Asha", "student": "S-001"})
    assert "Referred to the librarian" in r.text
    assert desk.post("/desk/delete", data={"book_id": "B-101"}).status_code == 404


def test_desk_search_by_category(desk):
    r = desk.get("/desk", params={"category": "Biography"})
    assert "Wings of Fire" in r.text and "Charlotte" not in r.text
    assert "<option selected>Biography</option>" in r.text
    assert "Students" not in r.text.split("Books")[1]  # a category-only lookup skips students
    r = desk.get("/desk", params={"q": "stories"})
    assert "Charlotte" in r.text and "Wings of Fire" not in r.text
    assert "Stories" in desk.get("/register").text


def test_desk_book_links_open_entry_form(desk):
    r = desk.get("/desk", params={"category": "Biography"})
    assert 'href="/desk?q=&amp;category=Biography&amp;book=B-201#act"' in r.text
    # An available book opens on Borrow with its ID already filled in.
    r = desk.get("/desk", params={"category": "Biography", "book": "b-201"})
    assert "Wings of Fire" in r.text  # the search results stay on screen
    assert 'id="t-borrow" class="visually-hidden" checked' in r.text
    assert 'id="b-book" name="book_id" required placeholder="B-101" value="B-201"' in r.text
    assert 'aria-current="true"' in r.text
    # A borrowed book opens on Return instead.
    desk.post("/desk/borrow", data={"book_id": "B-201", "student": "S-001"})
    desk.post("/approvals/1/approve")
    r = desk.get("/desk", params={"book": "B-201"})
    assert 'id="t-return" class="visually-hidden" checked' in r.text
    assert 'id="r-book" name="book_id" required value="B-201"' in r.text
    # An unknown ID is ignored.
    r = desk.get("/desk", params={"book": "X-999"})
    assert 'id="t-borrow" class="visually-hidden" checked' in r.text and 'value="X-999"' not in r.text


def test_borrowed_on_a_date(desk):
    from datetime import date, timedelta
    today = date.today().isoformat()
    r = desk.get("/borrowed")  # the old address now opens the Borrow tab of History
    assert r.status_code == 200 and f"Taken out on {today}" in r.text and "No books were taken out" in r.text
    desk.post("/desk/borrow", data={"book_id": "B-101", "student": "S-001"})
    assert "Charlotte" not in desk.get("/borrowed").text  # not listed until approved
    desk.post("/approvals/1/approve")
    desk.post("/desk/borrow", data={"book_id": "B-201", "student": "S-001"})
    desk.post("/approvals/2/approve")
    desk.post("/desk/return", data={"book_id": "B-201", "condition": "good"})
    desk.post("/approvals/3/approve")

    r = desk.get("/borrowed", params={"start": today, "end": today})
    assert "Charlotte" in r.text and "Wings of Fire" in r.text and "Asha Rao" in r.text
    assert "state-Returned" in r.text and "state-Out" in r.text
    assert 'href="/desk?book=B-101#act"' in r.text
    r = desk.get("/borrowed", params={"start": today, "show": "out"})
    assert "Charlotte" in r.text and "Wings of Fire" not in r.text
    # another day shows nothing; dates the wrong way round are swapped
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    assert "Charlotte" not in desk.get("/borrowed", params={"start": yesterday}).text
    r = desk.get("/borrowed", params={"start": today, "end": yesterday})
    assert f"Taken out from {yesterday} to {today}" in r.text and "Charlotte" in r.text
    assert desk.get("/borrowed", params={"start": "not-a-date"}).status_code == 200

    r = desk.get("/borrowed", params={"start": today, "download": "csv"})
    assert r.headers["content-type"].startswith("text/csv")
    assert f'borrowed-{today}.csv' in r.headers["content-disposition"]
    lines = r.text.strip().splitlines()
    assert lines[0].startswith("taken_on,book_id") and len(lines) == 3


def test_history_tabs(desk):
    from datetime import date
    today = date.today().isoformat()
    desk.post("/desk/borrow", data={"book_id": "B-101", "student": "S-001"})
    desk.post("/approvals/1/approve")
    desk.post("/desk/renew", data={"book_id": "B-101"})
    desk.post("/approvals/2/approve")
    desk.post("/desk/return", data={"book_id": "B-101", "condition": "good"})
    desk.post("/approvals/3/approve")
    desk.post("/desk/reserve", data={"book_id": "B-201", "student": "S-001"})
    desk.post("/desk/refer", data={"notes": "Cover is torn", "book_id": "B-201", "student": "S-001"})

    for kind, words in {"borrow": ["Taken out on", "Charlotte", "Asha Rao", "state-Returned"],
                        "return": ["Returned on", "Charlotte", "Asha Rao", "state-On-time"],
                        "renew": ["Renewed on", "Charlotte", "Asha Rao", "Approved by"],
                        "reserve": ["Reserved on", "Wings of Fire", "Asha Rao", "state-Held"],
                        "refer": ["Referred on", "Cover is torn", "Asha Rao", "state-Waiting"]}.items():
        r = desk.get("/history", params={"kind": kind})
        assert r.status_code == 200, kind
        for w in words:
            assert w in r.text, (kind, w)
        assert f'aria-current="page">{kind.title()}</a>' in r.text
        csv_text = desk.get("/history", params={"kind": kind, "start": today, "download": "csv"}).text
        assert len(csv_text.strip().splitlines()) == 2, kind
    # Book IDs open the book at the desk; nothing shows on another day.
    assert 'href="/desk?book=B-201#act"' in desk.get("/history", params={"kind": "reserve"}).text
    assert "Cover is torn" not in desk.get("/history", params={"kind": "refer", "start": "2020-01-01"}).text
    assert desk.get("/history", params={"kind": "nonsense"}).status_code == 200
    assert 'href="/desk?book=B-101#act"' in desk.get("/register").text


def test_register_edit_and_delete_books(desk):
    # Committee members see no Edit/Delete and can't use the pages.
    assert "/books/B-301/edit" not in desk.get("/register").text
    assert desk.get("/books/B-301/edit", follow_redirects=False).status_code in (303, 403)
    desk.get("/logout")
    desk.post("/login", data={"email": "lib@s.example"})
    r = desk.get("/register")
    assert 'href="/books/B-301/edit"' in r.text and 'href="/books/B-301/delete"' in r.text

    # Edit: bad input keeps what was typed and says why.
    r = desk.post("/books/B-301/edit", data={"name": "", "copy_number": "x", "year": "19"})
    assert "Name is missing" in r.text and "Copy number" in r.text and "Year must be 4 digits" in r.text
    r = desk.post("/books/b-301/edit", data={"name": "The Jungle Book (Illustrated)", "author": "Rudyard Kipling",
                                             "category": "Classics", "copy_number": "1", "year": "2019"})
    assert "Saved changes for B-301" in r.text and "The Jungle Book (Illustrated)" in r.text
    assert "Classics" in desk.get("/register").text
    assert "No changes for B-301" in desk.post("/books/B-301/edit", data={
        "name": "The Jungle Book (Illustrated)", "author": "Rudyard Kipling", "category": "Classics",
        "copy_number": "1", "year": "2019"}).text
    assert "EDIT_BOOK" in desk.get("/activity").text

    # Delete: a borrowed book can't be deleted; a reason is required.
    desk.post("/desk/borrow", data={"book_id": "B-201", "student": "S-001"})
    assert "waiting in Approvals" in desk.get("/books/B-201/delete").text
    desk.post("/approvals/1/approve")
    assert "is Borrowed" in desk.get("/books/B-201/delete").text
    assert "is Borrowed" in desk.post("/books/B-201/delete", data={"reason": "old"}).text
    assert "why the book is being deleted" in desk.post("/books/B-301/delete", data={"reason": " "}).text
    r = desk.post("/books/B-301/delete", data={"reason": "Entered twice"})
    assert "B-301 (The Jungle Book (Illustrated)) deleted" in r.text
    assert "/books/B-301/edit" not in desk.get("/register").text
    assert desk.get("/books/B-301/edit").status_code == 404
    assert "DELETE_BOOK" in desk.get("/activity").text


def test_restore_deleted_book(desk):
    desk.get("/logout")
    desk.post("/login", data={"email": "lib@s.example"})
    assert "Deleted books (" not in desk.get("/register").text
    desk.post("/books/B-301/delete", data={"reason": "Entered twice"})
    r = desk.get("/register")
    assert 'href="/books/deleted">Deleted books (1)' in r.text
    r = desk.get("/books/deleted")
    assert "B-301" in r.text and "Entered twice" in r.text and "Lib Rarian" in r.text
    r = desk.post("/books/B-301/restore")
    assert "B-301 (The Jungle Book) is back on the register as Available" in r.text
    assert 'href="/books/B-301/edit"' in desk.get("/register").text
    assert "No deleted books" in desk.get("/books/deleted").text
    assert "not a deleted book" in desk.post("/books/B-301/restore").text
    assert "RESTORE_BOOK" in desk.get("/activity").text
    # Committee members can't see or use it.
    desk.get("/logout")
    desk.post("/login", data={"email": "mem@s.example"})
    assert desk.get("/books/deleted", follow_redirects=False).status_code in (303, 403)
    assert desk.post("/books/B-301/restore", follow_redirects=False).status_code in (303, 403)


def test_librarian_edits_and_deletes_log_entries(desk, db_target):
    from library_agent import states
    c = connect(db_target)
    states.log_correction(c, "AI said Lost", "Found on the shelf", "Mis-scan", "Lib Rarian")
    c.commit()
    c.close()
    # Committee members can read the correction log but not change it.
    r = desk.get("/corrections")
    assert "Found on the shelf" in r.text and "/corrections/1/edit" not in r.text
    assert desk.post("/corrections/1/delete", follow_redirects=False).status_code in (303, 403)

    desk.get("/logout")
    desk.post("/login", data={"email": "lib@s.example"})
    desk.post("/books/B-301/edit", data={"name": "The Jungle Book", "author": "Kipling", "copy_number": "1"})
    r = desk.get("/activity")
    assert 'href="/activity/1/edit"' in r.text and 'action="/activity/1/delete"' in r.text

    # Edit the activity entry: the page shows the new text and who edited it.
    assert "B-301" in desk.get("/activity/1/edit").text
    r = desk.post("/activity/1/edit", data={"details": "B-301 author fixed"})
    assert "Entry #1 saved" in r.text and "B-301 author fixed" in r.text and "edited by Lib Rarian" in r.text
    assert "No changes to entry #1" in desk.post("/activity/1/edit", data={"details": "B-301 author fixed"}).text
    assert "be empty. Use Delete" in desk.post("/activity/1/edit", data={"details": "  "}).text

    # Edit and delete the correction entry.
    r = desk.post("/corrections/1/edit", data={"original_decision": "AI said Lost",
                                               "human_correction": "Found in class 5", "reason": "Mis-scan"})
    assert "Found in class 5" in r.text and "Found on the shelf" not in r.text
    r = desk.post("/corrections/1/delete")
    assert "Entry #1 deleted" in r.text and "Found in class 5" not in r.text and "No corrections yet" in r.text
    assert desk.get("/corrections/1/edit").status_code == 404
    r = desk.post("/activity/1/delete")
    assert "Entry #1 deleted" in r.text and "Nothing recorded yet" in r.text

    # The original rows are kept; the correction log is still locked.
    c = connect(db_target)
    assert c.execute("SELECT human_correction FROM correction_log").fetchone()[0] == "Found on the shelf"
    assert c.execute("SELECT COUNT(*) FROM log_changes").fetchone()[0] == 4
    c.close()

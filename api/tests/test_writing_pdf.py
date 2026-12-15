"""The teacher's PDF download of a student's writing (writing_pdf.py)."""

import pytest
from fastapi.testclient import TestClient

from api.app import writing_pdf
from api.app.main import app

from .conftest import as_student, become_teacher
from .test_exercises import AUTH, harness, student  # noqa: F401 (fixtures)
from .test_writing import SCRUBBED, TYPED, _assigned, _evaluate, _released, _typed_and_submitted

client = TestClient(app)


@pytest.fixture
def written(monkeypatch):
    """Records every block of text written into a PDF, since the PDF file
    itself stores text in a form a test can't easily search."""
    blocks: list[str] = []
    original = writing_pdf._Pdf.write_block

    def record(self, text, *args, **kwargs):
        blocks.append(text)
        return original(self, text, *args, **kwargs)

    monkeypatch.setattr(writing_pdf._Pdf, "write_block", record)
    return blocks


def _download(feedback=False, student_id="s1"):
    return client.get(f"/students/{student_id}/writing.pdf", params={"feedback": feedback}, headers=AUTH)


def test_pdf_without_feedback(monkeypatch, fake_db, as_teacher, harness, student, written):  # noqa: F811
    _released(monkeypatch, harness)
    response = _download()
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == 'attachment; filename="Alex-writing.pdf"'
    assert response.content.startswith(b"%PDF")
    text = "\n".join(written)
    assert "Describe your weekend." in text
    assert TYPED in text  # the original, not the scrubbed copy
    assert SCRUBBED not in text
    assert "Correction" not in text and "Watch your past tense." not in text


def test_pdf_with_feedback(monkeypatch, fake_db, as_teacher, harness, student, written):  # noqa: F811
    _released(monkeypatch, harness)
    response = _download(feedback=True)
    assert response.status_code == 200
    assert response.headers["content-disposition"] == 'attachment; filename="Alex-writing-feedback.pdf"'
    text = "\n".join(written)
    assert TYPED in text
    assert "VT (Verb tense)" in text
    assert "Correction: went" in text
    assert "Watch your past tense." in text


def test_unreleased_feedback_is_left_out(monkeypatch, fake_db, as_teacher, harness, student, written):  # noqa: F811
    exercise_id = _typed_and_submitted(monkeypatch, harness)
    assert _evaluate(exercise_id, harness).status_code == 200  # feedback drafted, not released
    _download(feedback=True)
    text = "\n".join(written)
    assert TYPED in text
    assert "Feedback: not released yet." in text
    assert "Correction" not in text


def test_only_submitted_writing_is_included(monkeypatch, fake_db, as_teacher, harness, student, written):  # noqa: F811
    _assigned(harness)  # assigned but not submitted
    _download()
    assert "No submitted writing yet." in written


def test_other_students_writing_is_not_included(monkeypatch, fake_db, as_teacher, harness, student, written):  # noqa: F811
    _released(monkeypatch, harness)  # belongs to s1
    assert _download(student_id="s2").status_code == 200
    assert TYPED not in "\n".join(written)


def test_accents_and_emoji_do_not_break_the_pdf():
    exercise = {"title": "Café", "prompt": "Écris ¿qué? 日本"}
    submission = {"state": "revision_open", "answers": {"text": "Naïve façade 😀"}, "evaluation": {"annotations": [], "comment": "Très bien"}}
    assert writing_pdf.build_pdf("José", [(exercise, submission)], with_feedback=True).startswith(b"%PDF")


def test_file_name_is_safe():
    assert writing_pdf._file_name('Ana "B"/../x', False) == "Ana-B-x-writing.pdf"
    assert writing_pdf._file_name("¿?", True) == "student-writing-feedback.pdf"


def test_students_and_unknown_ids_are_refused(monkeypatch, fake_db, harness, student):  # noqa: F811
    become_teacher(monkeypatch)
    assert _download(student_id="nobody").status_code == 404
    as_student(monkeypatch, "s1")
    assert _download().status_code == 403

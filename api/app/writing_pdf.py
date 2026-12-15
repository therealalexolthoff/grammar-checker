"""A student's writing as one PDF, for the teacher to download
(teacher request 2026-12-15).

Two versions, from the same endpoint:
- without feedback: each submitted writing exercise's title, prompt and
  the student's original text;
- with feedback: the same, plus - once the teacher has released it - each
  marked error (code, correction, explanation) and the overall comment.

Teacher only. Only writing exercises the student has submitted are
included; grammar exercises and unsubmitted drafts are left out. Like the
rest of the app, nothing here logs student text.

The PDF is built with fpdf2. Its built-in fonts only cover basic Latin, so
the DejaVu Sans font shipped in fonts/ is used, which covers accented
letters and most other alphabets.
"""

import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response
from fpdf import FPDF
from google.cloud.firestore_v1.base_query import FieldFilter

from shared.taxonomy import CODE_DESCRIPTIONS, ErrorCode

from .auth import CurrentUser, require_teacher
from .exercises import OPEN_STATES, RESULTS_STATES, _load_submission
from .firestore_client import get_db
from .models import WRITING_KEY

router = APIRouter(tags=["writing-pdf"])

_FONTS = Path(__file__).resolve().parent / "fonts"

# fpdf2 logs a warning naming any character the font can't draw (an emoji,
# say). Those characters come from student text, so its warnings are
# turned off.
logging.getLogger("fpdf").setLevel(logging.ERROR)


def _original_text(submission: dict) -> str:
    """The student's own words, as written: the transcription of their
    handwritten pages if that's the version the teacher chose, otherwise
    what they typed. Never the scrubbed copy."""
    typed = submission.get("answers", {}).get(WRITING_KEY, "")
    transcription = submission.get("transcription") or ""
    if submission.get("final_source") == "photo":
        return transcription
    return typed or transcription


def _submitted_writing(student_id: str) -> list[tuple[dict, dict]]:
    """(exercise, submission) for each writing exercise the student has
    submitted, oldest first."""
    docs = get_db().collection("exercises").where(filter=FieldFilter("student_id", "==", student_id)).stream()
    found = []
    for doc in docs:
        exercise = doc.to_dict()
        if exercise.get("kind") != "writing" or exercise.get("status") != "assigned":
            continue
        submission = _load_submission(doc.id) or {}
        if submission.get("state", "assigned") in OPEN_STATES:
            continue
        found.append((exercise, submission))
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    found.sort(key=lambda pair: pair[1].get("submitted_at") or pair[0].get("assigned_at") or oldest)
    return found


def _date(value) -> str:
    return f"{value.day} {value:%B %Y}" if isinstance(value, datetime) else ""


class _Pdf(FPDF):
    def __init__(self) -> None:
        super().__init__(format="A4")
        self.add_font("DejaVu", "", str(_FONTS / "DejaVuSans.ttf"))
        self.add_font("DejaVu", "B", str(_FONTS / "DejaVuSans-Bold.ttf"))
        self.set_auto_page_break(auto=True, margin=15)

    def footer(self) -> None:
        self.set_y(-12)
        self.set_font("DejaVu", "", 8)
        self.cell(0, 5, f"Page {self.page_no()}", align="C")

    def write_block(self, text: str, size: float = 11, bold: bool = False, space_after: float = 2) -> None:
        self.set_font("DejaVu", "B" if bold else "", size)
        self.multi_cell(0, size * 0.5, text, align="L", new_x="LMARGIN", new_y="NEXT")
        self.ln(space_after)


def build_pdf(username: str, writing: list[tuple[dict, dict]], with_feedback: bool) -> bytes:
    pdf = _Pdf()
    pdf.add_page()
    heading = f"{username}: writing" + (" with feedback" if with_feedback else "")
    pdf.write_block(heading, size=16, bold=True)
    pdf.write_block(f"Downloaded {_date(datetime.now(timezone.utc))}", size=9, space_after=6)

    if not writing:
        pdf.write_block("No submitted writing yet.")

    for number, (exercise, submission) in enumerate(writing, start=1):
        if number > 1:
            pdf.add_page()
        pdf.write_block(f"{number}. {exercise['title']}", size=14, bold=True)
        submitted = _date(submission.get("submitted_at"))
        if submitted:
            pdf.write_block(f"Submitted {submitted}", size=9)
        pdf.write_block("Task", bold=True, space_after=1)
        pdf.write_block(exercise["prompt"], space_after=4)
        pdf.write_block("Student's writing", bold=True, space_after=1)
        pdf.write_block(_original_text(submission) or "(No text.)", space_after=4)

        if with_feedback:
            _write_feedback(pdf, submission)

    return bytes(pdf.output())


def _write_feedback(pdf: _Pdf, submission: dict) -> None:
    """The released evaluation as the teacher approved it. Nothing before
    release: unreleased feedback may still change."""
    if submission.get("state") not in RESULTS_STATES:
        pdf.write_block("Feedback: not released yet.", bold=True)
        return
    evaluation = submission["evaluation"]
    annotations = evaluation.get("annotations", [])
    pdf.write_block(f"Errors marked ({len(annotations)})" if annotations else "No errors marked.", bold=True, space_after=1)
    for number, annotation in enumerate(annotations, start=1):
        meaning = CODE_DESCRIPTIONS[ErrorCode(annotation["code"])]
        pdf.write_block(
            f"{number}. “{annotation['span_text']}”  {annotation['code']} ({meaning})\n"
            f"Correction: {annotation['correction']}\n"
            f"{annotation['explanation']}",
            size=10,
        )
    if evaluation.get("comment"):
        pdf.ln(2)
        pdf.write_block("Teacher's comment", bold=True, space_after=1)
        pdf.write_block(evaluation["comment"])


def _file_name(username: str, with_feedback: bool) -> str:
    """A safe file name: letters, digits and dashes only."""
    safe = re.sub(r"[^A-Za-z0-9]+", "-", username).strip("-") or "student"
    return f"{safe}-writing{'-feedback' if with_feedback else ''}.pdf"


@router.get("/students/{student_id}/writing.pdf")
def download_writing(student_id: str, feedback: bool = False, user: CurrentUser = Depends(require_teacher)) -> Response:
    """All of a student's submitted writing as one PDF. ?feedback=true adds
    the released feedback."""
    student = get_db().collection("students").document(student_id).get()
    if not student.exists:
        raise HTTPException(status_code=404, detail="student not found")
    username = student.get("username")
    pdf = build_pdf(username, _submitted_writing(student_id), feedback)
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{_file_name(username, feedback)}"'},
    )

"""Reporting a problem from inside the app. See ``core.bug_reports``."""

from __future__ import annotations

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
)
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ..api_schemas import StatusOut
from ..auth import get_owner
from ..bug_reports import (
    MAX_SCREENSHOTS,
    NotStored,
    NotYourReport,
    TooManyReports,
    check_room,
    mail_report,
    reports_to,
    store_report,
)
from ..db_session import get_db
from ..pictures import BadPicture, clean_jpeg
from ..web_schemas import BugReportInput


def _reporting_only() -> None:
    if reports_to() is None:
        raise HTTPException(status_code=404, detail="Not Found")


router = APIRouter(dependencies=[Depends(_reporting_only)])

_MAX_BYTES = 8 * 1024 * 1024
_MAX_SIDE = 2000


def _screenshot(file: UploadFile) -> bytes:
    content = file.file.read(_MAX_BYTES + 1)
    if len(content) > _MAX_BYTES:
        raise HTTPException(status_code=413, detail="A screenshot can be at most 8 MB.")
    try:
        return clean_jpeg(content, _MAX_SIDE)
    except BadPicture as exc:
        raise HTTPException(
            status_code=400, detail="Screenshots must be JPEG, PNG or WebP pictures."
        ) from exc


@router.post("/api/reports", response_model=StatusOut)
def send_bug_report(
    background: BackgroundTasks,
    # A JSON BugReportInput; a multipart field has no richer type than text.
    report: str = Form(),
    screenshots: list[UploadFile] = File(default=[]),
    owner: str = Depends(get_owner),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Take a report in. Sending the same one again changes nothing."""
    try:
        parsed = BugReportInput.model_validate_json(report)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422, detail="Say what happened, in at most 4000 characters."
        ) from exc
    if len(screenshots) > MAX_SCREENSHOTS:
        raise HTTPException(
            status_code=400, detail=f"At most {MAX_SCREENSHOTS} screenshots."
        )
    try:
        check_room(db, owner, parsed)
        images = [_screenshot(file) for file in screenshots]
        new = store_report(db, owner, parsed, images)
    except NotYourReport as exc:
        raise HTTPException(
            status_code=400, detail="This report cannot be sent. Write it again."
        ) from exc
    except NotStored as exc:
        # Answered here: uncaught, its cause would be logged with the report in it.
        raise HTTPException(
            status_code=500, detail="Something went wrong. Try again."
        ) from exc
    except TooManyReports as exc:
        raise HTTPException(
            status_code=429,
            detail="Too many reports for today. Please send it tomorrow.",
            headers={"Retry-After": str(exc.retry_after_s)},
        ) from exc
    if new:
        background.add_task(mail_report, str(parsed.id))
    return {"status": "received"}

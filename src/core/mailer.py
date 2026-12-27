"""Send a one-time code or a bug report through the configured SMTP server.

``WCDA_MAIL=log`` writes the code to the log instead, for trying the app out
locally. Nothing else here logs a code, an address
or what a report says.
"""

from __future__ import annotations

import logging
import os
import smtplib
import ssl
from collections.abc import Sequence
from email.message import EmailMessage
from typing import Literal

logger = logging.getLogger("wcda.mail")

Purpose = Literal["sign_in", "delete"]

_TIMEOUT_S = 10
_TLS_PORT = 465
_STARTTLS_PORT = 587
_TITLE_CHARS = 60

_WORDS: dict[Purpose, tuple[str, str]] = {
    "sign_in": (
        "{code} is your Barista AI code",
        "Your sign-in code is {code}. It works for 10 minutes.\n"
        "If you did not ask for it, ignore this e-mail.\n",
    ),
    "delete": (
        "{code} confirms deleting your Barista AI account",
        "Your code is {code}. Entering it deletes your account and "
        "everything in it, for good.\n"
        "If you did not ask for this, do not enter the code or share it.\n",
    ),
}


class MailError(Exception):
    """The e-mail could not be sent."""


def _logs_codes() -> bool:
    return os.getenv("WCDA_MAIL") == "log"


def warn_if_logging_codes() -> None:
    if _logs_codes():
        logger.warning(
            "WCDA_MAIL=log: sign-in codes go to this log, not to an inbox. Whoever "
            "reads it can sign in as anyone. For local testing only."
        )


def _connect(host: str, port: int) -> smtplib.SMTP:
    context = ssl.create_default_context()
    if port == _TLS_PORT:
        return smtplib.SMTP_SSL(host, port, timeout=_TIMEOUT_S, context=context)
    return smtplib.SMTP(host, port, timeout=_TIMEOUT_S)


def _deliver(message: EmailMessage, to: str) -> None:
    port = int(os.getenv("WCDA_SMTP_PORT") or _STARTTLS_PORT)
    user = os.getenv("WCDA_SMTP_USER")
    try:
        with _connect(os.environ["WCDA_SMTP_HOST"], port) as server:
            if port != _TLS_PORT:
                # Raises if the server offers no TLS: never send in the clear.
                server.starttls(context=ssl.create_default_context())
            if user:
                server.login(user, os.getenv("WCDA_SMTP_PASSWORD", ""))
            server.send_message(message, to_addrs=[to])
    except (smtplib.SMTPException, OSError) as exc:
        # The type only: the text of an SMTP error can quote the address.
        logger.warning("could not send an e-mail: %s", type(exc).__name__)
        raise MailError("could not send the e-mail") from None


def send_code(email: str, code: str, purpose: Purpose) -> None:
    subject, text = _WORDS[purpose]
    if _logs_codes():
        logger.warning("code for %s: %s", email, subject.format(code=code))
        return

    message = EmailMessage()
    message["Subject"] = subject.format(code=code)
    message["From"] = os.environ["WCDA_MAIL_FROM"]
    message["To"] = email
    message.set_content(text.format(code=code))
    _deliver(message, email)


def send_report(
    to: str,
    reply_to: str,
    text: str,
    details: str,
    images: Sequence[bytes],
    report_id: str,
) -> None:
    """Mail a tester's bug report; answering it writes to the tester."""
    if _logs_codes():
        logger.info("bug report %s stored, not mailed", report_id)
        return

    # A header cannot hold a line break, and a title should fit on a phone.
    title = " ".join(text.strip().splitlines()[0].split())[:_TITLE_CHARS]
    message = EmailMessage()
    message["Subject"] = f"Barista AI report: {title}"
    message["From"] = os.environ["WCDA_MAIL_FROM"]
    message["To"] = to
    message["Reply-To"] = reply_to
    message.set_content(f"{text}\n\n---\n{details}\n\nReport {report_id}\n")
    for number, image in enumerate(images, start=1):
        message.add_attachment(
            image,
            maintype="image",
            subtype="jpeg",
            filename=f"screenshot-{number}.jpg",
        )
    _deliver(message, to)

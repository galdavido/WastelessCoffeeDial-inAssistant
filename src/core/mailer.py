"""Send a one-time code by e-mail, through whatever SMTP server is configured.

``WCDA_MAIL=log`` writes the code to the log instead, for trying the app out
locally. Nothing else here logs a code or an address.
"""

from __future__ import annotations

import logging
import os
import smtplib
import ssl
from email.message import EmailMessage
from typing import Literal

logger = logging.getLogger("wcda.mail")

Purpose = Literal["sign_in", "delete"]

_TIMEOUT_S = 10
_TLS_PORT = 465
_STARTTLS_PORT = 587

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
    """The code could not be sent."""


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

    port = int(os.getenv("WCDA_SMTP_PORT") or _STARTTLS_PORT)
    user = os.getenv("WCDA_SMTP_USER")
    try:
        with _connect(os.environ["WCDA_SMTP_HOST"], port) as server:
            if port != _TLS_PORT:
                # Raises if the server offers no TLS: never send in the clear.
                server.starttls(context=ssl.create_default_context())
            if user:
                server.login(user, os.getenv("WCDA_SMTP_PASSWORD", ""))
            server.send_message(message, to_addrs=[email])
    except (smtplib.SMTPException, OSError) as exc:
        # The type only: the text of an SMTP error can quote the address.
        logger.warning("could not send a code: %s", type(exc).__name__)
        raise MailError("could not send the e-mail") from None

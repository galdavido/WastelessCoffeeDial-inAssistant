"""Sending a one-time code: over TLS, with fixed words, and never into a log."""

from __future__ import annotations

import os
import smtplib
import ssl
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from core.mailer import (
    MailError,
    Purpose,
    send_code,
    send_report,
    warn_if_logging_codes,
)

_ENV = {
    "WCDA_SMTP_HOST": "mail.test",
    "WCDA_SMTP_USER": "me",
    "WCDA_SMTP_PASSWORD": "pw",
    "WCDA_MAIL_FROM": "Barista AI <no-reply@mail.test>",
}
_TO = "anna@example.com"
_CODE = "123456"


class MailerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        for patcher in (
            patch.dict(os.environ, _ENV),
            patch("core.mailer.smtplib.SMTP"),
            patch("core.mailer.smtplib.SMTP_SSL"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("WCDA_MAIL", "WCDA_SMTP_PORT"):
            os.environ.pop(name, None)
        # The classes smtplib now holds, and what `with` gives for each.
        self.plain: MagicMock = smtplib.SMTP  # type: ignore[assignment]
        self.tls: MagicMock = smtplib.SMTP_SSL  # type: ignore[assignment]
        self.server: MagicMock = self.plain.return_value.__enter__.return_value
        self.tls_server: MagicMock = self.tls.return_value.__enter__.return_value

    def sent(self, purpose: Purpose) -> tuple[str, str]:
        send_code(_TO, _CODE, purpose)
        message = self.server.send_message.call_args.args[0]
        # Not left to smtplib to read out of the header.
        self.assertEqual(self.server.send_message.call_args.kwargs["to_addrs"], [_TO])
        self.assertEqual(message["To"], _TO)
        self.assertEqual(message["From"], _ENV["WCDA_MAIL_FROM"])
        return message["Subject"], message.get_content()


class TestTheConnection(MailerTestCase):
    def test_the_default_port_upgrades_to_tls_before_logging_in(self) -> None:
        send_code(_TO, _CODE, "sign_in")
        self.plain.assert_called_once_with("mail.test", 587, timeout=10)
        names = [call[0] for call in self.server.method_calls]
        self.assertEqual(names, ["starttls", "login", "send_message"])
        context = self.server.starttls.call_args.kwargs["context"]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_port_465_is_tls_from_the_start(self) -> None:
        with patch.dict(os.environ, {"WCDA_SMTP_PORT": "465"}):
            send_code(_TO, _CODE, "sign_in")
        self.plain.assert_not_called()
        self.assertEqual(self.tls.call_args.args, ("mail.test", 465))
        self.assertEqual(self.tls.call_args.kwargs["timeout"], 10)
        self.assertTrue(self.tls.call_args.kwargs["context"].check_hostname)
        self.tls_server.send_message.assert_called_once()

    def test_no_user_means_no_login(self) -> None:
        del os.environ["WCDA_SMTP_USER"]
        send_code(_TO, _CODE, "sign_in")
        self.server.login.assert_not_called()

    def test_every_failure_is_a_mail_error_that_names_nobody(self) -> None:
        failures: tuple[Exception, ...] = (
            smtplib.SMTPRecipientsRefused({_TO: (550, b"no")}),
            smtplib.SMTPNotSupportedError("STARTTLS"),
            ConnectionRefusedError(_TO),
            TimeoutError(),
        )
        for failure in failures:
            with self.subTest(failure=failure):
                self.server.starttls.side_effect = failure
                with (
                    self.assertLogs("wcda.mail") as logs,
                    self.assertRaises(MailError) as ctx,
                ):
                    send_code(_TO, _CODE, "sign_in")
                self.server.send_message.assert_not_called()
                for text in (str(ctx.exception), *logs.output):
                    self.assertNotIn(_TO, text)
                    self.assertNotIn(_CODE, text)


class TestTheWords(MailerTestCase):
    def test_signing_in(self) -> None:
        subject, text = self.sent("sign_in")
        self.assertEqual(subject, "123456 is your Barista AI code")
        self.assertEqual(
            text,
            "Your sign-in code is 123456. It works for 10 minutes.\n"
            "If you did not ask for it, ignore this e-mail.\n",
        )

    def test_deleting(self) -> None:
        subject, text = self.sent("delete")
        self.assertEqual(subject, "123456 confirms deleting your Barista AI account")
        self.assertEqual(
            text,
            "Your code is 123456. Entering it deletes your account and "
            "everything in it, for good.\n"
            "If you did not ask for this, do not enter the code or share it.\n",
        )


class TestTheLog(MailerTestCase):
    def test_a_real_send_logs_nothing(self) -> None:
        with self.assertNoLogs("wcda.mail"):
            send_code(_TO, _CODE, "sign_in")
            warn_if_logging_codes()

    def test_log_mode_writes_the_code_and_opens_no_connection(self) -> None:
        with patch.dict(os.environ, {"WCDA_MAIL": "log"}):
            with self.assertLogs("wcda.mail", "WARNING") as logs:
                send_code(_TO, _CODE, "sign_in")
            self.assertIn(_CODE, logs.output[0])
            self.plain.assert_not_called()
            with self.assertLogs("wcda.mail", "WARNING"):
                warn_if_logging_codes()


class TestReports(MailerTestCase):
    def report(self, text: str = "It broke") -> Any:
        """Send one; the message that went out."""
        send_report(
            "owner@example.com", _TO, text, "Version: 62", [b"\xff1", b"\xff2"], "r-1"
        )
        if not self.server.send_message.called:
            return None
        self.assertEqual(
            self.server.send_message.call_args.kwargs["to_addrs"], ["owner@example.com"]
        )
        return self.server.send_message.call_args.args[0]

    def test_a_report_can_be_answered(self) -> None:
        message = self.report("It broke\nagain")
        self.assertEqual(message["To"], "owner@example.com")
        self.assertEqual(message["Reply-To"], _TO)
        self.assertEqual(message["From"], _ENV["WCDA_MAIL_FROM"])
        self.assertEqual(message["Subject"], "Barista AI report: It broke")
        self.assertEqual(
            message.get_body().get_content(),
            "It broke\nagain\n\n---\nVersion: 62\n\nReport r-1\n",
        )
        pictures = [
            (part.get_filename(), part.get_content_type(), part.get_content())
            for part in message.iter_attachments()
        ]
        self.assertEqual(
            pictures,
            [
                ("screenshot-1.jpg", "image/jpeg", b"\xff1"),
                ("screenshot-2.jpg", "image/jpeg", b"\xff2"),
            ],
        )

    def test_the_subject_is_always_one_short_line(self) -> None:
        message = self.report("\n\n  a\r\nBcc: x@y.z")
        self.assertEqual(message["Subject"], "Barista AI report: a")
        self.assertIsNone(message["Bcc"])
        subject = self.report("long " * 100)["Subject"]
        self.assertLessEqual(len(subject.removeprefix("Barista AI report: ")), 60)

    def test_a_failure_names_nobody(self) -> None:
        self.server.send_message.side_effect = smtplib.SMTPDataError(550, _TO.encode())
        with (
            self.assertLogs("wcda.mail") as logs,
            self.assertRaises(MailError) as ctx,
        ):
            self.report()
        for text in (str(ctx.exception), *logs.output):
            for private in (_TO, "owner@example.com", "It broke"):
                self.assertNotIn(private, text)

    def test_log_mode_says_only_that_there_is_one(self) -> None:
        with (
            patch.dict(os.environ, {"WCDA_MAIL": "log"}),
            self.assertLogs("wcda.mail") as logs,
        ):
            self.assertIsNone(self.report())
        self.plain.assert_not_called()
        self.assertIn("r-1", logs.output[0])
        for private in (_TO, "owner@example.com", "It broke"):
            self.assertNotIn(private, logs.output[0])


if __name__ == "__main__":
    unittest.main()

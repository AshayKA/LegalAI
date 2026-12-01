"""
Minimal transactional email via SMTP (e.g. Gmail).

Used for password-reset links. If SMTP isn't configured, send_email() logs and
returns False instead of raising — callers degrade gracefully.
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from typing import Optional

from ..config import get_settings

logger = logging.getLogger(__name__)


def send_email(to: str, subject: str, html: str, text: Optional[str] = None) -> bool:
    s = get_settings().auth
    if not s.email_enabled:
        logger.warning("SMTP not configured — cannot email %s (%s)", to, subject)
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = s.smtp_from or s.smtp_user
    msg["To"] = to
    msg.set_content(text or "Please view this message in an HTML-capable client.")
    msg.add_alternative(html, subtype="html")

    ctx = ssl.create_default_context()
    try:
        if int(s.smtp_port) == 465:
            with smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, context=ctx, timeout=20) as srv:
                srv.login(s.smtp_user, s.smtp_password)
                srv.send_message(msg)
        else:
            with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as srv:
                srv.starttls(context=ctx)
                srv.login(s.smtp_user, s.smtp_password)
                srv.send_message(msg)
        logger.info("Sent email to %s (%s)", to, subject)
        return True
    except Exception as e:
        logger.exception("send_email to %s failed: %s", to, e)
        return False

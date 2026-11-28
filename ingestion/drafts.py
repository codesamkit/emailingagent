"""Save a reply as a Gmail draft (never sends it).

The user reviews and sends from Gmail's own Drafts folder, so the
human-in-the-loop rule from CONTEXT.md holds: this module only calls
`users.drafts.create`, never `messages.send` / `drafts.send`.
"""

from __future__ import annotations

import base64
from email.message import EmailMessage
from email.utils import getaddresses
from typing import Any, Dict

from .backoff import with_retry
from .models import RawEmail


def _reply_headers(raw: RawEmail) -> Dict[str, str]:
    """Recipient + threading headers so Gmail files the draft in the thread."""
    to = raw.headers.get("Reply-To") or raw.sender
    subject = raw.subject or ""
    if not subject.lower().startswith("re:"):
        subject = "Re: " + subject
    headers = {"To": to, "Subject": subject}
    message_id = raw.headers.get("Message-ID")
    if message_id:
        headers["In-Reply-To"] = message_id
        headers["References"] = message_id
    return headers


def build_reply_message(raw: RawEmail, body: str) -> EmailMessage:
    """RFC 5322 reply to `raw` with `body` as plain text."""
    if not getaddresses([raw.headers.get("Reply-To") or raw.sender]):
        raise ValueError("Original email has no usable sender address.")
    msg = EmailMessage()
    for name, value in _reply_headers(raw).items():
        msg[name] = value
    msg.set_content(body)
    return msg


def create_reply_draft(service, raw: RawEmail, body: str) -> Dict[str, Any]:
    """Create the draft in the original thread; returns Gmail's draft resource
    (`id`, `message.id`, `message.threadId`)."""
    if not body or not body.strip():
        raise ValueError("Draft body is empty.")
    msg = build_reply_message(raw, body)
    encoded = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    payload = {"message": {"raw": encoded, "threadId": raw.thread_id}}
    return with_retry(
        lambda: service.users().drafts().create(userId="me", body=payload).execute(),
        description="users.drafts.create({0})".format(raw.email_id),
    )

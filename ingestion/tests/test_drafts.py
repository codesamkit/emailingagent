"""Gmail draft creation: threading headers, body, and the empty-body guard."""

import base64
from datetime import datetime, timezone
from email import message_from_bytes

import pytest

from ingestion.drafts import build_reply_message, create_reply_draft
from ingestion.models import RawEmail, UNREAD


def raw_email(**headers):
    return RawEmail(
        email_id="m1", thread_id="t1", sender="Dana <dana@example.com>",
        recipients=["me@example.com"], subject="Lunch?", body="Free Friday?",
        received_at=datetime(2026, 8, 24, tzinfo=timezone.utc), read_status=UNREAD,
        headers={"Message-ID": "<abc@mail>", **headers},
    )


class FakeService:
    def __init__(self):
        self.payload = None

    def users(self):
        return self

    def drafts(self):
        return self

    def create(self, userId, body):
        self.payload = body
        return self

    def execute(self):
        return {"id": "d1", "message": {"threadId": "t1"}}


def test_reply_threads_and_prefixes_subject():
    msg = build_reply_message(raw_email(), "Sounds good.")
    assert msg["To"] == "Dana <dana@example.com>"
    assert msg["Subject"] == "Re: Lunch?"
    assert msg["In-Reply-To"] == "<abc@mail>" and msg["References"] == "<abc@mail>"


def test_reply_to_header_wins_and_re_not_doubled():
    raw = raw_email(**{"Reply-To": "team@example.com"})
    raw.subject = "Re: Lunch?"
    msg = build_reply_message(raw, "ok")
    assert msg["To"] == "team@example.com"
    assert msg["Subject"] == "Re: Lunch?"


def test_create_draft_posts_raw_in_thread():
    service = FakeService()
    result = create_reply_draft(service, raw_email(), "Sounds good.")
    assert result["id"] == "d1"
    assert service.payload["message"]["threadId"] == "t1"
    mime = message_from_bytes(base64.urlsafe_b64decode(service.payload["message"]["raw"]))
    assert "Sounds good." in mime.get_payload()


def test_empty_body_rejected():
    with pytest.raises(ValueError):
        create_reply_draft(FakeService(), raw_email(), "   ")

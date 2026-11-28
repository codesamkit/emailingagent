"""API behavior against a temporary database — no LLM, no network."""

from __future__ import annotations

import types
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from api import main
from models.schema import (
    CalendarContext,
    CalendarSlot,
    ImportanceLevel,
    ProcessedEmail,
    ProposedEvent,
    ProposedEventStatus,
    ReadStatus,
    ReplyOutlineStatus,
)
from pipeline import persist

UTC = timezone.utc
NOW = datetime(2026, 8, 24, 12, tzinfo=UTC)


def email(email_id, **overrides) -> ProcessedEmail:
    defaults = dict(
        email_id=email_id, thread_id="t-" + email_id, sender="Dana <dana@example.com>",
        subject="Subject " + email_id, received_at=NOW, read_status=ReadStatus.READ,
        is_no_reply=False, importance_score=50.0, importance_level=ImportanceLevel.MEDIUM,
        summary="A summary.", is_scheduling_related=False, processed_at=NOW,
    )
    defaults.update(overrides)
    return ProcessedEmail(**defaults)


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "api.db"
    monkeypatch.setattr(main, "DB_PATH", db_path)
    persist.upsert(
        [
            email("read-eligible", reply_outline=["Existing bullet"],
                  reply_outline_status=ReplyOutlineStatus.SUGGESTED, importance_score=90.0,
                  importance_level=ImportanceLevel.URGENT, mentioned_dates=["Friday, Aug 28"],
                  category="team planning"),
            email("unread", read_status=ReadStatus.UNREAD, importance_score=70.0,
                  importance_level=ImportanceLevel.HIGH, category="team planning"),
            email("no-reply", is_no_reply=True, no_reply_reason="no-reply@ pattern",
                  reply_outline_status=ReplyOutlineStatus.NOT_APPLICABLE,
                  importance_score=10.0, importance_level=ImportanceLevel.LOW,
                  category="newsletter"),
            email("scheduling", is_scheduling_related=True, importance_score=60.0,
                  sender="Sam <sam@other.example>", subject="Coffee next week?",
                  calendar_context=CalendarContext(
                      range_start=NOW, range_end=NOW + timedelta(days=7),
                      suggested_slots=[CalendarSlot(NOW, NOW + timedelta(minutes=30))],
                      existing_events=[{"summary": "Standup", "start": NOW, "all_day": False}],
                  )),
            email("unscored", importance_score=None, importance_level=None, processed_at=None),
            email("proposed-meeting", is_scheduling_related=True, importance_score=55.0,
                  sender="Priya <priya@example.com>", subject="Sync Thursday?",
                  proposed_event=ProposedEvent(
                      title="Sync with Priya", start=NOW + timedelta(days=3),
                      end=NOW + timedelta(days=3, minutes=30), attendees=["priya@example.com"],
                  ),
                  proposed_event_status=ProposedEventStatus.SUGGESTED),
        ],
        db_path,
    )
    return TestClient(main.app)


class TestHealthAndStats:
    def test_health_reports_row_count(self, client):
        body = client.get("/api/health").json()
        assert body["status"] == "ok"
        assert body["processedEmails"] == 6

    def test_stats_counts(self, client):
        body = client.get("/api/stats").json()
        assert body["total"] == 6
        assert body["unread"] == 1
        assert body["noReply"] == 1
        assert body["scheduling"] == 2
        assert body["withOutline"] == 1
        assert body["unprocessed"] == 1
        assert body["byLevel"]["urgent"] == 1

    def test_stats_counts_topics_biggest_first(self, client):
        body = client.get("/api/stats").json()
        assert body["byCategory"] == {"team planning": 2, "newsletter": 1}
        assert list(body["byCategory"]) == ["team planning", "newsletter"]


class TestListEmails:
    def test_returns_all_by_default(self, client):
        body = client.get("/api/emails").json()
        assert body["total"] == 6
        assert len(body["emails"]) == 6

    def test_sorted_by_importance_descending(self, client):
        ids = [e["emailId"] for e in client.get("/api/emails").json()["emails"]]
        assert ids[0] == "read-eligible"   # 90
        assert ids[-1] == "unscored"       # None sorts last

    def test_unscored_sorts_last_even_ascending(self, client):
        """Unscored means 'not known', not 'least important'."""
        ids = [e["emailId"] for e in
               client.get("/api/emails?descending=false").json()["emails"]]
        assert ids[-1] == "unscored"

    def test_sort_by_received(self, client):
        assert client.get("/api/emails?sortBy=received").status_code == 200

    def test_invalid_sort_is_rejected(self, client):
        assert client.get("/api/emails?sortBy=nonsense").status_code == 422

    def test_filter_unread(self, client):
        body = client.get("/api/emails?readStatus=unread").json()
        assert [e["emailId"] for e in body["emails"]] == ["unread"]

    def test_filter_no_reply_true(self, client):
        body = client.get("/api/emails?noReply=true").json()
        assert [e["emailId"] for e in body["emails"]] == ["no-reply"]

    def test_filter_no_reply_false_excludes_unclassified(self, client):
        """noReply=false means 'known not to be', not 'not known to be'."""
        ids = [e["emailId"] for e in client.get("/api/emails?noReply=false").json()["emails"]]
        assert "no-reply" not in ids
        assert "read-eligible" in ids

    def test_filter_scheduling(self, client):
        body = client.get("/api/emails?scheduling=true").json()
        # Importance-descending: scheduling (60) before proposed-meeting (55).
        assert [e["emailId"] for e in body["emails"]] == ["scheduling", "proposed-meeting"]

    def test_filter_has_outline(self, client):
        body = client.get("/api/emails?hasOutline=true").json()
        assert [e["emailId"] for e in body["emails"]] == ["read-eligible"]

    def test_filter_by_importance_level(self, client):
        body = client.get("/api/emails?importance=urgent").json()
        assert [e["emailId"] for e in body["emails"]] == ["read-eligible"]

    def test_filter_by_category(self, client):
        body = client.get("/api/emails?category=newsletter").json()
        assert [e["emailId"] for e in body["emails"]] == ["no-reply"]

    def test_category_filter_is_case_insensitive(self, client):
        assert client.get("/api/emails?category=NEWSLETTER").json()["total"] == 1

    def test_category_appears_in_the_list_payload(self, client):
        body = client.get("/api/emails?category=team+planning").json()
        assert body["total"] == 2
        assert all(e["category"] == "team planning" for e in body["emails"])

    def test_uncategorized_emails_have_null_category(self, client):
        body = client.get("/api/emails/scheduling").json()
        assert body["category"] is None

    def test_search_matches_subject_and_sender(self, client):
        assert client.get("/api/emails?search=coffee").json()["total"] == 1
        assert client.get("/api/emails?search=sam@other").json()["total"] == 1

    def test_filters_combine(self, client):
        assert client.get("/api/emails?readStatus=read&noReply=true").json()["total"] == 1

    def test_total_reflects_the_filtered_set_not_the_page(self, client):
        body = client.get("/api/emails?limit=1").json()
        assert body["total"] == 6
        assert len(body["emails"]) == 1

    def test_pagination_offset(self, client):
        first = client.get("/api/emails?limit=1&offset=0").json()["emails"][0]
        second = client.get("/api/emails?limit=1&offset=1").json()["emails"][0]
        assert first["emailId"] != second["emailId"]

    def test_limit_bounds_are_enforced(self, client):
        assert client.get("/api/emails?limit=0").status_code == 422
        assert client.get("/api/emails?limit=99999").status_code == 422


class TestEligibilityIsServerComputed:
    def test_eligible_email_is_marked_eligible(self, client):
        body = client.get("/api/emails/read-eligible").json()
        assert body["outlineEligible"] is True

    def test_unread_is_still_eligible(self, client):
        """Drafting eligibility no longer depends on read status."""
        assert client.get("/api/emails/unread").json()["outlineEligible"] is True

    def test_no_reply_is_not_eligible(self, client):
        body = client.get("/api/emails/no-reply").json()
        assert body["outlineEligible"] is False
        assert body["replyOutlineStatus"] == "not_applicable"


class TestGetEmail:
    def test_includes_mentioned_dates(self, client):
        assert client.get("/api/emails/read-eligible").json()["mentionedDates"] == ["Friday, Aug 28"]

    def test_mentioned_dates_defaults_to_empty_list_not_null(self, client):
        """None (never summarized) must serialize as [], not null — the
        frontend shouldn't need to null-check before checking .length."""
        assert client.get("/api/emails/unread").json()["mentionedDates"] == []

    def test_includes_calendar_context(self, client):
        body = client.get("/api/emails/scheduling").json()
        assert body["calendarContext"] is not None
        assert len(body["calendarContext"]["suggestedSlots"]) == 1
        assert body["calendarContext"]["events"][0]["summary"] == "Standup"

    def test_list_view_omits_calendar_payload(self, client):
        """The list must not ship every email's full calendar blob."""
        body = client.get("/api/emails?scheduling=true").json()
        assert body["emails"][0]["calendarContext"] is None
        assert body["emails"][0]["hasCalendarContext"] is True

    def test_related_context_is_empty_before_any_extraction_has_run(self, client):
        """Real query against the context-graph tables (Checkpoint 0), which
        are empty until Track A's extraction pipeline runs -- not a fixture,
        just naturally empty right now."""
        body = client.get("/api/emails/read-eligible").json()
        assert body["relatedContext"] == {"entities": [], "relatedEmailIds": []}

    def test_related_context_surfaces_real_mentions(self, client):
        from models import db as models_db

        with models_db.connect(main.DB_PATH) as conn:
            models_db.prepare(conn)
            conn.execute(
                "INSERT INTO entity (entity_id, kind, canonical_name, normalized_key) "
                "VALUES ('ent-1', 'case', 'Henderson escalation', 'hend-4471')"
            )
            conn.execute(
                "INSERT INTO mention (mention_id, entity_id, email_id, span_text, confidence, source) "
                "VALUES ('m1', 'ent-1', 'read-eligible', 'Henderson', 1.0, 'regex')"
            )
            conn.execute(
                "INSERT INTO mention (mention_id, entity_id, email_id, span_text, confidence, source) "
                "VALUES ('m2', 'ent-1', 'unread', 'Henderson', 1.0, 'regex')"
            )
            conn.commit()

        body = client.get("/api/emails/read-eligible").json()
        assert body["relatedContext"]["entities"] == [
            {"entityId": "ent-1", "kind": "case", "name": "Henderson escalation"}
        ]
        assert body["relatedContext"]["relatedEmailIds"] == ["unread"]

    def test_unknown_id_is_404(self, client):
        assert client.get("/api/emails/nope").status_code == 404

    def test_detail_includes_original_body_from_raw_email(self, client):
        from ingestion.models import RawEmail
        from ingestion import store

        store.upsert_emails(
            [RawEmail(
                email_id="read-eligible", thread_id="t-read-eligible",
                sender="Dana <dana@example.com>", recipients=["me@example.com"],
                subject="Subject read-eligible", body="Hi,\n\nOriginal message text.",
                received_at=NOW, read_status=ReadStatus.READ,
            )],
            main.DB_PATH,
        )
        body = client.get("/api/emails/read-eligible").json()
        assert body["body"] == "Hi,\n\nOriginal message text."

    def test_detail_body_is_null_when_raw_email_is_gone(self, client):
        body = client.get("/api/emails/unread").json()
        assert body["body"] is None


class TestEditOutline:
    def test_saves_and_marks_edited(self, client):
        response = client.patch("/api/emails/read-eligible/outline",
                                json={"outline": ["Edited bullet", "Second"]})
        assert response.status_code == 200
        body = response.json()
        assert body["replyOutline"] == ["Edited bullet", "Second"]
        assert body["replyOutlineStatus"] == "edited"

    def test_blank_bullets_are_stripped(self, client):
        body = client.patch("/api/emails/read-eligible/outline",
                            json={"outline": ["Real", "   ", ""]}).json()
        assert body["replyOutline"] == ["Real"]

    def test_allows_edit_on_an_unread_but_eligible_email(self, client):
        """Drafting eligibility no longer depends on read status — an unread,
        not-no-reply email is eligible, so editing its outline succeeds."""
        response = client.patch("/api/emails/unread/outline", json={"outline": ["x"]})
        assert response.status_code == 200
        assert response.json()["replyOutline"] == ["x"]

    def test_rejects_edit_on_no_reply_email(self, client):
        response = client.patch("/api/emails/no-reply/outline", json={"outline": ["x"]})
        assert response.status_code == 409

    def test_unknown_id_is_404(self, client):
        assert client.patch("/api/emails/nope/outline", json={"outline": ["x"]}).status_code == 404


class TestAuth:
    """Local dev (no API_TOKEN set) must keep working unauthenticated — the
    `client` fixture already exercises that implicitly. This covers what
    happens once a deployment sets API_TOKEN, without needing a second
    fixture: monkeypatch the env var per-test."""

    def test_no_token_configured_is_a_noop(self, client):
        """The baseline every other test in this file relies on."""
        assert client.get("/api/health").status_code == 200

    def test_rejects_missing_token_once_configured(self, client, monkeypatch):
        monkeypatch.setenv("API_TOKEN", "secret")
        assert client.get("/api/health").status_code == 401

    def test_rejects_wrong_token(self, client, monkeypatch):
        monkeypatch.setenv("API_TOKEN", "secret")
        response = client.get("/api/health", headers={"Authorization": "Bearer wrong"})
        assert response.status_code == 401

    def test_accepts_correct_token(self, client, monkeypatch):
        monkeypatch.setenv("API_TOKEN", "secret")
        response = client.get("/api/health", headers={"Authorization": "Bearer secret"})
        assert response.status_code == 200

    def test_index_page_never_requires_a_token(self, client, monkeypatch):
        """The page shell must load so its own JS can prompt for a token."""
        monkeypatch.setenv("API_TOKEN", "secret")
        assert client.get("/").status_code == 200


class TestFeedback:
    def test_level_correction_applies_to_all_mail_from_the_sender(self, client):
        response = client.post("/api/emails/read-eligible/feedback", json={"level": "low"})

        assert response.status_code == 200
        body = response.json()
        assert body["email"]["importanceLevel"] == "low"
        assert body["affected"] >= 2  # dana@example.com sends several fixtures

        sibling = client.get("/api/emails/unread").json()
        assert sibling["importanceLevel"] == "low"
        assert "feedback" in sibling["importanceJustification"].lower()

    def test_no_reply_correction_strips_the_outline(self, client):
        response = client.post("/api/emails/read-eligible/feedback", json={"isNoReply": True})

        assert response.status_code == 200
        body = response.json()["email"]
        assert body["isNoReply"] is True
        assert body["replyOutline"] is None
        assert body["replyOutlineStatus"] == "not_applicable"

    def test_correction_survives_a_reprocess(self, client, tmp_path):
        """The loop part of the feedback loop: pipeline runs re-apply the
        prior, so the model can never silently undo a correction."""
        from pipeline.refresh import apply_feedback_priors

        client.post("/api/emails/read-eligible/feedback", json={"level": "low"})
        db_path = main.DB_PATH

        # Simulate the model re-scoring the row back to urgent on a later run.
        row = persist.get("read-eligible", db_path)
        row.importance_level = ImportanceLevel.URGENT
        row.importance_score = 90.0
        persist.upsert([row], db_path)

        assert apply_feedback_priors(db_path) >= 1
        assert persist.get("read-eligible", db_path).importance_level == ImportanceLevel.LOW

    def test_rejects_empty_and_garbage(self, client):
        assert client.post("/api/emails/read-eligible/feedback", json={}).status_code == 422
        assert client.post(
            "/api/emails/read-eligible/feedback", json={"level": "megaurgent"}
        ).status_code == 422

    def test_unknown_id_is_404(self, client):
        assert client.post("/api/emails/nope/feedback", json={"level": "low"}).status_code == 404


class TestClearFeedback:
    """Undo. Without it a correction is permanent: priors are per-sender and
    latest-wins, so one stray click follows every email from that sender."""

    @pytest.fixture(autouse=True)
    def _stub_rescore(self, monkeypatch):
        """Clearing re-scores the sender's mail, which is an LLM call per
        email. The route's job is to clear and then re-score; that it calls
        the scorer is what is asserted, not what the scorer returns."""
        calls = []
        monkeypatch.setattr(
            "pipeline.refresh.rescore_sender",
            lambda sender, db_path=None: calls.append(sender) or len(calls),
        )
        self.rescore_calls = calls

    def test_clearing_stops_the_prior_being_applied(self, client):
        client.post("/api/emails/read-eligible/feedback", json={"level": "low"})
        assert client.get("/api/emails/unread").json()["importanceLevel"] == "low"

        response = client.delete("/api/emails/read-eligible/feedback")

        assert response.status_code == 200
        assert response.json()["removed"] == 1
        assert self.rescore_calls  # the overwritten level has to be recomputed

        from feedback import store as feedback_store

        assert feedback_store.sender_priors(main.DB_PATH) == {}

    def test_can_clear_one_kind_and_keep_the_other(self, client):
        client.post("/api/emails/read-eligible/feedback", json={"level": "low"})
        client.post("/api/emails/read-eligible/feedback", json={"isNoReply": True})

        response = client.delete("/api/emails/read-eligible/feedback?kind=level")

        assert response.status_code == 200
        assert response.json()["removed"] == 1

        from feedback import store as feedback_store

        priors = feedback_store.sender_priors(main.DB_PATH)
        assert list(priors.values()) == [{"is_no_reply": True}]

    def test_clearing_nothing_is_a_success_not_an_error(self, client):
        """The UI shows the button unconditionally — it cannot know whether a
        prior exists — so "nothing to forget" must not read as a failure."""
        response = client.delete("/api/emails/read-eligible/feedback")

        assert response.status_code == 200
        assert response.json()["removed"] == 0
        assert not self.rescore_calls  # nothing changed, so nothing to re-score

    def test_rejects_a_garbage_kind(self, client):
        assert client.delete(
            "/api/emails/read-eligible/feedback?kind=nonsense"
        ).status_code == 422

    def test_unknown_id_is_404(self, client):
        assert client.delete("/api/emails/nope/feedback").status_code == 404


class TestIndexPage:
    def test_root_serves_the_review_ui(self, client):
        response = client.get("/")
        assert response.status_code == 200
        assert "text/html" in response.headers["content-type"]
        # Structural markers, not the product name — the page's branding is
        # free to change without breaking the API contract.
        assert 'id="queue"' in response.text
        assert 'id="detail"' in response.text


class TestExpandDraft:
    def test_expands_outline_into_a_draft(self, client, monkeypatch):
        """Returns prose for the user to review — nothing is sent."""
        import json as _json

        from drafting import expand as expand_module

        class _Block:
            type = "text"
            text = _json.dumps({"draft": "Hi,\n\nConfirmed.\n\nBest,"})

        class _Fake:
            class messages:
                @staticmethod
                def create(**kwargs):
                    return type("R", (), {"content": [_Block()]})()

        monkeypatch.setattr(expand_module, "_get_default_client", lambda: _Fake())

        response = client.post("/api/emails/read-eligible/expand")
        assert response.status_code == 200
        assert response.json()["draft"].startswith("Hi,")

    def test_email_without_outline_is_409(self, client):
        assert client.post("/api/emails/unread/expand").status_code == 409

    def test_unknown_id_is_404(self, client):
        assert client.post("/api/emails/nope/expand").status_code == 404


class TestGetCalendar:
    """GET /api/calendar -- the whole-window read behind the extension's
    Calendar tab. The Google call is stubbed; what's under test is the route's
    bounds checking, error mapping, and that it reuses calendar_to_json."""

    def _context(self):
        start = datetime(2026, 8, 24, 9, 0, tzinfo=timezone.utc)
        return CalendarContext(
            range_start=start,
            range_end=start + timedelta(days=7),
            busy_blocks=[CalendarSlot(start=start, end=start + timedelta(minutes=30))],
            existing_events=[
                {
                    "summary": "Standup",
                    "start": start,
                    "end": start + timedelta(minutes=30),
                    "all_day": False,
                }
            ],
            suggested_slots=[],
        )

    def test_returns_the_serialized_window(self, client, monkeypatch):
        from calendaring import context as context_module

        monkeypatch.setattr(
            context_module, "get_calendar_context", lambda **kwargs: self._context()
        )
        response = client.get("/api/calendar?days=7")
        assert response.status_code == 200
        body = response.json()
        assert body["eventCount"] == 1
        assert body["events"][0]["summary"] == "Standup"
        assert body["events"][0]["allDay"] is False
        assert len(body["busyBlocks"]) == 1

    def test_days_is_passed_through(self, client, monkeypatch):
        from calendaring import context as context_module

        seen = {}

        def fake(**kwargs):
            seen.update(kwargs)
            return self._context()

        monkeypatch.setattr(context_module, "get_calendar_context", fake)
        client.get("/api/calendar?days=3")
        assert seen["days"] == 3

    @pytest.mark.parametrize("days", [0, 31, -1])
    def test_days_is_bounded(self, client, days):
        """Rejected before any Google call -- one request must not be able to
        fan out into an unbounded Calendar fetch."""
        assert client.get("/api/calendar?days={0}".format(days)).status_code == 422

    def test_unreadable_calendar_is_503_not_500(self, client, monkeypatch):
        """A missing or expired token is a "go re-auth" condition, so it must
        surface as an actionable message rather than an opaque server error."""
        from calendaring import context as context_module

        def boom(**kwargs):
            raise RuntimeError("no token")

        monkeypatch.setattr(context_module, "get_calendar_context", boom)
        response = client.get("/api/calendar")
        assert response.status_code == 503
        assert "calendaring.cli auth" in response.json()["detail"]


class TestApproveCalendarEvent:
    def test_approve_creates_the_event_and_persists_the_id(self, client, monkeypatch):
        from calendaring import events as events_module

        def fake_create_event(proposed, **kwargs):
            from dataclasses import replace

            return replace(proposed, google_event_id="gcal-xyz")

        monkeypatch.setattr(events_module, "create_event", fake_create_event)

        response = client.post("/api/emails/proposed-meeting/calendar-event/approve")
        assert response.status_code == 200
        body = response.json()
        assert body["proposedEventStatus"] == "approved"
        assert body["proposedEvent"]["googleEventId"] == "gcal-xyz"

    def test_approve_persists_failure_without_raising_to_the_client(self, client, monkeypatch):
        from calendaring import events as events_module

        def fake_create_event(proposed, **kwargs):
            from dataclasses import replace

            return replace(proposed, google_event_id=None, error="quota exceeded")

        monkeypatch.setattr(events_module, "create_event", fake_create_event)

        response = client.post("/api/emails/proposed-meeting/calendar-event/approve")
        assert response.status_code == 502
        assert "quota exceeded" in response.json()["detail"]

        back = client.get("/api/emails/proposed-meeting").json()
        assert back["proposedEventStatus"] == "failed"

    def test_approve_on_email_with_no_pending_proposal_is_409(self, client):
        response = client.post("/api/emails/scheduling/calendar-event/approve")
        assert response.status_code == 409

    def test_unknown_id_is_404(self, client):
        assert client.post("/api/emails/nope/calendar-event/approve").status_code == 404

    def test_approve_is_rejected_a_second_time(self, client, monkeypatch):
        """A repeated approve must not double-book — the endpoint is not
        idempotent on purpose once a decision has been recorded."""
        from calendaring import events as events_module

        def fake_create_event(proposed, **kwargs):
            from dataclasses import replace

            return replace(proposed, google_event_id="gcal-once")

        monkeypatch.setattr(events_module, "create_event", fake_create_event)

        first = client.post("/api/emails/proposed-meeting/calendar-event/approve")
        assert first.status_code == 200
        second = client.post("/api/emails/proposed-meeting/calendar-event/approve")
        assert second.status_code == 409

    def test_retry_after_a_failed_attempt_is_allowed(self, client, monkeypatch):
        """The review UI's Retry button re-POSTs approve on a FAILED
        proposal — the gate must accept that starting state, not just
        SUGGESTED."""
        from calendaring import events as events_module
        from dataclasses import replace

        monkeypatch.setattr(
            events_module, "create_event",
            lambda proposed, **kwargs: replace(proposed, google_event_id=None, error="down"),
        )
        first = client.post("/api/emails/proposed-meeting/calendar-event/approve")
        assert first.status_code == 502
        assert client.get("/api/emails/proposed-meeting").json()["proposedEventStatus"] == "failed"

        monkeypatch.setattr(
            events_module, "create_event",
            lambda proposed, **kwargs: replace(proposed, google_event_id="gcal-retry-ok"),
        )
        retry = client.post("/api/emails/proposed-meeting/calendar-event/approve")
        assert retry.status_code == 200
        assert retry.json()["proposedEventStatus"] == "approved"


class TestDeclineCalendarEvent:
    def test_decline_records_the_decision_without_calling_calendar(self, client, monkeypatch):
        from calendaring import events as events_module

        class ExplodingCreateEvent:
            def __call__(self, *args, **kwargs):
                raise AssertionError("Calendar API must not be called on decline")

        monkeypatch.setattr(events_module, "create_event", ExplodingCreateEvent())

        response = client.post("/api/emails/proposed-meeting/calendar-event/decline")
        assert response.status_code == 200
        assert response.json()["proposedEventStatus"] == "declined"

    def test_decline_on_email_with_no_pending_proposal_is_409(self, client):
        response = client.post("/api/emails/scheduling/calendar-event/decline")
        assert response.status_code == 409

    def test_unknown_id_is_404(self, client):
        assert client.post("/api/emails/nope/calendar-event/decline").status_code == 404

    def test_decline_after_a_failed_approve_attempt_is_allowed(self, client, monkeypatch):
        from calendaring import events as events_module
        from dataclasses import replace

        monkeypatch.setattr(
            events_module, "create_event",
            lambda proposed, **kwargs: replace(proposed, google_event_id=None, error="down"),
        )
        assert client.post("/api/emails/proposed-meeting/calendar-event/approve").status_code == 502

        response = client.post("/api/emails/proposed-meeting/calendar-event/decline")
        assert response.status_code == 200
        assert response.json()["proposedEventStatus"] == "declined"


def _approve(client, monkeypatch, google_event_id="gcal-xyz"):
    """Get `proposed-meeting` into APPROVED state so update/cancel have
    something to act on — mirrors TestApproveCalendarEvent's own setup."""
    from calendaring import events as events_module
    from dataclasses import replace

    monkeypatch.setattr(
        events_module, "create_event",
        lambda proposed, **kwargs: replace(proposed, google_event_id=google_event_id),
    )
    response = client.post("/api/emails/proposed-meeting/calendar-event/approve")
    assert response.status_code == 200
    return response.json()


class TestUpdateCalendarEvent:
    def test_renames_and_reschedules_the_approved_event(self, client, monkeypatch):
        _approve(client, monkeypatch)
        from calendaring import events as events_module

        captured = {}

        def fake_update(event_id, **kwargs):
            captured["event_id"] = event_id
            captured.update(kwargs)
            return {"id": event_id}

        monkeypatch.setattr(events_module, "update_event", fake_update)

        new_start = NOW + timedelta(days=4)
        new_end = new_start + timedelta(minutes=30)
        response = client.post(
            "/api/emails/proposed-meeting/calendar-event/update",
            json={"summary": "Renamed sync", "start": new_start.isoformat(), "end": new_end.isoformat()},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["proposedEventStatus"] == "approved"
        assert body["proposedEvent"]["title"] == "Renamed sync"
        assert body["proposedEvent"]["start"] == new_start.isoformat()
        assert body["proposedEvent"]["googleEventId"] == "gcal-xyz"
        assert captured["event_id"] == "gcal-xyz"
        assert captured["summary"] == "Renamed sync"

    def test_partial_update_only_changes_given_fields(self, client, monkeypatch):
        approved = _approve(client, monkeypatch)
        from calendaring import events as events_module

        monkeypatch.setattr(events_module, "update_event", lambda event_id, **kwargs: {"id": event_id})

        response = client.post(
            "/api/emails/proposed-meeting/calendar-event/update",
            json={"location": "Room 5"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["proposedEvent"]["location"] == "Room 5"
        assert body["proposedEvent"]["title"] == approved["proposedEvent"]["title"]
        assert body["proposedEvent"]["start"] == approved["proposedEvent"]["start"]

    def test_requires_an_approved_event(self, client):
        """proposed-meeting starts SUGGESTED — nothing to update yet."""
        response = client.post(
            "/api/emails/proposed-meeting/calendar-event/update", json={"summary": "x"}
        )
        assert response.status_code == 409

    def test_unknown_id_is_404(self, client):
        response = client.post("/api/emails/nope/calendar-event/update", json={"summary": "x"})
        assert response.status_code == 404

    def test_failed_update_leaves_status_approved(self, client, monkeypatch):
        """A failed edit must not lose the fact that a real event exists."""
        _approve(client, monkeypatch)
        from calendaring import events as events_module
        from calendaring.tests.fakes import http_error

        def raise_403(event_id, **kwargs):
            raise http_error(403, "insufficientPermissions")

        monkeypatch.setattr(events_module, "update_event", raise_403)

        response = client.post(
            "/api/emails/proposed-meeting/calendar-event/update", json={"summary": "x"}
        )
        assert response.status_code == 503
        assert client.get("/api/emails/proposed-meeting").json()["proposedEventStatus"] == "approved"


class TestCancelCalendarEvent:
    def test_cancels_and_marks_declined(self, client, monkeypatch):
        _approve(client, monkeypatch)
        from calendaring import events as events_module

        captured = {}
        monkeypatch.setattr(
            events_module, "delete_event",
            lambda event_id, **kwargs: captured.setdefault("event_id", event_id),
        )

        response = client.post("/api/emails/proposed-meeting/calendar-event/cancel")
        assert response.status_code == 200
        body = response.json()
        assert body["proposedEventStatus"] == "declined"
        assert body["proposedEvent"]["googleEventId"] is None
        assert captured["event_id"] == "gcal-xyz"

    def test_requires_an_approved_event(self, client):
        response = client.post("/api/emails/proposed-meeting/calendar-event/cancel")
        assert response.status_code == 409

    def test_unknown_id_is_404(self, client):
        assert client.post("/api/emails/nope/calendar-event/cancel").status_code == 404

    def test_google_403_maps_to_503(self, client, monkeypatch):
        _approve(client, monkeypatch)
        from calendaring import events as events_module
        from calendaring.tests.fakes import http_error

        def raise_403(event_id, **kwargs):
            raise http_error(403, "insufficientPermissions")

        monkeypatch.setattr(events_module, "delete_event", raise_403)

        response = client.post("/api/emails/proposed-meeting/calendar-event/cancel")
        assert response.status_code == 503
        # Cancel failed — the event must still be considered approved.
        assert client.get("/api/emails/proposed-meeting").json()["proposedEventStatus"] == "approved"


class TestTodos:
    """The fixture's DB rows are written via persist.upsert alone, so the
    derived todo_item table starts empty — each test syncs it explicitly,
    the same way the pipeline does at the end of a run."""

    def _sync(self, db_path):
        from pipeline import persist as persist_module
        from pipeline import todo

        todo.sync(persist_module.all_processed(db_path), db_path)

    def test_action_items_appear_as_todos(self, client, tmp_path, monkeypatch):
        db_path = main.DB_PATH
        persist.upsert(
            [email("with-actions", action_items=["Send the signed contract"],
                   is_no_reply=True, reply_outline_status=ReplyOutlineStatus.NOT_APPLICABLE)],
            db_path,
        )
        self._sync(db_path)

        response = client.get("/api/todos")
        assert response.status_code == 200
        body = response.json()
        texts = {t["text"] for t in body["todos"]}
        assert "Send the signed contract" in texts

    def test_needs_reply_todo_for_unreplied_eligible_email(self, client):
        db_path = main.DB_PATH
        self._sync(db_path)

        response = client.get("/api/todos")
        todos = response.json()["todos"]
        assert any(
            t["kind"] == "needs_reply" and t["emailId"] == "read-eligible" for t in todos
        )

    def test_no_reply_and_unread_emails_get_no_needs_reply_todo(self, client):
        db_path = main.DB_PATH
        self._sync(db_path)

        todos = client.get("/api/todos").json()["todos"]
        email_ids = {t["emailId"] for t in todos if t["kind"] == "needs_reply"}
        assert "no-reply" not in email_ids

    def test_complete_removes_it_from_the_open_list(self, client):
        db_path = main.DB_PATH
        persist.upsert(
            [email("with-one-action", action_items=["Follow up with legal"],
                   is_no_reply=True, reply_outline_status=ReplyOutlineStatus.NOT_APPLICABLE)],
            db_path,
        )
        self._sync(db_path)
        todo_id = next(
            t["todoId"] for t in client.get("/api/todos").json()["todos"]
            if t["text"] == "Follow up with legal"
        )

        response = client.post("/api/todos/{0}/complete".format(todo_id))
        assert response.status_code == 200

        remaining = client.get("/api/todos").json()["todos"]
        assert not any(t["todoId"] == todo_id for t in remaining)

    def test_completing_unknown_id_is_404(self, client):
        assert client.post("/api/todos/does-not-exist/complete").status_code == 404

    def test_completing_twice_is_404_the_second_time(self, client):
        db_path = main.DB_PATH
        persist.upsert(
            [email("dup", action_items=["One task"],
                   is_no_reply=True, reply_outline_status=ReplyOutlineStatus.NOT_APPLICABLE)],
            db_path,
        )
        self._sync(db_path)
        todo_id = next(
            t["todoId"] for t in client.get("/api/todos").json()["todos"]
            if t["text"] == "One task"
        )

        assert client.post("/api/todos/{0}/complete".format(todo_id)).status_code == 200
        assert client.post("/api/todos/{0}/complete".format(todo_id)).status_code == 404


class TestGmailDraft:
    @staticmethod
    def _patch_gmail(monkeypatch, calls):
        from ingestion import drafts, gmail_auth, store

        raw = types.SimpleNamespace(thread_id="t-read-eligible")
        monkeypatch.setattr(store, "get", lambda email_id, db_path=None: raw)
        monkeypatch.setattr(gmail_auth, "get_gmail_service", lambda **kw: "svc")

        def fake_create(service, raw_email, body):
            calls.append((service, raw_email, body))
            return {"id": "d1"}

        monkeypatch.setattr(drafts, "create_reply_draft", fake_create)
        return raw

    def test_saves_override_text(self, client, monkeypatch):
        calls = []
        self._patch_gmail(monkeypatch, calls)
        r = client.post("/api/emails/read-eligible/gmail-draft", json={"draft": "Hello there"})
        assert r.status_code == 200
        assert r.json()["draftId"] == "d1"
        assert calls[0][2] == "Hello there"

    def test_no_reply_sender_refused(self, client, monkeypatch):
        self._patch_gmail(monkeypatch, [])
        assert client.post("/api/emails/no-reply/gmail-draft", json={"draft": "x"}).status_code == 409

    def test_no_stored_draft_and_no_override_conflicts(self, client, monkeypatch):
        self._patch_gmail(monkeypatch, [])
        assert client.post("/api/emails/unread/gmail-draft", json={}).status_code == 409

    def test_unknown_email_404(self, client, monkeypatch):
        self._patch_gmail(monkeypatch, [])
        assert client.post("/api/emails/nope/gmail-draft", json={"draft": "x"}).status_code == 404

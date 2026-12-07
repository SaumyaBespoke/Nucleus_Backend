"""Leave proposals are checked like Confirm before a card is shown (QA sheet fixes)."""

from datetime import date

from services.ai.leave.precheck import explain_refusal, precheck_leave_change
from services.ai.reply_cleanup import strip_closing_offer
from services.leave.request_service import RequestConflict, RequestError, RequestForbidden

TODAY = date(2026, 12, 7)


class _Savepoint:
    def __init__(self, log):
        self.log = log

    def rollback(self):
        self.log.append("rollback")


class _Session:
    def __init__(self):
        self.log = []

    def begin_nested(self):
        self.log.append("begin")
        return _Savepoint(self.log)


def test_a_refused_change_is_rolled_back_and_explained():
    db = _Session()

    def run():
        raise RequestError("retroactive request requires an HR exception")

    result = precheck_leave_change(db, run, start_date=date(2026, 11, 13), today=TODAY)
    assert result["refused"] is True
    assert "13 Nov 2026" in result["error"] and "more than 7 days in the past" in result["error"]
    assert db.log == ["begin", "rollback"]


def test_an_allowed_change_is_still_rolled_back():
    db = _Session()
    assert precheck_leave_change(db, lambda: None) is None
    assert db.log == ["begin", "rollback"]


def test_a_session_without_savepoints_skips_the_check():
    assert precheck_leave_change(object(), lambda: None) is None


def test_refusals_are_definite_sentences():
    assert "2028 leave balance has not been opened" in explain_refusal(
        "leave balance does not exist", start_date=date(2028, 2, 29), today=TODAY
    )
    assert "You already have leave" in explain_refusal(
        str(RequestConflict("leave session is already requested")), start_date=TODAY
    )
    assert "at most 500 characters" in explain_refusal("reason must be at most 500 characters")
    assert "in the past" in explain_refusal(
        str(RequestForbidden("an employee cannot cancel leave whose dates have already passed"))
    )
    assert "only before it starts" in explain_refusal(
        "an employee cannot cancel approved leave on or after the start date"
    )


def test_closing_offers_and_for_more_details_lines_are_removed():
    reply = (
        "The notice period is **60 days**.\n\n"
        'For more details, you may refer to the "Handbook.docx." If you have further questions, please let me know!'
    )
    assert strip_closing_offer(reply) == "The notice period is **60 days**."
    assert strip_closing_offer(
        "Please shorten your reason.\n\nIf you would like, I can assist in summarising it. Just let me know!"
    ) == "Please shorten your reason."
    fixed = "This is not covered in the HR policy document. Please contact HR Admin for this."
    assert strip_closing_offer(fixed) == fixed


def test_a_second_decision_is_refused_for_the_approver_only():
    import uuid
    from datetime import date, datetime, timezone
    from types import SimpleNamespace

    from services.ai.leave.precheck import already_decided

    approver = uuid.uuid4()
    request = SimpleNamespace(
        status="approved",
        assigned_approver_user_id=approver,
        decided_at=datetime(2026, 12, 2, tzinfo=timezone.utc),
        start_date=date(2026, 12, 9),
        end_date=date(2026, 12, 9),
    )
    db = SimpleNamespace(get=lambda _model, _code: request)
    refused = already_decided(db, uuid.uuid4(), member_id=approver)
    assert refused["refused"] is True and "already approved on 2 Dec 2026" in refused["error"]
    assert already_decided(db, uuid.uuid4(), member_id=uuid.uuid4()) is None  # someone else: no hint
    assert already_decided(db, uuid.uuid4(), hr=True)["status"] == "approved"
    request.status = "pending"
    assert already_decided(db, uuid.uuid4(), member_id=approver) is None


def test_invented_policy_quotes_are_removed_unless_the_policy_was_read():
    from langchain_core.messages import AIMessage, HumanMessage

    from services.ai.graph import drop_unsourced_policy_quotes
    from services.ai.routing_hints import LEAVE_DECISION_HINT, self_service_routing_hint

    reply = 'No.\n\n> "A manager cannot approve a leave request that has already been approved." (Section 4.3)'
    no_read = [HumanMessage(content="Can I approve Diya's already approved leave?"), AIMessage(content=reply)]
    assert "(Section 4.3)" not in drop_unsourced_policy_quotes(reply, no_read)
    read = [
        HumanMessage(content="Can I carry forward leave?"),
        AIMessage(content="", tool_calls=[{"name": "read_leave_policy_content", "args": {}, "id": "1"}]),
        AIMessage(content=reply),
    ]
    assert "(Section 4.3)" in drop_unsourced_policy_quotes(reply, read)
    assert self_service_routing_hint("Can I approve Diya's already approved leave?") == LEAVE_DECISION_HINT


def test_a_decision_on_someone_elses_request_is_refused():
    import uuid
    from types import SimpleNamespace

    from services.ai.leave.tools import _wrong_person

    owner = SimpleNamespace(full_name="Rohan Das", first_name="Rohan", last_name="Das")
    request = SimpleNamespace(job_code=uuid.uuid4())

    def get(model, key):
        return request if model.__name__ == "nc_leave_request" else owner

    db = SimpleNamespace(get=get)
    refused = _wrong_person(db, uuid.uuid4(), "Diya Patel")
    assert refused["refused"] is True and "belongs to Rohan Das, not Diya Patel" in refused["error"]
    assert _wrong_person(db, uuid.uuid4(), "Rohan") is None
    assert _wrong_person(db, uuid.uuid4(), None) is None

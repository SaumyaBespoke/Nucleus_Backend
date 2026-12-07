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

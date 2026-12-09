"""Phase 3 runtime hardening (production readiness audit, 9 Dec 2026).

H-07 database pool settings  H-03 AI request lifecycle  H-02 rate limits
H-08 health and readiness    M-01 no blocking work on the event loop
"""

import inspect
import itertools
import threading
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import text
from sqlalchemy.orm import Session

import security
from database import engine_options, get_db
from main import app
from models.user import nc_user
from services.rate_limit import Decision, InMemoryBackend, RateLimiter, Rule

_CODES = itertools.count(975000)


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


# --- H-02: the limiter ----------------------------------------------------------------


def test_window_expiry_frees_slots():
    clock = _Clock()
    limiter = RateLimiter(InMemoryBackend(), clock=clock)
    rule = Rule("k", 2, 60)
    assert limiter.backend.hit([rule], clock()).allowed
    assert limiter.backend.hit([rule], clock()).allowed
    refused = limiter.backend.hit([rule], clock())
    assert refused == Decision(False, 60)
    clock.now += 59
    assert limiter.backend.hit([rule], clock()).retry_after == 1
    clock.now += 1.01  # the first two events leave the 60 s window
    assert limiter.backend.hit([rule], clock()).allowed


def test_concurrent_hits_never_exceed_the_limit():
    backend = InMemoryBackend()
    rule = Rule("burst", 10, 60)
    barrier = threading.Barrier(50)
    results = []

    def worker():
        barrier.wait()
        results.append(backend.hit([rule], time.monotonic()).allowed)

    threads = [threading.Thread(target=worker) for _ in range(50)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count(True) == 10 and results.count(False) == 40


def test_concurrent_login_failures_are_all_counted(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_LOGIN_FAILURES", "25")
    limiter = RateLimiter(InMemoryBackend())
    threads = [threading.Thread(target=limiter.login_failed, args=("a@example.test",)) for _ in range(25)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert limiter.login_blocked("a@example.test").allowed is False


def test_counters_are_independent_per_email_and_per_user(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_LOGIN_FAILURES", "2")
    monkeypatch.setenv("RATE_LIMIT_CHAT_PER_MINUTE", "1")
    limiter = RateLimiter(InMemoryBackend())
    for _ in range(2):
        limiter.login_failed("Ana@Example.test ")
    assert limiter.login_blocked("ana@example.test").allowed is False  # same email, normalized
    assert limiter.login_blocked("ben@example.test").allowed is True
    first, second = uuid.uuid4(), uuid.uuid4()
    assert limiter.check_chat(first).allowed and limiter.check_chat(second).allowed
    assert limiter.check_chat(first).allowed is False and limiter.check_chat(uuid.uuid4()).allowed


def test_a_refused_check_records_nothing():
    backend = InMemoryBackend()
    small, big = Rule("a", 1, 60), Rule("b", 5, 60)
    assert backend.hit([small, big], 0).allowed
    for _ in range(3):
        assert backend.hit([small, big], 1).allowed is False
    assert backend.hit([big], 2).allowed  # b counted once, not four times


def test_limits_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    limiter = RateLimiter(InMemoryBackend())
    for _ in range(50):
        assert limiter.login_failed("x@example.test").allowed
        assert limiter.check_chat("u").allowed
    assert limiter.login_blocked("x@example.test").allowed
    assert limiter.check_login_source("1.2.3.4").allowed


# --- H-02: sign-in and chat over HTTP -----------------------------------------------------


@pytest.fixture
def client(postgres_db):
    assert postgres_db.execute(text("SELECT current_database()")).scalar_one() == "nucleus_alembic_scratch"

    def _override():
        yield postgres_db

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _account(db, password="Correct-horse-1", level=security.EMPLOYEE):
    code = next(_CODES)
    row = nc_user(user_code=code, accessLevel=level, emailID=f"rate.{code}@example.com", firstName="Rate",
                  lastName=str(code), status=1, deleted=False, password=security.hash_password(password))
    db.add(row)
    db.commit()  # a refused request rolls the session back; keep the account
    return row


def _login(client, email, password):
    return client.post("/api/1.0/userlogin", json={"member_email": email, "member_password": password})


def test_the_real_employee_is_never_locked_out(client, postgres_db):
    """Five wrong passwords (default threshold), then the correct one: accepted."""
    account = _account(postgres_db)
    codes = [_login(client, account.emailID, "wrong").status_code for _ in range(6)]
    assert codes == [401, 401, 401, 401, 401, 429]  # wrong passwords past the threshold: 429
    signed_in = _login(client, account.emailID, "Correct-horse-1")
    assert signed_in.status_code == 200 and signed_in.json()["access_token"]


def test_a_successful_sign_in_resets_the_counter_and_wrong_passwords_are_limited_again(client, postgres_db):
    account = _account(postgres_db)
    for _ in range(5):
        assert _login(client, account.emailID, "wrong").status_code == 401
    assert _login(client, account.emailID, "Correct-horse-1").status_code == 200  # clears the count
    codes = [_login(client, account.emailID, "wrong").status_code for _ in range(6)]
    assert codes == [401, 401, 401, 401, 401, 429]  # a fresh allowance of five, then limited again
    limited = _login(client, account.emailID, "wrong")
    assert limited.status_code == 429 and int(limited.headers["Retry-After"]) > 0
    assert limited.json()["message"] == "Too many sign-in attempts. Please wait a few minutes and try again."
    assert _login(client, account.emailID, "Correct-horse-1").status_code == 200  # still never locked out


def test_failures_are_counted_per_normalized_email(client, postgres_db):
    account = _account(postgres_db)
    for variant in (account.emailID.upper(), f"  {account.emailID}", account.emailID.title()):
        _login(client, variant, "wrong")
    for _ in range(2):
        _login(client, account.emailID, "wrong")
    assert _login(client, account.emailID, "wrong").status_code == 429  # all five variants counted together


def test_unknown_emails_get_the_same_answers_as_real_ones(client, postgres_db, monkeypatch):
    """Status, message, Retry-After presence and payload shape match: nothing shows which emails exist."""
    monkeypatch.setenv("RATE_LIMIT_LOGIN_FAILURES", "2")
    real = _account(postgres_db)
    unknown = f"nobody.{uuid.uuid4().hex[:8]}@example.com"

    def visible(response):
        body = response.json()
        return (response.status_code, body["message"], body["code"], sorted(body),
                "retry-after" in {k.lower() for k in response.headers})

    answers = {email: [visible(_login(client, email, "wrong")) for _ in range(4)] for email in (real.emailID, unknown)}
    assert answers[real.emailID] == answers[unknown]
    assert [answer[0] for answer in answers[unknown]] == [401, 401, 429, 429]
    assert [answer[4] for answer in answers[unknown]] == [False, False, True, True]


def test_the_shared_source_ceiling_is_generous_and_configurable(client, postgres_db, monkeypatch):
    # Every browser sign-in arrives from the NextAuth server's address.
    accounts = [_account(postgres_db) for _ in range(30)]
    assert all(_login(client, a.emailID, "Correct-horse-1").status_code == 200 for a in accounts)

    from services.rate_limit import limiter

    limiter.backend.clear()  # the 30 sign-ins above count in the same window
    monkeypatch.setenv("RATE_LIMIT_LOGIN_SOURCE_LIMIT", "2")
    codes = [_login(client, a.emailID, "Correct-horse-1").status_code for a in accounts[:3]]
    assert codes == [200, 200, 429]
    monkeypatch.setenv("RATE_LIMIT_LOGIN_SOURCE_LIMIT", "0")  # 0 switches the ceiling off
    assert _login(client, accounts[2].emailID, "Correct-horse-1").status_code == 200


def _chat_auth(account):
    return {"Authorization": f"Bearer {security.create_jwt_token(account.emailID, str(account.user_id))}"}


def _stub_turn(monkeypatch, gate=None):
    from schemas.ai.assistant import AssistantChatResponse

    def turn(body, current_user, db):
        if gate is not None:
            gate.wait(5)
        return AssistantChatResponse(message="ok", conversation_id=uuid.uuid4())

    monkeypatch.setattr("endpoints.ai.assistant._chat_turn", turn)


def test_chat_is_limited_per_user(client, postgres_db, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_CHAT_PER_MINUTE", "2")
    _stub_turn(monkeypatch)
    alice, bob = _account(postgres_db), _account(postgres_db)
    codes = [client.post("/api/1.0/ai/chat", json={"message": "hi"}, headers=_chat_auth(alice)).status_code
             for _ in range(3)]
    assert codes == [200, 200, 429]
    refused = client.post("/api/1.0/ai/chat", json={"message": "hi"}, headers=_chat_auth(alice))
    assert int(refused.headers["Retry-After"]) > 0 and "faster than the assistant" in refused.json()["message"]
    assert client.post("/api/1.0/ai/chat", json={"message": "hi"}, headers=_chat_auth(bob)).status_code == 200


def test_concurrent_chat_turns_are_capped_per_process(client, postgres_db, monkeypatch):
    import endpoints.ai.assistant as assistant

    monkeypatch.setattr(assistant, "_TURN_SLOTS", threading.BoundedSemaphore(1))
    gate = threading.Event()
    _stub_turn(monkeypatch, gate)
    first, second = _account(postgres_db), _account(postgres_db)
    result = {}
    slow = threading.Thread(target=lambda: result.setdefault(
        "first", client.post("/api/1.0/ai/chat", json={"message": "hi"}, headers=_chat_auth(first)).status_code))
    slow.start()
    for _ in range(50):  # wait until the first turn holds the only slot
        if assistant._TURN_SLOTS._value == 0:
            break
        time.sleep(0.05)
    busy = client.post("/api/1.0/ai/chat", json={"message": "hi"}, headers=_chat_auth(second))
    gate.set()
    slow.join()
    assert busy.status_code == 429 and busy.json()["message"] == "The assistant is busy right now. Please try again in a moment."
    assert result["first"] == 200
    assert client.post("/api/1.0/ai/chat", json={"message": "hi"}, headers=_chat_auth(second)).status_code == 200


# --- H-03: AI request lifecycle -------------------------------------------------------------


class _RecordingModel:
    def __init__(self, replies, on_invoke):
        self.replies = list(replies)
        self.on_invoke = on_invoke

    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        self.on_invoke()
        return self.replies.pop(0)


def test_the_database_connection_is_released_before_every_model_call(postgres_engine, monkeypatch):
    """While the model works, the request session holds no pooled connection (or lock)."""
    from langchain_core.tools import tool

    from services.ai import graph as graph_module

    session = Session(bind=postgres_engine)
    pool = postgres_engine.pool
    baseline = pool.checkedout()
    seen = []

    @tool("count_rows")
    def count_rows() -> str:
        """Read something from the database."""
        return str(session.execute(text("SELECT 1")).scalar_one())

    replies = [
        AIMessage(content="", tool_calls=[{"name": "count_rows", "args": {}, "id": "c1"}]),
        AIMessage(content="done"),
    ]
    model = _RecordingModel(replies, lambda: seen.append(pool.checkedout() - baseline))
    monkeypatch.setattr(graph_module, "build_chat_model", lambda: model)
    try:
        session.execute(text("SELECT 1"))  # the request already holds a connection
        assert pool.checkedout() - baseline == 1
        graph = graph_module.build_assistant_graph([count_rows], session, deadline=time.monotonic() + 30)
        state = graph.invoke({"messages": [HumanMessage(content="hi")], "tool_rounds": 0})
    finally:
        session.close()
    assert state["messages"][-1].content == "done"
    assert seen == [0, 0]  # no connection checked out during either model call


def test_a_turn_stops_cleanly_at_its_deadline(monkeypatch):
    from services.ai import graph as graph_module

    monkeypatch.setattr(graph_module, "available_tools", lambda current_user, db: [])
    monkeypatch.setattr(graph_module, "user_context_prompt", lambda current_user, db: "")
    monkeypatch.setattr(graph_module, "turn_deadline_seconds", lambda: 0.0)
    monkeypatch.setattr(graph_module, "build_chat_model", lambda: pytest.fail("no model call after the deadline"))
    assert graph_module.run_assistant("hi", [], {"member_id": str(uuid.uuid4())}, None) == graph_module.TURN_TIMED_OUT

    # A model call cut short by the time left ends the same way, not as an outage.
    monkeypatch.setattr(graph_module, "turn_deadline_seconds", lambda: 5.0)

    def slow_then_fail():
        def invoke(messages):
            monkeypatch.setattr(graph_module.time, "monotonic", lambda: time.perf_counter() + 10_000)
            raise TimeoutError("provider timed out")

        return type("M", (), {"bind_tools": lambda self, tools: self, "invoke": staticmethod(invoke)})()

    monkeypatch.setattr(graph_module, "build_chat_model", slow_then_fail)
    assert graph_module.run_assistant("hi", [], {"member_id": str(uuid.uuid4())}, None) == graph_module.TURN_TIMED_OUT


def test_model_calls_get_the_time_left_and_few_retries(monkeypatch):
    from services.ai import model as model_module

    built = {}
    monkeypatch.setattr(model_module, "selected_provider", lambda: "openai")
    def builder():
        built["timeout"] = model_module.effective_timeout()
        return type("M", (), {"bind_tools": lambda s, t: s, "invoke": lambda s, m: None})()

    monkeypatch.setitem(model_module._BUILDERS, "openai", builder)
    model_module.set_call_timeout(7.5)
    try:
        model_module.build_chat_model()
    finally:
        model_module.set_call_timeout(None)
    assert built["timeout"] == 7.5
    monkeypatch.delenv("AI_MODEL_MAX_RETRIES", raising=False)
    assert model_module.model_max_retries() == 1
    monkeypatch.setenv("AI_MODEL_MAX_RETRIES", "0")
    assert model_module.model_max_retries() == 0
    monkeypatch.setenv("AI_MODEL_TIMEOUT_SECONDS", "12")
    assert model_module.model_timeout_seconds() == 12


def test_the_openai_client_receives_the_timeout_and_retry_settings(monkeypatch):
    import langchain_openai

    from services.ai import model as model_module

    captured = {}

    class FakeChatOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(langchain_openai, "ChatOpenAI", FakeChatOpenAI)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")
    monkeypatch.setenv("AI_MODEL_MAX_RETRIES", "1")
    model_module.set_call_timeout(9.0)
    try:
        model_module._build_openai()
    finally:
        model_module.set_call_timeout(None)
    assert captured["timeout"] == 9.0 and captured["max_retries"] == 1


# --- H-08: health and readiness ---------------------------------------------------------


def test_healthz_and_readyz():
    with TestClient(app) as http:
        assert http.get("/healthz").json() == {"status": "ok"}
        ready = http.get("/readyz")
        assert ready.status_code == 200 and ready.json()["checks"] == {"database": "ok"}


def test_readyz_reports_503_without_details_while_healthz_stays_up(monkeypatch):
    from sqlalchemy import create_engine

    import database

    broken = create_engine("postgresql+psycopg2://nobody:secret-password@127.0.0.1:1/missing",
                           connect_args={"connect_timeout": 1})
    monkeypatch.setattr(database, "engine", broken)
    with TestClient(app) as http:
        ready = http.get("/readyz")
        assert ready.status_code == 503
        assert ready.json() == {"status": "unavailable", "checks": {"database": "unavailable"}}
        for secret in ("secret-password", "nobody", "127.0.0.1", "psycopg2", "Traceback"):
            assert secret not in ready.text
        assert http.get("/healthz").status_code == 200


# --- H-07: pool settings ---------------------------------------------------------------------


def test_pool_settings_have_safe_defaults_and_are_configurable(monkeypatch):
    for name in ("DB_POOL_SIZE", "DB_MAX_OVERFLOW", "DB_POOL_TIMEOUT_SECONDS", "DB_POOL_RECYCLE_SECONDS",
                 "DB_CONNECT_TIMEOUT_SECONDS", "DB_STATEMENT_TIMEOUT_MS", "DB_SSLMODE", "DB_SSLROOTCERT"):
        monkeypatch.delenv(name, raising=False)
    defaults = engine_options("postgresql+psycopg2://u:p@localhost:5434/nucleus")
    assert defaults["pool_pre_ping"] is True and defaults["pool_recycle"] == 1800
    assert (defaults["pool_size"], defaults["max_overflow"], defaults["pool_timeout"]) == (5, 5, 10)
    assert defaults["connect_args"] == {"connect_timeout": 10}  # no SSL or statement limit locally

    monkeypatch.setenv("DB_POOL_SIZE", "8")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "2")
    monkeypatch.setenv("DB_STATEMENT_TIMEOUT_MS", "30000")
    monkeypatch.setenv("DB_SSLMODE", "verify-full")
    monkeypatch.setenv("DB_SSLROOTCERT", "/etc/ssl/rds.pem")
    tuned = engine_options("postgresql+psycopg2://u:p@db.internal:5432/nucleus")
    assert (tuned["pool_size"], tuned["max_overflow"]) == (8, 2)
    assert tuned["connect_args"] == {"connect_timeout": 10, "options": "-c statement_timeout=30000",
                                     "sslmode": "verify-full", "sslrootcert": "/etc/ssl/rds.pem"}

    monkeypatch.setenv("DB_POOL_SIZE", "not-a-number")
    assert engine_options("postgresql://u:p@h/db")["pool_size"] == 5
    assert "pool_size" not in engine_options("sqlite:///local.db")  # non-PostgreSQL URLs keep their defaults


# --- M-01: blocking work stays off the event loop -----------------------------------------------


def test_blocking_handlers_are_plain_functions():
    from endpoints.job_posting import create_job
    from endpoints.policies import upload_policy

    for handler in (security.get_current_user, upload_policy, create_job):
        assert not inspect.iscoroutinefunction(handler), handler.__name__


def test_login_failed_reports_the_threshold_and_keeps_counting():
    clock = _Clock()
    limiter = RateLimiter(InMemoryBackend(), clock=clock)
    results = [limiter.login_failed("c@example.com").allowed for _ in range(7)]
    assert results == [True] * 5 + [False, False]  # threshold reached after five failures
    assert limiter.login_blocked("c@example.com").allowed is False  # read only: no extra count
    limiter.login_succeeded("c@example.com")
    assert limiter.login_blocked("c@example.com").allowed is True
    for _ in range(5):
        limiter.login_failed("c@example.com")
    clock.now += 901  # the failures leave the 15-minute window
    assert limiter.login_failed("c@example.com").allowed is True

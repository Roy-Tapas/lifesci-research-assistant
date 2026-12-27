"""Visitor identity (G1), session isolation, recruiter links and the operator commands (ADR 0019).

The API runs with the production identity settings here: no local test headers, a signing key and a
human check required. The agent is the scriptable fake of conftest. No paid calls."""

import base64
import hashlib
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import psycopg
import pytest
import pytest_asyncio
from api import admin
from core.visitor import DEV_ASSERTION_KEY, make_assertion
from pydantic import SecretStr
from ui.app import run_question
from ui.client import ApiClient, ApiFailure
from ui.identity import Visitor as UiVisitor
from ui.identity import VisitorIdentity
from ui.settings import UiSettings

from .conftest import Env, ask, build_env, new_session, post_message

pytestmark = pytest.mark.asyncio

KEY = "k" * 40
ROOMY = {"max_inflight_runs": 1000, "max_inflight_public": 1000}
VID_A, VID_B, VID_C = "a" * 32, "b" * 32, "c" * 32
NET_1, NET_2 = "1" * 32, "2" * 32


class As(httpx.Auth):
    """Signs every request with a fresh single-use assertion, like the UI does."""

    def __init__(
        self,
        vid: str = VID_A,
        *,
        net: str | None = NET_1,
        link: uuid.UUID | None = None,
        human: bool = True,
        key: str = KEY,
        shift: int = 0,
    ) -> None:
        self.vid, self.net, self.link = vid, net, link
        self.human, self.key, self.shift = human, key, shift

    def token(self) -> str:
        now = int(time.time()) + self.shift
        return make_assertion(
            self.key,
            visitor_id=self.vid,
            now=now,
            network_hash=self.net,
            link_id=self.link,
            human_until=now + 3600 if self.human else None,
        )

    def auth_flow(self, request: httpx.Request) -> Any:
        request.headers["X-Visitor-Assertion"] = self.token()
        yield request


def client_for(env: Env, auth: httpx.Auth | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=env.app),
        base_url="http://api",
        auth=auth,
        timeout=30,
    )


@pytest_asyncio.fixture
async def prod(db_url: str) -> AsyncIterator[Env]:
    """The API as it will run in production: assertions only, a human check required."""
    # Only the in-flight limits are loosened: the limits of app.controls are the real defaults, so
    # a setting changed with a plain UPDATE (the operator command) takes effect.
    async with build_env(
        db_url, ROOMY, local_identity=False, assertion_key=SecretStr(KEY)
    ) as built:
        yield built


def code_of(response: httpx.Response) -> str:
    return str(response.json()["detail"]["code"])


def sync_sql(
    env: Env, query: str, params: tuple[Any, ...] = ()
) -> list[tuple[Any, ...]]:
    with psycopg.connect(env.url) as conn:
        cur = conn.execute(query, params)  # type: ignore[call-overload]
        rows = cur.fetchall() if cur.description else []
        conn.commit()
        return rows


# --- G1: the signed assertion -------------------------------------------------------------


async def test_a_valid_assertion_is_accepted_and_makes_an_email_less_visitor(
    prod: Env,
) -> None:
    async with client_for(prod, As()) as c:
        assert (await c.post("/v1/sessions")).status_code == 201
    assert await prod.sql("SELECT user_id, email FROM app.users") == [
        (f"v_{VID_A}", None)
    ]


async def test_no_credentials_and_local_headers_are_refused_in_production(
    prod: Env,
) -> None:
    async with client_for(prod) as c:
        assert (await c.post("/v1/sessions")).status_code == 401
        response = await c.post("/v1/sessions", headers={"X-Local-User-Sub": "alice"})
        assert response.status_code == 401 and code_of(response) == "unauthenticated"
    audits = await prod.sql("SELECT event_type FROM app.audit")
    assert audits == [("authentication_failed",)] * 2
    assert await prod.sql("SELECT count(*) FROM app.users") == [(0,)]


async def test_tampered_wrong_key_expired_and_future_assertions_are_refused(
    prod: Env,
) -> None:
    body, tag = As().token().split(".")
    flipped = body[:-2] + ("AA" if not body.endswith("AA") else "BB")
    cases = {
        "tampered body": f"{flipped}.{tag}",
        "tampered tag": f"{body}.{tag[:-2]}AA",
        "wrong key": As(key="j" * 40).token(),
        "expired": As(shift=-120).token(),
        "from the future": As(shift=600).token(),
        "garbage": "not-a-token",
        "development key": As(key=DEV_ASSERTION_KEY).token(),
    }
    async with client_for(prod) as c:
        for name, bad in cases.items():
            response = await c.post(
                "/v1/sessions", headers={"X-Visitor-Assertion": bad}
            )
            assert response.status_code == 401, name
    assert await prod.sql("SELECT count(*) FROM app.users") == [(0,)]


async def test_a_replayed_assertion_is_refused(prod: Env) -> None:
    token = As().token()
    async with client_for(prod) as c:
        first = await c.post("/v1/sessions", headers={"X-Visitor-Assertion": token})
        again = await c.post("/v1/sessions", headers={"X-Visitor-Assertion": token})
        other = await c.post(
            "/v1/sessions", headers={"X-Visitor-Assertion": As().token()}
        )
    assert (first.status_code, again.status_code, other.status_code) == (201, 401, 201)


async def test_a_visitor_without_a_current_human_check_is_refused(prod: Env) -> None:
    async with client_for(prod, As(human=False)) as c:
        response = await c.post("/v1/sessions")
    assert response.status_code == 403 and code_of(response) == "human_check_required"
    now = int(time.time())
    stale = make_assertion(KEY, visitor_id=VID_A, now=now, human_until=now - 1)
    async with client_for(prod) as c:
        response = await c.post("/v1/sessions", headers={"X-Visitor-Assertion": stale})
    assert response.status_code == 403
    assert await prod.sql("SELECT count(*) FROM app.users") == [(0,)]


async def test_the_signature_covers_the_human_claim(prod: Env) -> None:
    """Someone cannot add human_until to an assertion that lacks it."""
    body, tag = As(human=False).token().split(".")
    data = json.loads(base64.urlsafe_b64decode(body + "=="))
    data["human_until"] = int(time.time()) + 3600
    forged = base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
    async with client_for(prod) as c:
        response = await c.post(
            "/v1/sessions", headers={"X-Visitor-Assertion": f"{forged}.{tag}"}
        )
    assert response.status_code == 401


async def test_local_mode_still_takes_the_old_headers_and_the_dev_key(env: Env) -> None:
    async with client_for(env) as c:
        ok = await c.post("/v1/sessions", headers={"X-Local-User-Sub": "alice"})
        assert ok.status_code == 201
        dev = await c.post("/v1/sessions", auth=As(key=DEV_ASSERTION_KEY, human=False))
        assert dev.status_code == 201  # no human check in local mode
        # an assertion that is present but bad does not fall back to the headers
        bad = await c.post(
            "/v1/sessions",
            headers={"X-Visitor-Assertion": "junk", "X-Local-User-Sub": "alice"},
        )
        assert bad.status_code == 401


# --- session isolation --------------------------------------------------------------------


async def test_visitor_b_gets_404_on_visitor_as_session_run_stream_and_message(
    prod: Env,
) -> None:
    async with client_for(prod, As(VID_A)) as a, client_for(prod, As(VID_B)) as b:
        session_id, run_id = await ask(a)
        events = await a.get(f"/v1/runs/{run_id}/events")
        assert events.status_code == 200 and "final" in events.text
        final = next(
            json.loads(line[5:])
            for line in events.text.splitlines()
            if line.startswith("data:") and '"final"' in line
        )
        passage_id = final["result"]["citations"][0]["passage_id"]
        runs_before = await prod.sql("SELECT count(*) FROM app.runs")

        assert (await b.get(f"/v1/sessions/{session_id}")).status_code == 404
        assert (await b.get(f"/v1/runs/{run_id}/events")).status_code == 404
        gone = await b.get(f"/v1/runs/{run_id}/passages/{passage_id}")
        assert gone.status_code == 404
        message = await post_message(b, session_id, key="b-key-0001")
        assert message.status_code == 404 and code_of(message) == "not_found"
        # the same answer as for a session that does not exist, so nothing is revealed
        nothing = await b.get(f"/v1/sessions/{uuid.uuid4()}")
        assert nothing.status_code == 404 and nothing.json() == message.json()

        assert (await a.get(f"/v1/sessions/{session_id}")).status_code == 200
        ok = await a.get(f"/v1/runs/{run_id}/passages/{passage_id}")
        assert ok.status_code == 200
    assert await prod.sql("SELECT count(*) FROM app.runs") == runs_before
    denied = await prod.sql(
        "SELECT user_id FROM app.audit WHERE event_type = 'ownership_denied'"
    )
    assert {r[0] for r in denied} == {f"v_{VID_B}"} and len(denied) == 5
    # B's refused message used none of B's questions
    assert await prod.sql(
        "SELECT count(*) FROM app.subject_usage WHERE subject = %s", (f"v_{VID_B}",)
    ) == [(0,)]


# --- network hash -------------------------------------------------------------------------


async def test_the_network_hash_limits_public_visitors_and_only_the_hash_is_stored(
    db_url: str,
) -> None:
    limits = ROOMY | {"public_network_limit": 2}
    async with build_env(
        db_url, limits, local_identity=False, assertion_key=SecretStr(KEY)
    ) as env:
        results = []
        for vid, net in [
            (VID_A, NET_1),
            (VID_B, NET_1),
            (VID_C, NET_1),
            (VID_C, NET_2),
        ]:
            async with client_for(env, As(vid, net=net)) as c:
                sid = await new_session(c)
                results.append(await post_message(c, sid, key=f"k-{vid[:4]}-{net[:2]}"))
        assert [r.status_code for r in results] == [202, 202, 429, 202]
        assert code_of(results[2]) == "network_limit"
        rows = await env.sql(
            "SELECT subject, questions FROM app.subject_usage WHERE kind = 'network'"
        )
        assert sorted(rows) == [(NET_1, 2), (NET_2, 1)]
        stored = await env.sql("SELECT network_hash FROM app.runs")
        assert {r[0] for r in stored} == {NET_1, NET_2}


# --- recruiter links ----------------------------------------------------------------------


class Made:
    def __init__(self, link: admin.NewLink) -> None:
        self.id = link.link_id
        self.key = link.url.split("#k=")[1]
        self.secret = self.key.split(".")[1]
        self.url = link.url


def admin_link(env: Env, label: str = "Acme", **kw: Any) -> Made:
    with psycopg.connect(env.url) as conn:
        return Made(admin.create_link(conn, label, **kw))


async def redeem(env: Env, key: str, vid: str = VID_C) -> httpx.Response:
    async with client_for(env, As(vid, human=False)) as c:  # no human check to redeem
        return await c.post("/v1/links/redeem", json={"key": key})


async def test_a_good_key_redeems_and_a_link_question_uses_only_the_links_pool(
    prod: Env,
) -> None:
    link = admin_link(prod)
    good = await redeem(prod, link.key)
    assert good.status_code == 200 and good.json() == {"link_id": str(link.id)}
    async with client_for(prod, As(VID_C, link=link.id, human=False)) as c:
        _, run_id = await ask(c)  # no Turnstile for link visitors
        assert (await c.get(f"/v1/runs/{run_id}/events")).status_code == 200
    run = await prod.sql("SELECT pool, link_id, network_hash FROM app.runs")
    assert run == [("links", link.id, None)]  # link visitors do not use the network row
    assert await prod.sql("SELECT pool, questions FROM app.pool_usage") == [
        ("links", 1)
    ]
    assert await prod.sql("SELECT kind, questions FROM app.subject_usage") == [
        ("link", 1)
    ]
    assert await prod.sql("SELECT pool FROM app.spend") == [("links",)]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda link: f"{uuid.uuid4()}.{link.secret}",  # forged: unknown link id
        lambda link: f"{link.id}.{'x' * 43}",  # right link, wrong secret
        lambda link: f"{link.id}.{link.secret[:-1]}",  # almost right
        lambda link: link.secret,
        lambda link: "",
        lambda link: f"{link.id}.{'a' * 500}",
        lambda link: f"{str(link.id).upper()}.{link.secret}",
    ],
)
async def test_a_forged_key_is_a_plain_404(
    prod: Env, mutate: Callable[[Made], str]
) -> None:
    link = admin_link(prod)
    response = await redeem(prod, mutate(link))
    assert response.status_code == 404 and code_of(response) == "not_found"
    failed = await prod.sql(
        "SELECT count(*) FROM app.audit WHERE event_type = 'link_redeem_failed'"
    )
    assert failed[0][0] == 1


async def test_redeem_rejects_a_missing_oversized_or_non_json_body(prod: Env) -> None:
    async with client_for(prod, As(human=False)) as c:
        for content in (
            b"",
            b"not json",
            b'{"key": 5}',
            b'{"other": "x"}',
            b"x" * 2000,
        ):
            response = await c.post("/v1/links/redeem", content=content)
            assert response.status_code == 404, content[:10]
    async with client_for(prod) as c:  # no assertion at all
        assert (await c.post("/v1/links/redeem", json={"key": "x"})).status_code == 401


async def test_expired_and_revoked_are_told_only_when_the_secret_is_right(
    prod: Env,
) -> None:
    link = admin_link(prod)
    sync_sql(
        prod, "UPDATE app.access_links SET expires_at = now() - interval '1 minute'"
    )
    expired = await redeem(prod, link.key)
    assert expired.status_code == 410 and code_of(expired) == "link_expired"
    assert (
        await redeem(prod, f"{link.id}.{'x' * 43}")
    ).status_code == 404  # not disclosed
    with psycopg.connect(prod.url) as conn:
        admin.renew_link(conn, "Acme")
    assert (await redeem(prod, link.key)).status_code == 200
    with psycopg.connect(prod.url) as conn:
        admin.revoke_link(conn, "Acme")
    gone = await redeem(prod, link.key)
    assert gone.status_code == 410 and code_of(gone) == "link_revoked"


async def test_a_revoked_link_stops_at_once_and_renewing_does_not_undo_it(
    prod: Env,
) -> None:
    link = admin_link(prod)
    async with client_for(prod, As(VID_C, link=link.id, human=False)) as c:
        sid = await new_session(c)
        assert (await post_message(c, sid, key="q-0000001")).status_code == 202
        with psycopg.connect(prod.url) as conn:
            admin.revoke_link(conn, "Acme")
        refused = await post_message(c, sid, key="q-0000002")  # the very next question
        assert refused.status_code == 429 and code_of(refused) == "link_revoked"
        with (
            psycopg.connect(prod.url) as conn,
            pytest.raises(admin.AdminError, match="revoked"),
        ):
            admin.renew_link(conn, "Acme")
        assert code_of(await post_message(c, sid, key="q-0000003")) == "link_revoked"
    assert await prod.sql("SELECT questions FROM app.pool_usage") == [(1,)]


async def test_expiry_is_checked_on_every_question_and_renewal_reopens_it(
    prod: Env,
) -> None:
    link = admin_link(prod)
    async with client_for(prod, As(VID_C, link=link.id, human=False)) as c:
        sid = await new_session(c)
        assert (await post_message(c, sid, key="q-0000001")).status_code == 202
        sync_sql(
            prod, "UPDATE app.access_links SET expires_at = now() - interval '1 second'"
        )
        assert code_of(await post_message(c, sid, key="q-0000002")) == "link_expired"
        with psycopg.connect(prod.url) as conn:
            admin.renew_link(conn, "Acme", days=7)
        assert (await post_message(c, sid, key="q-0000002")).status_code == 202


async def test_a_link_holds_its_daily_limit_for_everyone_who_has_it(prod: Env) -> None:
    link = admin_link(prod, daily_limit=2)
    codes: list[Any] = []
    for vid in (VID_A, VID_B, VID_C):
        async with client_for(prod, As(vid, link=link.id, human=False)) as c:
            sid = await new_session(c)
            r = await post_message(c, sid, key=f"q-{vid[:4]}-0001")
            codes.append(r.status_code if r.status_code == 202 else code_of(r))
    assert codes == [202, 202, "link_limit"]
    assert await prod.sql("SELECT questions FROM app.pool_usage") == [(2,)]


async def test_an_assertion_naming_an_unknown_link_cannot_ask(prod: Env) -> None:
    """A compromised UI could name any link id; the database still decides."""
    async with client_for(prod, As(link=uuid.uuid4(), human=False)) as c:
        sid = await new_session(c)
        r = await post_message(c, sid)
    assert r.status_code == 429 and code_of(r) == "link_unavailable"
    assert await prod.sql("SELECT count(*) FROM app.runs") == [(0,)]


async def test_public_and_link_pools_do_not_borrow_from_each_other(prod: Env) -> None:
    sync_sql(prod, "UPDATE app.controls SET public_daily_limit = 1")
    link = admin_link(prod)
    async with client_for(prod, As(VID_A)) as a:
        await ask(a)
        sid = await new_session(a)
        assert code_of(await post_message(a, sid, key="q-0000002")) == "pool_limit"
    async with client_for(prod, As(VID_B, link=link.id, human=False)) as b:
        await ask(b)  # still open


async def test_a_link_holder_cannot_read_a_public_visitors_session(prod: Env) -> None:
    link = admin_link(prod)
    async with (
        client_for(prod, As(VID_A)) as a,
        client_for(prod, As(VID_C, link=link.id, human=False)) as c,
    ):
        session_id, run_id = await ask(a)
        assert (await c.get(f"/v1/sessions/{session_id}")).status_code == 404
        assert (await c.get(f"/v1/runs/{run_id}/events")).status_code == 404


# --- operator commands --------------------------------------------------------------------


def run_admin(
    env: Env, monkeypatch: pytest.MonkeyPatch, *argv: str
) -> tuple[int, list[str]]:
    lines: list[str] = []
    monkeypatch.setenv("DATABASE_URL", env.url)
    return admin.main(list(argv), out=lines.append), lines


async def test_create_prints_the_link_once_and_stores_only_its_hash(
    prod: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, lines = run_admin(
        prod,
        monkeypatch,
        *(
            "link",
            "create",
            "--label",
            "Acme Bio",
            "--base-url",
            "https://demo.example",
        ),
    )
    assert code == 0
    url = next(line for line in lines if line.startswith("https://demo.example/#k="))
    link_id, secret = url.split("#k=")[1].split(".")
    assert sum(secret in line for line in lines) == 1  # printed exactly once
    stored = sync_sql(
        prod,
        "SELECT link_id::text, label, secret_sha256, daily_limit FROM app.access_links",
    )
    assert stored == [
        (link_id, "Acme Bio", hashlib.sha256(secret.encode()).hexdigest(), 10)
    ]
    everything = json.dumps(
        sync_sql(prod, "SELECT row_to_json(t)::text FROM app.access_links t")
        + sync_sql(prod, "SELECT row_to_json(t)::text FROM app.audit t")
    )
    assert secret not in everything and link_id in everything
    assert (
        await redeem(prod, f"{link_id}.{secret}")
    ).status_code == 200  # and it works


async def test_create_refuses_a_duplicate_label_and_bad_values(prod: Env) -> None:
    admin_link(prod, "Acme")
    with psycopg.connect(prod.url) as conn:
        with pytest.raises(admin.AdminError, match="already exists"):
            admin.create_link(conn, "Acme")
        bad_values: list[dict[str, Any]] = [
            {"label": ""},
            {"label": "x" * 101},
            {"label": "B", "days": 0},
            {"label": "B", "daily_limit": -1},
        ]
        for bad in bad_values:
            with pytest.raises(admin.AdminError):
                admin.create_link(conn, **bad)


async def test_report_counts_questions_and_cost_by_label_and_renew_extends(
    prod: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = admin_link(prod, "Alpha Co")
    admin_link(prod, "Beta Co")
    async with client_for(prod, As(VID_A, link=a.id, human=False)) as c:
        for n in range(2):
            _, run_id = await ask(c, key=f"q-{n:07d}")
            await c.get(f"/v1/runs/{run_id}/events")  # run to the end: records the cost
    code, out = run_admin(prod, monkeypatch, "link", "report")
    assert code == 0
    lines = "\n".join(out).splitlines()
    alpha = next(line for line in lines if line.startswith("Alpha Co")).split()
    beta = next(line for line in lines if line.startswith("Beta Co")).split()
    assert "active" in alpha
    assert alpha[-4] == "2" and alpha[-2] == "2"  # questions today and in total
    assert float(alpha[-3]) > 0 and float(alpha[-1]) == float(
        alpha[-3]
    )  # recorded cost
    assert beta[-4:] == ["0", "0.0000", "0", "0.0000"]
    only = "\n".join(
        run_admin(prod, monkeypatch, "link", "report", "--label", "Beta Co")[1]
    ).splitlines()
    assert any("Beta Co" in x for x in only) and not any("Alpha Co" in x for x in only)
    assert a.secret not in "\n".join(lines)
    code, _ = run_admin(
        prod,
        monkeypatch,
        *("link", "renew", "--label", "Alpha Co", "--days", "30", "--daily-limit", "3"),
    )
    assert code == 0
    assert sync_sql(
        prod,
        "SELECT daily_limit, expires_at > now() + interval '29 days'"
        " FROM app.access_links WHERE label = 'Alpha Co'",
    ) == [(3, True)]
    assert run_admin(prod, monkeypatch, "link", "renew", "--label", "Nobody")[0] == 2


async def test_a_setting_applies_to_the_next_question_with_no_restart(
    prod: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with client_for(prod, As(VID_A)) as a:
        sid = await new_session(a)
        assert (await post_message(a, sid, key="q-0000001")).status_code == 202
        assert (
            run_admin(prod, monkeypatch, "setting", "public_visitor_limit", "1")[0] == 0
        )
        assert code_of(await post_message(a, sid, key="q-0000002")) == "visitor_limit"
        assert (
            run_admin(prod, monkeypatch, "setting", "public_visitor_limit", "5")[0] == 0
        )
        assert (await post_message(a, sid, key="q-0000002")).status_code == 202
    assert run_admin(prod, monkeypatch, "setting", "public_cap_usd", "7.25")[0] == 0
    assert (
        float(sync_sql(prod, "SELECT public_cap_usd FROM app.controls")[0][0]) == 7.25
    )


@pytest.mark.parametrize(
    "argv",
    [
        ("setting", "kill_switch; DROP TABLE app.users", "1"),
        ("setting", "nonsense", "1"),
        ("setting", "public_visitor_limit", "many"),
        ("setting", "public_visitor_limit", "-1"),
        ("setting", "retention_days", "0"),
        ("setting", "public_cap_usd", "lots"),
    ],
)
async def test_bad_settings_are_refused_and_change_nothing(
    prod: Env, monkeypatch: pytest.MonkeyPatch, argv: tuple[str, ...]
) -> None:
    before = sync_sql(prod, "SELECT * FROM app.controls")
    assert run_admin(prod, monkeypatch, *argv)[0] == 2
    assert sync_sql(prod, "SELECT * FROM app.controls") == before


async def test_the_kill_switch_stops_questions_and_turns_back_off(
    prod: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with client_for(prod, As(VID_A)) as a:
        sid = await new_session(a)
        assert run_admin(prod, monkeypatch, "kill-switch", "on")[0] == 0
        assert code_of(await post_message(a, sid, key="q-0000001")) == "kill_switch"
        assert run_admin(prod, monkeypatch, "kill-switch", "off")[0] == 0
        assert (await post_message(a, sid, key="q-0000001")).status_code == 202


async def test_every_command_is_audited_without_secrets(
    prod: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = admin_link(prod, "Acme")
    run_admin(prod, monkeypatch, "link", "renew", "--label", "Acme")
    run_admin(prod, monkeypatch, "link", "report")
    run_admin(prod, monkeypatch, "setting", "retention_days", "9")
    run_admin(prod, monkeypatch, "kill-switch", "on")
    run_admin(prod, monkeypatch, "link", "revoke", "--label", "Acme")
    rows = sync_sql(
        prod, "SELECT event_type, detail::text FROM app.audit ORDER BY audit_id"
    )
    assert [r[0] for r in rows] == [
        "admin_link_create",
        "admin_link_renew",
        "admin_link_report",
        "admin_setting",
        "admin_kill_switch",
        "admin_link_revoke",
    ]
    assert made.secret not in json.dumps(rows)


async def test_admin_connection_failure_message_has_no_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:pw-very-secret@127.0.0.1:1/db")
    assert admin.main(["kill-switch", "on"]) == 2
    seen = capsys.readouterr()
    assert "pw-very-secret" not in seen.out + seen.err and "cannot connect" in seen.err


# --- the UI against the real API ----------------------------------------------------------


def ui_pair(env: Env, **settings: Any) -> tuple[ApiClient, VisitorIdentity]:
    s = UiSettings(
        local_mode=False,
        assertion_key=SecretStr(KEY),
        cookie_secret=SecretStr("s" * 40),
        turnstile_site_key="1x00000000000000000000AA",
        turnstile_secret=SecretStr("1x0000000000000000000000000000000AA"),
        **settings,
    )
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=env.app), base_url="http://api", timeout=30
    )
    return ApiClient(s, http), VisitorIdentity(s)


def browser(
    identity: VisitorIdentity, *, human: bool = True, ip: str = "203.0.113.5"
) -> UiVisitor:
    """A new browser: a fresh visitor cookie, and a passed Turnstile check unless told not to."""
    vid, spec = identity.new_visitor_cookie()
    cookies = {spec.name: spec.value}
    if human:
        human_cookie = identity.human_cookie(vid)
        cookies[human_cookie.name] = human_cookie.value
    found = identity.visitor(cookies, ip, None)
    assert found is not None
    return found


async def ask_through_ui(
    client: ApiClient,
    visitor: UiVisitor | None,
    question: str = "What did semaglutide do?",
    session: str = "",
    require_human: bool = True,
) -> Any:
    updates = [
        u
        async for u in run_question(
            client, question, "agentic", [], session, visitor, require_human
        )
    ]
    return updates[-1]


async def test_two_browsers_never_see_each_others_chats(prod: Env) -> None:
    client, identity = ui_pair(prod)
    a, b = browser(identity), browser(identity)
    first = await ask_through_ui(client, a, "Question from A")
    assert first.session_id and "Semaglutide" in first.history[-1]["content"]
    # B presents A's session id (for instance copied from A's page state)
    second = await ask_through_ui(
        client, b, "Question from B", session=first.session_id
    )
    assert second.history[-1]["content"].startswith(
        "That conversation is no longer available"
    )
    assert second.session_id == ""  # B starts fresh next time
    run_id = uuid.UUID(
        sync_sql(prod, "SELECT run_id::text FROM app.runs LIMIT 1")[0][0]
    )
    with pytest.raises(ApiFailure) as info:
        async for _ in client.stream_events(b, run_id):
            pass
    assert info.value.kind == "not_found"
    third = await ask_through_ui(
        client, b, "Question from B", session=second.session_id
    )
    assert third.session_id and third.session_id != first.session_id
    owners = await prod.sql("SELECT user_id, count(*) FROM app.sessions GROUP BY 1")
    assert len(owners) == 2 and all(n == 1 for _, n in owners)


async def test_ui_refuses_without_a_cookie_or_a_human_check_before_calling_the_api(
    prod: Env,
) -> None:
    client, identity = ui_pair(prod)
    none = await ask_through_ui(client, None)
    assert none.history[-1]["content"].startswith("We couldn't identify this browser")
    unproven = await ask_through_ui(client, browser(identity, human=False))
    assert "confirm you're a person" in unproven.history[-1]["content"]
    assert await prod.sql("SELECT count(*) FROM app.users") == [(0,)]  # API not called


async def test_the_api_refuses_a_visitor_the_ui_would_have_let_through(
    prod: Env,
) -> None:
    """Both sides check the human claim: a UI that skips it is still stopped by the API."""
    client, identity = ui_pair(prod)
    unproven = await ask_through_ui(
        client, browser(identity, human=False), require_human=False
    )
    assert "confirm you're a person" in unproven.history[-1]["content"]


async def test_a_link_visitor_asks_through_the_ui_without_a_human_check(
    prod: Env,
) -> None:
    client, identity = ui_pair(prod)
    link = admin_link(prod)
    visitor = browser(identity, human=False)
    redeemed = await client.redeem_link(visitor, link.key)
    assert redeemed == link.id
    with_link = UiVisitor(visitor.visitor_id, visitor.network_hash, redeemed, None)
    done = await ask_through_ui(client, with_link)
    assert "Semaglutide" in done.history[-1]["content"]
    with psycopg.connect(prod.url) as conn:
        admin.revoke_link(conn, "Acme")
    refused = await ask_through_ui(client, with_link)
    assert "link can't be used" in refused.history[-1]["content"]


async def test_local_ui_talks_to_a_local_api_with_the_development_key(env: Env) -> None:
    """The setup of docker compose today: no keys, no Turnstile."""
    s = UiSettings()
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=env.app), base_url="http://api", timeout=30
    )
    identity = VisitorIdentity(s)
    _, spec = identity.new_visitor_cookie()
    visitor = identity.visitor({spec.name: spec.value}, "127.0.0.1", None)
    done = await ask_through_ui(
        ApiClient(s, http), visitor, require_human=s.require_human
    )
    assert done.session_id and "Semaglutide" in done.history[-1]["content"]


# --- nothing sensitive in any log ---------------------------------------------------------


async def test_no_key_token_question_or_address_in_any_log(
    prod: Env,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    sentinel_question = "SENTINEL-QUESTION-TEXT about semaglutide"
    sentinel_ip = "198.51.100.23"
    client, identity = ui_pair(prod, trusted_proxy_hops=1)
    link = admin_link(prod)
    vid, spec = identity.new_visitor_cookie()
    human = identity.human_cookie(vid)
    cookie_values = [spec.value, human.value]
    visitor = identity.visitor(
        {spec.name: spec.value, human.name: human.value},
        "10.0.0.9",
        f"6.6.6.6, {sentinel_ip}",
    )
    assert visitor is not None
    tokens: list[str] = []
    real_headers = client._headers

    def spy(v: UiVisitor) -> dict[str, str]:
        headers = real_headers(v)
        tokens.extend(headers.values())
        return headers

    client._headers = spy  # type: ignore[method-assign, assignment]
    await ask_through_ui(client, visitor, sentinel_question)
    redeemed = await client.redeem_link(visitor, link.key)
    await ask_through_ui(
        client,
        UiVisitor(visitor.visitor_id, visitor.network_hash, redeemed),
        sentinel_question,
    )
    with pytest.raises(ApiFailure):
        await client.redeem_link(visitor, f"{uuid.uuid4()}.{link.secret}")
    async with client_for(prod) as c:  # failures log nothing either
        await c.post("/v1/sessions", headers={"X-Visitor-Assertion": "junk"})
    assert tokens

    out = capsys.readouterr()
    haystack = caplog.text + out.out + out.err
    leaked = [KEY, sentinel_question, sentinel_ip, link.secret, link.key, "s" * 40]
    for secret in [*leaked, *tokens, *cookie_values]:
        assert secret not in haystack, secret[:12]
    for table in ("runs", "audit", "users", "sessions", "subject_usage", "messages"):
        dump = json.dumps(
            sync_sql(prod, f"SELECT row_to_json(t)::text FROM app.{table} t")  # type: ignore[arg-type]
        )
        assert sentinel_ip not in dump and link.secret not in dump and KEY not in dump


async def test_migration_007_lets_visitors_have_no_email_and_keeps_existing_ones(
    prod: Env,
) -> None:
    nullable = await prod.sql(
        "SELECT is_nullable FROM information_schema.columns"
        " WHERE table_schema = 'app' AND table_name = 'users' AND column_name = 'email'"
    )
    assert nullable == [("YES",)]
    await prod.store.upsert("old-user", "old@x.invalid")
    await prod.store.upsert("old-user", None)  # None never erases a stored email
    await prod.store.upsert("v_new", None)
    rows = await prod.sql("SELECT user_id, email FROM app.users ORDER BY user_id")
    assert rows == [("old-user", "old@x.invalid"), ("v_new", None)]


@pytest.mark.asyncio
async def test_stats_command_prints_counts_only(prod: Env) -> None:
    with psycopg.connect(prod.url) as conn:
        stats = admin.collect_stats(conn)
        assert (stats.documents, stats.passages, stats.runs_today) == (1, 3, 0)
        assert stats.kill_switch is False
        lines: list[str] = []
        args = admin.build_parser().parse_args(["stats"])
        admin.run(args, conn, lines.append)
        assert lines == [
            f"documents=1 passages=3 runs_today=0 kill_switch=off fingerprint={stats.passage_fingerprint}"
        ]
        assert len(stats.passage_fingerprint) == 32
        conn.execute(
            "UPDATE knowledge.passages SET text = text || ' x' WHERE passage_id = (SELECT min(passage_id) FROM knowledge.passages)"
        )
        assert (
            admin.collect_stats(conn).passage_fingerprint != stats.passage_fingerprint
        )
        events = conn.execute(
            "SELECT count(*) FROM app.audit WHERE event_type = 'admin_stats'"
        ).fetchone()
        assert events == (3,)

"""Setting Suno up alone: sign up, get a number either way, forward, and prove it works."""

import pytest
from sqlalchemy import select, text

from app.db import Account, Call, Person, make_sessionmaker
from app.numbers import forwarding_codes
from tests.conftest import OPERATOR, FakeBolna, World, execution


def hook(world, me):
    with world.sessions() as s:
        account = s.scalars(select(Account).where(Account.name == world.get("/me", me)["name"])).one()
        return f"/webhook?token={account.hook_token}"


def test_suno_number_from_invite_to_first_call(world):
    me = world.sign_up(invite=world.invite())
    assert world.get("/me", me)["step"] == "number"
    assert world.get("/numbers", me) == {"suno": "ready", "connected": False, "numbers": []}

    r = world.do("/numbers/suno", who=me).json()
    assert (r["step"], r["number"], r["number_source"]) == ("forward", "+91 80455 50123", "suno")
    assert (r["forward_on"], r["forward_off"]) == ("**004*08045550123#", "##004#")
    agent_id = world.pool.numbers[0]["agent_id"]
    agent = world.pool.agents[agent_id]["agent_config"]
    assert agent["agent_welcome_message"].startswith("{greeting}, I'm Asha's AI assistant")
    assert len(world.pool.dispositions[agent_id]) == 9

    assert world.do("/forwarded", who=me).json()["step"] == "try"
    assert world.client.post(hook(world, me), json=execution()).status_code == 200
    done = world.get("/me", me)
    assert (done["step"], done["calls_seen"], done["caller_id"]) == ("done", 1, "ok")


def test_a_suno_number_needs_an_invite_and_an_invite_works_once(world):
    code = world.invite()
    first, second = world.sign_up("Asha", invite=code), world.sign_up("Vikram", invite=code)
    assert world.get("/numbers", first)["suno"] == "ready"
    assert world.get("/numbers", second)["suno"] == "invite"
    assert world.do("/numbers/suno", who=second).status_code == 403
    assert world.do("/invite", {"code": world.invite().lower()}, who=second).json() == {"ok": True}
    assert world.get("/numbers", second)["suno"] == "ready"


def test_pool_gives_each_person_their_own_number_until_it_runs_out(world):
    got = [
        world.do("/numbers/suno", who=world.sign_up(n, invite=world.invite())).json().get("number")
        for n in ("Asha", "Vikram", "Neha")
    ]
    assert got == ["+91 80455 50123", "+91 80455 50124", None]


def test_pool_never_takes_a_number_that_already_answers_something(world):
    world.pool.numbers[0]["agent_id"] = "someone-elses-agent"
    me = world.sign_up(invite=world.invite())
    assert world.do("/numbers/suno", who=me).json()["number"] == "+91 80455 50124"
    assert world.pool.numbers[0]["agent_id"] == "someone-elses-agent"


def test_bring_your_own_number_needs_no_invite(world):
    mine = world.accounts["my-key"] = FakeBolna("+912245550142")
    me = world.sign_up()
    assert "didn't accept" in world.do("/numbers/connect", {"key": "wrong"}, me).json()["detail"]
    numbers = world.do("/numbers/connect", {"key": " my-key "}, me).json()["numbers"]
    assert numbers == [{"id": "id-+912245550142", "number": "+912245550142", "busy": False}]
    r = world.do("/numbers/use", {"id": numbers[0]["id"]}, me).json()
    assert (r["step"], r["number_source"]) == ("forward", "own")
    assert len(mine.agents) == 1 and world.pool.agents == {}  # on their account, not the operator's

    with world.sessions() as s:
        assert "my-key" not in s.scalars(select(Account).where(Account.name == "Asha")).one().bolna_key


def test_replacing_another_agent_has_to_be_confirmed(world):
    mine = world.accounts["my-key"] = FakeBolna("+912245550142")
    mine.numbers[0]["agent_id"] = "my-shop-bot"
    me = world.sign_up()
    (n,) = world.do("/numbers/connect", {"key": "my-key"}, me).json()["numbers"]
    assert n["busy"] is True
    assert world.do("/numbers/use", {"id": n["id"]}, me).status_code == 409
    assert mine.numbers[0]["agent_id"] == "my-shop-bot"
    assert world.do("/numbers/use", {"id": n["id"], "replace": True}, me).status_code == 200
    assert mine.numbers[0]["agent_id"] != "my-shop-bot"


@pytest.mark.parametrize("broken", ["create_agent", "bulk_create_dispositions", "set_inbound_agent"])
def test_a_failed_setup_gives_the_number_back_and_can_be_retried(world, broken):
    me = world.sign_up(invite=world.invite())
    world.pool.fail[broken] = 500
    r = world.do("/numbers/suno", who=me)
    assert r.status_code == 502 and "failed" not in r.json()["detail"]
    assert world.get("/me", me)["step"] == "number"
    world.pool.fail.clear()
    assert world.do("/numbers/suno", who=me).json()["number"] == "+91 80455 50123"
    assert len(world.pool.agents) == 1  # the retry reuses the agent it already made


def test_change_number_frees_it_and_starts_the_check_again(world):
    me = world.sign_up(invite=world.invite())
    world.do("/numbers/suno", who=me)
    world.client.post(hook(world, me), json=execution())
    assert world.get("/me", me)["step"] == "done"
    assert world.do("/numbers", who=me, method="DELETE").json()["step"] == "number"
    assert world.pool.numbers[0]["agent_id"] is None
    assert world.do("/numbers/suno", who=me).json()["step"] == "forward"  # the old call doesn't count


def test_a_returned_number_is_kept_from_everyone_else_for_a_while(world):
    """The old owner's SIM may still forward to it, and those callers must not reach a stranger."""
    first = world.sign_up("Asha", invite=world.invite())
    world.do("/numbers/suno", who=first)
    world.do("/me", who=first, method="DELETE")
    assert world.pool.numbers[0]["agent_id"] is None
    second = world.sign_up("Vikram", invite=world.invite())
    assert world.do("/numbers/suno", who=second).json()["number"] == "+91 80455 50124"
    with world.sessions() as s:
        s.execute(text("UPDATE number_holds SET released_at = '2020-01-01 00:00:00'"))
        s.commit()
    third = world.sign_up("Neha", invite=world.invite())
    assert world.do("/numbers/suno", who=third).json()["number"] == "+91 80455 50123"


def test_pause_stops_answering_but_keeps_the_number(world):
    me = world.sign_up(invite=world.invite())
    world.do("/numbers/suno", who=me)
    agent = world.pool.numbers[0]["agent_id"]
    world.do("/chat", {"text": "pause"}, me)
    assert world.pool.numbers[0]["agent_id"] is None and world.get("/me", me)["paused"]
    other = world.sign_up("Vikram", invite=world.invite())
    assert world.do("/numbers/suno", who=other).json()["number"] == "+91 80455 50124"
    world.do("/me", {"paused": False}, me, "PATCH")
    assert world.pool.numbers[0]["agent_id"] == agent and not world.get("/me", me)["paused"]
    world.pool.fail["unlink_inbound"] = 500
    assert world.do("/me", {"paused": True}, me, "PATCH").status_code == 502
    assert not world.get("/me", me)["paused"]  # never says paused while it still answers


def forwarded_check(world, me, number="+918045550123", id_="check-in"):
    body = execution("in-progress", id_=id_)
    body["telephony_data"]["from_number"] = number
    world.client.post(hook(world, me), json=body)


def test_the_check_proves_forwarding_and_leaves_no_note(world):
    me = world.sign_up(invite=world.invite())
    assert world.do("/check", who=me).status_code == 409
    world.do("/numbers/suno", who=me)
    assert "don't pick up" in world.do("/check", who=me).json()["message"]
    assert world.pool.user_data["relation"] == "check"
    assert world.get("/inbox", me)["checking"] and world.get("/me", me)["step"] == "try"
    forwarded_check(world, me, "+918045550124")  # Bolna called from another number on the same account
    inbox = world.get("/inbox", me)
    assert (inbox["checking"], inbox["step"], inbox["calls"], inbox["on_call"]) == (False, "done", [], None)
    assert "It works" in inbox["chat"][-1]["text"]
    assert len(world.get("/inbox", me)["chat"]) == 1  # said once


def test_a_real_caller_during_the_check_is_not_lost(world):
    me = world.sign_up(invite=world.invite())
    world.do("/numbers/suno", who=me)
    world.do("/check", who=me)
    world.client.post(hook(world, me), json=execution())
    inbox = world.get("/inbox", me)
    assert inbox["step"] == "done" and inbox["calls"][0]["who"] == "Riya, TalentHub"


def test_a_check_that_never_arrives_says_what_to_do(world):
    me = world.sign_up(invite=world.invite())
    world.do("/numbers/suno", who=me)
    world.do("/check", who=me)
    with world.sessions() as s:
        s.execute(text("UPDATE accounts SET check_at = '2020-01-01 00:00:00' WHERE id = 2"))
        s.commit()
    inbox = world.get("/inbox", me)
    assert not inbox["checking"] and "didn't reach me" in inbox["chat"][-1]["text"] and inbox["step"] == "try"


def test_a_check_that_cannot_ring_is_not_left_running(world):
    me = world.sign_up(invite=world.invite())
    world.do("/numbers/suno", who=me)
    world.pool.fail["make_call"] = 500
    assert world.do("/check", who=me).status_code == 502
    assert world.get("/inbox", me)["checking"] is False


def test_an_agent_from_an_older_version_is_updated_before_it_needs_new_words(world):
    me = world.sign_up(invite=world.invite())
    world.do("/numbers/suno", who=me)
    (agent_id,) = world.pool.agents
    world.pool.agents[agent_id]["agent_prompts"]["task_1"]["system_prompt"] = "old"
    with world.sessions() as s:
        s.execute(text("UPDATE accounts SET agent_rev = 0"))
        s.commit()
    world.do("/chat", {"text": "ask which floor"}, me)
    assert "{questions}" in world.pool.agents[agent_id]["agent_prompts"]["task_1"]["system_prompt"]


def test_switching_to_your_own_number_keeps_the_old_one_until_the_key_works(world):
    me = world.sign_up(invite=world.invite())
    world.do("/numbers/suno", who=me)
    world.accounts["empty"], world.accounts["mine"] = FakeBolna(), FakeBolna("+912245550142")
    assert world.do("/numbers/connect", {"key": "wrong"}, me).status_code == 422
    assert world.do("/numbers/connect", {"key": "empty"}, me).status_code == 422
    assert world.get("/me", me)["number"] == "+91 80455 50123"
    (n,) = world.do("/numbers/connect", {"key": "mine"}, me).json()["numbers"]
    assert world.pool.numbers[0]["agent_id"] is None and world.pool.agents == {}
    assert world.do("/numbers/use", {"id": n["id"]}, me).json()["number_source"] == "own"


def test_number_stays_when_bolna_cannot_unlink_it(world):
    me = world.sign_up(invite=world.invite())
    world.do("/numbers/suno", who=me)
    world.pool.fail["unlink_inbound"] = 500
    assert world.do("/numbers", who=me, method="DELETE").status_code == 502
    assert world.get("/me", me)["number"]


def test_carrier_that_hides_the_caller_is_spotted(world):
    me = world.sign_up(phone="+919876500001", invite=world.invite())
    world.do("/numbers/suno", who=me)
    body = execution()
    body["telephony_data"]["from_number"] = "+919876500001"  # their own mobile, not the caller's
    world.client.post(hook(world, me), json=body)
    assert world.get("/me", me)["caller_id"] == "hidden"
    (call,) = world.get("/inbox", me)["calls"]
    assert call["number"] == "" and call["call_back"] == "+919900000044"  # the one the caller gave


def test_a_missing_call_type_still_counts_when_it_came_to_the_number(world):
    me = world.sign_up(invite=world.invite())
    world.do("/numbers/suno", who=me)
    body = execution()
    del body["telephony_data"]["call_type"]
    body["telephony_data"]["to_number"] = "+918045550123"
    world.client.post(hook(world, me), json=body)
    assert world.get("/me", me)["step"] == "done"


def test_forwarding_codes():
    assert forwarding_codes("+91 80455 50123")[0] == "**004*08045550123#"
    assert forwarding_codes("+14155550123")[0] == "**004*+14155550123#"


def test_changing_name_or_kind_updates_the_agent(world):
    me = world.sign_up(invite=world.invite())
    world.do("/numbers/suno", who=me)
    (agent_id,) = world.pool.agents
    voice = world.pool.agents[agent_id]["agent_config"]["tasks"][0]["tools_config"]["synthesizer"]
    voice["provider_config"]["voice"] = "picked-in-bolna"

    def live_voice():
        task = world.pool.agents[agent_id]["agent_config"]["tasks"][0]
        return task["tools_config"]["synthesizer"]["provider_config"]["voice"]

    world.do("/me", {"name": "Asha K"}, me, "PATCH")
    assert "Asha K" in world.pool.agents[agent_id]["agent_config"]["agent_welcome_message"]
    assert live_voice() == "picked-in-bolna"

    world.do("/me", {"kind": "broker"}, me, "PATCH")
    assert "Namaste" in world.pool.agents[agent_id]["agent_config"]["agent_welcome_message"]
    assert live_voice() == "Ishita"  # the lead prompt speaks in the feminine
    assert {d["category"] for d in world.pool.dispositions[agent_id]} == {"Lead"}


def test_a_half_finished_change_is_finished_by_saving_again(world):
    me = world.sign_up(invite=world.invite())
    world.do("/numbers/suno", who=me)
    world.pool.fail["bulk_create_dispositions"] = 500
    assert world.do("/me", {"kind": "broker"}, me, "PATCH").status_code == 502
    world.pool.fail.clear()
    assert world.do("/me", {"kind": "broker"}, me, "PATCH").status_code == 200
    (rows,) = world.pool.dispositions.values()
    assert {d["category"] for d in rows} == {"Lead"}


def test_sign_up_checks_and_limits(world):
    bad = [{"name": " ", "phone": "9876500001"}, {"name": "A", "phone": "123"}, {"name": "A", "phone": "", "kind": "x"}]
    for body in bad:
        assert world.client.post("/api/signup", json=body).status_code == 422
    me = world.sign_up(name="Asha {caller_name}\n<b>")
    assert world.get("/me", me)["name"] == "Asha caller_nameb"  # nothing Bolna would read as a variable
    codes = [world.client.post("/api/signup", json={"name": "A", "phone": "9876500001"}).status_code for _ in range(10)]
    assert codes == [200] * 9 + [429]


def test_sign_in_link_works_once(world):
    me = world.sign_up()
    code = world.do("/signin-code", who=me).json()["code"]
    token = world.client.post("/api/signin", json={"code": code}).json()["token"]
    other = {"Authorization": f"Bearer {token}"}
    assert world.get("/me", other)["name"] == "Asha"
    assert world.client.post("/api/signin", json={"code": code}).status_code == 422
    world.do("/signout", who=other)
    assert world.client.get("/api/me", headers=other).status_code == 401
    assert world.get("/me", me)["name"] == "Asha"  # the first phone is still in


def test_sign_in_code_expires(world):
    code = world.do("/signin-code", who=world.sign_up()).json()["code"]
    with world.sessions() as s:
        s.execute(text("UPDATE signin_codes SET created_at = '2020-01-01 00:00:00'"))
        s.commit()
    assert world.client.post("/api/signin", json={"code": code}).status_code == 422


def test_iphone_home_screen_icon_opens_signed_in(client):
    assert client.get("/app/manifest.webmanifest").json()["start_url"] == "/app/"
    r = client.get("/app/manifest.webmanifest?code=ABCDEFGH23")
    assert r.json()["start_url"] == "/app/#code=ABCDEFGH23"
    assert client.get("/app/manifest.webmanifest?code=//evil.example").json()["start_url"] == "/app/"


def test_test_calls_ring_only_your_own_phone_and_are_capped_on_a_suno_number(world):
    me = world.sign_up(phone="9876500001", invite=world.invite())
    assert world.do("/testcall", who=me).status_code == 409
    world.do("/numbers/suno", who=me)
    codes = [world.do("/testcall", who=me).status_code for _ in range(6)]
    assert codes == [200] * 5 + [429]
    assert {to for _, to in world.pool.calls} == {"+919876500001"}
    assert world.get("/me", me)["step"] == "forward"  # a test call doesn't prove forwarding


def test_delete_removes_everything_and_frees_the_number(world):
    me = world.sign_up(invite=world.invite())
    world.do("/numbers/suno", who=me)
    world.client.post(hook(world, me), json=execution())
    assert world.do("/me", who=me, method="DELETE").status_code == 200
    assert world.client.get("/api/me", headers=me).status_code == 401
    assert world.pool.agents == {} and world.pool.numbers[0]["agent_id"] is None
    with world.sessions() as s:
        assert s.scalars(select(Call)).all() == []
        assert [a.id for a in s.scalars(select(Account))] == [1]
    assert world.get("/invites")[0]["used_by"] == "Deleted account"
    assert world.do("/me", who=OPERATOR, method="DELETE").status_code == 403


def test_only_the_operator_makes_invites(world):
    me = world.sign_up()
    assert world.do("/invites", who=me).status_code == 403
    assert world.client.get("/api/invites", headers=me).status_code == 403


def test_a_server_without_a_secret_takes_no_sign_ups(tmp_path):
    w = World(f"sqlite:///{tmp_path}/x.db", api_token="")
    assert w.client.post("/api/signup", json={"name": "A", "phone": "9876500001"}).status_code == 503


def test_llms_txt_names_only_real_routes(client):
    import re

    paths = {r.replace("{", "").split("}")[0] for r in client.get("/openapi.json").json()["paths"]}
    for path in re.findall(r"/api/[\w/-]+", client.get("/llms.txt").text):
        assert path in paths, path


# ---------- moving over from the single-user version ----------

OLD_SCHEMA = """
CREATE TABLE calls (execution_id VARCHAR(64) PRIMARY KEY, status VARCHAR(32) NOT NULL, from_number VARCHAR(32) NOT NULL,
  caller_name VARCHAR(128) NOT NULL, caller_org VARCHAR(128) NOT NULL, bucket VARCHAR(32) NOT NULL, reason TEXT NOT NULL,
  urgency VARCHAR(16) NOT NULL, callback_number VARCHAR(32) NOT NULL, caller_is_ai VARCHAR(16) NOT NULL,
  transferred BOOLEAN NOT NULL, duration_s INTEGER NOT NULL, transcript TEXT NOT NULL, recording_url TEXT NOT NULL,
  termination_reason VARCHAR(64) NOT NULL, notified_at DATETIME, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL);
CREATE TABLE contacts (number VARCHAR(32) PRIMARY KEY, name VARCHAR(128) NOT NULL, relation VARCHAR(64) NOT NULL,
  vip BOOLEAN NOT NULL, created_at DATETIME NOT NULL);
CREATE TABLE kv (key VARCHAR(64) PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO calls VALUES ('old-1', 'completed', '+919900000044', 'Riya', '', 'message', 'Backend role', 'Low', '', 'No',
  0, 30, 'hi', '', '', NULL, '2026-12-08 10:00:00', '2026-12-08 10:00:00');
INSERT INTO contacts VALUES ('+919800000001', 'Aai', 'vip', 1, '2026-12-08'), ('+911400000001', 'Spam', 'blocked', 0, '2026-12-08');
INSERT INTO kv VALUES ('agent_id', 'old-agent'), ('suno_number', '+918045550123'), ('quiet_hours', '22:00-07:00');
"""


def test_the_old_database_and_settings_become_the_operators_account(tmp_path):
    import sqlite3

    db = sqlite3.connect(tmp_path / "old.db")
    db.executescript(OLD_SCHEMA)
    db.close()
    url = f"sqlite:///{tmp_path}/old.db"
    w = World(url)
    me = w.get("/me")
    assert (me["name"], me["number"], me["quiet_hours"], me["operator"]) == (
        "Omkar",
        "+91 80455 50123",
        "22:00-07:00",
        True,
    )
    assert [c["who"] for c in w.get("/inbox")["calls"]] == ["Riya"]
    assert {p["name"]: p["kind"] for p in w.get("/people")} == {"Aai": "vip", "Spam": "blocked"}
    # The agent already on Bolna keeps working: same tokens, same URLs.
    assert w.client.post("/webhook?token=hook-secret", json=execution()).status_code == 200
    look = w.client.get("/lookup?contact_number=9800000001", headers={"Authorization": "Bearer lookup-secret"})
    assert look.json()["caller_name"] == "Aai"
    # Nobody else is handed the operator's number, and a restart changes nothing.
    friend = w.sign_up(invite=w.invite())
    assert w.do("/numbers/suno", who=friend).json()["number"] == "+91 80455 50124"
    assert World(url).get("/me")["name"] == "Omkar"
    # Changing the number finds and frees the old link, which was saved without an id.
    w.pool.numbers[0]["agent_id"] = "old-agent"
    w.do("/numbers", method="DELETE")
    assert w.pool.numbers[0]["agent_id"] is None


def test_opening_the_same_database_twice_is_harmless(tmp_path):
    for _ in range(2):
        with make_sessionmaker(f"sqlite:///{tmp_path}/x.db")() as s:
            assert s.scalars(select(Person)).all() == []


def test_postgres_urls_name_the_driver_we_install():
    from app.db import with_driver

    for url in ("postgres://u:p@h/d", "postgresql://u:p@h/d", "postgresql+psycopg://u:p@h/d"):
        assert with_driver(url) == "postgresql+psycopg://u:p@h/d"
    assert with_driver("sqlite:///./suno.db") == "sqlite:///./suno.db"

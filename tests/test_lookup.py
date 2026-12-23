import pytest

AUTH = {"Authorization": "Bearer lookup-secret"}


@pytest.fixture(autouse=True)
def people(world):
    world.do("/people", {"number": "+919800000001", "name": "Aai", "kind": "vip"})
    world.do("/people", {"number": "+919800000002", "name": "Karan", "kind": "contact"})


def test_known_vip_caller(client):
    body = client.get("/lookup", params={"contact_number": "+919800000001", "agent_id": "a"}, headers=AUTH).json()
    assert {k: body[k] for k in ("caller_name", "relation", "is_vip", "greeting", "quiet_hours")} == {
        "caller_name": "Aai",
        "relation": "vip",
        "is_vip": "yes",
        "greeting": "Hi Aai",
        "quiet_hours": "no",
    }
    assert body["local_time"]


def test_number_formats_match(client):
    for raw in ("9800000002", "09800000002", "+91 98000-00002", "919800000002"):
        assert client.get("/lookup", params={"contact_number": raw}, headers=AUTH).json()["caller_name"] == "Karan", raw


def test_unknown_caller_gets_defaults_not_404(client):
    body = client.get("/lookup", params={"contact_number": "+911400000001"}, headers=AUTH).json()
    assert (body["caller_name"], body["relation"], body["is_vip"], body["greeting"]) == (
        "",
        "unknown",
        "no",
        "Hi there",
    )


def test_the_owners_own_number_is_not_the_caller(client):
    """Some carriers replace the caller's number with the forwarding phone's."""
    body = client.get("/lookup", params={"contact_number": "+919800000000"}, headers=AUTH).json()
    assert body["caller_number"] == "unknown"


def test_lookup_requires_token(client):
    for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Bearer hook-secret"}):
        assert client.get("/lookup", params={"contact_number": "+919800000001"}, headers=headers).status_code == 401

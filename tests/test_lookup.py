AUTH = {"Authorization": "Bearer lookup-secret"}


def test_known_vip_caller(client):
    r = client.get(
        "/lookup", params={"contact_number": "+919800000001", "agent_id": "a", "execution_id": "e"}, headers=AUTH
    )
    assert r.status_code == 200
    assert r.json() == {"caller_name": "Aai", "relation": "mother", "is_vip": "yes", "greeting": "Hi Aai"}


def test_number_formats_match(client):
    for raw in ("9800000002", "09800000002", "+91 98000-00002", "919800000002"):
        r = client.get("/lookup", params={"contact_number": raw}, headers=AUTH)
        assert r.json()["caller_name"] == "Karan", raw


def test_unknown_caller_gets_defaults_not_404(client):
    r = client.get("/lookup", params={"contact_number": "+911400000001"}, headers=AUTH)
    assert r.status_code == 200
    assert r.json() == {"caller_name": "", "relation": "unknown", "is_vip": "no", "greeting": "Hi there"}


def test_lookup_requires_token(client):
    assert client.get("/lookup", params={"contact_number": "+919800000001"}).status_code == 401
    bad = {"Authorization": "Bearer nope"}
    assert client.get("/lookup", params={"contact_number": "+919800000001"}, headers=bad).status_code == 401

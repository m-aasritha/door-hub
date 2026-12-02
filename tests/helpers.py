"""Shared test helpers: run the real two-step sign-up / login flow (codes come back in the response because tests run with AUTH_DEV_MODE=1)."""


def register(client, email, name="T", phone=None, channel="email", password="secret1"):
    """Sign up AND verify. Returns (token, auth_header)."""
    body = {"email": email, "name": name, "password": password, "channel": channel}
    if phone:
        body["phone"] = phone
    r = client.post("/api/auth/signup", json=body)
    assert r.status_code == 200, r.text
    step = r.json()
    assert step["step"] == "verify" and "token" not in step  # no session until the second step
    v = client.post("/api/auth/verify", json={"challenge_id": step["challenge_id"], "code": step["dev_code"]})
    assert v.status_code == 200, v.text
    tok = v.json()["token"]
    return tok, {"Authorization": f"Bearer {tok}"}


def login(client, identifier, password="secret1", channel=None):
    """Log in through both steps. Returns (token, auth_header)."""
    body = {"identifier": identifier, "password": password}
    if channel:
        body["channel"] = channel
    r = client.post("/api/auth/login", json=body)
    assert r.status_code == 200, r.text
    step = r.json()
    v = client.post("/api/auth/verify", json={"challenge_id": step["challenge_id"], "code": step["dev_code"]})
    assert v.status_code == 200, v.text
    return v.json()["token"], {"Authorization": f"Bearer {v.json()['token']}"}

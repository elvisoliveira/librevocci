#!/usr/bin/env python3
"""
Fetch the USER ID and BIND KEY for your Vocci ring, using your own account.

The ring's binding is gated by a per-ring secret (BIND KEY) and your account id
(USER ID). Both are minted by Vocci's backend and are NOT stored on the ring, so
LibreVocci needs you to supply them once. This script logs into your Vocci account
(Clerk, email + password) and reads them back from the server:

  1. POST clerk.vocci.ai/v1/client/sign_ins            (identifier = email)
  2. POST .../sign_ins/<id>/attempt_first_factor        (strategy = password)
     -> a session + the session JWT used as the API Bearer + your USER ID
  3. GET  durer.proactiva.ai/api/device/app/bind-list    (Bearer JWT)
     -> the BIND KEY (+ sn, firmwareDeviceId, mac) of each ring on the account

It talks only to Vocci's own servers over HTTPS; no adb or rooted device needed.
Credentials come from the VOCCI_EMAIL / VOCCI_PASSWORD environment variables, or
are prompted interactively (the password via getpass, never echoed). Nothing is
written to disk.

Requires: Python 3 standard library only.

Note: this works only if your account signs in with a password. If you created the
account with "Sign in with Google/Apple", set a password in the Vocci app first, or
this flow cannot authenticate.
"""
import os, sys, json, getpass, urllib.request, urllib.parse, urllib.error

CLERK = "https://clerk.vocci.ai"
DURER = "https://durer.proactiva.ai/api"
UA    = "okhttp/4.12.0"


def _req(method, url, *, headers=None, form=None, timeout=20):
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    h = {"User-Agent": UA}
    if form is not None:
        h["Content-Type"] = "application/x-www-form-urlencoded"
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode()


def clerk_sign_in(email, password):
    """Sign in with email + password. Returns (session_jwt, user_id)."""
    # 1) start the sign-in with the identifier (email)
    st, hdr, body = _req(
        "POST", f"{CLERK}/v1/client/sign_ins?_is_native=true",
        form={"identifier": email})
    if st != 200:
        raise RuntimeError(f"sign_ins failed ({st}): {body[:300]}")
    j = json.loads(body)
    sid = j["response"]["id"]
    # Clerk's native flow returns the client token in the Authorization header;
    # it must be echoed back on the following calls.
    client_token = hdr.get("Authorization")
    factors = [f.get("strategy") for f in j["response"].get("supported_first_factors") or []]
    if "password" not in factors:
        raise RuntimeError(
            f"password is not an accepted factor for this account; factors={factors}. "
            "Set a password in the Vocci app first (accounts created via Google/Apple "
            "have none).")

    # 2) attempt the first factor (password)
    auth_h = {"Authorization": client_token} if client_token else {}
    st, hdr, body = _req(
        "POST", f"{CLERK}/v1/client/sign_ins/{sid}/attempt_first_factor?_is_native=true",
        headers=auth_h, form={"strategy": "password", "password": password})
    if st != 200:
        raise RuntimeError(f"attempt_first_factor failed ({st}): {body[:300]}")
    j = json.loads(body)
    resp = j["response"]
    if resp.get("status") != "complete":
        raise RuntimeError(f"sign-in did not complete: status={resp.get('status')}")

    client = j.get("client") or {}
    sessions = client.get("sessions") or []
    if not sessions:
        raise RuntimeError("no session in the response")
    sess = sessions[0]
    user_id = (sess.get("user") or {}).get("id")
    session_jwt = (sess.get("last_active_token") or {}).get("jwt")

    # fallback: mint a session token explicitly
    if not session_jwt:
        token_auth = {"Authorization": hdr.get("Authorization") or client_token}
        st, _, body = _req(
            "POST", f"{CLERK}/v1/client/sessions/{sess['id']}/tokens?_is_native=true",
            headers=token_auth, form={})
        if st != 200:
            raise RuntimeError(f"tokens failed ({st}): {body[:300]}")
        session_jwt = json.loads(body).get("jwt")
    if not session_jwt:
        raise RuntimeError("could not obtain the session JWT")
    return session_jwt, user_id


def durer_bind_list(jwt):
    """Return the list of ring bindings on the account."""
    st, _, body = _req(
        "GET", f"{DURER}/device/app/bind-list",
        headers={"Authorization": "Bearer " + jwt})
    if st != 200:
        raise RuntimeError(f"bind-list failed ({st}): {body[:300]}")
    j = json.loads(body)
    if not j.get("success"):
        raise RuntimeError(f"bind-list unsuccessful: {body[:300]}")
    data = j.get("data")
    # data may be a list of bindings, or an object wrapping one
    if isinstance(data, dict):
        for k in ("list", "records", "items", "devices"):
            if isinstance(data.get(k), list):
                data = data[k]
                break
    return data if isinstance(data, list) else [data]


def _pick(d, *names):
    for n in names:
        if d.get(n):
            return d[n]
    return None


def main():
    email = os.environ.get("VOCCI_EMAIL") or input("Vocci email: ").strip()
    password = os.environ.get("VOCCI_PASSWORD") or getpass.getpass("Password: ")

    jwt, user_id = clerk_sign_in(email, password)
    print(f"\nUSER ID: {user_id}")

    rings = durer_bind_list(jwt)
    if not rings or rings == [None]:
        print("No ring bound to this account.")
        return
    for i, r in enumerate(rings, 1):
        bk  = _pick(r, "bindKey", "bind_key")
        sn  = _pick(r, "sn", "serialNumber")
        fw  = _pick(r, "firmwareDeviceId", "deviceId", "firmware_device_id", "device_id")
        mac = _pick(r, "macAddress", "bluetoothMac", "bluetooth_mac", "mac")
        print(f"\n--- ring {i} ---")
        print(f"BIND KEY:         {bk}")
        print(f"SN:               {sn}")
        print(f"firmwareDeviceId: {fw}")
        print(f"MAC:              {mac}")
        if not bk:
            print(f"(raw fields: {json.dumps(r)[:400]})")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

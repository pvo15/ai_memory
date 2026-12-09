"""
Optional single sign-on for the dashboard (OpenID Connect), e.g. WSO2 Identity Server, which can
also pass the login on to Azure AD / Entra ID. Off unless OIDC_ISSUER and OIDC_CLIENT_ID are set.

The existing logins keep working, unchanged:
  * opened on localhost: the page logs itself in with a cookie (LOCAL_AUTO_LOGIN, default on);
  * a pasted token (Bearer) -- also what the AI tools and the session hooks use.
New, next to them:
  * "Sign in with <OIDC_LABEL>": the identity provider -> back with a session cookie that opens
    only the dashboard data (/api/*), never /mcp or /context (those keep needing the token).
  * PUBLIC_URL: a host name besides localhost that the server answers on (e.g. a server in the
    office network). On that host the page never logs itself in: SSO or a token is needed.

Flow: authorization code + PKCE (S256), with `state` (bound to a short-lived cookie) and `nonce`.
The ID token comes straight from the token endpoint over a verified TLS connection, so its issuer,
audience, expiry and nonce are checked and the signature check is not needed (OpenID Connect
Core 1.0, 3.1.3.7 rule 6) -- no crypto library required. Plain http is refused for the identity
provider unless it runs on this machine (localhost / host.docker.internal: tests only).
Sessions live in the database (only a hash of the cookie value), so they survive restarts.
"""
import base64
import hashlib
import html
import json
import os
import secrets
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing

PUBLIC_URL = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
ISSUER = os.environ.get("OIDC_ISSUER", "").strip().rstrip("/")
CLIENT_ID = os.environ.get("OIDC_CLIENT_ID", "").strip()
CLIENT_SECRET = os.environ.get("OIDC_CLIENT_SECRET", "").strip()
SCOPES = os.environ.get("OIDC_SCOPES", "").strip() or "openid profile email groups"
LABEL = os.environ.get("OIDC_LABEL", "").strip() or "WSO2"
GROUPS_CLAIM = os.environ.get("OIDC_GROUPS_CLAIM", "").strip() or "groups"
ALLOWED_GROUPS = {g.strip() for g in os.environ.get("OIDC_ALLOWED_GROUPS", "").split(",") if g.strip()}
ALLOWED_USERS = {u.strip().lower() for u in os.environ.get("OIDC_ALLOWED_USERS", "").split(",") if u.strip()}
SESSION_HOURS = float(os.environ.get("OIDC_SESSION_HOURS", "") or 8)
CA_FILE = os.environ.get("OIDC_CA_FILE", "").strip()
LOCAL_AUTO_LOGIN = os.environ.get("LOCAL_AUTO_LOGIN", "on").strip().lower() not in ("off", "0", "false", "no")

LOCAL_HOSTS = {"localhost", "127.0.0.1", "host.docker.internal"}
COOKIE = "aimem_sso"
STATE_COOKIE = "aimem_sso_state"
PENDING_TTL = 600  # seconds a started login may take


def _host_of(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


PUBLIC_HOST = _host_of(PUBLIC_URL) if PUBLIC_URL else ""


def enabled() -> bool:
    return bool(ISSUER and CLIENT_ID)


class LoginError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- storage
SCHEMA = """
CREATE TABLE IF NOT EXISTS dashboard_sessions(
  id_hash    TEXT PRIMARY KEY,               -- sha256 of the cookie value (the value itself is never stored)
  user       TEXT NOT NULL,
  name       TEXT NOT NULL DEFAULT '',
  email      TEXT NOT NULL DEFAULT '',
  groups     TEXT NOT NULL DEFAULT '',       -- JSON list
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL
);
"""


def init(db) -> None:
    with closing(db()) as con, con:
        con.executescript(SCHEMA)
        con.execute("DELETE FROM dashboard_sessions WHERE expires_at < ?", (time.time(),))
    if enabled():
        where = f"{PUBLIC_URL} and localhost" if PUBLIC_URL else "localhost"
        print(f"dashboard SSO: on ({LABEL}, {ISSUER}) for {where}", flush=True)
        if PUBLIC_URL and not PUBLIC_URL.startswith("https://") and not PUBLIC_HOST.endswith(".localhost"):
            print("dashboard SSO: warning: PUBLIC_URL is not https, so the session cookie travels "
                  "unencrypted; put the server behind HTTPS", flush=True)
    if PUBLIC_URL:
        print(f"public address: {PUBLIC_URL} (no automatic login there: SSO or token)", flush=True)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def session_user(db, value: str) -> dict | None:
    """The signed-in user for a session cookie value, or None (unknown or expired)."""
    if not value or not enabled():
        return None
    with closing(db()) as con:
        r = con.execute("SELECT user, name, email, groups, expires_at FROM dashboard_sessions WHERE id_hash=?",
                        (_hash(value),)).fetchone()
    if not r or r["expires_at"] < time.time():
        return None
    return {"user": r["user"], "name": r["name"], "email": r["email"], "groups": json.loads(r["groups"] or "[]"),
            "expires_at": r["expires_at"]}


# ---------------------------------------------------------------- identity provider calls
def _check_url(url: str) -> str:
    if url.startswith("https://") or (url.startswith("http://") and _host_of(url) in LOCAL_HOSTS):
        return url
    raise LoginError(f"Refusing a non-HTTPS identity provider address: {url}", 502)


def _http(url: str, data: bytes | None = None, headers: dict | None = None) -> dict:
    _check_url(url)
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET",
                                 headers={"Accept": "application/json", **(headers or {})})
    ctx = ssl.create_default_context(cafile=CA_FILE or None) if url.startswith("https://") else None
    try:
        with urllib.request.urlopen(req, timeout=10, context=ctx) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            body = json.load(e)
            why = body.get("error_description") or body.get("error") or ""
        except Exception:
            why = ""
        raise LoginError(f"The identity provider answered {e.code}{': ' + why if why else ''}.", 502)
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise LoginError(f"Could not reach the identity provider ({getattr(e, 'reason', e)}).", 502)


_disc: dict = {"at": 0.0, "doc": None}


def discovery() -> dict:
    """The provider's OpenID configuration (cached for an hour)."""
    if _disc["doc"] and time.time() - _disc["at"] < 3600:
        return _disc["doc"]
    doc = _http(ISSUER + "/.well-known/openid-configuration")
    if str(doc.get("issuer", "")).rstrip("/") != ISSUER:
        raise LoginError("The identity provider's issuer does not match OIDC_ISSUER.", 502)
    for k in ("authorization_endpoint", "token_endpoint"):
        if not doc.get(k):
            raise LoginError(f"The identity provider's configuration has no {k}.", 502)
        _check_url(doc[k])
    _disc.update(at=time.time(), doc=doc)
    return doc


# ---------------------------------------------------------------- login flow
_pending: dict[str, dict] = {}
_lock = threading.Lock()


def _base(host_header: str, host: str) -> str:
    """This dashboard's address as the browser sees it (for the callback URL)."""
    if PUBLIC_HOST and host == PUBLIC_HOST:
        return PUBLIC_URL
    return f"http://{host_header}"  # localhost (BearerAuth only lets allowed hosts through)


def _cookie(name: str, value: str, base: str, path: str, max_age: int, same_site: str) -> bytes:
    secure = "; Secure" if base.startswith("https://") else ""
    return f"{name}={value}; Path={path}; HttpOnly; SameSite={same_site}; Max-Age={max_age}{secure}".encode()


def start(host_header: str, host: str) -> tuple[str, bytes]:
    """Begin a login: (URL to send the browser to, state cookie)."""
    doc = discovery()
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    base = _base(host_header, host)
    redirect_uri = base + "/auth/callback"
    now = time.time()
    with _lock:
        for k in [k for k, v in _pending.items() if now - v["at"] > PENDING_TTL]:
            del _pending[k]
        _pending[state] = {"nonce": nonce, "verifier": verifier, "redirect_uri": redirect_uri, "base": base, "at": now}
    query = urllib.parse.urlencode({
        "response_type": "code", "client_id": CLIENT_ID, "redirect_uri": redirect_uri, "scope": SCOPES,
        "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"})
    sep = "&" if "?" in doc["authorization_endpoint"] else "?"
    # Lax, not Strict: the browser comes back from the provider's site, a cross-site navigation.
    return doc["authorization_endpoint"] + sep + query, _cookie(STATE_COOKIE, state, base, "/auth", PENDING_TTL, "Lax")


def _claims(id_token: str) -> dict:
    parts = (id_token or "").split(".")
    if len(parts) != 3:
        raise LoginError("The identity provider sent no valid ID token.", 502)
    try:
        return json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except Exception:
        raise LoginError("The identity provider sent an unreadable ID token.", 502)


def _groups(value) -> list[str]:
    if isinstance(value, str):
        return [g.strip() for g in value.split(",") if g.strip()]
    if isinstance(value, list):
        return [str(g).strip() for g in value if str(g).strip()]
    return []


def allowed(user: str, email: str, groups: list[str]) -> bool:
    if not (ALLOWED_USERS or ALLOWED_GROUPS):
        return True  # anyone the identity provider lets into this application
    if user.lower() in ALLOWED_USERS or (email and email.lower() in ALLOWED_USERS):
        return True
    # WSO2 may prefix groups with their user store ("PRIMARY/devs", "Internal/devs"): match either form.
    names = set(groups) | {g.rsplit("/", 1)[-1] for g in groups}
    return bool(names & ALLOWED_GROUPS)


def finish(db, params: dict, state_cookie: str) -> tuple[bytes, dict, str]:
    """Complete a login from the callback: (session cookie, user, where to go next)."""
    if params.get("error"):
        raise LoginError(f"Sign-in was not completed: {params.get('error_description') or params['error']}.", 400)
    state, code = params.get("state", ""), params.get("code", "")
    if not state or not code:
        raise LoginError("The sign-in answer is incomplete.", 400)
    if not secrets.compare_digest(state, state_cookie or ""):
        raise LoginError("This sign-in was not started in this browser (or took too long). Please try again.", 400)
    with _lock:
        p = _pending.pop(state, None)
    if not p or time.time() - p["at"] > PENDING_TTL:
        raise LoginError("This sign-in has expired. Please try again.", 400)

    doc = discovery()
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": p["redirect_uri"],
            "code_verifier": p["verifier"]}
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if CLIENT_SECRET:
        pair = f"{urllib.parse.quote(CLIENT_ID, safe='')}:{urllib.parse.quote(CLIENT_SECRET, safe='')}"
        headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
    else:  # public client: PKCE only
        form["client_id"] = CLIENT_ID
    tok = _http(doc["token_endpoint"], urllib.parse.urlencode(form).encode(), headers)

    c = _claims(tok.get("id_token", ""))
    now = time.time()
    aud = c.get("aud")
    auds = aud if isinstance(aud, list) else [aud]
    if str(c.get("iss", "")).rstrip("/") != ISSUER:
        raise LoginError("The ID token comes from another issuer.", 502)
    if CLIENT_ID not in auds or (len(auds) > 1 and c.get("azp") != CLIENT_ID):
        raise LoginError("The ID token was issued for another application.", 502)
    if float(c.get("exp") or 0) < now - 60:
        raise LoginError("The ID token has expired. Check the server clock and try again.", 502)
    if not secrets.compare_digest(str(c.get("nonce", "")), p["nonce"]):
        raise LoginError("The ID token does not belong to this sign-in.", 502)

    if doc.get("userinfo_endpoint") and tok.get("access_token"):  # email / groups are often only here
        try:
            ui = _http(doc["userinfo_endpoint"], headers={"Authorization": f"Bearer {tok['access_token']}"})
            if ui.get("sub") == c.get("sub"):
                c = {**c, **ui}
        except LoginError:
            pass

    email = str(c.get("email") or "")
    user = str(c.get("preferred_username") or c.get("username") or email or c.get("sub") or "")
    name = str(c.get("name") or " ".join(x for x in (c.get("given_name"), c.get("family_name")) if x) or user)
    groups = _groups(c.get(GROUPS_CLAIM))
    if not user:
        raise LoginError("The identity provider did not say who you are.", 502)
    if not allowed(user, email, groups):
        print(f"dashboard SSO: refused {user} (not in OIDC_ALLOWED_GROUPS / OIDC_ALLOWED_USERS)", flush=True)
        raise LoginError(f"Your account ({user}) is not allowed to use this dashboard. "
                         "Ask the admin to add you to the right group.", 403)

    value = secrets.token_urlsafe(32)
    ttl = max(300, int(SESSION_HOURS * 3600))
    with closing(db()) as con, con:
        con.execute("DELETE FROM dashboard_sessions WHERE expires_at < ?", (now,))
        con.execute("INSERT INTO dashboard_sessions(id_hash,user,name,email,groups,created_at,expires_at)"
                    " VALUES (?,?,?,?,?,?,?)", (_hash(value), user, name, email, json.dumps(groups), now, now + ttl))
    print(f"dashboard SSO: {user} signed in", flush=True)
    return (_cookie(COOKIE, value, p["base"], "/", ttl, "Strict"),
            {"user": user, "name": name, "email": email, "groups": groups}, p["base"] + "/ui")


def logout(db, value: str, host_header: str, host: str) -> tuple[bytes, str]:
    """End a session: (cookie that clears it, provider sign-out URL or "")."""
    if value:
        with closing(db()) as con, con:
            con.execute("DELETE FROM dashboard_sessions WHERE id_hash=?", (_hash(value),))
    base = _base(host_header, host)
    url = ""
    try:
        end = discovery().get("end_session_endpoint") if enabled() else None
        if end:
            _check_url(end)
            url = end + ("&" if "?" in end else "?") + urllib.parse.urlencode(
                {"client_id": CLIENT_ID, "post_logout_redirect_uri": base + "/ui"})
    except LoginError:
        url = ""
    return _cookie(COOKIE, "", base, "/", 0, "Strict"), url


def info(host: str) -> dict:
    """What the login dialog needs to know (public, no secrets)."""
    local = host in LOCAL_HOSTS
    return {"sso": enabled(), "label": LABEL, "local": local, "auto_login": local and LOCAL_AUTO_LOGIN}


# ---------------------------------------------------------------- ASGI glue (/auth/*)
def _page(title: str, message: str, status: int) -> list[dict]:
    body = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>ai-memory</title><style>body{{font:15px/1.5 system-ui,sans-serif;max-width:560px;margin:12vh auto;padding:0 16px;color:#222;background:#fafafa}}
@media(prefers-color-scheme:dark){{body{{color:#ddd;background:#161616}}}}
a.btn{{display:inline-block;margin:8px 8px 0 0;padding:8px 14px;border-radius:8px;background:#3b6fd8;color:#fff;text-decoration:none}}</style></head>
<body><h2>{html.escape(title)}</h2><p>{html.escape(message)}</p>
<p><a class="btn" href="/auth/login">Try again</a><a class="btn" href="/ui">Back to the dashboard</a></p></body></html>"""
    return [{"type": "http.response.start", "status": status, "headers": _secure_headers(b"text/html; charset=utf-8")},
            {"type": "http.response.body", "body": body.encode()}]


def _secure_headers(ctype: bytes, extra: list | None = None) -> list:
    return [(b"content-type", ctype), (b"cache-control", b"no-store"), (b"referrer-policy", b"no-referrer"),
            (b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
            (b"content-security-policy", b"default-src 'none'; style-src 'unsafe-inline'")] + (extra or [])


def _redirect(location: str, cookies: list[bytes]) -> list[dict]:
    headers = _secure_headers(b"text/plain", [(b"location", location.encode())] + [(b"set-cookie", c) for c in cookies])
    return [{"type": "http.response.start", "status": 302, "headers": headers},
            {"type": "http.response.body", "body": b""}]


def cookies_of(headers: dict) -> dict:
    return dict(c.strip().split("=", 1) for c in headers.get("cookie", "").split(";") if "=" in c)


async def handle(db, scope, send, headers: dict, host: str) -> None:
    """GET /auth/info, /auth/login, /auth/callback (no login needed to reach these)."""
    import asyncio
    path, host_header = scope["path"], headers.get("host", "")
    if path == "/auth/info":
        msgs = [{"type": "http.response.start", "status": 200, "headers": _secure_headers(b"application/json")},
                {"type": "http.response.body", "body": json.dumps(info(host)).encode()}]
    elif scope.get("method") != "GET" or path not in ("/auth/login", "/auth/callback"):
        msgs = [{"type": "http.response.start", "status": 404, "headers": _secure_headers(b"text/plain")},
                {"type": "http.response.body", "body": b"not found"}]
    elif not enabled():
        msgs = _page("Single sign-on is off", "This ai-memory has no identity provider set up (OIDC_ISSUER).", 404)
    else:
        loop = asyncio.get_running_loop()
        try:
            if path == "/auth/login":
                url, state_cookie = await loop.run_in_executor(None, start, host_header, host)
                msgs = _redirect(url, [state_cookie])
            else:
                params = {k: v[0] for k, v in urllib.parse.parse_qs(scope.get("query_string", b"").decode()).items()}
                state_cookie = cookies_of(headers).get(STATE_COOKIE, "")
                session, _user, nxt = await loop.run_in_executor(None, finish, db, params, state_cookie)
                base = _base(host_header, host)
                msgs = _redirect(nxt, [session, _cookie(STATE_COOKIE, "", base, "/auth", 0, "Lax")])
        except LoginError as e:
            msgs = _page("Sign-in failed", str(e), e.status)
    for m in msgs:
        await send(m)

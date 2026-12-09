#!/usr/bin/env python3
# Staff sign-in, against the real Flask app. Env is set before the app loads.
# Writes go to a temp directory and are removed at the end.
#
#   python scripts/rtcs_staff_test.py
#
# Covers: password set / unset / wrong, constant-time helper, existing client
# session and password-only login, every route a signed-in session can use,
# and the staff flag on the page. Runs every check, then exits non-zero if
# any failed.

import logging
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SESSION_SECRET = "staff-test-salt"
OWNER_PASSWORD = "owner-password-test-value"
STAFF_PASSWORD = "staff-password-test-value"
SECRETS = [OWNER_PASSWORD, STAFF_PASSWORD]

os.environ["SESSION_SECRET"] = SESSION_SECRET
os.environ["DASHBOARD_PASSWORD"] = OWNER_PASSWORD
os.environ["RTCS_STAFF_PASSWORD"] = STAFF_PASSWORD
os.environ["APPFOLIO_CLIENT_ID"] = ""
os.environ["APPFOLIO_CLIENT_SECRET"] = ""
os.environ["RENTENGINE_API_TOKEN"] = ""

_TMP = tempfile.mkdtemp(prefix="rtcs-staff-")
os.chdir(_TMP)

_leaks = []


class _LeakHandler(logging.Handler):
    def emit(self, record):
        try:
            text = self.format(record)
        except Exception:
            text = str(record.getMessage())
        if any(secret in text for secret in SECRETS):
            _leaks.append(record.levelname)


_root = logging.getLogger()
_root.setLevel(logging.INFO)
_root.addHandler(_LeakHandler())

import rtcs_staff  # noqa: E402
import app as dashboard  # noqa: E402

passed = 0
failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print("  ok  " + name)
    else:
        failed += 1
        print("  FAIL " + name + ((" — " + extra) if extra else ""), file=sys.stderr)


def client():
    return dashboard.app.test_client()


def post_login(c, password, username=None, ip=None):
    data = {"password": password}
    if username is not None:
        data["username"] = username
    kwargs = {}
    if ip is not None:
        kwargs["environ_overrides"] = {"REMOTE_ADDR": ip}
    return c.post("/login", data=data, follow_redirects=False, **kwargs)


def signed_in(c):
    res = c.get("/", follow_redirects=False)
    return res.status_code == 200, res


def session_dict(c):
    with c.session_transaction() as sess:
        return dict(sess)


def cookie_text(c):
    cookie = c.get_cookie("session")
    if cookie is None:
        return ""
    return str(getattr(cookie, "value", cookie))


# ── Module ──────────────────────────────────────────────────────────────────
check("app kept the test session secret", dashboard.app.secret_key == SESSION_SECRET)
check("app kept the test client password", dashboard.DASHBOARD_PASSWORD == OWNER_PASSWORD)
check("enabled when the env var is set", rtcs_staff.staff_login_enabled())

token = rtcs_staff.staff_session_token(SESSION_SECRET)
owner_like = __import__("hashlib").sha256(
    (SESSION_SECRET + "::" + OWNER_PASSWORD).encode("utf-8")
).hexdigest()
check(
    "token is stable and not the client password hash",
    bool(token) and token == rtcs_staff.staff_session_token(SESSION_SECRET) and token != owner_like,
)
check("staff cookie matches that token", rtcs_staff.is_staff_session(token, SESSION_SECRET))
check("a client-style hash is not a staff session", not rtcs_staff.is_staff_session(owner_like, SESSION_SECRET))
check("empty cookie is not a staff session", not rtcs_staff.is_staff_session("", SESSION_SECRET))
check("missing cookie is not a staff session", not rtcs_staff.is_staff_session(None, SESSION_SECRET))
check("equal strings match", rtcs_staff.constant_time_equal("abc", "abc"))
check("different lengths do not match", not rtcs_staff.constant_time_equal("a", "abcdef"))
check(
    "different values do not match",
    not rtcs_staff.constant_time_equal(STAFF_PASSWORD, OWNER_PASSWORD),
)

ok = rtcs_staff.authenticate_staff("  RTCS ", STAFF_PASSWORD, SESSION_SECRET, "unit-ok")
check(
    "username rtcs is case-insensitive and trimmed",
    ok["status"] == "ok" and ok.get("token") == token,
)
wrong = rtcs_staff.authenticate_staff("rtcs", STAFF_PASSWORD + " ", SESSION_SECRET, "unit-wrong")
check("password is not trimmed and a mismatch is rejected", wrong["status"] == "reject")
other = rtcs_staff.authenticate_staff("dashboard", STAFF_PASSWORD, SESSION_SECRET, "unit-other")
check("any other username leaves the existing login in charge", other["status"] == "disabled")
blank = rtcs_staff.authenticate_staff("", STAFF_PASSWORD, SESSION_SECRET, "unit-blank")
check("blank username leaves the existing login in charge", blank["status"] == "disabled")
missing = rtcs_staff.authenticate_staff(None, STAFF_PASSWORD, SESSION_SECRET, "unit-missing")
check("missing username leaves the existing login in charge", missing["status"] == "disabled")

last = None
for _ in range(rtcs_staff.STAFF_FAILURE_LIMIT):
    last = rtcs_staff.authenticate_staff("rtcs", "nope", SESSION_SECRET, "unit-limit")
check("failures under the limit are rejects", last is not None and last["status"] == "reject")
limited = rtcs_staff.authenticate_staff("rtcs", STAFF_PASSWORD, SESSION_SECRET, "unit-limit")
check("the next attempt is limited even with the right password", limited["status"] == "limited")
rtcs_staff._failures["unit-limit"]["reset_at"] = int(time.time() * 1000) - 1
expired = rtcs_staff.authenticate_staff("rtcs", "nope", SESSION_SECRET, "unit-limit")
check("a window that has elapsed accepts a new failure", expired["status"] == "reject")
rtcs_staff.reset_staff_failures()

prev = os.environ["RTCS_STAFF_PASSWORD"]
os.environ["RTCS_STAFF_PASSWORD"] = ""
check("empty env disables staff login", not rtcs_staff.staff_login_enabled())
check("empty env does not mint a token", rtcs_staff.staff_session_token(SESSION_SECRET) == "")
check(
    "empty env ignores the staff username",
    rtcs_staff.authenticate_staff("rtcs", STAFF_PASSWORD, SESSION_SECRET, "unit-off")["status"] == "disabled",
)
del os.environ["RTCS_STAFF_PASSWORD"]
check("unset env disables staff login", not rtcs_staff.staff_login_enabled())
check(
    "unset env ignores the staff username",
    rtcs_staff.authenticate_staff("rtcs", OWNER_PASSWORD, SESSION_SECRET, "unit-off2")["status"] == "disabled",
)
os.environ["RTCS_STAFF_PASSWORD"] = prev
check("restoring the env re-enables staff login", rtcs_staff.staff_login_enabled())
rtcs_staff.reset_staff_failures()

# ── HTTP ────────────────────────────────────────────────────────────────────
page_on = client().get("/login")
page_on_text = page_on.get_data(as_text=True)
check(
    "sign-in page shows a username field when staff login is on",
    page_on.status_code == 200 and 'id="u"' in page_on_text and ">Username<" in page_on_text,
)
check(
    "sign-in page keeps the existing subtitle and no staff hint",
    "Enter the password to continue" in page_on_text
    and "rtcs" not in page_on_text.lower()
    and STAFF_PASSWORD not in page_on_text,
)
check(
    "idle sign-in page has no extra helper text",
    "Too many attempts" not in page_on_text,
)

bad_client = client()
bad = post_login(bad_client, "wrong-password", username="rtcs")
bad_text = bad.get_data(as_text=True)
check("wrong staff password is rejected", bad.status_code == 401 and not signed_in(bad_client)[0])
check("wrong staff password response does not echo it", "wrong-password" not in bad_text)
check("wrong staff password shows the existing error", "Incorrect password. Please try again." in bad_text)

owner_as_staff_c = client()
owner_as_staff = post_login(owner_as_staff_c, OWNER_PASSWORD, username="rtcs")
check(
    "staff username does not accept the client password",
    owner_as_staff.status_code == 401 and not signed_in(owner_as_staff_c)[0],
)

staff = client()
staff_res = post_login(staff, STAFF_PASSWORD, username="rtcs")
staff_sess = session_dict(staff)
check(
    "staff login sets the staff token",
    staff_res.status_code == 302 and staff_sess.get("staff") == token and "authenticated" not in staff_sess,
)
check("staff token is not stored as the client flag", staff_sess.get("authenticated") is not True)
check("staff cookie does not contain the password", STAFF_PASSWORD not in cookie_text(staff))
ok_page, staff_page = signed_in(staff)
staff_html = staff_page.get_data(as_text=True)
check("staff session is served the dashboard", ok_page and "Sync Now" in staff_html)
check(
    "staff page is flagged staff",
    'window.__PAGE__ = {"staff": true}' in staff_html and STAFF_PASSWORD not in staff_html,
)
for tab in ("leasing", "delinquency", "maintenance", "marketing"):
    res = staff.get("/?tab=" + tab)
    text = res.get_data(as_text=True)
    check(
        "staff can open the " + tab + " tab",
        res.status_code == 200 and "switchTab('" + tab + "')" in text and 'window.__PAGE__ = {"staff": true}' in text,
    )
check("staff dashboard has no password field", 'type="password"' not in staff_html)

owner = client()
owner_res = post_login(owner, OWNER_PASSWORD)
owner_sess = session_dict(owner)
check(
    "password-only client login still works",
    owner_res.status_code == 302 and owner_sess.get("authenticated") is True and "staff" not in owner_sess,
)
_, owner_page = signed_in(owner)
owner_html = owner_page.get_data(as_text=True)
check(
    "client page is not flagged staff",
    owner_page.status_code == 200 and "window.__PAGE__" not in owner_html and "Sync Now" in owner_html,
)
check("client dashboard has no password field", 'type="password"' not in owner_html)

named = client()
named_res = post_login(named, OWNER_PASSWORD, username="dashboard")
check(
    "a non-staff username still signs in as the client",
    named_res.status_code == 302 and session_dict(named).get("authenticated") is True and "staff" not in session_dict(named),
)
blank_user = client()
blank_res = post_login(blank_user, OWNER_PASSWORD, username="")
check(
    "a blank username still signs in as the client",
    blank_res.status_code == 302 and session_dict(blank_user).get("authenticated") is True,
)
blank_staff_pw = post_login(client(), STAFF_PASSWORD, username="")
check("a blank username does not accept the staff password", blank_staff_pw.status_code == 200)
check(
    "a blank username with the staff password shows the existing error",
    "Incorrect password. Please try again." in blank_staff_pw.get_data(as_text=True),
)

# Session minted the way the server always has. No login call.
prior = client()
with prior.session_transaction() as sess:
    sess["authenticated"] = True
prior_ok, _prior_page = signed_in(prior)
check("a previously issued client session is still accepted", prior_ok)
check("that client session is not flagged staff", "window.__PAGE__" not in _prior_page.get_data(as_text=True))

routes = [
    ("GET", "/sync-status", None),
    ("GET", "/marketing", None),
    ("POST", "/filter", {"range_key": "last_30_days"}),
    ("POST", "/log-reviews", {"Team Total": 1}),
    ("POST", "/sync", {"range_key": "last_30_days"}),
]
for method, path, body in routes:
    if method == "GET":
        res = staff.get(path)
    else:
        res = staff.post(path, json=body)
    check(
        "staff can call " + path,
        res.status_code == 200 and b"authentication required" not in res.data,
        "status %s %s" % (res.status_code, res.get_data(as_text=True)[:180]),
    )
    anon = client()
    anon_res = anon.get(path) if method == "GET" else anon.post(path, json=body)
    check(
        "anonymous " + path + " is still rejected",
        anon_res.status_code == 401,
        "status %s" % anon_res.status_code,
    )

# Sync starts a background pull. Wait until it finishes so later checks are quiet.
for _ in range(50):
    if not dashboard.sync_in_progress:
        break
    time.sleep(0.05)
check("staff sync did not stay stuck", not dashboard.sync_in_progress)

filter_body = staff.post("/filter", json={"range_key": "last_30_days"}).get_json()
check(
    "staff filter runs and reports there is no synced data yet",
    isinstance(filter_body, dict) and filter_body.get("ok") is False and "No data synced yet" in filter_body.get("error", ""),
)
reviews = staff.post("/log-reviews", json={"Taylor": 2}).get_json()
check("staff can log reviews", isinstance(reviews, dict) and reviews.get("ok") is True)

owner_filter = owner.post("/filter", json={"range_key": "last_7_days"})
check("client can still filter", owner_filter.status_code == 200)

anon_dash = client().get("/")
check("anonymous dashboard request is still rejected", anon_dash.status_code == 302 and "/login" in anon_dash.headers.get("Location", ""))

# Keep a copy of the staff token, then log out. Logout only clears this
# browser's cookie. The client session issued above must keep working.
stale_staff = client()
with stale_staff.session_transaction() as sess:
    sess["staff"] = token
check("a stored staff token is accepted while staff login is on", signed_in(stale_staff)[0])

logged_out = staff.post("/logout", follow_redirects=False)
check("logout still clears the staff session", logged_out.status_code == 302 and not signed_in(staff)[0])
owner_after = signed_in(owner)[0]
check("logout does not invalidate the client session", owner_after)

# Disabled: username is ignored, page goes back to password-only.
os.environ["RTCS_STAFF_PASSWORD"] = ""
page_off = client().get("/login")
page_off_text = page_off.get_data(as_text=True)
check(
    "with the env empty, the sign-in page is password-only",
    page_off.status_code == 200 and 'id="u"' not in page_off_text and ">Username<" not in page_off_text,
)
disabled_staff = post_login(client(), STAFF_PASSWORD, username="rtcs")
check(
    "with the env empty, the staff password is rejected",
    disabled_staff.status_code == 200 and not signed_in(client())[0],
)
disabled_owner_c = client()
disabled_owner = post_login(disabled_owner_c, OWNER_PASSWORD, username="rtcs")
check(
    "with the env empty, the client password still signs in",
    disabled_owner.status_code == 302 and session_dict(disabled_owner_c).get("authenticated") is True,
)
check(
    "with the env empty, that session is not flagged staff",
    "window.__PAGE__" not in disabled_owner_c.get("/").get_data(as_text=True),
)
disabled_only = client()
disabled_only_res = post_login(disabled_only, OWNER_PASSWORD)
check(
    "with the env empty, password-only login still signs in",
    disabled_only_res.status_code == 302 and session_dict(disabled_only).get("authenticated") is True,
)
check("with the env empty, a stored staff token is no longer accepted", not signed_in(stale_staff)[0])
check("with the env empty, the client session is still accepted", signed_in(prior)[0])

del os.environ["RTCS_STAFF_PASSWORD"]
unset_staff = post_login(client(), STAFF_PASSWORD, username="rtcs")
check("with the env unset, the staff password is rejected", unset_staff.status_code == 200)
unset_owner = client()
unset_owner_res = post_login(unset_owner, OWNER_PASSWORD, username="rtcs")
check(
    "with the env unset, the client password still signs in",
    unset_owner_res.status_code == 302 and session_dict(unset_owner).get("authenticated") is True,
)

os.environ["RTCS_STAFF_PASSWORD"] = STAFF_PASSWORD
staff_again = client()
again_res = post_login(staff_again, STAFF_PASSWORD, username="Rtcs")
check(
    "restoring the env makes staff login work again",
    again_res.status_code == 302 and session_dict(staff_again).get("staff") == rtcs_staff.staff_session_token(SESSION_SECRET),
)

rtcs_staff.reset_staff_failures()
limited_status = 0
for i in range(rtcs_staff.STAFF_FAILURE_LIMIT + 1):
    res = post_login(client(), "nope-%s" % i, username="rtcs")
    limited_status = res.status_code
    if i < rtcs_staff.STAFF_FAILURE_LIMIT:
        check("staff failure %s is a 401" % (i + 1), res.status_code == 401, "status %s" % res.status_code)
check("further staff failures are rate-limited", limited_status == 429)
limited_right = post_login(client(), STAFF_PASSWORD, username="rtcs")
limited_text = limited_right.get_data(as_text=True)
check(
    "the right staff password stays limited",
    limited_right.status_code == 429 and "Too many attempts. Try again later." in limited_text and STAFF_PASSWORD not in limited_text,
)
owner_during = client()
owner_during_res = post_login(owner_during, OWNER_PASSWORD)
check(
    "client login is not rate-limited by staff failures",
    owner_during_res.status_code == 302 and session_dict(owner_during).get("authenticated") is True,
)
for i in range(3):
    res = post_login(client(), "owner-miss-%s" % i)
    check(
        "client failure %s is still the existing login response" % (i + 1),
        res.status_code == 200 and "Incorrect password. Please try again." in res.get_data(as_text=True),
        "status %s" % res.status_code,
    )

other_ip = client()
other_res = post_login(other_ip, STAFF_PASSWORD, username="rtcs", ip="203.0.113.10")
check(
    "a different IP is not limited",
    other_res.status_code == 302 and session_dict(other_ip).get("staff") == rtcs_staff.staff_session_token(SESSION_SECRET),
)

check("passwords were not logged", len(_leaks) == 0, "%s log record(s)" % len(_leaks))

print("%s passed, %s failed" % (passed, failed))
try:
    import shutil
    shutil.rmtree(_TMP, ignore_errors=True)
except Exception:
    pass
sys.exit(1 if failed else 0)

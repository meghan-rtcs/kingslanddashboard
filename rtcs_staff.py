# RTCS staff login.
#
# When RTCS_STAFF_PASSWORD is unset or empty, every function behaves as if
# this module were not installed.
#
# Wire-up:
#   1. Sign-in. If the posted username is "rtcs" and staff login is enabled,
#      accept only RTCS_STAFF_PASSWORD and store the returned token on the
#      existing session. Any other username — including a blank one — keeps
#      the dashboard's existing login, unchanged.
#   2. Session check. A request is signed in when it carries the existing
#      client session OR is_staff_session(token, session_secret) is true.
#      Use the dashboard's current SESSION_SECRET. Do not add a new salt or
#      cookie name, and do not change how the client session is signed.
#   3. Secondary locks. Wherever a tab, admin, or owner password is checked,
#      treat a staff session as already unlocked. Do not prompt. For a lock
#      that lives only in the browser, inject a boolean (and nothing else)
#      into the page when the staff session is present, and skip that prompt.
#
# The staff token is a hash of the session secret and the staff password. It
# is not the client session, so existing sessions stay valid. The password is
# never logged, stored, or returned. Compare it only through constant_time_equal.
#
# Failed staff attempts are limited to STAFF_FAILURE_LIMIT per
# STAFF_FAILURE_WINDOW_MS per caller-supplied key (use the request IP). Client
# sign-in is not counted.

import hashlib
import hmac
import os
import threading
import time

STAFF_USERNAME = "rtcs"
STAFF_FAILURE_LIMIT = 8
STAFF_FAILURE_WINDOW_MS = 15 * 60 * 1000

_failures = {}
_failures_lock = threading.Lock()


def _js_string(value):
    # Match the JS String() used on the salt and on compared values.
    if value is None:
        return "null"
    return str(value)


def staff_password():
    value = os.environ.get("RTCS_STAFF_PASSWORD")
    return value if isinstance(value, str) else ""


def staff_login_enabled():
    return len(staff_password()) > 0


def is_staff_username(username):
    # Nullish usernames are blank. Everything else is trimmed and lowercased.
    if username is None:
        text = ""
    else:
        text = str(username)
    return text.strip().lower() == STAFF_USERNAME


def constant_time_equal(a, b):
    # Hash both sides so different lengths still take the same compare path.
    ha = hashlib.sha256(_js_string(a).encode("utf-8")).digest()
    hb = hashlib.sha256(_js_string(b).encode("utf-8")).digest()
    return hmac.compare_digest(ha, hb)


def staff_session_token(session_salt):
    password = staff_password()
    if not password:
        return ""
    material = _js_string(session_salt) + "\0rtcs-staff\0" + password
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def is_staff_session(cookie_value, session_salt):
    token = staff_session_token(session_salt)
    if not token or cookie_value is None or cookie_value == "":
        return False
    return constant_time_equal(cookie_value, token)


def _failure_key(key):
    if key is None:
        return ""
    return str(key)


def _failure_row(key):
    ident = _failure_key(key)
    row = _failures.get(ident)
    if row is None:
        return ident, None
    if time.time() * 1000 >= row["reset_at"]:
        del _failures[ident]
        return ident, None
    return ident, row


def staff_attempts_limited(key):
    with _failures_lock:
        _ident, row = _failure_row(key)
        count = 0 if row is None else row["count"]
        return count >= STAFF_FAILURE_LIMIT


def record_staff_failure(key):
    with _failures_lock:
        ident, row = _failure_row(key)
        if row is None:
            _failures[ident] = {
                "count": 1,
                "reset_at": int(time.time() * 1000) + STAFF_FAILURE_WINDOW_MS,
            }
            return
        row["count"] += 1


def clear_staff_failures(key):
    with _failures_lock:
        _failures.pop(_failure_key(key), None)


def reset_staff_failures():
    with _failures_lock:
        _failures.clear()


def authenticate_staff(username, password, session_salt, rate_key):
    # Only call this with the raw posted username and password. Do not log either.
    # status "disabled" means the caller must continue with the existing login.
    # status "reject" must not fall through to the client password.
    if not is_staff_username(username) or not staff_login_enabled():
        return {"status": "disabled"}
    provided = "" if password is None else str(password)
    if staff_attempts_limited(rate_key):
        constant_time_equal(provided, staff_password())
        return {"status": "limited"}
    if constant_time_equal(provided, staff_password()):
        clear_staff_failures(rate_key)
        return {"status": "ok", "token": staff_session_token(session_salt)}
    record_staff_failure(rate_key)
    return {"status": "reject"}

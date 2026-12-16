import hashlib
import hmac
import re
import secrets
import time
from http.cookies import CookieError, SimpleCookie


USERNAME = 'admin.prima'
COOKIE = 'prima_admin'
ITERATIONS = 600_000
SESSION_SECONDS = 8 * 60 * 60
LOGIN_WINDOW = 15 * 60
LOGIN_LIMIT = 8


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS admin_credentials (
        username TEXT PRIMARY KEY, salt BLOB NOT NULL, password_hash BLOB NOT NULL
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS admin_sessions (
        token_hash TEXT PRIMARY KEY, expires INTEGER NOT NULL
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS admin_attempts (
        address TEXT PRIMARY KEY, failures INTEGER NOT NULL, expires INTEGER NOT NULL
    )''')


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, ITERATIONS)


def configure(db, password):
    if not password or len(password) > 256:
        raise ValueError('Mot de passe vide ou trop long.')
    salt = secrets.token_bytes(16)
    digest = password_hash(password, salt)
    db.execute('INSERT OR REPLACE INTO admin_credentials VALUES (?, ?, ?)', (USERNAME, salt, digest))
    db.execute('DELETE FROM admin_sessions')
    db.execute('DELETE FROM admin_attempts')


def sign_in(db, address, username, password):
    now = int(time.time())
    db.execute('DELETE FROM admin_attempts WHERE expires <= ?', (now,))
    attempt = db.execute('SELECT failures FROM admin_attempts WHERE address=?', (address,)).fetchone()
    if attempt and attempt['failures'] >= LOGIN_LIMIT:
        return None, 429

    admin = db.execute('SELECT * FROM admin_credentials WHERE username=?', (USERNAME,)).fetchone()
    if admin is None:
        return None, 503
    digest = password_hash(password, admin['salt'])
    if username != USERNAME or not hmac.compare_digest(digest, admin['password_hash']):
        db.execute('''INSERT INTO admin_attempts VALUES (?, 1, ?)
            ON CONFLICT(address) DO UPDATE SET failures=admin_attempts.failures+1''', (address, now + LOGIN_WINDOW))
        return None, 401

    token = secrets.token_urlsafe(32)
    db.execute('DELETE FROM admin_attempts WHERE address=?', (address,))
    db.execute('DELETE FROM admin_sessions WHERE expires <= ?', (now,))
    db.execute('INSERT INTO admin_sessions VALUES (?, ?)', (token_hash(token), now + SESSION_SECONDS))
    return token, 200


def token_hash(token):
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def session_hash(header):
    try:
        cookies = SimpleCookie(header)
    except CookieError:
        return None
    cookie = cookies.get(COOKIE)
    if cookie and re.fullmatch(r'[A-Za-z0-9_-]{43}', cookie.value):
        return token_hash(cookie.value)
    return None


def signed_in(db, digest):
    return db.execute('SELECT 1 FROM admin_sessions WHERE token_hash=? AND expires>?',
                      (digest, int(time.time()))).fetchone() is not None


def session_cookie(token, secure):
    lifetime = SESSION_SECONDS if token else 0
    return (f'{COOKIE}={token or ""}; Path=/api/admin; HttpOnly; SameSite=Strict; Max-Age={lifetime}'
            + ('; Secure' if secure else ''))

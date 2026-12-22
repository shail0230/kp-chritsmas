from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from contextlib import contextmanager
from datetime import datetime, timezone
import hmac
import json
import os
import secrets
import sqlite3
import time
from collections import defaultdict, deque

ROOT = Path(__file__).resolve().parent
DB = ROOT / 'entries.sqlite3'
LEGACY_ENTRIES = ROOT / 'entries.json'
INTERAKT_URL = 'https://api.interakt.ai/v1/public/message/'
admin_sessions = {}
login_failures = defaultdict(deque)
SESSION_TTL = 8 * 60 * 60
OTP_TTL = 5 * 60
OTP_RESEND_WAIT = 60
PAGE_SIZE_MAX = 100
PRIZES = [
    'Free 1 Plate Chinese Bhel',
    'Free 1 Guava Chilli Drink',
    'Free 1 Plate Pani Puri',
    'Free 1 Peri Peri French Fries',
    'Free 1 Plate Bhel Puri',
]


def load_local_env():
    env_file = ROOT / '.env'
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding='utf-8').splitlines():
        line = line.strip().lstrip('\ufeff')
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            if value and not os.environ.get(key, '').strip():
                os.environ[key] = value


load_local_env()


def connect_db():
    connection = sqlite3.connect(DB)
    connection.row_factory = sqlite3.Row
    connection.execute('''CREATE TABLE IF NOT EXISTS entries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        country TEXT NOT NULL DEFAULT 'India',
        phone TEXT NOT NULL,
        verified INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        offer TEXT NOT NULL DEFAULT ''
    )''')
    columns = {row['name'] for row in connection.execute('PRAGMA table_info(entries)')}
    if 'offer' not in columns:
        connection.execute("ALTER TABLE entries ADD COLUMN offer TEXT NOT NULL DEFAULT ''")
    connection.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_entries_phone_unique ON entries(phone)')
    connection.execute('''CREATE TABLE IF NOT EXISTS pending_otps (
        phone TEXT PRIMARY KEY, code_hash TEXT NOT NULL, expires REAL NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0, last_sent REAL NOT NULL
    )''')
    connection.execute('''CREATE TABLE IF NOT EXISTS otp_issued (
        phone TEXT PRIMARY KEY, first_sent REAL NOT NULL
    )''')
    connection.execute('INSERT OR IGNORE INTO otp_issued(phone,first_sent) SELECT phone,last_sent FROM pending_otps')
    connection.execute('''CREATE TABLE IF NOT EXISTS admin_sessions (
        token_hash TEXT PRIMARY KEY, expires REAL NOT NULL
    )''')
    connection.commit()
    return connection


@contextmanager
def db_session():
    connection = connect_db()
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def normalize_indian_phone(value):
    digits = ''.join(character for character in str(value or '') if character.isdigit())
    if len(digits) == 10:
        return '+91' + digits
    if len(digits) == 11 and digits.startswith('0'):
        return '+91' + digits[1:]
    if len(digits) == 12 and digits.startswith('91'):
        return '+' + digits
    if len(digits) == 14 and digits.startswith('0091'):
        return '+' + digits[2:]
    return None


def find_existing_offer(connection, phone):
    target = normalize_indian_phone(phone)
    for row in connection.execute('SELECT phone,offer FROM entries'):
        if normalize_indian_phone(row['phone']) == target:
            return row
    return None


def phone_has_issued_otp(connection, phone):
    target = normalize_indian_phone(phone)
    return any(
        normalize_indian_phone(row['phone']) == target
        for row in connection.execute('SELECT phone FROM otp_issued')
    )


def initialize_db():
    with db_session() as connection:
        count = connection.execute('SELECT COUNT(*) FROM entries').fetchone()[0]
        if count == 0 and LEGACY_ENTRIES.exists():
            try:
                legacy = json.loads(LEGACY_ENTRIES.read_text(encoding='utf-8'))
            except (OSError, json.JSONDecodeError):
                legacy = []
            for item in legacy if isinstance(legacy, list) else []:
                if not isinstance(item, dict) or not item.get('name') or not item.get('phone'):
                    continue
                connection.execute(
                    'INSERT INTO entries(name,country,phone,verified,created_at) VALUES(?,?,?,?,?)',
                    (str(item['name']), 'India', str(item['phone']), int(bool(item.get('verified'))),
                     str(item.get('createdAt') or datetime.now(timezone.utc).isoformat()))
                )


def send_interakt_otp(phone, otp):
    load_local_env()
    api_key = os.environ.get('INTERAKT_API_KEY', '').strip()
    template_name = os.environ.get('INTERAKT_OTP_TEMPLATE', '').strip()
    language_code = os.environ.get('INTERAKT_OTP_LANGUAGE', 'en').strip()
    if not api_key or not template_name:
        raise RuntimeError('Interakt is not configured. Set INTERAKT_API_KEY and INTERAKT_OTP_TEMPLATE on the server.')
    payload = {
        'countryCode': '+91',
        'phoneNumber': phone.removeprefix('+91'),
        'type': 'Template',
        'template': {
            'name': template_name,
            'languageCode': language_code,
            'bodyValues': [otp],
            'buttonValues': {'0': [otp]},
        },
    }
    request = Request(INTERAKT_URL, data=json.dumps(payload).encode(), method='POST', headers={
        'Authorization': f'Basic {api_key}',
        'Content-Type': 'application/json',
    })
    try:
        with urlopen(request, timeout=30) as response:
            result = json.loads(response.read() or b'{}')
            if response.status >= 300 or result.get('result') is False:
                raise RuntimeError('Interakt did not accept the OTP message.')
    except HTTPError as error:
        raise RuntimeError(f'Interakt rejected the OTP request (HTTP {error.code}).') from None
    except URLError as error:
        reason = error.reason
        print(f'Interakt connection error: {type(reason).__name__}: {reason}', flush=True)
        raise RuntimeError(
            f'Could not connect to Interakt ({type(reason).__name__}). Check the server network and try again.'
        ) from None


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def send_json(self, status, payload, extra_headers=None):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        if extra_headers:
            for name, value in extra_headers:
                self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def read_json(self):
        length = int(self.headers.get('Content-Length', '0'))
        if length > 10000:
            raise ValueError('Request too large.')
        return json.loads(self.rfile.read(length) or b'{}')

    def session_token(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get('Cookie', ''))
            return cookies['kp_admin'].value if 'kp_admin' in cookies else ''
        except Exception:
            return ''

    def is_admin(self):
        token = self.session_token()
        if not token:
            return False
        token_hash = hmac.new(os.environ.get('ADMIN_PASSWORD', '').encode(), token.encode(), 'sha256').hexdigest()
        with db_session() as connection:
            row = connection.execute('SELECT expires FROM admin_sessions WHERE token_hash=?', (token_hash,)).fetchone()
            expires = row['expires'] if row else None
            if expires and expires >= time.time():
                connection.execute('UPDATE admin_sessions SET expires=? WHERE token_hash=?', (time.time() + SESSION_TTL, token_hash))
        if expires is None or expires < time.time():
            with db_session() as connection:
                connection.execute('DELETE FROM admin_sessions WHERE token_hash=?', (token_hash,))
            return False
        return True

    def do_GET(self):
        path = urlparse(self.path).path
        if path == '/admin':
            self.path = '/admin.html'
            return super().do_GET()
        if path == '/api/admin/session':
            return self.send_json(200, {'authenticated': self.is_admin()})
        if path == '/api/admin/entries':
            if not self.is_admin():
                return self.send_json(401, {'error': 'Admin login required.'})
            try:
                limit = max(1, min(PAGE_SIZE_MAX, int(self.headers.get('X-Page-Size', '50'))))
                offset = max(0, int(self.headers.get('X-Page-Offset', '0')))
            except ValueError:
                return self.send_json(400, {'error': 'Invalid page request.'})
            params = parse_qs(urlparse(self.path).query)
            query = params.get('q', [''])[0].strip()
            start_date = params.get('from', [''])[0]
            end_date = params.get('to', [''])[0]
            clauses, values = [], []
            if query:
                clauses.append('(name LIKE ? OR phone LIKE ? OR offer LIKE ?)')
                values.extend([f'%{query}%'] * 3)
            if start_date:
                clauses.append('date(created_at) >= date(?)')
                values.append(start_date)
            if end_date:
                clauses.append('date(created_at) <= date(?)')
                values.append(end_date)
            where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
            with db_session() as connection:
                rows = connection.execute(
                    f'SELECT id,name,country,phone,verified,created_at,offer FROM entries{where} ORDER BY id DESC LIMIT ? OFFSET ?',
                    (*values, limit, offset)
                ).fetchall()
                total = connection.execute(f'SELECT COUNT(*) FROM entries{where}', values).fetchone()[0]
                verified_total = connection.execute('SELECT COUNT(*) FROM entries WHERE verified=1').fetchone()[0]
            entries = [{
                'id': row['id'], 'name': row['name'], 'country': row['country'],
                'phone': row['phone'], 'verified': bool(row['verified']), 'createdAt': row['created_at'],
                'offer': row['offer'],
            } for row in rows]
            return self.send_json(200, {'entries': entries, 'total': total, 'verifiedTotal': verified_total, 'offset': offset, 'pageSize': limit})
        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            body = self.read_json()
        except (ValueError, json.JSONDecodeError):
            return self.send_json(400, {'error': 'Invalid JSON request.'})

        if path == '/api/admin/login':
            now = time.time()
            peer = self.client_address[0]
            failures = login_failures[peer]
            while failures and failures[0] < now - 900:
                failures.popleft()
            if len(failures) >= 5:
                return self.send_json(429, {'error': 'Too many sign-in attempts. Try again in 15 minutes.'}, [('Retry-After', '900')])
            configured_password = os.environ.get('ADMIN_PASSWORD', '')
            if not configured_password:
                return self.send_json(503, {'error': 'Set ADMIN_PASSWORD in the server environment before admin login.'})
            if not hmac.compare_digest(str(body.get('password', '')), configured_password):
                failures.append(now)
                return self.send_json(401, {'error': 'Incorrect admin password.'})
            failures.clear()
            token = secrets.token_urlsafe(32)
            token_hash = hmac.new(configured_password.encode(), token.encode(), 'sha256').hexdigest()
            with db_session() as connection:
                connection.execute('INSERT INTO admin_sessions(token_hash,expires) VALUES(?,?)', (token_hash, time.time() + SESSION_TTL))
            cookie = f'kp_admin={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_TTL}'
            if self.headers.get('X-Forwarded-Proto', '').lower() == 'https' or self.connection.getsockname()[1] == 443:
                cookie += '; Secure'
            return self.send_json(200, {'message': 'Signed in.'}, [
                ('Set-Cookie', cookie)
            ])
        if path == '/api/admin/logout':
            token = self.session_token()
            token_hash = hmac.new(os.environ.get('ADMIN_PASSWORD', '').encode(), token.encode(), 'sha256').hexdigest()
            with db_session() as connection:
                connection.execute('DELETE FROM admin_sessions WHERE token_hash=?', (token_hash,))
            return self.send_json(200, {'message': 'Signed out.'}, [
                ('Set-Cookie', 'kp_admin=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0')
            ])

        country = body.get('country', 'India')
        if path == '/api/send-otp':
            if country != 'India':
                return self.send_json(400, {'error': 'OTP verification is available for Indian numbers only.'})
            phone = normalize_indian_phone(body.get('phone', ''))
            if not phone:
                return self.send_json(400, {'error': 'Enter a valid 10-digit Indian mobile number.'})
            with db_session() as connection:
                existing = find_existing_offer(connection, phone)
            if existing:
                return self.send_json(409, {
                    'error': 'This number has already received its offer. Use the offer from the first entry.',
                    'offer': existing['offer'],
                    'alreadyEntered': True,
                })
            otp_secret = os.environ.get('OTP_SECRET', '').strip()
            if not otp_secret:
                return self.send_json(503, {'error': 'OTP verification is not configured. Set OTP_SECRET on the server.'})
            now = time.time()
            code = f'{secrets.randbelow(1_000_000):06d}'
            with db_session() as connection:
                connection.execute('BEGIN IMMEDIATE')
                existing = find_existing_offer(connection, phone)
                if existing:
                    return self.send_json(409, {
                        'error': 'This number has already received its offer. Use the offer from the first entry.',
                        'offer': existing['offer'],
                        'alreadyEntered': True,
                    })
                if phone_has_issued_otp(connection, phone):
                    return self.send_json(409, {
                        'error': 'This number has already received its one-time verification code. Another OTP cannot be sent.',
                        'otpAlreadyIssued': True,
                    })
                connection.execute('INSERT INTO otp_issued(phone,first_sent) VALUES(?,?)', (phone, now))
                connection.execute('INSERT INTO pending_otps(phone,code_hash,expires,attempts,last_sent) VALUES(?,?,?,?,?) ON CONFLICT(phone) DO UPDATE SET code_hash=excluded.code_hash,expires=excluded.expires,attempts=0,last_sent=excluded.last_sent',
                    (phone, hmac.new(otp_secret.encode(), code.encode(), 'sha256').hexdigest(), now + OTP_TTL, 0, now))
            try:
                send_interakt_otp(phone, code)
            except RuntimeError as error:
                with db_session() as connection:
                    connection.execute('DELETE FROM pending_otps WHERE phone=? AND last_sent=?', (phone, now))
                    connection.execute('DELETE FROM otp_issued WHERE phone=? AND first_sent=?', (phone, now))
                return self.send_json(503, {'error': str(error)})
            return self.send_json(200, {'message': 'OTP sent.', 'expiresIn': OTP_TTL, 'resendAfter': OTP_RESEND_WAIT})
        if path == '/api/entries':
            if country != 'India':
                return self.send_json(400, {'error': 'This promotion is available to Indian residents only.'})
            if not str(body.get('name', '')).strip():
                return self.send_json(400, {'error': 'Name is required.'})
            phone = normalize_indian_phone(body.get('phone', ''))
            if not phone:
                return self.send_json(400, {'error': 'Request a new OTP before submitting.'})
            with db_session() as connection:
                pending = connection.execute('SELECT * FROM pending_otps WHERE phone=?', (phone,)).fetchone()
                if not pending or time.time() > pending['expires']:
                    connection.execute('DELETE FROM pending_otps WHERE phone=?', (phone,))
                    return self.send_json(400, {'error': 'Your code expired. Request a new OTP to continue.'})
                attempts = pending['attempts'] + 1
                if attempts > 5:
                    connection.execute('DELETE FROM pending_otps WHERE phone=?', (phone,))
                    return self.send_json(429, {'error': 'Too many incorrect codes. Request a new OTP.'})
                otp_secret = os.environ.get('OTP_SECRET', '').strip()
                if not otp_secret:
                    return self.send_json(503, {'error': 'OTP verification is not configured. Set OTP_SECRET on the server.'})
                code_hash = hmac.new(otp_secret.encode(), str(body.get('otp', '')).encode(), 'sha256').hexdigest()
                if not secrets.compare_digest(code_hash, pending['code_hash']):
                    connection.execute('UPDATE pending_otps SET attempts=? WHERE phone=?', (attempts, phone))
                    return self.send_json(400, {'error': f'Incorrect code. {5-attempts} attempts remaining.'})
            with db_session() as connection:
                existing = find_existing_offer(connection, phone)
                if existing:
                    offer = existing['offer']
                    already_entered = True
                else:
                    offer = secrets.choice(PRIZES)
                    try:
                        connection.execute(
                            'INSERT INTO entries(name,country,phone,verified,created_at,offer) VALUES(?,?,?,?,?,?)',
                            (str(body['name']).strip(), 'India', phone, 1,
                             datetime.now(timezone.utc).isoformat(), offer)
                        )
                        already_entered = False
                    except sqlite3.IntegrityError:
                        existing = find_existing_offer(connection, phone)
                        if not existing:
                            raise
                        offer = existing['offer']
                        already_entered = True
            with db_session() as connection:
                connection.execute('DELETE FROM pending_otps WHERE phone=?', (phone,))
            return self.send_json(409 if already_entered else 201, {
                'message': 'Entry saved.' if not already_entered else 'This number has already received its offer.',
                'error': '' if not already_entered else 'This number has already received its offer. Use the offer from the first entry.',
                'offer': offer,
                'alreadyEntered': already_entered,
            })
        return self.send_json(404, {'error': 'Not found.'})

    def log_message(self, fmt, *args):
        if not urlparse(self.path).path.startswith('/api/'):
            super().log_message(fmt, *args)


if __name__ == '__main__':
    initialize_db()
    server = ThreadingHTTPServer(('0.0.0.0', 8002), Handler)
    print('Development server: http://0.0.0.0:8002', flush=True)
    server.serve_forever()

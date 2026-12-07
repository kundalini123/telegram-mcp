"""OAuth authorization for the owner-only Telegram MCP server.

Owner approval codes are generated locally by the server operator, for a
specific pending request, and are never returned by an HTTP endpoint.
"""
import base64
import hashlib
import html
import json
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from .scopes import LABELS

SCOPES = frozenset(LABELS)
BROWSER_COOKIE = '__Host-telegram-mcp-owner'
BROWSER_TTL = 8 * 3600
DEFAULT_SCOPE = 'telegram:read telegram:send'
CALLBACK = 'https://chatgpt.com/connector_platform_oauth_redirect'
NO_CACHE = {'Cache-Control': 'no-store', 'Pragma': 'no-cache'}


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


async def read_body(request, limit=8192):
    result = bytearray()
    async for chunk in request.stream():
        result.extend(chunk)
        if len(result) > limit:
            raise HTTPException(413, 'request_too_large')
    return bytes(result)


async def form(request):
    try:
        values = parse_qs((await read_body(request)).decode(), keep_blank_values=True, max_num_fields=30)
        if any(len(v) != 1 for v in values.values()):
            raise ValueError()
        return {k: v[0] for k, v in values.items()}
    except (UnicodeDecodeError, ValueError):
        raise HTTPException(400, 'invalid_request') from None


def append_query(url, params):
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path,
                       '&'.join(filter(None, [parts.query, urlencode(params)])), parts.fragment))


def page(content, redirect_uri=None):
    form_action = "'self'"
    if redirect_uri:
        redirect = urlsplit(redirect_uri)
        origin = f"{redirect.scheme}://{redirect.netloc}"
        if re.fullmatch(r"https?://(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(?::[0-9]+)?", origin):
            form_action += " " + origin
    return HTMLResponse('<!doctype html><html lang="ru"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Доступ к Telegram</title><body style="font:16px system-ui;max-width:620px;margin:40px auto;padding:20px"><h1>Доступ к Telegram</h1>' + content + '</body></html>', headers={**NO_CACHE, 'Content-Security-Policy': f"default-src 'none'; style-src 'unsafe-inline'; form-action {form_action}; frame-ancestors 'none'", 'Referrer-Policy': 'same-origin', 'X-Content-Type-Options': 'nosniff'})


class OAuth:
    def __init__(self, base_url, db_path, static_clients=None, *, scopes=None):
        self.base = base_url.rstrip('/')
        self.resource = self.base + '/mcp'
        self.db_path = str(db_path)
        self.static_clients = static_clients or {}
        self.scopes = SCOPES if scopes is None else frozenset(scopes)
        with self.db() as c:
            c.executescript('''
            CREATE TABLE IF NOT EXISTS clients (id TEXT PRIMARY KEY, redirects TEXT NOT NULL UNIQUE);
            CREATE TABLE IF NOT EXISTS flows (id TEXT PRIMARY KEY, payload TEXT NOT NULL, expires REAL NOT NULL, owner_hash TEXT, attempts INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS grants (id TEXT PRIMARY KEY, client TEXT NOT NULL, scope TEXT NOT NULL, created REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS codes (hash TEXT PRIMARY KEY, payload TEXT NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS tokens (hash TEXT PRIMARY KEY, grant_id TEXT NOT NULL, kind TEXT NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS browser_sessions (hash TEXT PRIMARY KEY, grant_id TEXT NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS used_refresh (hash TEXT PRIMARY KEY, grant_id TEXT NOT NULL, expires REAL NOT NULL);
            ''')
        self.router = self._router()

    @contextmanager
    def db(self):
        c = sqlite3.connect(self.db_path, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def _redirects(self, c, client):
        if client in self.static_clients:
            return self.static_clients[client]
        row = c.execute('SELECT redirects FROM clients WHERE id=?', (client,)).fetchone()
        return json.loads(row[0]) if row else []

    def pending_flows(self):
        with self.db() as c:
            rows = c.execute('SELECT id,payload,expires FROM flows WHERE expires>? ORDER BY expires', (time.time(),)).fetchall()
            return [{'id': r['id'], 'client_id': json.loads(r['payload'])['client_id'], 'expires': r['expires']} for r in rows]

    def create_owner_code(self, flow_id):
        code = secrets.token_urlsafe(24)
        with self.db() as c:
            c.execute('BEGIN IMMEDIATE')
            cur = c.execute('UPDATE flows SET owner_hash=?, attempts=0 WHERE id=? AND expires>?', (digest(code), flow_id, time.time()))
            if not cur.rowcount:
                raise ValueError('Unknown or expired authorization request')
        return code

    def list_grants(self):
        with self.db() as c:
            return [dict(r) for r in c.execute('SELECT id,client,scope,created,revoked FROM grants ORDER BY created DESC')]

    def revoke_grant(self, grant_id):
        with self.db() as c:
            return bool(c.execute('UPDATE grants SET revoked=1 WHERE id=? AND revoked=0', (grant_id,)).rowcount)

    def authenticate(self, token):
        if not isinstance(token, str) or len(token) > 1024:
            return None
        with self.db() as c:
            row = c.execute('SELECT g.id,g.client,g.scope,g.created FROM tokens t JOIN grants g ON g.id=t.grant_id WHERE t.hash=? AND t.kind="access" AND t.expires>? AND g.revoked=0', (digest(token), time.time())).fetchone()
            return dict(row) if row else None

    def authenticate_browser(self, value):
        if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', value):
            return None
        with self.db() as c:
            row = c.execute(
                'SELECT g.id,g.scope FROM browser_sessions b JOIN grants g ON g.id=b.grant_id '
                'WHERE b.hash=? AND b.expires>? AND g.revoked=0',
                (digest(value), time.time()),
            ).fetchone()
            return dict(row) if row else None

    def _issue(self, c, grant, scope):
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        now = time.time()
        c.executemany('INSERT INTO tokens VALUES(?,?,?,?)', [(digest(access), grant, 'access', now+3600), (digest(refresh), grant, 'refresh', now+90*86400)])
        return {'access_token': access, 'token_type': 'Bearer', 'expires_in': 3600, 'refresh_token': refresh, 'scope': scope, 'resource': self.resource}

    def _router(self):
        r = APIRouter()
        @r.get('/.well-known/oauth-protected-resource')
        @r.get('/.well-known/oauth-protected-resource/mcp')
        def resource():
            return {'resource': self.resource, 'authorization_servers': [self.base], 'scopes_supported': sorted(self.scopes)}

        @r.get('/.well-known/oauth-authorization-server')
        def metadata():
            return {'issuer': self.base, 'authorization_endpoint': self.base+'/oauth/authorize', 'token_endpoint': self.base+'/oauth/token', 'registration_endpoint': self.base+'/oauth/register', 'revocation_endpoint': self.base+'/oauth/revoke', 'response_types_supported': ['code'], 'grant_types_supported': ['authorization_code', 'refresh_token'], 'code_challenge_methods_supported': ['S256'], 'token_endpoint_auth_methods_supported': ['none'], 'scopes_supported': sorted(self.scopes), 'authorization_response_iss_parameter_supported': True}

        @r.post('/oauth/register')
        async def register(request: Request):
            try:
                data = json.loads(await read_body(request, 4096))
                redirects = data['redirect_uris']
                if not isinstance(redirects, list) or redirects != [CALLBACK] or data.get('token_endpoint_auth_method', 'none') != 'none':
                    raise ValueError()
            except (ValueError, KeyError, TypeError):
                return JSONResponse({'error': 'invalid_client_metadata'}, 400, headers=NO_CACHE)
            encoded = json.dumps(redirects)
            with self.db() as c:
                c.execute('BEGIN IMMEDIATE')
                row = c.execute('SELECT id FROM clients WHERE redirects=?', (encoded,)).fetchone()
                client = row[0] if row else secrets.token_urlsafe(24)
                if not row:
                    c.execute('INSERT INTO clients VALUES(?,?)', (client, encoded))
            return JSONResponse({'client_id': client, 'redirect_uris': redirects, 'token_endpoint_auth_method': 'none', 'grant_types': ['authorization_code', 'refresh_token'], 'response_types': ['code']}, 201, headers=NO_CACHE)

        @r.get('/oauth/authorize')
        def authorize(request: Request):
            p = dict(request.query_params)
            if len(request.scope.get('query_string', b'')) > 8192 or any(len(request.query_params.getlist(k)) != 1 for k in p):
                raise HTTPException(400, 'invalid_request')
            with self.db() as c:
                if p.get('redirect_uri') not in self._redirects(c, p.get('client_id', '')):
                    raise HTTPException(400, 'invalid_redirect_uri')
                if p.get('response_type') != 'code' or p.get('code_challenge_method') != 'S256' or not re.fullmatch(r'[A-Za-z0-9_-]{43}', p.get('code_challenge', '')):
                    raise HTTPException(400, 'PKCE S256 required')
                if p.get('resource') != self.resource:
                    raise HTTPException(400, 'invalid_target')
                scopes = set(p.get('scope', DEFAULT_SCOPE).split())
                if 'telegram:read' not in scopes or not scopes <= self.scopes:
                    raise HTTPException(400, 'invalid_scope')
                p['scope'] = ' '.join(sorted(scopes))
                flow = secrets.token_urlsafe(24)
                c.execute('BEGIN IMMEDIATE')
                c.execute('DELETE FROM flows WHERE expires<=?', (time.time(),))
                if c.execute('SELECT count(*) FROM flows').fetchone()[0] >= 1000:
                    raise HTTPException(429, 'too_many_requests')
                c.execute('INSERT INTO flows(id,payload,expires) VALUES(?,?,?)', (flow, json.dumps(p), time.time()+600))
            res = RedirectResponse('/oauth/consent', 303)
            res.set_cookie('telegram_mcp_flow', flow, max_age=600, secure=True, httponly=True, samesite='lax', path='/oauth')
            res.headers.update(NO_CACHE)
            return res

        @r.get('/oauth/consent')
        def consent_page(request: Request):
            flow = request.cookies.get('telegram_mcp_flow', '')
            with self.db() as c:
                row = c.execute('SELECT payload FROM flows WHERE id=? AND expires>?', (flow, time.time())).fetchone()
            if not row:
                raise HTTPException(400, 'Запрос истёк. Начните подключение заново')
            payload = json.loads(row[0])
            client = html.escape(payload['client_id'])
            requested = set(payload['scope'].split())
            optional = []
            for scope in sorted(self.scopes - {'telegram:read'}):
                field = html.escape(scope)
                checked = ' checked' if scope in requested else ''
                optional.append(
                    f'<label><input type="checkbox" name="scope_{field}" value="yes"{checked}> '
                    + html.escape(LABELS[scope]) + '</label><br>'
                )
            return page(
                '<p>Клиент: ' + client + '</p><p>Выбери, что разрешить этому подключению. '
                'Чтение переписок входит в доступ.</p><p>Код запроса: <code>'
                + html.escape(flow) + '</code>. Получите одноразовый код подтверждения через SSH.</p>'
                '<form method="post" action="/oauth/consent">'
                '<input type="hidden" name="select_permissions" value="yes">'
                + ''.join(optional) +
                '<label>Код подтверждения <input name="owner_code" required autocomplete="off"></label>'
                '<button name="decision" value="allow">Разрешить</button></form>'
                '<form method="post" action="/oauth/consent">'
                '<button name="decision" value="deny">Отказать</button></form>',
                payload['redirect_uri'],
            )

        @r.post('/oauth/consent')
        async def consent(request: Request):
            if request.headers.get('origin') != self.base:
                raise HTTPException(403, 'invalid_origin')
            data = await form(request)
            flow = request.cookies.get('telegram_mcp_flow', '')
            browser_session = None
            with self.db() as c:
                c.execute('BEGIN IMMEDIATE')
                row = c.execute('SELECT * FROM flows WHERE id=? AND expires>?', (flow, time.time())).fetchone()
                if not row:
                    raise HTTPException(400, 'expired_flow')
                if data.get('decision') == 'allow':
                    code = data.get('owner_code', '')
                    if not row['owner_hash'] or not secrets.compare_digest(digest(code), row['owner_hash']):
                        c.execute('UPDATE flows SET attempts=attempts+1, owner_hash=CASE WHEN attempts>=9 THEN NULL ELSE owner_hash END WHERE id=?', (flow,))
                        return page('<p>Неверный код. Вернитесь назад и попробуйте снова.</p>')
                elif data.get('decision') != 'deny':
                    raise HTTPException(400, 'invalid_request')
                p = json.loads(row['payload'])
                c.execute('DELETE FROM flows WHERE id=?', (flow,))
                out = {'iss': self.base}
                if 'state' in p:
                    out['state'] = p['state']
                if data['decision'] == 'allow':
                    if data.get('select_permissions') == 'yes':
                        selected = {key.removeprefix('scope_') for key, value in data.items()
                                    if key.startswith('scope_') and value == 'yes'}
                        if not selected <= self.scopes:
                            raise HTTPException(400, 'invalid_scope')
                        p['scope'] = ' '.join(sorted({'telegram:read'} | selected))
                    grant = secrets.token_hex(16)
                    c.execute('INSERT INTO grants(id,client,scope,created) VALUES(?,?,?,?)', (grant, p['client_id'], p['scope'], time.time()))
                    code = secrets.token_urlsafe(32)
                    p['grant'] = grant
                    c.execute('INSERT INTO codes VALUES(?,?,?)', (digest(code), json.dumps(p), time.time()+120))
                    out['code'] = code
                    browser_session = secrets.token_urlsafe(32)
                    now = time.time()
                    c.execute('DELETE FROM browser_sessions WHERE expires<=?', (now,))
                    c.execute('INSERT INTO browser_sessions VALUES(?,?,?)',
                              (digest(browser_session), grant, now + BROWSER_TTL))
                else:
                    out['error'] = 'access_denied'
            res = RedirectResponse(append_query(p['redirect_uri'], out), 303)
            res.delete_cookie('telegram_mcp_flow', path='/oauth')
            if browser_session:
                res.set_cookie(BROWSER_COOKIE, browser_session, max_age=BROWSER_TTL,
                               secure=True, httponly=True, samesite='lax', path='/')
            res.headers.update(NO_CACHE)
            return res

        @r.post('/oauth/token')
        async def token(request: Request):
            p = await form(request)
            def fail(): return JSONResponse({'error': 'invalid_grant'}, 400, headers=NO_CACHE)
            if p.get('resource') != self.resource:
                return fail()
            with self.db() as c:
                c.execute('BEGIN IMMEDIATE')
                if p.get('grant_type') == 'authorization_code':
                    row = c.execute('SELECT payload FROM codes WHERE hash=? AND expires>?', (digest(p.get('code', '')), time.time())).fetchone()
                    if not row: return fail()
                    saved = json.loads(row[0]); verifier = p.get('code_verifier', '')
                    if not re.fullmatch(r'[A-Za-z0-9._~-]{43,128}', verifier): return fail()
                    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
                    if not secrets.compare_digest(challenge, saved['code_challenge']) or p.get('client_id') != saved['client_id'] or p.get('redirect_uri') != saved['redirect_uri']: return fail()
                    grant = saved['grant']
                    c.execute('DELETE FROM codes WHERE hash=?', (digest(p['code']),))
                elif p.get('grant_type') == 'refresh_token':
                    hashed = digest(p.get('refresh_token', ''))
                    row = c.execute('SELECT g.id,g.client,t.expires FROM tokens t JOIN grants g ON g.id=t.grant_id WHERE t.hash=? AND t.kind="refresh" AND t.expires>? AND g.revoked=0', (hashed, time.time())).fetchone()
                    if not row:
                        reused = c.execute('SELECT g.id FROM used_refresh u JOIN grants g ON g.id=u.grant_id WHERE u.hash=? AND u.expires>? AND g.client=?', (hashed, time.time(), p.get('client_id'))).fetchone()
                        if reused: c.execute('UPDATE grants SET revoked=1 WHERE id=?', (reused['id'],))
                        return fail()
                    if row['client'] != p.get('client_id'): return fail()
                    grant = row['id']
                    c.execute('DELETE FROM tokens WHERE hash=?', (hashed,))
                    c.execute('INSERT INTO used_refresh VALUES(?,?,?)', (hashed, grant, row['expires']))
                else:
                    return JSONResponse({'error': 'unsupported_grant_type'}, 400, headers=NO_CACHE)
                g = c.execute('SELECT revoked,scope FROM grants WHERE id=?', (grant,)).fetchone()
                if not g or g[0]: return fail()
                return JSONResponse(self._issue(c, grant, g['scope']), headers=NO_CACHE)

        @r.post('/oauth/revoke')
        async def revoke(request: Request):
            p = await form(request)
            with self.db() as c:
                c.execute('UPDATE grants SET revoked=1 WHERE client=? AND id IN (SELECT grant_id FROM tokens WHERE hash=?)', (p.get('client_id', ''), digest(p.get('token', ''))))
            return Response(status_code=200, headers=NO_CACHE)
        return r

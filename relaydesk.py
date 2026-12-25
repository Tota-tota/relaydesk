import base64
import json
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.error import URLError
from urllib.request import Request as HTTPRequest, urlopen
from uuid import UUID, uuid4

import psycopg
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field, field_validator


class BodyLimit:
    def __init__(self, app, limit):
        self.app = app
        self.limit = limit

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['method'] not in {'POST', 'PUT'}:
            return await self.app(scope, receive, send)
        chunks = bytearray()
        while True:
            message = await receive()
            if message['type'] == 'http.disconnect':
                return
            chunk = message.get('body', b'')
            if len(chunks) + len(chunk) > self.limit:
                response = JSONResponse({'detail': 'Request body exceeds 256 KiB'}, status_code=413)
                return await response(scope, receive, send)
            chunks.extend(chunk)
            if not message.get('more_body', False):
                break

        pending = True

        async def replay():
            nonlocal pending
            if pending:
                pending = False
                return {'type': 'http.request', 'body': bytes(chunks), 'more_body': False}
            return await receive()

        await self.app(scope, replay, send)


def destinations():
    return {
        'warehouse': os.environ.get('DESTINATION_URL', 'http://receiver:8000/events'),
        'crm': os.environ.get('CRM_URL', 'http://crm:8000/events'),
    }


def connect():
    return psycopg.connect(os.environ['DATABASE_URL'], row_factory=dict_row, connect_timeout=3)


def initialize():
    with connect() as db:
        db.execute('SELECT pg_advisory_xact_lock(716254812)')
        db.execute('''CREATE TABLE IF NOT EXISTS deliveries (
            id uuid PRIMARY KEY, payload jsonb NOT NULL,
            status text NOT NULL DEFAULT 'pending', attempts integer NOT NULL DEFAULT 0,
            due timestamptz NOT NULL DEFAULT now(), created timestamptz NOT NULL DEFAULT now()
        )''')
        db.execute('''CREATE TABLE IF NOT EXISTS attempts (
            delivery_id uuid REFERENCES deliveries(id), number integer,
            outcome text NOT NULL, created timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (delivery_id, number)
        )''')
        db.execute("ALTER TABLE deliveries ADD COLUMN IF NOT EXISTS destination text NOT NULL DEFAULT 'warehouse'")
        db.execute('ALTER TABLE deliveries ADD COLUMN IF NOT EXISTS event_id uuid')
        db.execute('UPDATE deliveries SET event_id = id WHERE event_id IS NULL')
        db.execute('ALTER TABLE deliveries ALTER COLUMN event_id SET NOT NULL')
        db.execute('ALTER TABLE deliveries ADD COLUMN IF NOT EXISTS cycle_attempts integer NOT NULL DEFAULT 0')
        db.execute('''CREATE INDEX IF NOT EXISTS deliveries_pending_due
            ON deliveries (due, id) WHERE status = 'pending' ''')
        db.execute('CREATE INDEX IF NOT EXISTS deliveries_event_id ON deliveries (event_id)')
        db.execute('CREATE INDEX IF NOT EXISTS deliveries_recent ON deliveries (created DESC, id DESC)')
        db.execute('''CREATE TABLE IF NOT EXISTS intake (
            key text PRIMARY KEY, body jsonb NOT NULL, event_id uuid NOT NULL
        )''')


@asynccontextmanager
async def lifespan(app):
    initialize()
    yield


app = FastAPI(title='RelayDesk', lifespan=lifespan)
app.add_middleware(BodyLimit, limit=256 * 1024)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, error: RequestValidationError):
    return JSONResponse({'detail': [
        {key: issue[key] for key in ('loc', 'msg', 'type')} for issue in error.errors()
    ]}, status_code=422)


@app.exception_handler(psycopg.errors.UntranslatableCharacter)
async def unsupported_character(request: Request, error: psycopg.Error):
    return JSONResponse({'detail': 'Payload contains a character unsupported by JSONB'}, status_code=422)


@app.middleware('http')
async def access_control(request: Request, call_next):
    if request.method == 'GET' and request.url.path == '/healthz':
        return await call_next(request)
    password = os.environ.get('RELAYDESK_PASSWORD')
    if password:
        token = base64.b64encode(f'operator:{password}'.encode()).decode()
        actual = request.headers.get('Authorization', '').encode()
        if not secrets.compare_digest(actual, f'Basic {token}'.encode()):
            return JSONResponse({'detail': 'Authentication required'}, status_code=401,
                                headers={'WWW-Authenticate': 'Basic realm="RelayDesk"'})
    if request.method in {'POST', 'PUT'} and request.headers.get('origin'):
        expected = os.environ.get('RELAYDESK_ORIGIN') or str(request.base_url).rstrip('/')
        if request.headers['origin'] != expected:
            return JSONResponse({'detail': 'Origin not allowed'}, status_code=403)
    return await call_next(request)


class Event(BaseModel):
    payload: dict
    destinations: list[str] = Field(default_factory=lambda: ['warehouse'], min_length=1, max_length=2)

    @field_validator('payload')
    @classmethod
    def validate_json(cls, value):
        try:
            json.dumps(value, allow_nan=False, ensure_ascii=False).encode('utf-8')
        except (ValueError, UnicodeError, RecursionError) as error:
            raise ValueError('Payload must contain finite, valid UTF-8 JSON') from error
        return value


@app.get('/healthz', include_in_schema=False)
def health():
    try:
        with connect() as db:
            db.execute('SELECT 1')
    except psycopg.Error as error:
        raise HTTPException(503, 'Database unavailable') from error
    return {'status': 'ok'}


@app.post('/deliveries', status_code=202)
def enqueue(event: Event, idempotency_key: str | None = Header(default=None, min_length=1, max_length=128)):
    targets = sorted(set(event.destinations))
    if any(target not in destinations() for target in targets):
        raise HTTPException(422, 'Unknown destination')
    event_id = uuid4()
    is_new = True
    body = {'payload': event.payload, 'destinations': targets}
    with connect() as db:
        if idempotency_key is not None:
            inserted = db.execute('''INSERT INTO intake (key, body, event_id) VALUES (%s, %s, %s)
                ON CONFLICT DO NOTHING RETURNING event_id''',
                                  (idempotency_key, Jsonb(body), event_id)).fetchone()
            if inserted is None:
                is_new = False
                saved = db.execute('SELECT event_id, body = %s AS matches FROM intake WHERE key = %s',
                                   (Jsonb(body), idempotency_key)).fetchone()
                if not saved['matches']:
                    raise HTTPException(409, 'Idempotency key already used for different data')
                event_id = saved['event_id']
        if is_new:
            for target in targets:
                db.execute('''INSERT INTO deliveries (id, event_id, payload, destination)
                    VALUES (%s, %s, %s, %s)''', (uuid4(), event_id, Jsonb(event.payload), target))
        rows = db.execute('''SELECT id, destination, status FROM deliveries
            WHERE event_id = %s ORDER BY destination''', (event_id,)).fetchall()
    return {'id': rows[0]['id'], 'status': rows[0]['status'], 'event_id': event_id, 'deliveries': rows}


@app.get('/deliveries')
def deliveries(
    status: Literal['pending', 'delivered', 'failed'] | None = None,
    limit: int = Query(default=50, ge=1, le=100),
):
    query = '''SELECT id, event_id, destination, status, attempts, due, created
        FROM deliveries'''
    parameters = [limit]
    if status is not None:
        query += ' WHERE status = %s'
        parameters.insert(0, status)
    with connect() as db:
        return db.execute(query + ' ORDER BY created DESC, id DESC LIMIT %s', parameters).fetchall()


@app.get('/deliveries/{delivery_id}')
def delivery(delivery_id: UUID):
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        record = db.execute('SELECT * FROM deliveries WHERE id = %s', (delivery_id,)).fetchone()
        if record is None:
            raise HTTPException(404, 'Delivery not found')
        record['history'] = db.execute(
            'SELECT number, outcome, created FROM attempts WHERE delivery_id = %s ORDER BY number',
            (delivery_id,),
        ).fetchall()
    return record


@app.post('/deliveries/{delivery_id}/retry', status_code=202)
def retry(delivery_id: UUID):
    with connect() as db:
        row = db.execute('''UPDATE deliveries SET status = 'pending', cycle_attempts = 0, due = now()
            WHERE id = %s AND status = 'failed' RETURNING id''', (delivery_id,)).fetchone()
        if row is None:
            if not db.execute('SELECT 1 FROM deliveries WHERE id = %s', (delivery_id,)).fetchone():
                raise HTTPException(404, 'Delivery not found')
            raise HTTPException(409, 'Only failed deliveries can be retried')
    return {'id': delivery_id, 'status': 'pending'}


@app.get('/metrics')
def metrics():
    with connect() as db:
        db.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        counts = db.execute('SELECT status, count(*) AS total FROM deliveries GROUP BY status').fetchall()
        timing = db.execute('''SELECT count(*) AS attempts,
            count(*) FILTER (WHERE outcome LIKE 'HTTP 2%') AS succeeded FROM attempts''').fetchone()
        waiting = db.execute('''SELECT coalesce(extract(epoch FROM now() - min(due)), 0) AS seconds
            FROM deliveries WHERE status = 'pending' AND due <= now()''').fetchone()
    return {'deliveries': {row['status']: row['total'] for row in counts}, **timing,
            'oldest_ready_seconds': float(waiting['seconds'])}


@app.get('/', include_in_schema=False)
def dashboard():
    return FileResponse(Path(__file__).with_name('dashboard.html'))


@app.get('/configuration')
def configuration():
    return {'demo': os.environ.get('RELAYDESK_DEMO') == '1'}


class DemoMode(BaseModel):
    available: bool


@app.put('/demo/mode')
def demo_mode(mode: DemoMode):
    if os.environ.get('RELAYDESK_DEMO') != '1':
        raise HTTPException(404)
    body = b'{"available":true}' if mode.available else b'{"available":false}'
    request = HTTPRequest('http://receiver:8000/mode', data=body, method='PUT',
                          headers={'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=3):
            return mode
    except (URLError, OSError) as error:
        raise HTTPException(502, 'Demo receiver unavailable') from error

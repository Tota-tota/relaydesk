import os
from threading import Lock
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Response
from pydantic import BaseModel

app = FastAPI(title='RelayDesk demo receiver')
status = int(os.environ.get('RECEIVER_STATUS', '503'))
seen: set[UUID] = set()
lock = Lock()


class Mode(BaseModel):
    available: bool = False
    status: int | None = None


@app.put('/mode')
def set_mode(mode: Mode):
    global status
    if mode.status not in {None, 200, 400, 429, 503}:
        raise HTTPException(422, 'Unsupported demo status')
    with lock:
        status = mode.status if mode.status is not None else 200 if mode.available else 503
        return {'available': status == 200, 'status': status}


@app.post('/events')
def receive(x_relaydesk_event_id: UUID = Header()):
    with lock:
        if status != 200:
            return Response(status_code=status, headers={'Retry-After': '12'} if status == 429 else {})
        duplicate = x_relaydesk_event_id in seen
        seen.add(x_relaydesk_event_id)
        return {'accepted': True, 'duplicate': duplicate}

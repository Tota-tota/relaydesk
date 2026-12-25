from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title='RelayDesk demo receiver')
available = False


class Mode(BaseModel):
    available: bool


@app.put('/mode')
def set_mode(mode: Mode):
    global available
    available = mode.available
    return {'available': available}


@app.post('/events')
def receive():
    if not available:
        raise HTTPException(503, 'Simulated outage')
    return {'accepted': True}

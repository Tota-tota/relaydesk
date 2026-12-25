import os
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import psycopg
from fastapi import FastAPI, HTTPException
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel


def connect():
    return psycopg.connect(os.environ['DATABASE_URL'], row_factory=dict_row)


def initialize():
    with connect() as db:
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


@asynccontextmanager
async def lifespan(app):
    initialize()
    yield


app = FastAPI(title='RelayDesk', lifespan=lifespan)


class Event(BaseModel):
    payload: dict


@app.post('/deliveries', status_code=202)
def enqueue(event: Event):
    delivery_id = uuid4()
    with connect() as db:
        db.execute('INSERT INTO deliveries (id, payload) VALUES (%s, %s)',
                   (delivery_id, Jsonb(event.payload)))
    return {'id': delivery_id, 'status': 'pending'}


@app.get('/deliveries')
def deliveries():
    with connect() as db:
        return db.execute('SELECT * FROM deliveries ORDER BY created DESC LIMIT 50').fetchall()


@app.get('/deliveries/{delivery_id}')
def delivery(delivery_id: UUID):
    with connect() as db:
        record = db.execute('SELECT * FROM deliveries WHERE id = %s', (delivery_id,)).fetchone()
        if record is None:
            raise HTTPException(404, 'Delivery not found')
        record['history'] = db.execute(
            'SELECT number, outcome, created FROM attempts WHERE delivery_id = %s ORDER BY number',
            (delivery_id,),
        ).fetchall()
    return record

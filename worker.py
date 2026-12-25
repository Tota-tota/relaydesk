import json
import os
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from math import ceil
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from relaydesk import connect, destinations


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


opener = build_opener(NoRedirects())


def retry_after(value):
    if not value:
        return 0
    try:
        return min(86400, max(0, int(value)))
    except ValueError:
        try:
            seconds = (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()
            return min(86400, max(0, ceil(seconds)))
        except (TypeError, ValueError, OverflowError):
            return 0


def send(delivery):
    request = Request(destinations()[delivery['destination']], method='POST',
                      data=json.dumps(delivery['payload']).encode(), headers={
                          'Content-Type': 'application/json',
                          'X-RelayDesk-Event-ID': str(delivery['event_id']),
                      })
    try:
        with opener.open(request, timeout=3) as response:
            return 'delivered', f'HTTP {response.status}', 0
    except HTTPError as error:
        with error:
            retryable = error.code in {408, 429} or 500 <= error.code < 600
            return ('pending' if retryable else 'failed', f'HTTP {error.code}',
                    retry_after(error.headers.get('Retry-After')) if retryable else 0)
    except (URLError, OSError, HTTPException):
        return 'pending', 'Connection failed, timed out or returned invalid HTTP', 0


def process_one():
    with connect() as db:
        delivery = db.execute('''SELECT * FROM deliveries
            WHERE status = 'pending' AND due <= now()
            ORDER BY due, id LIMIT 1 FOR UPDATE SKIP LOCKED''').fetchone()
        if delivery is None:
            return False

        number = delivery['attempts'] + 1
        cycle = delivery['cycle_attempts'] + 1
        status, outcome, minimum_delay = send(delivery)
        if status == 'pending' and cycle >= 5:
            status = 'failed'
        delay = max(int(os.getenv('RETRY_BASE_SECONDS', '5')) * 2 ** (cycle - 1), minimum_delay)
        db.execute('INSERT INTO attempts (delivery_id, number, outcome) VALUES (%s, %s, %s)',
                   (delivery['id'], number, outcome))
        db.execute('''UPDATE deliveries SET status = %s, attempts = %s, cycle_attempts = %s,
            due = clock_timestamp() + %s * interval '1 second' WHERE id = %s''',
                   (status, number, cycle, delay, delivery['id']))
    print(json.dumps({'delivery_id': str(delivery['id']), 'event_id': str(delivery['event_id']),
                      'destination': delivery['destination'], 'attempt': number,
                      'status': status, 'outcome': outcome}), flush=True)
    return True


if __name__ == '__main__':
    while True:
        if not process_one():
            time.sleep(1)

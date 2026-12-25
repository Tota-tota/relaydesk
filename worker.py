import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from relaydesk import connect


def send(delivery):
    request = Request(os.environ['DESTINATION_URL'], method='POST',
                      data=json.dumps(delivery['payload']).encode(), headers={
                          'Content-Type': 'application/json',
                          'X-RelayDesk-Event-ID': str(delivery['id']),
                      })
    try:
        with urlopen(request, timeout=3) as response:
            return True, f'HTTP {response.status}'
    except HTTPError as error:
        error.close()
        return False, f'HTTP {error.code}'
    except (URLError, OSError):
        return False, 'Connection failed or timed out'


def process_one():
    with connect() as db:
        delivery = db.execute('''SELECT * FROM deliveries
            WHERE status = 'pending' AND due <= now()
            ORDER BY due, id LIMIT 1 FOR UPDATE SKIP LOCKED''').fetchone()
        if delivery is None:
            return False

        number = delivery['attempts'] + 1
        success, outcome = send(delivery)
        status = 'delivered' if success else 'failed' if number >= 5 else 'pending'
        delay = 5 * 2 ** (number - 1)
        db.execute('INSERT INTO attempts (delivery_id, number, outcome) VALUES (%s, %s, %s)',
                   (delivery['id'], number, outcome))
        db.execute('''UPDATE deliveries SET status = %s, attempts = %s,
            due = clock_timestamp() + %s * interval '1 second' WHERE id = %s''',
                   (status, number, delay, delivery['id']))
    return True


if __name__ == '__main__':
    while True:
        if not process_one():
            time.sleep(1)

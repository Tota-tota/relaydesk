import json
import sys
import time
from urllib.request import Request, urlopen


def request(url, method='GET', data=None, *, key=None):
    body = json.dumps(data).encode() if data is not None else None
    headers = {'Content-Type': 'application/json'}
    if key is not None:
        headers['Idempotency-Key'] = key
    with urlopen(Request(url, data=body, method=method,
                         headers=headers), timeout=5) as response:
        return json.load(response)


def wait_for(url, predicate):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        record = request(url)
        if predicate(record):
            return record
        time.sleep(0.5)
    raise AssertionError('Timed out waiting for delivery')


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else None
    mode_url = 'http://localhost:8001/mode'
    base_url = 'http://localhost:8000/deliveries'
    if action == 'recover':
        delivery_id = sys.argv[2]
    else:
        request(mode_url, 'PUT', {'available': False})
        delivery_id = request(base_url, 'POST', {'payload': {'order_id': 418}})['id']
        failed_once = wait_for(f'{base_url}/{delivery_id}', lambda row: bool(row['history']))
        assert failed_once['history'][0]['outcome'] == 'HTTP 503', failed_once
        print(f'First attempt: HTTP 503 ({delivery_id})', file=sys.stderr)
        if action == 'prepare':
            print(delivery_id)
            return

    request(mode_url, 'PUT', {'available': True})
    delivered = wait_for(f'{base_url}/{delivery_id}', lambda row: row['status'] == 'delivered')
    assert delivered['history'][0]['outcome'] == 'HTTP 503', delivered
    assert delivered['history'][-1]['outcome'] == 'HTTP 200', delivered
    print(f'Delivered after {delivered["attempts"]} attempts ({delivery_id})')


if __name__ == '__main__':
    main()

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from smoke import request, wait_for

API = 'http://localhost:8000'
DELIVERIES = f'{API}/deliveries'
MODE = 'http://localhost:8001/mode'


def expect_error(code, url, method, data=None, **options):
    try:
        request(url, method, data, **options)
    except HTTPError as error:
        with error:
            assert error.code == code, error.code
    else:
        raise AssertionError(f'Expected HTTP {code} from {url}')


def main():
    verify_intake_validation()
    request(MODE, 'PUT', {'status': 400})
    key = str(uuid4())
    event = {'payload': {'order_id': 418}, 'destinations': ['warehouse', 'crm']}
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: request(DELIVERIES, 'POST', event, key=key), range(4)))
    assert len({result['event_id'] for result in results}) == 1
    assert len({item['id'] for result in results for item in result['deliveries']}) == 2
    expect_error(409, DELIVERIES, 'POST', {'payload': {}}, key=key)
    expect_error(422, DELIVERIES, 'POST', {'payload': {}, 'destinations': ['unknown']})

    urls = {row['destination']: f"{DELIVERIES}/{row['id']}" for row in results[0]['deliveries']}
    warehouse = urls['warehouse']
    wait_for(urls['crm'], lambda row: row['status'] == 'delivered')
    failed = wait_for(warehouse, lambda row: row['status'] == 'failed')
    assert [item['outcome'] for item in failed['history']] == ['HTTP 400']
    failure_page = request(f'{DELIVERIES}?status=failed&limit=1')
    assert len(failure_page) == 1 and failure_page[0]['id'] == failed['id']
    expect_error(422, f'{DELIVERIES}?limit=101', 'GET')
    expect_error(422, f'{DELIVERIES}?status=unknown', 'GET')

    request(MODE, 'PUT', {'status': 429})
    request(f'{warehouse}/retry', 'POST')
    expect_error(409, f'{warehouse}/retry', 'POST')
    throttled = wait_for(warehouse, lambda row: len(row['history']) == 2)
    assert throttled['status'] == 'pending' and throttled['history'][-1]['outcome'] == 'HTTP 429'
    interval = datetime.fromisoformat(throttled['due']) - datetime.fromisoformat(throttled['history'][-1]['created'])
    assert interval.total_seconds() >= 12
    request(MODE, 'PUT', {'available': True})
    delivered = wait_for(warehouse, lambda row: row['status'] == 'delivered')
    assert [item['outcome'] for item in delivered['history']] == ['HTTP 400', 'HTTP 429', 'HTTP 200']
    assert request(f'{API}/metrics')['succeeded'] >= 2

    request(MODE, 'PUT', {'status': 503})
    exhausted_id = request(DELIVERIES, 'POST', {'payload': {'order_id': 419}})['id']
    exhausted_url = f'{DELIVERIES}/{exhausted_id}'
    exhausted = wait_for(exhausted_url, lambda row: row['status'] == 'failed')
    assert exhausted['attempts'] == 5 and len(exhausted['history']) == 5
    request(MODE, 'PUT', {'available': True})
    request(f'{exhausted_url}/retry', 'POST')
    recovered = wait_for(exhausted_url, lambda row: row['status'] == 'delivered')
    assert recovered['attempts'] == 6 and recovered['history'][-1]['number'] == 6
    print('Verified concurrent intake, independent destinations, retry conflict, Retry-After and preserved history.')


def verify_intake_validation():
    key = str(uuid4())
    saved = request(DELIVERIES, 'POST', {'payload': {'value': True}, 'destinations': ['crm']}, key=key)
    expect_error(409, DELIVERIES, 'POST', {'payload': {'value': 1}, 'destinations': ['crm']}, key=key)
    for data, expected in (
        (b'{"payload":{"value":NaN}}', 422),
        (b'{"payload":{"value":"\\u0000"}}', 422),
        (iter([b'x' * 131072] * 3), 413),
    ):
        incoming = Request(DELIVERIES, data=data, method='POST', headers={'Content-Type': 'application/json'})
        try:
            with urlopen(incoming, timeout=5):
                raise AssertionError(f'Expected HTTP {expected}')
        except HTTPError as error:
            with error:
                assert error.code == expected, error.code
    recent = request(DELIVERIES)
    assert any(item['id'] == saved['id'] for item in recent)
    assert all('payload' not in item for item in recent)
    assert request(f"{DELIVERIES}/{saved['id']}")['payload'] == {'value': True}


if __name__ == '__main__':
    main()

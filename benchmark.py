import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor

from smoke import request, wait_for


def benchmark(count):
    base = 'http://localhost:8000/deliveries'
    start = time.perf_counter()

    def submit(index):
        response = request(base, 'POST', {'payload': {'index': index}, 'destinations': ['crm']})
        return f"{base}/{response['id']}"

    with ThreadPoolExecutor(max_workers=8) as pool:
        urls = list(pool.map(submit, range(count)))
        results = list(pool.map(lambda url: wait_for(url, lambda row: row['status'] == 'delivered'), urls))
    assert all(row['attempts'] == 1 for row in results)
    elapsed = time.perf_counter() - start
    return {'deliveries': count, 'elapsed_seconds': round(elapsed, 3),
            'deliveries_per_second': round(count / elapsed, 2)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--count', type=int, default=80, choices=range(1, 501), metavar='1..500')
    print(json.dumps(benchmark(parser.parse_args().count), indent=2))

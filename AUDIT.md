# RelayDesk engineering audit

Reviewed the intake API, database transitions, worker, Compose environment, browser console and integration workflow against the local-demo scope.

| Finding | Impact | Change |
|---|---|---|
| Python equality treated JSON booleans and numbers as equal. | Reusing an idempotency key for `true` versus `1` could replay the wrong event. | Compare normalized request bodies using PostgreSQL JSONB equality. Test a conflicting boolean and number. |
| Intake had no request size limit. | Large bodies reached JSON parsing and persistence. | Reject bodies over 256 KiB, including streamed requests. Return `422` for non-finite numbers and JSONB-incompatible characters. |
| The delivery row and its history used separate database snapshots. | A worker commit between reads could show a newer attempt beside an older status. | Read each detail response and metrics response from one repeatable-read transaction. |
| Recent deliveries included full event payloads. | Polling downloaded data the console did not use. | Project only summary fields and index descending creation order. Payloads remain on the detail endpoint. |
| Unexpected receiver HTTP protocol errors could stop the worker. | A malformed response could keep a due event at the front of the queue. | Classify HTTP protocol errors as retryable transport failures. |
| Schema initialization and container builds had avoidable exposure. | Concurrent startup could contend on DDL, and the Docker context included unrelated workspace files. | Serialize initialization with a transaction-scoped advisory lock, allowlist the build context and run the app image without root privileges. |
| The previous FastAPI pin selected Starlette 0.46.2, which has published advisories. | Dependency maintenance was overdue even for the local demo. | Upgrade FastAPI and pin Starlette 1.11.2. Upgrade Uvicorn and Psycopg and rerun the full integration suite. See [old version advisories](https://pypi.org/pypi/starlette/0.46.2/json) and [installed version metadata](https://pypi.org/pypi/starlette/1.11.2/json). |

## Operational boundaries

- Delivery is at least once in the retry window. A receiver can process an event before the worker commits the successful attempt. Receivers that apply business side effects need durable, transactional deduplication.
- A worker holds a database row lock while calling a destination. This keeps the demo implementation inspectable. For many slow destinations, move to expiring claims with ownership tokens and bound outbound request duration at the network layer. A socket timeout alone is not a wall-clock deadline.
- The prototype uses a shared operator credential, fixed operator-selected destinations, and no automatic retention. Public multi-tenant use would require scoped credentials and authorization, destination and egress policies, payload retention, and storage safeguards. The Compose defaults are loopback-only for local use.
- Metric queries scan accumulated history. The benchmark describes one small Compose run. Sustained production traffic would need retention and incremental or external metrics.

# Performance benchmarks

[IntegrateIQ](../README.md) · [All guides](../README.md#documentation)

These results measure a two-tenant local workload with the PostgreSQL queue, partner simulators and AI disabled. [Download the observations](../benchmarks/local.json) or [explore them in the dashboard](https://tosynthegeek.github.io/integrateiq/benchmarks.html).

On 19 December 2026, four workers served 2.23 orders/s in the 20-order batch,
compared with 1.03 for one worker. The larger burst kept throughput near
2.26 orders/s but took 41.5 s to complete at p95. The API acknowledged those
requests in 219 ms at p95. Queue wait grew as orders competed for worker time.
For capacity planning, measure completion and queue age alongside webhook latency.

## Reproduce

Use the prerequisites in the [release guide](development.md#local-release-check).
Start fresh simulator processes after changing their mounted Python sources.
Run from the repository root, one command at a time, with no other load tests.

```sh
sh scripts/benchmark.sh 20 1 4 20
sh scripts/benchmark.sh 20 4 4 20
sh scripts/benchmark.sh 100 4 4 20
```

Arguments are unique events (2–10,000), concurrent worker loops (1–8),
concurrent producers (1–64) and the percentage of orders selected for one
HTTP 429 (0–100). The default is the first row. For larger trials, start
with `sh scripts/benchmark.sh 1000 4 8 10`. Allow time for four dispatches
and three partner writes per order plus verification. Results go to
`.local/benchmark-<events>-<workers>-<concurrency>-<percent>.json`.
Repeated runs with the same settings overwrite the local report.

## Observed results

[Recorded results](../benchmarks/local.json) from one run per configuration. Percentiles
use nearest rank and are in milliseconds. The 20-event p99 is the maximum.

| Orders | Workers | Batch seconds | Orders/s | Acknowledgment p50 / p95 / p99 | Completion p50 / p95 / p99 |
| ---: | ---: | ---: | ---: | --- | --- |
| 20 | 1 | 19.47 | 1.027 | 97 / 276 / 279 | 16,202 / 18,972 / 19,085 |
| 20 | 4 | 8.99 | 2.225 | 109 / 278 / 282 | 7,181 / 8,698 / 8,924 |
| 100 | 4 | 44.19 | 2.263 | 128 / 219 / 293 | 34,976 / 41,509 / 41,709 |

| Orders / workers | Queue to attempt p95 | Retry recovery p95 | North / South completion p95 | Peak process MiB | Verified writes | Extra writes |
| --- | ---: | ---: | --- | ---: | ---: | ---: |
| 20 / 1 | 4,500 | 6,131 | 19,085 / 18,972 | 192.1 | 60 | 0 |
| 20 / 4 | 1,996 | 3,772 | 8,698 / 8,924 | 192.3 | 60 | 0 |
| 100 / 4 | 9,346 | 11,418 | 41,195 / 41,520 | 198.8 | 300 | 0 |

## Measurement boundaries

- Host was an Intel Core i7-9750H at 2.60 GHz with 12 logical CPUs, 16 GiB
  RAM and macOS 26.6.2 on x86-64. Docker reported 12 CPUs and 11.68 GiB.
  Python 3.14.5 used the locked dependencies. PostgreSQL 18 hosted the
  disposable platform database and local queue. AI was disabled.
- FastAPI, HTTPX ASGI transport, the producers and worker loops shared one
  Python process. REST, SOAP, external PostgreSQL and SFTP ran in separate
  local containers. The measurements exclude public ingress and Azure.
  Peak RSS covers the Python process up to completion, including test setup.
  Container memory and post-run verification are excluded.
- Each run publishes the four-step order workflow separately for North and
  South. Orders alternate between tenants. South payment requests have 100 ms
  of extra delay. Seed 42 selects the throttled orders, with one HTTP 429 on
  the first read. The 20-order runs had two retries per tenant. In the larger
  run North had seven and South had thirteen. Both tenants completed all work.
  The sample is too small to guarantee fairness or set service objectives.
- Producers sign the event bytes and post a duplicate for every fifth order.
  Each duplicate must return the original execution ID. There were four,
  four and twenty duplicates respectively. Acknowledgment measures the first
  POST through HTTP 202. Completion starts at that same POST and ends when
  the harness observes terminal success in SQL. Polling every 50 ms plus
  database and event-loop delays adds measurement overhead.
- Queue time runs from dispatch due time to durable attempt start. It includes
  publication, consumption and preparation. Retry recovery runs from the 429
  attempt finishing to the successful payment read finishing, including the
  configured backoff. Throughput uses unique orders divided by wall time from
  starting producers until all completions are observed.
- After timing, the harness checks execution count, confirmed business effects,
  write attempts, ERP create and lookup counts, accounting rows and downloaded
  shipments with matching references. Extra writes count additional recorded
  write attempts beyond three per order. The benchmark fails on a missing
  effect, a repeated create, an unexpected retry or a mismatched reference.
  CI runs `sh scripts/benchmark.sh 4 2 2 50` and checks that neither tenant
  can download the other tenant's shipment. The harness leaves synthetic
  partner data for the [scoped reset](development.md#reset-synthetic-orders).

These results are a local baseline. Repeat each configuration on the target
deployment before raising concurrency. Watch partner throttling, database pool
waits and per-tenant completion times as worker count changes.

# Order benchmark

[Results and methodology](../docs/benchmarks.md) · [Raw measurements](local.json) · [Interactive comparison](https://tosynthegeek.github.io/integrateiq/benchmarks.html)

In a local burst of 100 synthetic orders, four worker loops confirmed 300
writes with no extra write attempts. The run included 20 duplicate webhook
deliveries and 20 throttled payment reads. Acknowledgment p95 was 219 ms
and completion p95 was 41.5 seconds.

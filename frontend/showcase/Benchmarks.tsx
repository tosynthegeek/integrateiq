import { ExternalLink } from "lucide-react";
import { useState } from "react";
import results from "../../benchmarks/local.json";
import { files, mount } from "./Site";
import "./benchmarks.css";

const peak = Math.max(...results.map((row) => row.orders_per_second));
const seconds = (ms: number) => `${(ms / 1000).toFixed(2)} s`;

function Benchmarks() {
  const [selected, select] = useState(results.length - 1);
  const run = results[selected];
  return (
    <section id="benchmarks" aria-labelledby="results-title">
      <div className="intro">
        <h1 id="results-title">Performance benchmarks</h1>
        <p>
          We tested small batches of 20 and 100 orders locally.{" "}
          <strong>One run per configuration.</strong> Each test used two tenants, four producers and
          simulated partners with AI disabled.
        </p>
      </div>
      <p className="instruction">
        Select a run to inspect retries and writes. Ack measures time to acceptance. Completion
        includes queue time and retries. At p95, 95% of orders finished within the listed time.
      </p>
      <div className="card comparison">
        <div className="measurement headings">
          <span>Orders</span>
          <span>Workers</span>
          <span>Orders/s</span>
          <span>Ack p95</span>
          <span>Completion p95</span>
        </div>
        {results.map((r, i) => (
          <button
            className="measurement"
            key={`${r.events}-${r.workers}`}
            type="button"
            aria-pressed={i === selected}
            onClick={() => select(i)}
            aria-label={`${r.events} orders, ${r.workers} worker${r.workers === 1 ? "" : "s"}, ${r.orders_per_second} orders per second, p95 acknowledgment ${Math.round(r.ack_ms.p95)} ms, p95 completion ${seconds(r.completion_ms.p95)}`}
          >
            <span>{r.events}</span>
            <span>{r.workers}</span>
            <strong>
              <svg width="100%" height="10" aria-hidden="true">
                <rect
                  width={`${(100 * r.orders_per_second) / peak}%`}
                  height="10"
                  rx="5"
                  fill="currentColor"
                />
              </svg>
              <span>{r.orders_per_second.toFixed(3)}</span>
            </strong>
            <span>{Math.round(r.ack_ms.p95)} ms</span>
            <span>{seconds(r.completion_ms.p95)}</span>
          </button>
        ))}
        <dl aria-live="polite">
          <div>
            <dt>Duplicate posts</dt>
            <dd>{run.duplicate_posts}</dd>
          </div>
          <div>
            <dt>Retries</dt>
            <dd>{run.retries}</dd>
          </div>
          <div>
            <dt>Queue wait p95</dt>
            <dd>{seconds(run.queue_to_attempt_ms.p95)}</dd>
          </div>
          <div>
            <dt>Retry recovery p95</dt>
            <dd>{seconds(run.retry_recovery_ms.p95)}</dd>
          </div>
          <div>
            <dt>Verified writes</dt>
            <dd>{run.verified_effects}</dd>
          </div>
          <div>
            <dt>Extra writes</dt>
            <dd>{run.extra_writes}</dd>
          </div>
        </dl>
      </div>
      <div className="references">
        <a href={`${files}/docs/benchmarks.md`}>
          How we measured <ExternalLink size={14} />
        </a>
        <a href={`${files}/benchmarks/local.json`}>
          Raw JSON <ExternalLink size={14} />
        </a>
      </div>
    </section>
  );
}

mount("benchmarks", <Benchmarks />);

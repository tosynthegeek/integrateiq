import { ExternalLink } from "lucide-react";
import { useState } from "react";
import results from "../../benchmarks/local.json";
import diagnosis from "../../docs/screenshots/diagnosis.png";
import overview from "../../docs/screenshots/overview.png";
import partial from "../../docs/screenshots/partial.png";
import recovery from "../../docs/screenshots/recovery.png";
import workflow from "../../docs/screenshots/workflow.png";
import "./portfolio.css";

export const repository = "https://github.com/tosynthegeek/integrateiq";
const files = `${repository}/blob/main`;
const views = [
  ["Overview", overview, "Track six orders, queue health and two open incidents at North Store."],
  ["Workflow", workflow, "Preview the REST, SOAP, PostgreSQL and SFTP steps in a dry run."],
  [
    "Partial failure",
    partial,
    "Check the three completed steps before resuming a failed shipment.",
  ],
  [
    "AI diagnosis",
    diagnosis,
    "Review four cited sources for an ERP failure. This example uses an offline fixture.",
  ],
  [
    "Approved recovery",
    recovery,
    "Compare the two shipment attempts after an administrator approved the recovery.",
  ],
];

export function Gallery() {
  const [selected, select] = useState(0);
  const [title, image, caption] = views[selected];
  return (
    <section id="dashboard" className="portfolio" aria-labelledby="gallery-title">
      <h2 id="gallery-title">Inside the operations dashboard</h2>
      <p>Five screenshots from the running application with synthetic orders.</p>
      <nav aria-label="Dashboard screenshots">
        {views.map(([name], i) => (
          <button key={name} type="button" aria-pressed={i === selected} onClick={() => select(i)}>
            {name}
          </button>
        ))}
      </nav>
      <figure className="card">
        <figcaption aria-live="polite">
          {caption}
          <a href={image} target="_blank" rel="noreferrer">
            Full size <ExternalLink size={14} />
          </a>
        </figcaption>
        <div className="viewport" key={image}>
          <img src={image} alt={`${title} dashboard screenshot. ${caption}`} loading="lazy" />
        </div>
      </figure>
    </section>
  );
}

const peak = Math.max(...results.map((row) => row.orders_per_second));
const seconds = (ms: number) => `${(ms / 1000).toFixed(2)} s`;

export function Benchmarks() {
  const [selected, select] = useState(results.length - 1);
  const run = results[selected];
  return (
    <section id="benchmarks" className="portfolio" aria-labelledby="results-title">
      <h2 id="results-title">Performance benchmarks</h2>
      <p>
        One local run per configuration with two tenants, four producers, simulated partners and AI
        disabled. Select a run to inspect its retries and writes.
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

const guides = [
  ["architecture", "Architecture"],
  ["workflow-engine", "Workflow engine"],
  ["connectors", "Connectors"],
  ["reliability", "Reliability and recovery"],
  ["ai-diagnostics", "AI diagnostics"],
  ["security", "Security and access"],
  ["api-reference", "API reference"],
  ["azure-deployment", "Azure deployment"],
  ["benchmarks", "Benchmarks"],
  ["development", "Local development"],
];

export function Guides() {
  return (
    <section className="portfolio" id="docs" aria-labelledby="guides-title">
      <h2 id="guides-title">Documentation</h2>
      <div className="guides">
        {guides.map(([file, name]) => (
          <a className="card" href={`${files}/docs/${file}.md`} key={file}>
            {name} <ExternalLink size={14} />
          </a>
        ))}
      </div>
      <div className="references">
        <a href="#demo">Back to the demo</a>
        <a href={repository}>
          View source on GitHub <ExternalLink size={14} />
        </a>
      </div>
    </section>
  );
}

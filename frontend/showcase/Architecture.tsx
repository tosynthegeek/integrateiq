import {
  ArrowRight,
  ArrowUpRight,
  Database,
  ListOrdered,
  Network,
  Server,
  Settings2,
  Webhook,
} from "lucide-react";
import { useState } from "react";
import { guideUrl, mount } from "./Site";
import "./architecture.css";

function Architecture() {
  const [azure, setAzure] = useState(false);
  const components = [
    [
      Webhook,
      "Trigger",
      "Signed webhook",
      "The store sends an order.completed event. A repeated delivery with the same event ID returns the original execution.",
    ],
    [
      Server,
      "FastAPI",
      azure ? "Container Apps" : "Local API",
      "The API checks the signature and saves the execution and dispatch request in one transaction before acknowledging the webhook.",
    ],
    [
      Database,
      "PostgreSQL",
      azure ? "Flexible Server" : "Local database",
      "The database keeps the workflow version, step attempts and transactional outbox. If the queue is unavailable, the publisher can retry dispatch.",
    ],
    [
      ListOrdered,
      "Queue",
      azure ? "Azure Service Bus" : "PostgreSQL",
      "The publisher forwards due outbox jobs to the queue. Delivery can repeat, so the worker checks the execution state before running a step.",
    ],
    [
      Settings2,
      "Worker",
      azure ? "Container Apps" : "Local process",
      "The worker runs the published steps in order and saves each result. If a write times out, the worker checks the destination before deciding whether to retry.",
    ],
    [
      Network,
      "Partners",
      "API, SQL, SFTP",
      "Connectors verify payment over REST, create a SOAP purchase order, record a PostgreSQL ledger entry and upload a shipment file over SFTP.",
    ],
  ] as const;
  const [selected, select] = useState(2);
  const [, name, , detail] = components[selected];
  return (
    <>
      <div className="intro">
        <h1>System architecture</h1>
        <p>Select a component to trace an order from webhook to shipment.</p>
      </div>
      <fieldset className="environments" aria-label="Deployment">
        <button type="button" aria-pressed={!azure} onClick={() => setAzure(false)}>
          Local
        </button>
        <button type="button" aria-pressed={azure} onClick={() => setAzure(true)}>
          Azure
        </button>
      </fieldset>
      <figure className="diagram card">
        <div className="route">
          {components.map(([Icon, title, context], index) => (
            <button
              key={title}
              type="button"
              aria-pressed={selected === index}
              onClick={() => select(index)}
            >
              <Icon size={24} strokeWidth={1.65} />
              <strong>{title}</strong>
              <small>{context}</small>
              {index < components.length - 1 && <ArrowRight className="edge" size={19} />}
            </button>
          ))}
          <div className="feedback">
            <span>Step results and checkpoints</span>
          </div>
        </div>
        <figcaption aria-live="polite">
          <strong>{name}</strong>
          <p>{detail}</p>
        </figcaption>
      </figure>
      <div className="support">
        <div>
          <h3>Incident diagnosis</h3>
          <p>
            A separate worker retrieves execution evidence and approved documents. The AI proposes a
            cause. IntegrateIQ checks the citations before showing them to an operator.
          </p>
        </div>
        <div>
          <h3>Reconciliation and repair</h3>
          <p>
            Reconciliation workers compare source records with destination files and reports. An
            admin reviews proposed changes before authorizing a repair.
          </p>
        </div>
      </div>
      <div className="references">
        <a href={guideUrl("architecture")}>
          Design tradeoffs <ArrowUpRight size={15} />
        </a>
        <a href="./benchmarks.html">
          Benchmark results <ArrowRight size={15} />
        </a>
      </div>
    </>
  );
}

mount("architecture", <Architecture />);

import { ChevronRight } from "lucide-react";
import { useState } from "react";
import guide from "../../examples/contract-guide.json";
import type { Timeline } from "../src/api";
import { label } from "../src/format";
import { Status, TimelinePanel } from "../src/Timeline";
import { mount } from "./Site";
import "./demo.css";
import snapshots from "./runs.json";

type Scenario = keyof typeof snapshots;
const runs = snapshots as Record<Scenario, Timeline>;
const stages = [
  {
    name: "Verify payment",
    protocol: "REST",
    detail:
      "Check that the existing payment is marked paid and matches the order amount and currency.",
  },
  {
    name: "Create order",
    protocol: "SOAP",
    detail:
      "Map the order to the ERP contract and request one purchase order using a stable order ID.",
  },
  {
    name: "Record payment",
    protocol: "PostgreSQL",
    detail:
      "Record the amount and ERP reference in the accounting ledger under the original order ID.",
  },
  {
    name: "Send shipment",
    protocol: "SFTP",
    detail:
      "Publish a shipment CSV with both references, then verify the delivered file against its digest.",
  },
];

const scenarios = [
  ["fulfilled", "Successful order"],
  ["schema", "ERP schema change"],
  ["denied", "Shipment recovery"],
] as const;

function Review({
  scenario,
  switchTo,
}: {
  scenario: Scenario;
  switchTo: (value: Scenario) => void;
}) {
  if (scenario === "schema")
    return (
      <section className="review-card" aria-label="Sample AI diagnosis">
        <h2>AI diagnosis</h2>
        <h3>ERP contract mismatch</h3>
        <p>
          The ERP rejected the order because its new schema requires <code>CostCenter</code>. The
          published mapping omits that field. Accounting and shipping never started.
        </p>
        <details>
          <summary>Inspect two sources</summary>
          <p>
            <b>ERP attempt 1</b> · HTTP 500 · <code>{runs.schema.failure_code}</code>
          </p>
          <p>
            <b>{guide.title}</b> · {guide.content}
          </p>
        </details>
        <p className="decision">
          Before replaying the order, confirm what CostCenter means with the ERP owner and test the
          updated mapping.
        </p>
      </section>
    );
  const resumed = scenario === "resumed";
  return (
    <section className="review-card" aria-label="Recovery review">
      <h2>{scenario === "fulfilled" ? "Delivery checks" : "Recovery review"}</h2>
      {scenario === "fulfilled" ? (
        <>
          <h3>One order, three confirmed writes</h3>
          <p>
            The store sent the event twice. Both requests returned the same execution ID. The worker
            created one purchase order, one ledger entry and one shipment file.
          </p>
          <button type="button" onClick={() => switchTo("schema")}>
            Inspect the ERP failure
          </button>
        </>
      ) : (
        <>
          <h3>{resumed ? "Only the shipment ran again" : "Shipping access denied"}</h3>
          <p>
            {resumed
              ? "The second upload succeeded after an admin approved it. The worker kept the original purchase order and ledger entry."
              : "The SFTP server denied access before the worker wrote the file. The purchase order and ledger entry already exist. An admin can approve another upload."}
          </p>
          <button
            className="primary"
            type="button"
            onClick={() => switchTo(resumed ? "denied" : "resumed")}
          >
            {resumed ? "View original failure" : "See approved recovery"}
          </button>
        </>
      )}
    </section>
  );
}

function Demo() {
  const initial =
    new URLSearchParams(location.search).get("case") === "shipment" ? "denied" : "schema";
  const [scenario, setScenario] = useState<Scenario>(initial);
  const [selected, select] = useState(runs[initial].steps.length - 1);
  const run = runs[scenario];
  const step = run.steps[selected];
  const stage = stages[selected];
  function switchTo(next: Scenario) {
    setScenario(next);
    select(runs[next].steps.length - 1);
  }
  return (
    <>
      <div className="intro">
        <h1>Order fulfillment demo</h1>
        <p>Follow an order from payment to shipping. Select a step to inspect its attempts.</p>
        <small>Read-only recording with synthetic orders and an offline AI diagnosis.</small>
      </div>
      <nav className="scenarios" aria-label="Order scenarios">
        {scenarios.map(([key, name]) => (
          <button
            type="button"
            key={key}
            aria-pressed={scenario === key || (key === "denied" && scenario === "resumed")}
            onClick={() => switchTo(key)}
          >
            {name}
          </button>
        ))}
      </nav>
      <section className="flow" aria-label="Order workflow">
        <div className="line">
          <h2>Signed order webhook</h2>
          <code>order.completed</code>
        </div>
        <div className="stages">
          {stages.map(({ name, protocol }, i) => {
            const status = run.steps[i]?.status;
            return (
              <button
                type="button"
                key={name}
                aria-pressed={selected === i}
                onClick={() => select(i)}
              >
                <strong>
                  {i + 1}. {name}
                </strong>
                <span className={status === "failed" ? "error" : undefined}>
                  {protocol} · {status ? label(status) : "Not started"}
                </span>
                {i < stages.length - 1 && <ChevronRight className="arrow" size={17} />}
              </button>
            );
          })}
        </div>
      </section>
      <div className="panels" aria-live="polite">
        <section className="inspection" aria-label="Step details">
          <div className="line">
            <h2>{stage.name}</h2>
            {step ? <Status value={step.status} /> : <small>Not started</small>}
          </div>
          <p>{stage.detail}</p>
          {!step && (
            <p className="decision">The ERP rejected the order. No request reached this step.</p>
          )}
          {step?.attempts.map((a) => (
            <div className="attempt" key={a.number}>
              <div className="line">
                <b>
                  Attempt {a.number} · {label(a.kind)}
                </b>
                <span>
                  {a.http_status && `HTTP ${a.http_status} · `}
                  {Date.parse(a.finished_at || a.started_at) - Date.parse(a.started_at)} ms
                </span>
              </div>
              {a.error_code && (
                <p className="failure">
                  {a.error_code === "soap_contract_mismatch"
                    ? "SOAP contract mismatch"
                    : label(a.error_code)}
                </p>
              )}
              {a.external_reference && (
                <p>
                  External reference <code>{a.external_reference}</code>
                </p>
              )}
              <small>Trace ID</small>
              <code>{a.trace_id}</code>
            </div>
          ))}
        </section>
        <Review scenario={scenario} switchTo={switchTo} />
      </div>
      <details className="card history" key={scenario}>
        <summary>View full execution timeline</summary>
        <TimelinePanel name="Order fulfillment" data={run} />
      </details>
    </>
  );
}

mount("demo", <Demo />);

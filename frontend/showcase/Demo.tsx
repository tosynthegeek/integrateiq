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
      "IntegrateIQ checks that the customer paid the correct amount in the expected currency. This step never charges the customer.",
  },
  {
    name: "Create order",
    protocol: "SOAP",
    detail:
      "IntegrateIQ converts the order into the format the ERP expects and requests a purchase order using the store’s order ID.",
  },
  {
    name: "Record payment",
    protocol: "PostgreSQL",
    detail:
      "IntegrateIQ records the payment in the accounting ledger and links it to the purchase order.",
  },
  {
    name: "Send shipment",
    protocol: "SFTP",
    detail:
      "IntegrateIQ uploads a CSV file to the shipping partner and checks that the delivered file matches the original.",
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
        <h3>The order is missing a required field</h3>
        <p>
          The ERP now requires a <code>CostCenter</code> value. The workflow still sends the old
          format, so the ERP rejected the order. IntegrateIQ stopped before recording the payment or
          sending the shipment file.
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
          Retrying the same request would fail again. Confirm which value the ERP expects, update
          the field mapping and test it before replaying the order.
        </p>
      </section>
    );
  const resumed = scenario === "resumed";
  return (
    <section className="review-card" aria-label="Recovery review">
      <h2>{scenario === "fulfilled" ? "Delivery checks" : "Recovery review"}</h2>
      {scenario === "fulfilled" ? (
        <>
          <h3>Two notifications, one order</h3>
          <p>
            The store sent the same order twice. IntegrateIQ recognized the duplicate and returned
            the original run ID. The result was one purchase order, one ledger entry and one
            shipment file.
          </p>
          <button type="button" onClick={() => switchTo("schema")}>
            Inspect the ERP failure
          </button>
        </>
      ) : (
        <>
          <h3>
            {resumed ? "The second upload succeeded" : "The shipping partner denied the upload"}
          </h3>
          <p>
            {resumed
              ? "After an admin approved the retry, IntegrateIQ sent the file. Open the timeline to compare the two upload attempts with the single purchase order and ledger entry."
              : "The purchase order and ledger entry already exist. The shipping server denied access before it received the file, so an admin can approve a retry of the upload alone."}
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
        <p>
          This demo shows how IntegrateIQ coordinates four systems after a customer checks out. It
          verifies the payment, creates a purchase order in the store’s purchasing system (ERP),
          records the payment in the ledger and sends shipping details to the carrier.
        </p>
        <p>
          Choose a scenario and select a step to see what happened.{" "}
          <strong>ERP schema change</strong> shows how AI explains a rejected order.{" "}
          <strong>Shipment recovery</strong> shows how to retry a failed upload without creating a
          second order.
        </p>
        <small>
          Read-only recording with sample orders and an offline AI diagnosis. No live orders are
          sent.
        </small>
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

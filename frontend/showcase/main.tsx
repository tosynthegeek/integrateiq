import "@fontsource-variable/inter";
import "../src/style.css";
import "./style.css";
import {
  ArrowRight,
  BookOpen,
  Check,
  ChevronRight,
  CircleAlert,
  CreditCard,
  Database,
  ExternalLink,
  FileText,
  GitFork,
  History,
  ShieldCheck,
  Sparkles,
  Truck,
} from "lucide-react";
import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import guide from "../../examples/contract-guide.json";
import type { Timeline } from "../src/api";
import { label } from "../src/format";
import { Status, TimelinePanel } from "../src/Timeline";
import { Benchmarks, Gallery, Guides, repository } from "./Portfolio";
import snapshots from "./runs.json";

type Scenario = keyof typeof snapshots;
const runs = snapshots as Record<Scenario, Timeline>;
const stages = [
  {
    name: "Verify payment",
    protocol: "REST",
    icon: CreditCard,
    detail:
      "Check that the existing payment is marked paid and matches the order amount and currency.",
  },
  {
    name: "Create order",
    protocol: "SOAP",
    icon: FileText,
    detail:
      "Map the order to the ERP contract and request one purchase order using a stable order ID.",
  },
  {
    name: "Record payment",
    protocol: "PostgreSQL",
    icon: Database,
    detail:
      "Record the amount and ERP reference in the accounting ledger under the original order ID.",
  },
  {
    name: "Send shipment",
    protocol: "SFTP",
    icon: Truck,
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
      <section className="card review-card" aria-label="Sample AI diagnosis">
        <h2>
          <Sparkles size={18} /> AI diagnosis <small>Offline example</small>
        </h2>
        <h3>ERP contract mismatch</h3>
        <p>
          The ERP now requires <code>CostCenter</code>. The published contract cannot send it.
          Payment was verified, but the ERP rejected the order before any downstream writes.
        </p>
        <details>
          <summary>
            <BookOpen size={15} /> Inspect two sources
          </summary>
          <p>
            <b>ERP attempt 1</b> · HTTP 500 · <code>{runs.schema.failure_code}</code>
          </p>
          <p>
            <b>{guide.title}</b> · {guide.content}
          </p>
        </details>
        <p className="decision">
          Recovery blocked. Confirm the field with the ERP owner and test a compatible contract
          before replay.
        </p>
      </section>
    );
  const resumed = scenario === "resumed";
  return (
    <section className="card review-card" aria-label="Recovery review">
      <h2>
        <ShieldCheck size={19} /> {scenario === "fulfilled" ? "Delivery checks" : "Recovery review"}
      </h2>
      {scenario === "fulfilled" ? (
        <>
          <h3>One order, three confirmed writes</h3>
          <p>
            The store sent the same signed event twice. Both deliveries returned the same execution
            ID. The demo verified one ERP order, one ledger entry and one shipment file.
          </p>
          <button type="button" onClick={() => switchTo("schema")}>
            Explore a failed order <ArrowRight size={16} />
          </button>
        </>
      ) : (
        <>
          <h3>{resumed ? "Only the shipment ran again" : "Shipping access denied"}</h3>
          <p>
            {resumed
              ? "After admin approval the worker resumed the same execution. The second SFTP attempt succeeded. The ERP order and ledger entry each still have one attempt."
              : "The partner denied access before file publication. The order and ledger entry already exist. An admin can approve resuming just the shipment step."}
          </p>
          <button
            className="primary"
            type="button"
            onClick={() => switchTo(resumed ? "denied" : "resumed")}
          >
            {resumed ? "View original failure" : "See approved recovery"} <ArrowRight size={16} />
          </button>
        </>
      )}
    </section>
  );
}

function Showcase() {
  const [scenario, setScenario] = useState<Scenario>("schema");
  const [selected, select] = useState(1);
  useEffect(() => {
    document.getElementById(window.location.hash.slice(1))?.scrollIntoView();
  }, []);
  const run = runs[scenario];
  const step = run.steps[selected];
  const stage = stages[selected];
  function switchTo(next: Scenario) {
    setScenario(next);
    select(runs[next].steps.length - 1);
  }
  return (
    <>
      <header id="demo">
        <div className="shell bar">
          <div className="brand">
            <span>
              <GitFork size={22} />
            </span>
            IntegrateIQ
          </div>
          <div className="jump">
            <a href="#dashboard">Dashboard</a>
            <a href="#benchmarks">Benchmarks</a>
            <a href="#docs">Docs</a>
          </div>
          <a href={repository}>
            View on GitHub <ExternalLink size={15} />
          </a>
        </div>
      </header>
      <main className="shell">
        <div className="intro">
          <strong>AI-powered integration platform · Interactive demo</strong>
          <h1>From payment to shipment</h1>
          <p>
            Follow a North Store order across four systems. Inspect a failed step, check the AI
            diagnosis and see what runs again after approval.
          </p>
        </div>
        <nav aria-label="Order scenarios">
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
        <section className="card flow" aria-label="Order workflow">
          <div className="line">
            <h2>Signed order webhook</h2>
            <code>order.completed</code>
          </div>
          <div className="stages">
            {stages.map(({ name, protocol, icon: Icon }, i) => {
              const status = run.steps[i]?.status;
              return (
                <button
                  type="button"
                  key={name}
                  aria-pressed={selected === i}
                  onClick={() => select(i)}
                >
                  <span className="line">
                    <Icon size={22} />
                    {status === "failed" ? (
                      <CircleAlert className="error" size={18} />
                    ) : status ? (
                      <Check className="ok" size={18} />
                    ) : null}
                  </span>
                  <strong>{name}</strong>
                  <span>
                    {protocol} · {status ? label(status) : "Not started"}
                  </span>
                  {i < stages.length - 1 && <ChevronRight className="arrow" size={17} />}
                </button>
              );
            })}
          </div>
        </section>
        <div className="panels" aria-live="polite">
          <section className="card inspection" aria-label="Step details">
            <div className="line">
              <h2>
                <stage.icon size={18} /> {stage.name}
              </h2>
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
                {a.error_code && <p className="failure">{label(a.error_code)}</p>}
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
          <summary>
            <History size={18} /> View full execution timeline
          </summary>
          <TimelinePanel name="Order fulfillment" data={run} />
        </details>
        <Gallery />
        <Benchmarks />
        <Guides />
        <footer>
          Read-only demo · Recorded test runs with synthetic orders. No live systems or AI services
          are contacted.
        </footer>
      </main>
    </>
  );
}

const root = document.getElementById("root");
if (root) createRoot(root).render(<Showcase />);

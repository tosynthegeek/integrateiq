import { Cable, Layers, ListChecks, RotateCcw, ScanSearch, Server } from "lucide-react";
import { guideUrl, mount } from "./Site";
import "./platform.css";

const features = [
  [
    Cable,
    "Multi-protocol integration",
    "Map fields between REST and SOAP APIs, SFTP files, PostgreSQL and SQL Server. Test each mapping with a sample event.",
    "connectors",
    "Connectors",
  ],
  [
    Layers,
    "Durable orchestration",
    "PostgreSQL saves each run and its outbox entry in one transaction. Workers run the published version and record every attempt.",
    "workflow-engine",
    "Workflow engine",
  ],
  [
    RotateCcw,
    "Intelligent recovery",
    "Limit retries, resume from checkpoints and use idempotency keys to prevent duplicate writes. Verify uncertain outcomes before retrying.",
    "reliability",
    "Recovery rules",
  ],
  [
    ScanSearch,
    "AI incident diagnostics",
    "Choose an AI provider. Check its diagnosis against the cited attempts and approved documents. An admin authorizes the repair.",
    "ai-diagnostics",
    "AI providers",
  ],
  [
    ListChecks,
    "Data reconciliation",
    "Sync changed records, quarantine invalid rows and compare source data with reports and shipment files. Review discrepancies before applying corrections.",
    "reliability",
    "Reconciliation",
    "#reconcile-reports-and-shipment-files",
  ],
  [
    Server,
    "Enterprise infrastructure",
    "Separate organizations with role-based access and Microsoft Entra ID. Use Terraform to provision Azure Service Bus, Container Apps and PostgreSQL.",
    "azure-deployment",
    "Azure deployment",
  ],
] as const;

mount(
  "platform",
  <>
    <div className="intro">
      <h1>How IntegrateIQ works</h1>
      <p>
        IntegrateIQ connects applications, databases and file servers so teams can automate tasks
        that span several systems. You define what starts a workflow, which steps run and how data
        passes from one step to the next.
      </p>
      <p>
        The dashboard shows which steps succeeded and where a run stopped. If a step fails, AI can
        suggest a cause and point you to the relevant records and documentation.
      </p>
      <p>
        For example, when a store receives an order, IntegrateIQ verifies the payment, creates a
        purchase order, records the payment in the ledger and sends a file to the shipping partner.
        If the upload fails, an admin can approve a retry of just that step. The original purchase
        order and ledger entry stay intact.
      </p>
      <a href="./demo.html?case=shipment">See how to retry only the shipment</a>
    </div>
    <section className="setup">
      <h2>Build a workflow</h2>
      <ol className="instructions">
        <li>
          Register each system in <strong>Connections</strong> and test access.
        </li>
        <li>
          In <strong>Workflows</strong>, map fields between steps, test a sample event and publish a
          version.
        </li>
        <li>
          Run it manually, on a schedule or by webhook. Select a step in the timeline to inspect its
          attempts.
        </li>
      </ol>
      <a href={`${guideUrl("development")}#configure-and-recover-an-order-from-the-dashboard`}>
        Setup instructions
      </a>
    </section>
    <h2>Engineering capabilities</h2>
    <div className="capabilities">
      {features.map(([Icon, title, copy, doc, label, section = ""]) => (
        <article key={title}>
          <Icon size={24} strokeWidth={1.4} />
          <h3>{title}</h3>
          <p>{copy}</p>
          <a className="brackets" href={guideUrl(doc) + section}>
            {label}
          </a>
        </article>
      ))}
    </div>
  </>,
);

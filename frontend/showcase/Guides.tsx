import { ArrowUpRight } from "lucide-react";
import { guideUrl, mount } from "./Site";
import "./guides.css";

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

mount(
  "docs",
  <>
    <div className="intro">
      <h1>Documentation</h1>
      <p>
        Start with the <a href={guideUrl("development")}>local setup</a>, then{" "}
        <a href={`${guideUrl("development")}#configure-and-recover-an-order-from-the-dashboard`}>
          configure your first workflow
        </a>
        .
      </p>
    </div>
    <div className="guides">
      {guides.map(([file, name]) => (
        <a href={guideUrl(file)} key={file}>
          {name} <ArrowUpRight size={16} />
        </a>
      ))}
    </div>
  </>,
);

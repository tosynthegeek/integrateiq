import { mount } from "./Site";
import "./home.css";

mount(
  "index",
  <>
    <h1 className="hero-name">
      <svg viewBox="0 0 1000 165" aria-hidden="true">
        <defs>
          <pattern id="pixels" width="3.2" height="3.2" patternUnits="userSpaceOnUse">
            <rect width="2.55" height="2.55" fill="currentColor" />
          </pattern>
          <pattern id="mobile-pixels" width="8" height="8" patternUnits="userSpaceOnUse">
            <rect width="6.2" height="6.2" fill="currentColor" />
          </pattern>
        </defs>
        <text
          x="500"
          y="127"
          textAnchor="middle"
          textLength="992"
          lengthAdjust="spacingAndGlyphs"
          fill="url(#pixels)"
        >
          IntegrateIQ
        </text>
      </svg>
      <span>IntegrateIQ</span>
    </h1>
    <div className="statement">
      <p>IntegrateIQ automates how data moves between your apps, databases and file servers.</p>
      <p>Trace every step, diagnose failures with AI and retry only what failed.</p>
      <a href="./demo.html" className="brackets">
        Try the workflow demo
      </a>
    </div>
  </>,
);

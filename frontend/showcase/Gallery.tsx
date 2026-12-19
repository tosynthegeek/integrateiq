import { ArrowLeft, ArrowRight, ExternalLink, Maximize2, X, ZoomIn, ZoomOut } from "lucide-react";
import { useRef, useState } from "react";
import diagnosis from "../../docs/screenshots/diagnosis.png";
import overview from "../../docs/screenshots/overview.png";
import partial from "../../docs/screenshots/partial.png";
import recovery from "../../docs/screenshots/recovery.png";
import workflow from "../../docs/screenshots/workflow.png";
import { mount } from "./Site";
import "./gallery.css";

const views = [
  [
    "Overview",
    overview,
    "North Store has six orders and two open incidents. Check queue health before investigating a run.",
  ],
  [
    "Workflow editor",
    workflow,
    "Test the REST, SOAP, PostgreSQL and SFTP mappings with a sample order before publishing.",
  ],
  [
    "Partial failure",
    partial,
    "Shipping failed after three successful steps. The recovery plan preserves the purchase order and ledger entry.",
  ],
  [
    "AI diagnosis",
    diagnosis,
    "The ERP rejected a separate order. The diagnosis cites four sources, including the failed attempt and the approved contract guide.",
  ],
  [
    "Approved recovery",
    recovery,
    "An admin approved the shipment retry. The timeline shows two upload attempts and one ledger entry.",
  ],
];

function Gallery() {
  const [selected, setSelected] = useState(0);
  const [zoom, setZoom] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const [title, image, caption] = views[selected];
  const alt = `${title} dashboard screenshot. ${caption}`;
  function select(index: number) {
    setSelected((index + views.length) % views.length);
    setZoom(false);
  }

  const controls = (
    <div className="paging">
      <button type="button" aria-label="Previous screenshot" onClick={() => select(selected - 1)}>
        <ArrowLeft size={17} />
      </button>
      <span>
        {selected + 1} / {views.length}
      </span>
      <button type="button" aria-label="Next screenshot" onClick={() => select(selected + 1)}>
        <ArrowRight size={17} />
      </button>
    </div>
  );
  return (
    <>
      <div className="intro">
        <h1>Operations dashboard</h1>
        <p>
          Follow a sample order from workflow setup to an approved retry. Select a screenshot to
          enlarge it.
        </p>
      </div>
      <div className="gallery">
        <nav aria-label="Dashboard screenshots">
          {views.map(([name, src], i) => (
            <button
              key={name}
              type="button"
              aria-pressed={i === selected}
              onClick={() => select(i)}
            >
              <img alt="" src={src} />
              {name}
            </button>
          ))}
        </nav>
        <figure>
          <div className="viewer-bar">
            {controls}
            <button type="button" onClick={() => dialog.current?.showModal()}>
              <Maximize2 size={15} /> Enlarge
            </button>
          </div>
          <figcaption aria-live="polite">
            <strong>{title}</strong> — {caption}
          </figcaption>
          <button type="button" className="capture" onClick={() => dialog.current?.showModal()}>
            <img src={image} alt={alt} />
          </button>
          <div className="references">
            <a href={image} target="_blank" rel="noreferrer">
              Full size <ExternalLink size={14} />
            </a>
            <a href="./demo.html">
              Try the workflow demo <ArrowRight size={15} />
            </a>
          </div>
        </figure>
      </div>
      <dialog
        className="lightbox"
        aria-label="Screenshot viewer"
        ref={dialog}
        onClose={() => setZoom(false)}
        onKeyDown={(event) => {
          if (event.key === "ArrowLeft") select(selected - 1);
          if (event.key === "ArrowRight") select(selected + 1);
        }}
      >
        <div className="viewer-bar">
          {controls}
          <strong aria-live="polite">{title}</strong>
          <button type="button" aria-pressed={zoom} onClick={() => setZoom(!zoom)}>
            {zoom ? <ZoomOut size={17} /> : <ZoomIn size={17} />}
            {zoom ? "Fit width" : "Zoom in"}
          </button>
          <button type="button" aria-label="Close viewer" onClick={() => dialog.current?.close()}>
            <X size={18} />
          </button>
        </div>
        <div key={image} className={zoom ? "enlarged" : ""}>
          <img src={image} alt={alt} />
        </div>
      </dialog>
    </>
  );
}

mount("dashboard", <Gallery />);

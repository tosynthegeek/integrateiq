import { ArrowRight, CreditCard, Play, X } from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { type Api, ApiError, type Payment, type Workflow } from "./api";
import { paymentInput } from "./format";

type Props = {
  api: Api;
  workflows: Workflow[];
  close: () => void;
  accepted: (id: string) => void;
};

export function PaymentDialog({ api, workflows, close, accepted }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [review, setReview] = useState<{ workflow: Workflow; payment: Payment; key: string }>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  useEffect(() => {
    const el = dialog.current;
    el?.showModal();
    return () => el?.close();
  }, []);
  function prepare(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const values = new FormData(e.currentTarget);
    const workflow = workflows.find((w) => w.id === values.get("workflow"));
    if (!workflow) return setError("Select a published manual workflow.");
    try {
      const payment = paymentInput(
        String(values.get("payment")),
        String(values.get("amount")),
        String(values.get("currency")),
      );
      setReview({ workflow, payment, key: crypto.randomUUID() });
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Check your payment details.");
    }
  }
  async function run() {
    if (!review || busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await api.submit(review.workflow, review.payment, review.key);
      accepted(result.execution_id);
    } catch (err) {
      if (err instanceof ApiError && err.status < 500) {
        setError(
          err.status === 409
            ? "The workflow changed. Close this window and refresh the list."
            : err.status === 422
              ? "The payment does not match the workflow input requirements."
              : "Unable to submit. Check access to the workflow.",
        );
      } else {
        setUncertain(true);
        setError(
          "Submission could not be confirmed. Retry here with the same request key or check history before starting another run.",
        );
      }
    } finally {
      setBusy(false);
    }
  }
  return (
    <dialog
      ref={dialog}
      aria-labelledby="check-title"
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) close();
      }}
    >
      <div className="line">
        <span className="tile">
          <CreditCard />
        </span>
        <button type="button" className="icon" aria-label="Close" disabled={busy} onClick={close}>
          <X size={18} />
        </button>
      </div>
      <h2 id="check-title">{review ? "Review payment check" : "New payment check"}</h2>
      <p>This looks up an existing payment. No charge will be made.</p>
      <form onSubmit={prepare} hidden={!!review}>
        <label>
          Workflow
          <select name="workflow" required>
            {workflows.map((w) => (
              <option key={w.id} value={w.id}>
                {w.name} · v{w.version} · {w.id.slice(0, 8)}
              </option>
            ))}
          </select>
        </label>
        <label>
          Payment ID
          <input name="payment" placeholder="pay-001" required maxLength={128} autoComplete="off" />
        </label>
        <div className="amount">
          <label>
            Amount in minor units
            <input name="amount" inputMode="numeric" placeholder="12500" required />
          </label>
          <label>
            Currency
            <input name="currency" defaultValue="USD" maxLength={3} required />
          </label>
        </div>
        <button type="submit" className="primary">
          Review check
          <ArrowRight size={16} />
        </button>
      </form>
      {review && (
        <>
          <dl className="review">
            <dt>Workflow</dt>
            <dd>
              {review.workflow.name} · v{review.workflow.version}
            </dd>
            <dt>Payment ID</dt>
            <dd>{review.payment.payment_id}</dd>
            <dt>Minor units</dt>
            <dd>
              {review.payment.total_minor} {review.payment.currency}
            </dd>
          </dl>
          <div className="actions">
            <button
              type="button"
              disabled={busy || uncertain}
              onClick={() => {
                setReview(undefined);
                setError("");
              }}
            >
              Edit
            </button>
            <button type="button" disabled={busy} className="primary" onClick={run}>
              <Play size={15} />
              {busy ? "Submitting…" : uncertain ? "Retry submission" : "Confirm and run"}
            </button>
          </div>
        </>
      )}
      {error && <p role="alert">{error}</p>}
    </dialog>
  );
}

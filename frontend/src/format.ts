export const statuses: Record<string, string> = {
  pending: "Pending",
  running: "Running",
  retry_wait: "Retry scheduled",
  succeeded: "Succeeded",
  failed: "Failed",
  cancelled: "Cancelled",
  outcome_unknown: "Outcome unknown",
};
export const stepStatuses: Record<string, string> = {
  ...statuses,
  skipped: "Skipped",
  interrupted: "Interrupted",
};

export const active = (state: string) => ["pending", "running", "retry_wait"].includes(state);
export const label = (value: string) =>
  value.charAt(0).toUpperCase() + value.slice(1).replaceAll("_", " ");
export const timestamp = (value: string) =>
  new Date(value).toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
export function paymentInput(id: string, amount: string, currency: string) {
  if (!/^[a-zA-Z0-9_-]{1,128}$/.test(id))
    throw new Error("Use letters, digits, underscores or hyphens for the payment ID.");
  if (!/^\d+$/.test(amount) || !Number.isSafeInteger(Number(amount)))
    throw new Error(
      "Enter a non-negative whole number of minor units within the safe integer range.",
    );
  if (!/^[A-Za-z]{3}$/.test(currency)) throw new Error("Enter a three-letter currency code.");
  return { payment_id: id, total_minor: Number(amount), currency: currency.toUpperCase() };
}

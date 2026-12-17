import { expect, test } from "vitest";
import { active, paymentInput } from "./format";

test("uses exact minor units", () => {
  expect(paymentInput("pay-001", "00012500", "usd")).toEqual({
    payment_id: "pay-001",
    total_minor: 12500,
    currency: "USD",
  });
  expect(paymentInput("A", "0", "EUR").total_minor).toBe(0);
});
test.each(["", "1.25", "1e2", "-2", "9007199254740993"])(
  "rejects invalid or unsafe amounts %s",
  (amount) => {
    expect(() => paymentInput("pay-001", amount, "USD")).toThrow();
  },
);
test("validates payment identifiers and currencies", () => {
  expect(() => paymentInput("../pay", "1", "USD")).toThrow();
  expect(() => paymentInput("pay", "1", "US")).toThrow();
});
test("polls only unfinished execution details", () => {
  expect(["pending", "running", "retry_wait"].every(active)).toBe(true);
  expect(["failed", "succeeded", "outcome_unknown", "cancelled"].some(active)).toBe(false);
});

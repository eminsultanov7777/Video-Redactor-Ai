/** Display helpers for AI data. Unknown (null) values are never shown as zero. */

export const UNKNOWN = "unknown";

const ERROR_LABELS: Record<string, string> = {
  configuration: "not configured",
  authentication: "key rejected",
  permission: "permission denied",
  rate_limited: "rate limited",
  timeout: "timed out",
  connection: "could not connect",
  provider_unavailable: "provider unavailable",
  invalid_request: "request rejected",
  response_invalid: "invalid response",
  cancelled: "cancelled",
  unknown: "unknown error",
};

/** A fixed label for a backend error category; anything unexpected is shown as a generic failure. */
export const errorCategoryLabel = (code: string | null | undefined) =>
  code ? (ERROR_LABELS[code] ?? "failed") : "";

export const formatTokens = (value: number | null | undefined) =>
  value === null || value === undefined ? UNKNOWN : value.toLocaleString();

export const formatLimit = (value: number | null | undefined) =>
  value === null || value === undefined ? "not documented" : value.toLocaleString();

/**
 * Format integer billionths of a currency unit exactly (no floating-point arithmetic):
 * 1_234_500_000 nano-units → "1.2345". At least two decimals, at most nine.
 */
export function formatNanoUnits(nano: number | bigint): string {
  const value = BigInt(nano);
  const negative = value < 0n;
  const magnitude = negative ? -value : value;
  const whole = magnitude / 1_000_000_000n;
  let fraction = (magnitude % 1_000_000_000n).toString().padStart(9, "0").replace(/0+$/, "");
  if (fraction.length < 2) fraction = fraction.padEnd(2, "0");
  return `${negative ? "-" : ""}${whole.toString()}.${fraction}`;
}

export const formatCost = (nano: number | null | undefined, currency: string | null | undefined) =>
  nano === null || nano === undefined || !currency ? UNKNOWN : `${formatNanoUnits(nano)} ${currency}`;

/** Remove a just-submitted secret from any message before it is displayed. */
export function withoutSecret(message: string, secret: string): string {
  return secret && message.includes(secret) ? "The request failed." : message;
}

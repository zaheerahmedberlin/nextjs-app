// The one place that decides whether a vendor is a real direct/CPC deal.
// Every outbound-link decision in the app should call this instead of
// comparing vendors.source itself, so there is exactly one definition of
// "direct" to change if that ever needs to grow beyond a single value.
export function isDirect(source) {
  return source === "direct";
}

// isDirect() is an exact string match, so "Direct" or "direct " (trailing
// space from a pasted value, say) would silently behave as an unbilled
// network vendor instead of erroring loudly. Every write path normalizes
// through this first. Returns null for anything that doesn't normalize to
// a non-empty value within the column's own length — callers should treat
// that as "reject the input", not "fall back to some default".
export function normalizeSource(input) {
  if (typeof input !== "string") return null;
  const normalized = input.trim().toLowerCase();
  if (!normalized || normalized.length > 50 || !/^[a-z0-9_-]+$/.test(normalized)) return null;
  return normalized;
}

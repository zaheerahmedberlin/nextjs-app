// The one place that decides whether a vendor is a real direct/CPC deal.
// Every outbound-link decision in the app should call this instead of
// comparing vendors.source itself, so there is exactly one definition of
// "direct" to change if that ever needs to grow beyond a single value.
export function isDirect(source) {
  return source === "direct";
}

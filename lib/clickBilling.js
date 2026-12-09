// Shared logic for recording a direct-vendor click as a billable event.
// Used by app/api/track/route.js and the /go routes — the three places a
// direct vendor's click can originate. Network (AWIN etc.) vendors never
// call this; isDirect() gates that at each call site.
import { createHmac } from "crypto";
import { query } from "@/lib/db";

// Real crawlers/bots/HTTP libraries that follow a tracking link but are
// never a billable human click. Not exhaustive — anything missed just
// falls through to the dedupe check instead, same as a genuine repeat
// visitor, so it still can't inflate a vendor's bill unbounded.
const BOT_USER_AGENT = /bot|crawl|spider|slurp|facebookexternalhit|preview|headless|curl|wget|python-requests|python-urllib|go-http-client|java\/|libwww|axios|node-fetch/i;

export function isBotUserAgent(userAgent) {
  return !userAgent || BOT_USER_AGENT.test(userAgent);
}

// Daily-rotating salt derived from JWT_SECRET (already provisioned in prod
// for vendor auth — reusing it avoids a separate secret/deploy step). Two
// visits on different days hash to different values for the same IP, so a
// single day's leak doesn't let someone join a visitor's history across
// days. Still not real anonymization against a determined attacker with
// that day's data (IPv4 space is brute-forceable) — good enough to not be
// a plaintext-equivalent unsalted hash, not a privacy guarantee on its own.
function dailySalt() {
  const day = new Date().toISOString().slice(0, 10); // UTC date
  const secret = process.env.JWT_SECRET || "dev-only-fallback-secret";
  return createHmac("sha256", secret).update(`click-ip-salt:${day}`).digest("hex");
}

export function hashIp(ip) {
  return createHmac("sha256", dailySalt()).update(ip).digest("hex");
}

// A second click from the same visitor on the same product+vendor within
// this window doesn't bill again — a vendor shouldn't pay twice for one
// person double-clicking, reloading, or a comparison-box click right after
// the main CTA on the same page view.
const DEDUPE_WINDOW = "10 minutes";

async function isDuplicateClick({ vendorId, productId, ipHash }) {
  if (!vendorId || !ipHash) return false;
  // product_id is NULL for every coupon click (no products row involved) —
  // "product_id = NULL" is never true in SQL, so a plain "=" would have
  // made coupon clicks un-dedupeable. IS NOT DISTINCT FROM treats NULL = NULL
  // as a match, same as every other field here.
  const result = await query(
    `SELECT 1 FROM click_events
     WHERE vendor_id = $1 AND product_id IS NOT DISTINCT FROM $2 AND ip_hash = $3 AND is_billable = TRUE
       AND clicked_at > NOW() - INTERVAL '${DEDUPE_WINDOW}'
     LIMIT 1`,
    [vendorId, productId || null, ipHash]
  );
  return result.rows.length > 0;
}

// Always inserts a row — a billing dispute should be answerable from the
// raw data, not "trust us, we filtered it" — but only sets is_billable
// (and snapshots charged_rate_eur) when the click passes both checks.
export async function recordBillableClick(request, { productId, vendorId, billingRate, url }) {
  const forwarded = request.headers.get("x-forwarded-for");
  const ip = forwarded ? forwarded.split(",")[0].trim() : null;
  // No usable IP (header missing) — never dedupe on it. A shared "unknown"
  // value would hash to the same ip_hash for every such visitor, making
  // each one look like a repeat of every other one for 10 minutes and
  // undercounting the vendor's bill. Store ip_hash as NULL instead of a
  // hash of a placeholder string.
  const ipHash = ip ? hashIp(ip) : null;
  const userAgent = request.headers.get("user-agent") || "";

  const bot = isBotUserAgent(userAgent);
  const duplicate = !bot && ipHash && (await isDuplicateClick({ vendorId, productId, ipHash }));
  const billable = !bot && !duplicate;

  await query(
    `INSERT INTO click_events (product_id, vendor_id, product_url, ip_hash, user_agent, is_billable, charged_rate_eur)
     VALUES ($1, $2, $3, $4, $5, $6, $7)`,
    [productId || null, vendorId || null, url, ipHash, userAgent, billable, billable ? billingRate : null]
  );
}

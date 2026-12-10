// Shared logic for recording a direct-vendor click as a billable event.
// Used by app/api/track/route.js and the /go routes — the three places a
// direct vendor's click can originate. Network (AWIN etc.) vendors never
// call this; isDirect() gates that at each call site.
import { createHmac } from "crypto";
import { db, query } from "@/lib/db";
import { setVendorActive } from "@/lib/vendorState";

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

// Takes a client (not the shared pool) so it runs inside the same
// transaction/lock as the caller — see recordBillableClick.
async function isDuplicateClick(client, { vendorId, productId, ipHash }) {
  if (!vendorId || !ipHash) return false;
  // product_id is NULL for every coupon click (no products row involved) —
  // "product_id = NULL" is never true in SQL, so a plain "=" would have
  // made coupon clicks un-dedupeable. IS NOT DISTINCT FROM treats NULL = NULL
  // as a match, same as every other field here.
  const result = await client.query(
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
// (and snapshots charged_rate_eur, and debits the vendor's credit) when
// the click passes every check: not a bot, not a repeat, and the vendor
// still has enough credit for this one click.
//
// Runs as one transaction with the vendor row locked (SELECT ... FOR
// UPDATE) for its whole duration. Two concurrent clicks against the same
// vendor now execute one after another instead of racing — the second
// one sees the first one's debit (and, incidentally, its click_events
// row for the dedupe check) before deciding anything. Without this lock,
// two simultaneous clicks could both read the same starting balance,
// both pass the "enough credit" check, and both get billed even though
// the second one should have found the vendor already out of credit.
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

  if (!vendorId) {
    // No vendor row to lock or charge — just record the click, never billable.
    await query(
      `INSERT INTO click_events (product_id, vendor_id, product_url, ip_hash, user_agent, is_billable, charged_rate_eur)
       VALUES ($1, NULL, $2, $3, $4, FALSE, NULL)`,
      [productId || null, url, ipHash, userAgent]
    );
    return;
  }

  const client = await db.connect();
  try {
    await client.query("BEGIN");

    const vendorRow = await client.query(
      `SELECT credit_balance_eur, paused_reason FROM vendors WHERE id = $1 FOR UPDATE`,
      [vendorId]
    );
    const balanceBefore = vendorRow.rows[0] ? parseFloat(vendorRow.rows[0].credit_balance_eur) : 0;
    const rate = parseFloat(billingRate) || 0;

    const duplicate = !bot && ipHash && (await isDuplicateClick(client, { vendorId, productId, ipHash }));
    const outOfCredit = balanceBefore < rate;
    const billable = !bot && !duplicate && !outOfCredit;

    const inserted = await client.query(
      `INSERT INTO click_events (product_id, vendor_id, product_url, ip_hash, user_agent, is_billable, charged_rate_eur)
       VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING id`,
      [productId || null, vendorId, url, ipHash, userAgent, billable, billable ? rate : null]
    );

    if (billable) {
      // Subtract in SQL against the NUMERIC column itself, not
      // balanceBefore - rate in JS float arithmetic — the row is already
      // locked by the FOR UPDATE above, so no other write can land between
      // this read and this update, and NUMERIC end to end avoids any float
      // rounding drift from ever entering a billing ledger.
      const debited = await client.query(
        `UPDATE vendors SET credit_balance_eur = credit_balance_eur - $1::numeric
         WHERE id = $2 RETURNING credit_balance_eur`,
        [rate, vendorId]
      );
      await client.query(
        `INSERT INTO vendor_credit_transactions (vendor_id, amount_eur, reason, click_event_id)
         VALUES ($1, $2, 'click_debit', $3)`,
        [vendorId, -rate, inserted.rows[0].id]
      );
      if (parseFloat(debited.rows[0].credit_balance_eur) <= 0) {
        // Out of credit: stop all of the vendor's activity (products hidden,
        // /go and the portal refuse it) — the vendor can still log in to
        // see why and top up.
        await setVendorActive(client, vendorId, false, { reason: "out_of_credit" });
      }
    } else if (outOfCredit) {
      // The debit above only pauses a vendor whose balance crosses zero
      // on this exact click. A vendor whose balance was already positive
      // but below their own rate (so every click declines, forever, with
      // nothing left to cross zero) would otherwise stay is_active=TRUE
      // indefinitely — looking fine on the admin dashboard while quietly
      // rejecting every click. Catch that case here too.
      if (vendorRow.rows[0]?.paused_reason !== "out_of_credit") {
        await setVendorActive(client, vendorId, false, { reason: "out_of_credit" });
      }
    }

    await client.query("COMMIT");
  } catch (err) {
    await client.query("ROLLBACK");
    throw err;
  } finally {
    client.release();
  }
}

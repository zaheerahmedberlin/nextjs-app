// GET  — used by newsletter email links: looks the product up by its own
// id and redirects to its own stored URL. Never trusts a client-supplied
// target (an earlier version read a `redirect` query param, which would
// have been an open redirect once a GET handler existed at all). Only
// records a click for source='direct' vendors — network vendors (AWIN
// etc.) are never billed off this table, so there is nothing to record
// for them, same rule as /go.
// POST — used by on-site buttons: records a click and echoes back the URL
// the caller already has, so the caller can navigate there itself.
//
// Depends on vendors.source (migration 009) and click_events.is_billable/
// charged_rate_eur (migration 010) existing in production — run those
// migrations before this deploys.
import { query } from "@/lib/db";
import { NextResponse } from "next/server";
import { buildAffiliateUrl } from "@/lib/affiliate";
import { isDirect } from "@/lib/vendorSource";
import { recordBillableClick } from "@/lib/clickBilling";

// HEAD falls through to GET in the App Router unless a HEAD handler exists
// — an uptime monitor or link checker doing HEAD would otherwise redirect
// and (for a direct vendor) record a real click for a request no visitor
// ever made.
export async function HEAD() {
  return new NextResponse(null, { status: 204, headers: { "Cache-Control": "no-store" } });
}

export async function GET(request) {
  const { searchParams } = new URL(request.url);
  const id = searchParams.get("id");
  const fallback = new URL("/", request.url);
  if (!id) return NextResponse.redirect(fallback);

  try {
    const result = await query(
      `SELECT p.id, p.url, p.is_active AS product_active, p.vendor_id, v.name AS vendor, v.source AS vendor_source, v.billing_rate, v.is_active AS vendor_active
       FROM products p
       LEFT JOIN vendors v ON v.id = p.vendor_id
       WHERE p.id = $1`,
      [id]
    );
    const product = result.rows[0];
    if (!product || !product.url) return NextResponse.redirect(fallback);
    // A deactivated vendor (or one of its products) gets no traffic at all.
    if (!product.product_active || product.vendor_active === false) return NextResponse.redirect(fallback);

    const destination = buildAffiliateUrl(product.url, product.vendor);
    if (isDirect(product.vendor_source)) {
      // See app/go/[productId]/route.js — a billing failure must never
      // cost the vendor the click by falling through to the outer catch,
      // which would send the shopper to our home page instead of theirs.
      try {
        await recordBillableClick(request, {
          productId: product.id,
          vendorId: product.vendor_id,
          billingRate: product.billing_rate,
          url: product.url,
        });
      } catch (err) {
        console.error("Track click (GET) billing error (visitor still redirected):", err);
      }
    }
    return NextResponse.redirect(destination, { headers: { "Cache-Control": "no-store" } });
  } catch (err) {
    console.error("Track click (GET) error:", err);
    return NextResponse.redirect(fallback);
  }
}

export async function POST(request) {
  const { productId, vendor, url } = await request.json();
  try {
    if (!vendor || !url) {
      return NextResponse.json({ error: "vendor and url required" }, { status: 400 });
    }

    const vendorRow = await query(
      `SELECT id, source, billing_rate FROM vendors WHERE name = $1 AND is_active = TRUE`,
      [vendor]
    );
    const vendorRecord = vendorRow.rows[0];

    // Home-page cards cover every vendor, but only a direct vendor is ever
    // billed off this table — a network (AWIN) click gets zero
    // instrumentation here, same rule as GET above and both /go routes.
    if (vendorRecord && isDirect(vendorRecord.source)) {
      await recordBillableClick(request, {
        productId,
        vendorId: vendorRecord.id,
        billingRate: vendorRecord.billing_rate,
        url,
      });
    }

    return NextResponse.json({ url });
  } catch (err) {
    console.error("Track click error:", err);
    // Still return the URL so the user isn't blocked even if tracking fails
    return NextResponse.json({ url }, { status: 200 });
  }
}

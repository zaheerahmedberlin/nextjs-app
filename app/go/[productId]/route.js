// GET /go/<productId>
// Server-side redirect used for source='direct' vendor links. Unlike the
// plain affiliate <a> used for network vendors, this one actually runs on
// our server before the visitor leaves — so it's the only place that can
// reliably record a billable click (a client-side beacon is lost to ad
// blockers, closed tabs or a slow network, and billing a direct vendor
// needs an exact count, not a best-effort one).
import { query } from "@/lib/db";
import { NextResponse } from "next/server";
import { createHash } from "crypto";
import { buildAffiliateUrl } from "@/lib/affiliate";
import { isDirect } from "@/lib/vendorSource";

// HEAD falls through to GET in the App Router unless a HEAD handler
// exists — an uptime monitor or link checker doing HEAD would otherwise
// trigger a real billable click for a request no visitor ever made.
export async function HEAD() {
  return new NextResponse(null, { status: 204, headers: { "Cache-Control": "no-store" } });
}

export async function GET(request, { params }) {
  const fallback = new URL("/", request.url);
  const productId = parseInt(params.productId);
  if (!productId) return NextResponse.redirect(fallback);

  try {
    const result = await query(
      `SELECT p.id, p.url, p.vendor_id, v.name AS vendor, v.source
       FROM products p
       LEFT JOIN vendors v ON v.id = p.vendor_id
       WHERE p.id = $1`,
      [productId]
    );
    const product = result.rows[0];
    if (!product || !product.url) return NextResponse.redirect(fallback);

    const destination = buildAffiliateUrl(product.url, product.vendor);
    const headers = { "Cache-Control": "no-store" };

    // Pages only ever build a /go link for source='direct'. If one somehow
    // arrives here for a network vendor anyway, just send them on untracked
    // — that network is the real ledger, not us.
    if (!isDirect(product.source)) {
      return NextResponse.redirect(destination, { headers });
    }

    const forwarded = request.headers.get("x-forwarded-for");
    const ip = forwarded ? forwarded.split(",")[0].trim() : "unknown";
    const ipHash = createHash("sha256").update(ip).digest("hex");
    const userAgent = request.headers.get("user-agent") || "";

    await query(
      `INSERT INTO click_events (product_id, vendor_id, product_url, ip_hash, user_agent)
       VALUES ($1, $2, $3, $4, $5)`,
      [product.id, product.vendor_id, product.url, ipHash, userAgent]
    );

    return NextResponse.redirect(destination, { headers });
  } catch (err) {
    console.error("/go redirect error:", err);
    return NextResponse.redirect(fallback);
  }
}

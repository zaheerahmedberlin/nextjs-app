// GET  — used by newsletter email links: looks the product up by its own
// id and redirects to its own stored URL. Never trusts a client-supplied
// target (an earlier version read a `redirect` query param, which would
// have been an open redirect once a GET handler existed at all).
// POST — used by on-site buttons: records a click and echoes back the URL
// the caller already has, so the caller can navigate there itself.
import { query } from "@/lib/db";
import { NextResponse } from "next/server";
import { createHash } from "crypto";
import { buildAffiliateUrl } from "@/lib/affiliate";

async function recordClick(request, { productId, vendorId, url }) {
  // Hash the IP for privacy (GDPR) — never store raw IP
  const forwarded = request.headers.get("x-forwarded-for");
  const ip = forwarded ? forwarded.split(",")[0].trim() : "unknown";
  const ipHash = createHash("sha256").update(ip).digest("hex");
  const userAgent = request.headers.get("user-agent") || "";

  await query(
    `INSERT INTO click_events (product_id, vendor_id, product_url, ip_hash, user_agent)
     VALUES ($1, $2, $3, $4, $5)`,
    [productId || null, vendorId || null, url, ipHash, userAgent]
  );
}

export async function GET(request) {
  const { searchParams } = new URL(request.url);
  const id = searchParams.get("id");
  const fallback = new URL("/", request.url);
  if (!id) return NextResponse.redirect(fallback);

  try {
    const result = await query(
      `SELECT id, url, vendor, vendor_id FROM products WHERE id = $1`,
      [id]
    );
    const product = result.rows[0];
    if (!product || !product.url) return NextResponse.redirect(fallback);

    const destination = buildAffiliateUrl(product.url, product.vendor);
    await recordClick(request, { productId: product.id, vendorId: product.vendor_id, url: product.url });
    return NextResponse.redirect(destination);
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

    const vendorRow = await query(`SELECT id FROM vendors WHERE name = $1 AND is_active = TRUE`, [vendor]);
    const vendorId  = vendorRow.rows[0]?.id || null;

    await recordClick(request, { productId, vendorId, url });

    return NextResponse.json({ url });
  } catch (err) {
    console.error("Track click error:", err);
    // Still return the URL so the user isn't blocked even if tracking fails
    return NextResponse.json({ url }, { status: 200 });
  }
}

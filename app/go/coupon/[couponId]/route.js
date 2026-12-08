// GET /go/coupon/<couponId>
// Same purpose as /go/<productId> (see that file) but for the coupon
// listing, which links out by coupon, not by product — there's no
// products row to look up here, so this looks up the coupon's own
// tracking_url and vendor instead.
import { query } from "@/lib/db";
import { NextResponse } from "next/server";
import { createHash } from "crypto";
import { isDirect } from "@/lib/vendorSource";

// HEAD falls through to GET in the App Router unless a HEAD handler
// exists — see app/go/[productId]/route.js for why that matters here.
export async function HEAD() {
  return new NextResponse(null, { status: 204, headers: { "Cache-Control": "no-store" } });
}

export async function GET(request, { params }) {
  const fallback = new URL("/gutscheine", request.url);
  const couponId = parseInt(params.couponId);
  if (!couponId) return NextResponse.redirect(fallback);

  try {
    const result = await query(
      `SELECT c.tracking_url, c.vendor_id, v.source
       FROM coupons c
       JOIN vendors v ON v.id = c.vendor_id
       WHERE c.id = $1`,
      [couponId]
    );
    const coupon = result.rows[0];
    if (!coupon || !coupon.tracking_url) return NextResponse.redirect(fallback);

    const headers = { "Cache-Control": "no-store" };

    if (!isDirect(coupon.source)) {
      return NextResponse.redirect(coupon.tracking_url, { headers });
    }

    const forwarded = request.headers.get("x-forwarded-for");
    const ip = forwarded ? forwarded.split(",")[0].trim() : "unknown";
    const ipHash = createHash("sha256").update(ip).digest("hex");
    const userAgent = request.headers.get("user-agent") || "";

    await query(
      `INSERT INTO click_events (product_id, vendor_id, product_url, ip_hash, user_agent)
       VALUES (NULL, $1, $2, $3, $4)`,
      [coupon.vendor_id, coupon.tracking_url, ipHash, userAgent]
    );

    return NextResponse.redirect(coupon.tracking_url, { headers });
  } catch (err) {
    console.error("/go/coupon redirect error:", err);
    return NextResponse.redirect(fallback);
  }
}

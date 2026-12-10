// GET /go/coupon/<couponId>
// Same purpose as /go/<productId> (see that file) but for the coupon
// listing, which links out by coupon, not by product — there's no
// products row to look up here, so this looks up the coupon's own
// tracking_url and vendor instead.
import { query } from "@/lib/db";
import { NextResponse } from "next/server";
import { isDirect } from "@/lib/vendorSource";
import { recordBillableClick } from "@/lib/clickBilling";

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
      `SELECT c.tracking_url, c.vendor_id, v.source, v.billing_rate, v.is_active AS vendor_active
       FROM coupons c
       JOIN vendors v ON v.id = c.vendor_id
       WHERE c.id = $1`,
      [couponId]
    );
    const coupon = result.rows[0];
    if (!coupon || !coupon.tracking_url) return NextResponse.redirect(fallback);
    if (coupon.vendor_active === false) return NextResponse.redirect(fallback); // deactivated vendor: no traffic

    const headers = { "Cache-Control": "no-store" };

    if (!isDirect(coupon.source)) {
      return NextResponse.redirect(coupon.tracking_url, { headers });
    }

    // See app/go/[productId]/route.js — a billing failure must never cost
    // the vendor the click by falling through to the outer catch below,
    // which would send the shopper to /gutscheine instead of the vendor.
    try {
      await recordBillableClick(request, {
        productId: null,
        vendorId: coupon.vendor_id,
        billingRate: coupon.billing_rate,
        url: coupon.tracking_url,
      });
    } catch (err) {
      console.error("/go/coupon billing error (visitor still redirected):", err);
    }

    return NextResponse.redirect(coupon.tracking_url, { headers });
  } catch (err) {
    console.error("/go/coupon redirect error:", err);
    return NextResponse.redirect(fallback);
  }
}

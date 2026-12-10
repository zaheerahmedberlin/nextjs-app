import { NextResponse } from "next/server";
import { requireVendor } from "@/lib/auth";
import { query } from "@/lib/db";
import { isDirect } from "@/lib/vendorSource";

// GET /api/vendor/credit — prepaid credit balance + ledger for the logged-in vendor
export async function GET() {
  const { vendor, error } = await requireVendor({ allowOutOfCredit: true });
  if (error) return error;

  try {
    const { rows } = await query(
      `SELECT source, billing_rate, credit_balance_eur, paused_reason FROM vendors WHERE id = $1`,
      [vendor.vendorId]
    );
    const v = rows[0];
    if (!v) return NextResponse.json({ error: "Not found" }, { status: 404 });

    if (!isDirect(v.source)) {
      return NextResponse.json({ source: v.source });
    }

    const { rows: ledger } = await query(
      `SELECT amount_eur, reason, created_at FROM vendor_credit_transactions
       WHERE vendor_id = $1 ORDER BY created_at DESC LIMIT 50`,
      [vendor.vendorId]
    );

    return NextResponse.json({
      source: v.source,
      billing_rate: parseFloat(v.billing_rate),
      credit_balance_eur: parseFloat(v.credit_balance_eur),
      paused_reason: v.paused_reason,
      transactions: ledger.map((r) => ({ ...r, amount_eur: parseFloat(r.amount_eur) })),
    });
  } catch (err) {
    console.error("Vendor credit error:", err);
    return NextResponse.json({ error: "Internal server error" }, { status: 500 });
  }
}

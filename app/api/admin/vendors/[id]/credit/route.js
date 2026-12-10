// GET  /api/admin/vendors/[id]/credit — recent ledger entries + balance
// POST /api/admin/vendors/[id]/credit — top up a vendor's prepaid credit
import { db, query } from "@/lib/db";
import { requireAdmin } from "@/lib/auth";
import { setVendorActive } from "@/lib/vendorState";
import { NextResponse } from "next/server";

// Below this, a top-up isn't worth the admin work of recording it.
const MIN_TOP_UP_EUR = 10;

export async function GET(request, { params }) {
  const { error } = await requireAdmin();
  if (error) return error;
  const { id } = await params;

  try {
    const vendor = await query(`SELECT credit_balance_eur, paused_reason FROM vendors WHERE id = $1`, [id]);
    if (!vendor.rows[0]) return NextResponse.json({ error: "Not found" }, { status: 404 });

    const ledger = await query(
      `SELECT id, amount_eur, reason, click_event_id, created_by, created_at
       FROM vendor_credit_transactions WHERE vendor_id = $1
       ORDER BY created_at DESC LIMIT 50`,
      [id]
    );
    return NextResponse.json({
      credit_balance_eur: parseFloat(vendor.rows[0].credit_balance_eur),
      paused_reason: vendor.rows[0].paused_reason,
      transactions: ledger.rows.map((r) => ({ ...r, amount_eur: parseFloat(r.amount_eur) })),
    });
  } catch (err) {
    console.error("Vendor credit ledger error:", err);
    return NextResponse.json({ error: "Internal server error" }, { status: 500 });
  }
}

export async function POST(request, { params }) {
  const { error, admin } = await requireAdmin();
  if (error) return error;
  const { id } = await params;

  try {
    const { amount_eur } = await request.json();
    const amount = parseFloat(amount_eur);
    if (!amount || amount < MIN_TOP_UP_EUR) {
      return NextResponse.json({ error: `amount_eur must be at least ${MIN_TOP_UP_EUR}` }, { status: 400 });
    }

    const client = await db.connect();
    try {
      await client.query("BEGIN");

      const vendorRow = await client.query(
        `SELECT source, paused_reason FROM vendors WHERE id = $1 FOR UPDATE`,
        [id]
      );
      if (!vendorRow.rows[0]) {
        await client.query("ROLLBACK");
        return NextResponse.json({ error: "Not found" }, { status: 404 });
      }
      if (vendorRow.rows[0].source !== "direct") {
        await client.query("ROLLBACK");
        return NextResponse.json({ error: "Only a source='direct' vendor has a prepaid credit balance to top up" }, { status: 400 });
      }

      // A top-up only lifts an auto-pause caused by running out of credit —
      // never a manual deactivation the admin set for an unrelated reason,
      // which leaves paused_reason NULL.
      const wasOutOfCredit = vendorRow.rows[0].paused_reason === "out_of_credit";

      // Add in SQL against the NUMERIC column itself, not balanceBefore +
      // amount in JS float arithmetic — same reasoning as the click debit
      // in lib/clickBilling.js. Row already locked by the FOR UPDATE above.
      const updated = await client.query(
        `UPDATE vendors SET credit_balance_eur = credit_balance_eur + $1::numeric
         WHERE id = $2 RETURNING *`,
        [amount, id]
      );
      let vendorAfter = updated.rows[0];
      if (wasOutOfCredit && parseFloat(vendorAfter.credit_balance_eur) > 0) {
        // Lifts the out-of-credit pause and restores the vendor's products.
        await setVendorActive(client, id, true);
        vendorAfter = (await client.query(`SELECT * FROM vendors WHERE id = $1`, [id])).rows[0];
      }
      await client.query(
        `INSERT INTO vendor_credit_transactions (vendor_id, amount_eur, reason, created_by)
         VALUES ($1, $2, 'top_up', $3)`,
        [id, amount, admin.email]
      );

      await client.query("COMMIT");
      return NextResponse.json(vendorAfter);
    } catch (err) {
      await client.query("ROLLBACK");
      throw err;
    } finally {
      client.release();
    }
  } catch (err) {
    console.error("Vendor credit top-up error:", err);
    return NextResponse.json({ error: "Internal server error" }, { status: 500 });
  }
}

// GET  /api/admin/vendors/[id]/credit — recent ledger entries + balance
// POST /api/admin/vendors/[id]/credit — top up a vendor's prepaid credit
import { db, query } from "@/lib/db";
import { requireAdmin } from "@/lib/auth";
import { NextResponse } from "next/server";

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
    if (!amount || amount <= 0) {
      return NextResponse.json({ error: "amount_eur must be a positive number" }, { status: 400 });
    }

    const client = await db.connect();
    try {
      await client.query("BEGIN");

      const vendorRow = await client.query(
        `SELECT credit_balance_eur, paused_reason FROM vendors WHERE id = $1 FOR UPDATE`,
        [id]
      );
      if (!vendorRow.rows[0]) {
        await client.query("ROLLBACK");
        return NextResponse.json({ error: "Not found" }, { status: 404 });
      }

      const balanceBefore = parseFloat(vendorRow.rows[0].credit_balance_eur);
      const balanceAfter  = balanceBefore + amount;
      // A top-up only lifts an auto-pause caused by running out of credit —
      // never a manual deactivation the admin set for an unrelated reason,
      // which leaves paused_reason NULL.
      const wasOutOfCredit = vendorRow.rows[0].paused_reason === "out_of_credit";

      const updated = await client.query(
        `UPDATE vendors SET
           credit_balance_eur = $1::numeric,
           is_active      = CASE WHEN $2 AND $1::numeric > 0 THEN TRUE ELSE is_active END,
           paused_reason   = CASE WHEN $2 AND $1::numeric > 0 THEN NULL ELSE paused_reason END
         WHERE id = $3 RETURNING *`,
        [balanceAfter, wasOutOfCredit, id]
      );
      await client.query(
        `INSERT INTO vendor_credit_transactions (vendor_id, amount_eur, reason, created_by)
         VALUES ($1, $2, 'top_up', $3)`,
        [id, amount, admin.email]
      );

      await client.query("COMMIT");
      return NextResponse.json(updated.rows[0]);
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

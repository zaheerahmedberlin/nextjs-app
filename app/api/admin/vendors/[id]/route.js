// PATCH /api/admin/vendors/[id]  — update vendor
// DELETE /api/admin/vendors/[id] — deactivate vendor
import { db, query } from "@/lib/db";
import { setVendorActive } from "@/lib/vendorState";
import { requireAdmin } from "@/lib/auth";
import { normalizeSource } from "@/lib/vendorSource";
import { NextResponse } from "next/server";

export async function PATCH(request, { params }) {
  const { error } = await requireAdmin();
  if (error) return error;

  try {
    const { name, website_url, logo_url, contact_email, billing_rate, is_active, member_since, source, confirm_direct } = await request.json();
    const { id } = await params;

    let normalizedSource = null;
    if (source !== undefined && source !== null) {
      normalizedSource = normalizeSource(source);
      if (!normalizedSource) {
        return NextResponse.json({ error: "source must be 1-50 chars of a-z/0-9/_/-" }, { status: 400 });
      }
    }

    if (normalizedSource === "direct") {
      const current = await query(`SELECT source, billing_rate, credit_balance_eur FROM vendors WHERE id = $1`, [id]);
      if (!current.rows[0]) return NextResponse.json({ error: "Not found" }, { status: 404 });
      const row = current.rows[0];
      if (row.source !== "direct") {
        // Switching an existing non-direct vendor to direct: we agreed this
        // is an explicit, confirmed step, not a side effect of an unrelated
        // edit — direct billing needs a real rate and starting credit, or
        // the very first click finds it already out of credit and
        // auto-pauses it (is_active=FALSE hides its products immediately).
        const effectiveRate = parseFloat(billing_rate ?? row.billing_rate);
        const hasCredit     = parseFloat(row.credit_balance_eur) > 0;
        if (!((effectiveRate > 0 && hasCredit) || confirm_direct === true)) {
          return NextResponse.json({
            error: "Switching to direct needs billing_rate > 0 and existing credit_balance_eur > 0, or confirm_direct: true to proceed anyway.",
          }, { status: 400 });
        }
      }
    }

    // is_active is NOT part of this UPDATE: switching a vendor on or off goes
    // through setVendorActive below, which also pauses/restores its products
    // and clears an old out-of-credit pause on reactivation.
    const client = await db.connect();
    try {
      await client.query("BEGIN");
      const result = await client.query(
        `UPDATE vendors SET
          name           = COALESCE($1, name),
          website_url    = COALESCE($2, website_url),
          logo_url       = COALESCE($3, logo_url),
          contact_email  = COALESCE($4, contact_email),
          billing_rate   = COALESCE($5, billing_rate),
          member_since   = COALESCE($6, member_since),
          source         = COALESCE($7, source)
        WHERE id = $8 RETURNING *`,
        [name, website_url, logo_url, contact_email, billing_rate, member_since, normalizedSource, id]
      );
      if (!result.rows[0]) {
        await client.query("ROLLBACK");
        return NextResponse.json({ error: "Not found" }, { status: 404 });
      }
      let row = result.rows[0];
      if (typeof is_active === "boolean" && is_active !== row.is_active) {
        await setVendorActive(client, id, is_active);
        row = (await client.query(`SELECT * FROM vendors WHERE id = $1`, [id])).rows[0];
      }
      await client.query("COMMIT");
      return NextResponse.json(row);
    } catch (err) {
      await client.query("ROLLBACK");
      throw err;
    } finally {
      client.release();
    }
  } catch (err) {
    console.error("Update vendor error:", err);
    return NextResponse.json({ error: "Internal server error" }, { status: 500 });
  }
}

export async function DELETE(request, { params }) {
  const { error } = await requireAdmin();
  if (error) return error;

  const { id } = await params;
  // Soft delete — deactivate rather than remove (preserves click history);
  // pauses all of the vendor's products too.
  const client = await db.connect();
  try {
    await client.query("BEGIN");
    await setVendorActive(client, id, false);
    await client.query("COMMIT");
    return NextResponse.json({ ok: true });
  } catch (err) {
    await client.query("ROLLBACK");
    console.error("Deactivate vendor error:", err);
    return NextResponse.json({ error: "Internal server error" }, { status: 500 });
  } finally {
    client.release();
  }
}

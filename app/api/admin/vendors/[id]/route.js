// PATCH /api/admin/vendors/[id]  — update vendor
// DELETE /api/admin/vendors/[id] — deactivate vendor
import { query } from "@/lib/db";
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

    // Manually (re)activating a vendor here always clears an old
    // out-of-credit auto-pause, same as a real credit top-up would —
    // otherwise toggling is_active back on would leave a stale
    // paused_reason that the admin UI would keep reading as still paused.
    const result = await query(
      `UPDATE vendors SET
        name           = COALESCE($1, name),
        website_url    = COALESCE($2, website_url),
        logo_url       = COALESCE($3, logo_url),
        contact_email  = COALESCE($4, contact_email),
        billing_rate   = COALESCE($5, billing_rate),
        is_active      = COALESCE($6, is_active),
        member_since   = COALESCE($7, member_since),
        source         = COALESCE($8, source),
        paused_reason  = CASE WHEN $6 = TRUE THEN NULL ELSE paused_reason END
      WHERE id = $9 RETURNING *`,
      [name, website_url, logo_url, contact_email, billing_rate, is_active, member_since, normalizedSource, id]
    );
    if (!result.rows[0]) return NextResponse.json({ error: "Not found" }, { status: 404 });
    return NextResponse.json(result.rows[0]);
  } catch (err) {
    console.error("Update vendor error:", err);
    return NextResponse.json({ error: "Internal server error" }, { status: 500 });
  }
}

export async function DELETE(request, { params }) {
  const { error } = await requireAdmin();
  if (error) return error;

  const { id } = await params;
  // Soft delete — deactivate rather than remove (preserves click history)
  await query("UPDATE vendors SET is_active = FALSE WHERE id = $1", [id]);
  return NextResponse.json({ ok: true });
}

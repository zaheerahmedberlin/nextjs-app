// GET  /api/admin/vendors        — list all vendors
// POST /api/admin/vendors        — create a vendor
import { query } from "@/lib/db";
import { requireAdmin } from "@/lib/auth";
import { normalizeSource } from "@/lib/vendorSource";
import { NextResponse } from "next/server";

export async function GET() {
  const { error } = await requireAdmin();
  if (error) return error;

  try {
    // products and click_events are both one-to-many against vendors, so
    // joining both straight into one GROUP BY fans out: a vendor with 2
    // products and 1 click would see that click counted twice. COUNT(DISTINCT
    // ...) papers over it for the count columns, but there's no DISTINCT
    // equivalent for a SUM — total_billed_eur would be inflated by the
    // vendor's own product count. Pre-aggregate each relation in its own
    // subquery first so each vendor row only ever joins one row from each.
    const result = await query(`
      SELECT
        v.*,
        COALESCE(p.product_count, 0)    AS product_count,
        COALESCE(p.active_products, 0)  AS active_products,
        COALESCE(p.paused_products, 0)  AS paused_products,
        COALESCE(c.total_clicks, 0)     AS total_clicks,
        COALESCE(c.total_billed_eur, 0) AS total_billed_eur
      FROM vendors v
      LEFT JOIN (
        SELECT vendor_id,
               COUNT(*)                                  AS product_count,
               COUNT(*) FILTER (WHERE is_active = TRUE)  AS active_products,
               COUNT(*) FILTER (WHERE is_active = FALSE) AS paused_products
        FROM products GROUP BY vendor_id
      ) p ON p.vendor_id = v.id
      LEFT JOIN (
        SELECT vendor_id,
               COUNT(*)                                                       AS total_clicks,
               COALESCE(SUM(charged_rate_eur) FILTER (WHERE is_billable), 0)   AS total_billed_eur
        FROM click_events GROUP BY vendor_id
      ) c ON c.vendor_id = v.id
      ORDER BY v.name
    `);
    return NextResponse.json(result.rows);
  } catch (err) {
    console.error("Vendors list error:", err);
    return NextResponse.json({ error: "Internal server error" }, { status: 500 });
  }
}

export async function POST(request) {
  const { error } = await requireAdmin();
  if (error) return error;

  try {
    const { name, website_url, logo_url, contact_email, billing_rate, member_since, source, confirm_direct } = await request.json();
    if (!name) return NextResponse.json({ error: "name required" }, { status: 400 });

    const normalizedSource = source ? normalizeSource(source) : "awin";
    if (!normalizedSource) {
      return NextResponse.json({ error: "source must be 1-50 chars of a-z/0-9/_/-" }, { status: 400 });
    }
    // A brand-new vendor always starts at credit_balance_eur=0 (the column's
    // own default) — there's no field to seed it on creation — so creating
    // one as source='direct' means its very first click would find it
    // already out of credit and auto-pause it. Require the admin to say
    // they know that (confirm_direct), same guard PATCH applies when
    // switching an existing vendor to direct.
    const effectiveRate = parseFloat(billing_rate ?? 0.005);
    if (normalizedSource === "direct" && !(effectiveRate > 0 && confirm_direct === true)) {
      return NextResponse.json({
        error: "Creating a direct vendor needs billing_rate > 0 and confirm_direct: true — it will start at €0 credit and be paused until topped up.",
      }, { status: 400 });
    }

    const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, "-");
    const result = await query(
      `INSERT INTO vendors (name, slug, website_url, logo_url, contact_email, billing_rate, member_since, source)
       VALUES ($1,$2,$3,$4,$5,$6,$7,$8) RETURNING *`,
      [name, slug, website_url || null, logo_url || null, contact_email || null,
       billing_rate ?? 0.005, member_since || new Date().toISOString().split("T")[0], normalizedSource]
    );
    return NextResponse.json(result.rows[0], { status: 201 });
  } catch (err) {
    if (err.code === "23505") return NextResponse.json({ error: "Vendor already exists" }, { status: 409 });
    console.error("Create vendor error:", err);
    return NextResponse.json({ error: "Internal server error" }, { status: 500 });
  }
}

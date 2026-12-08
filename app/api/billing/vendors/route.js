import { query } from "@/lib/db";
import { requireAdmin } from "@/lib/auth";
import { NextResponse } from "next/server";

export async function GET() {
  const { error } = await requireAdmin();
  if (error) return error;

  try {
    const result = await query(`
      SELECT v.name AS vendor, COUNT(ce.id) AS clicks
      FROM click_events ce
      JOIN vendors v ON v.id = ce.vendor_id
      GROUP BY v.name
      ORDER BY clicks DESC
    `);
    return NextResponse.json(result.rows);
  } catch (err) {
    console.error("Billing vendors error:", err);
    return NextResponse.json({ error: "Internal server error" }, { status: 500 });
  }
}

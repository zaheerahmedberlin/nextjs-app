// The one place that changes whether a vendor is active.
//
// Deactivating a vendor stops all of its activity: its products are switched
// off (every listing, search, product page, comparison box, sitemap and
// newsletter query already hides is_active = FALSE products), and the
// vendor-portal and click endpoints refuse it. paused_by_vendor marks exactly
// the products switched off HERE, so reactivating restores those and never a
// product that was deactivated for another reason (dead link, retired,
// hand-paused). Pass a transaction client so the vendor row and its products
// change together.
//
// reason: null for a manual deactivation by an admin, "out_of_credit" for the
// automatic prepaid-credit pause (the vendor may still log in to see why).
export async function setVendorActive(client, vendorId, active, { reason = null } = {}) {
  if (active) {
    await client.query(
      `UPDATE vendors SET is_active = TRUE, paused_reason = NULL WHERE id = $1`,
      [vendorId]
    );
    const r = await client.query(
      `UPDATE products SET is_active = TRUE, paused_by_vendor = FALSE
       WHERE vendor_id = $1 AND paused_by_vendor`,
      [vendorId]
    );
    return { productsRestored: r.rowCount };
  }
  await client.query(
    `UPDATE vendors SET is_active = FALSE, paused_reason = $2 WHERE id = $1`,
    [vendorId, reason]
  );
  const r = await client.query(
    `UPDATE products SET is_active = FALSE, paused_by_vendor = TRUE
     WHERE vendor_id = $1 AND is_active`,
    [vendorId]
  );
  return { productsPaused: r.rowCount };
}

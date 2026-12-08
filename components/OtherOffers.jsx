import { buildAffiliateUrl } from "@/lib/affiliate";
import { isDirect } from "@/lib/vendorSource";

const eur = (n) =>
  new Intl.NumberFormat("de-DE", { style: "currency", currency: "EUR" }).format(n);

// Same product (same EAN) at other shops, cheapest first. Server component.
// `product` = the page's own offer; `offers` = rows from getOtherOffers().
export default function OtherOffers({ product, offers }) {
  if (!offers || offers.length === 0) return null;

  const own = parseFloat(product.price);
  const cheapestOther = parseFloat(offers[0].price);
  // "Bester Preis" only when this offer is also available, otherwise the
  // cheapest of the others gets it.
  const ownCounts = product.in_stock;
  const bestPrice = ownCounts ? Math.min(own, cheapestOther) : cheapestOther;

  return (
    <section
      className="mt-4"
      aria-labelledby="weitere-angebote"
      style={{ background: "#fff", borderRadius: 12, border: "1px solid #dfe6f5", padding: "16px 20px" }}
    >
      <h2 id="weitere-angebote" className="h6 fw-bold mb-1" style={{ color: "#1A3A6B" }}>
        Weitere Angebote für dieses Produkt
      </h2>
      <p className="text-muted mb-3" style={{ fontSize: "0.78rem" }}>
        Gleiche EAN{product.ean ? ` (${product.ean})` : ""} bei anderen Händlern · Preise inkl. MwSt.
      </p>

      {ownCounts && own <= cheapestOther && (
        <p className="fw-bold mb-2" style={{ fontSize: "0.82rem", color: "#2d7a3a" }}>
          ✓ Dieses Angebot ist aktuell das günstigste.
        </p>
      )}

      <ul className="list-unstyled mb-0">
        {offers.map((o, i) => {
          const price = parseFloat(o.price);
          const diff = price - own;
          // No "Bester Preis" on a shop that merely ties this page's own offer
          // ("günstigste" above and "Bester Preis" here would contradict).
          const tiesOwn = ownCounts && Math.abs(diff) < 0.005;
          const isBest = price <= bestPrice && !tiesOwn;
          return (
            <li
              key={o.id}
              className="d-flex align-items-center flex-wrap gap-2 py-2"
              style={{ borderTop: i === 0 ? "none" : "1px solid #eef0f8" }}
            >
              <div style={{ flex: "1 1 160px", minWidth: 0 }}>
                <div className="fw-bold" style={{ fontSize: "0.9rem", color: "#1A3A6B" }}>{o.vendor}</div>
                {isBest && (
                  <span className="badge" style={{ background: "#2d7a3a", color: "#fff", fontSize: "0.68rem" }}>
                    Bester Preis
                  </span>
                )}
              </div>
              <div className="text-end" style={{ flex: "0 0 auto" }}>
                <div className="fw-bold" style={{ fontSize: "1.05rem" }}>{eur(price)}</div>
                {Math.abs(diff) >= 0.005 ? (
                  <div style={{ fontSize: "0.72rem", color: diff < 0 ? "#2d7a3a" : "#888" }}>
                    {diff < 0 ? `${eur(-diff)} günstiger` : `${eur(diff)} teurer`}
                  </div>
                ) : (
                  <div style={{ fontSize: "0.72rem", color: "#888" }}>gleicher Preis</div>
                )}
              </div>
              <a
                href={isDirect(o.vendor_source) ? `/go/${o.id}` : buildAffiliateUrl(o.url, o.vendor)}
                target="_blank"
                rel={isDirect(o.vendor_source) ? "noopener sponsored nofollow" : "noopener sponsored"}
                className="btn btn-offer fw-bold"
                style={{ flex: "0 0 auto" }}
              >
                Zum Angebot →
              </a>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

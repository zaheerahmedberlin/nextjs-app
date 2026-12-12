import { notFound } from "next/navigation";
import Link from "next/link";
import { trustedHistory } from "@/lib/staleHistory";
import { query } from "@/lib/db";
import { priceTrend } from "@/lib/priceTrend";
import PriceDisplay from "@/components/PriceDisplay";
import PriceHistoryChart from "@/components/PriceHistoryChart";
import OtherOffers from "@/components/OtherOffers";
import { getOtherOffers } from "@/lib/offers";
import { getIndexingDecision } from "@/lib/seoIndexing";
import PriceAlarmFormClient from "@/components/PriceAlarmFormClient";
import { buildAffiliateUrl } from "@/lib/affiliate";
import { isDirect } from "@/lib/vendorSource";
import { safeJsonLd } from "@/lib/jsonLd";

// ISR instead of fully dynamic per-request rendering — with ~454k product
// pages and no generateStaticParams (pre-rendering all of them at build
// time isn't practical), every request was doing a live, uncached SSR DB
// round-trip with Cache-Control: private, no-store. That's part of why
// Google throttled crawling almost to zero across the whole site (see the
// matching fix + rationale in app/kategorie/[slug]/page.jsx). Prices only
// actually change once a day via the nightly AWIN sync/snapshot cron, so an
// hour of staleness here costs nothing real.
export const revalidate = 3600;

// Pre-render a small real sample at build time (454k total products, so
// pre-rendering all of them isn't practical) — confirmed empirically that
// returning an empty array here does NOT enable on-demand ISR caching for
// the rest (Next still served every id as fully dynamic, no cache file ever
// written); a non-empty seed list is what actually activates on-demand
// static generation + caching for every other id via dynamicParams.
export async function generateStaticParams() {
  try {
    const res = await query(
      "SELECT id FROM products WHERE is_active = TRUE ORDER BY updated_at DESC LIMIT 500"
    );
    return res.rows.map((r) => ({ id: String(r.id) }));
  } catch {
    return [];
  }
}

export async function generateMetadata({ params }) {
  const id = parseInt(params.id);
  if (!id) return {};
  try {
    const result = await query(
      `SELECT p.title, p.description, p.image, p.price, p.in_stock, v.name AS vendor
       FROM products p LEFT JOIN vendors v ON v.id = p.vendor_id
       WHERE p.id = $1 AND p.is_active = TRUE`,
      [id]
    );
    if (!result.rows.length) return {};
    const p = result.rows[0];
    const price = new Intl.NumberFormat("de-DE", { style: "currency", currency: "EUR" }).format(p.price);

    // A real multi-shop comparison is worth indexing (one canonical page per
    // product, see lib/seoIndexing.js); everything else stays noindex as before.
    let decision = { index: false, canonicalId: id };
    try { decision = await getIndexingDecision(id); } catch (e) { console.error("indexing decision failed", e.message); }
    if (decision.index) {
      const eur = (n) => new Intl.NumberFormat("de-DE", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(n);
      const tail = ` ab ${eur(decision.lo)} € | Preisgucken`;
      const maxT = 60 - tail.length;
      const t = p.title.length > maxT ? p.title.slice(0, maxT - 1).replace(/\s+\S*$/, "") + "…" : p.title;
      const priceRange = decision.hi > decision.lo * 1.005 ? `ab ${eur(decision.lo)} € bis ${eur(decision.hi)} €` : `${eur(decision.lo)} €`;
      const desc = `${p.title} im Preisvergleich: ${priceRange} bei ${decision.shops} Shops. Preisverlauf und Preisalarm kostenlos.`;
      return {
        title: { absolute: `${t}${tail}` },
        description: desc.length <= 155 ? desc : `${p.title.slice(0, 80).replace(/\s+\S*$/, "")}…: ${priceRange} bei ${decision.shops} Shops im Preisvergleich.`,
        alternates: { canonical: `https://www.preisgucken.de/produkt/${decision.canonicalId}` },
        openGraph: { images: p.image ? [p.image] : [] },
        robots: { index: true, follow: true },
      };
    }
    return {
      // Root layout's title template already appends " | Preisgucken –
      // Preisvergleich" — don't repeat the brand name here too (was
      // producing "... | Preisgucken | Preisgucken – Preisvergleich").
      title: `${p.title} – ${price}`,
      description: `${p.title} jetzt für ${price} bei ${p.vendor || "Online-Shop"} kaufen. Preisverlauf und Preisalarm auf Preisgucken.de.`,
      alternates: { canonical: `https://www.preisgucken.de/produkt/${id}` },
      openGraph: { images: p.image ? [p.image] : [] },
      // Extended 2026-09-20 from out-of-stock-only to every product page.
      // Confirmed via real GSC exports: 458,387 of ~506k submitted URLs sat
      // frozen at "Discovered - currently not indexed" for 10+ straight
      // days, and sitemap sampling showed ~99.7% of all submitted URLs were
      // individual /produkt/ pages — Google was being asked to crawl and
      // index half a million thin, constantly-changing, largely duplicate
      // listings (price + vendor link), which is exactly what triggers
      // mass crawl-budget deprioritization at this scale. Matches how real
      // price-comparison sites (idealo.de, confirmed live) actually rank —
      // on category/search-term pages, not individual product URLs. Pages
      // stay fully reachable/linkable (follow: true, still in the site nav
      // and internal links) so PageRank keeps flowing to category pages;
      // they're just excluded from Google's index itself.
      robots: { index: false, follow: true },
    };
  } catch {
    return {};
  }
}

async function getProduct(id) {
  const result = await query(
    `SELECT p.id, p.title, p.description, p.image, p.url,
            p.price, p.old_price, p.currency,
            p.category, p.ean, p.in_stock, p.is_active,
            p.active_from, p.active_until, p.updated_at,
            v.name AS vendor, v.logo_url AS vendor_logo, v.source AS vendor_source,
            c.slug AS category_slug, c.name AS category_name,
            (SELECT MIN(ph.price) FROM price_history ph
             WHERE ph.product_id = p.id
               AND ${trustedHistory("ph")}
               AND ph.recorded_at >= CURRENT_DATE - INTERVAL '30 days'
               AND ph.recorded_at < CURRENT_DATE
               AND (SELECT COUNT(*) FROM price_history ph2
                    WHERE ph2.product_id = p.id
                      AND ${trustedHistory("ph2")}
                      AND ph2.recorded_at >= CURRENT_DATE - INTERVAL '30 days') >= 7
            ) AS price_30d_min,
            (SELECT MAX(ph.price) FROM price_history ph
             WHERE ph.product_id = p.id
               AND ${trustedHistory("ph")}
               AND ph.recorded_at >= CURRENT_DATE - INTERVAL '30 days'
               AND ph.recorded_at < CURRENT_DATE
               AND (SELECT COUNT(*) FROM price_history ph2
                    WHERE ph2.product_id = p.id
                      AND ${trustedHistory("ph2")}
                      AND ph2.recorded_at >= CURRENT_DATE - INTERVAL '30 days') >= 7
            ) AS price_30d_max
     FROM products p
     LEFT JOIN vendors v ON v.id = p.vendor_id
     LEFT JOIN categories c ON c.id = p.category_id
     WHERE p.id = $1 AND p.is_active = TRUE`,
    [id]
  );
  return result.rows[0] || null;
}

// With offers from other shops: AggregateOffer (low/high price + each offer).
function aggregateOffer(product, others) {
  const rows = [
    ...(product.in_stock ? [{ vendor: product.vendor, price: product.price, url: product.url }] : []),
    ...others,
  ];
  const prices = rows.map((r) => parseFloat(r.price));
  return {
    "@type": "AggregateOffer",
    priceCurrency: "EUR",
    lowPrice: Math.min(...prices),
    highPrice: Math.max(...prices),
    offerCount: rows.length,
    offers: rows.map((r) => ({
      "@type": "Offer",
      price: r.price,
      priceCurrency: "EUR",
      availability: "https://schema.org/InStock",
      url: r.url,
      seller: { "@type": "Organization", name: r.vendor || "Händler" },
    })),
  };
}

function fmt(v) {
  return new Intl.NumberFormat("de-DE", { style: "currency", currency: "EUR" }).format(v);
}

export default async function ProductDetailPage({ params }) {
  const id = parseInt(params.id);
  if (!id) notFound();

  const product = await getProduct(id);
  if (!product) notFound();

  const trend = priceTrend(product.price, product.price_30d_min, product.price_30d_max);

  // Same product (same EAN) at other shops. Never blocks the page.
  let otherOffers = [];
  try {
    otherOffers = await getOtherOffers(product);
  } catch (e) {
    console.error("getOtherOffers failed", e.message);
  }

  const productSchema = {
    "@context": "https://schema.org",
    "@type": "Product",
    name: product.title,
    image: product.image || "https://www.preisgucken.de/placeholder.png",
    description: product.description || product.title,
    brand: product.vendor ? { "@type": "Brand", name: product.vendor } : undefined,
    // gtin is schema.org's generic GTIN property (accepts any length —
    // EAN-8/12/13/14 — unlike the length-specific gtin8/gtin12/gtin13
    // variants), and a real product identifier here is what Google's
    // Merchant Center / Product rich-result guidelines actually want for
    // eligibility. Already stored and shown to users (see the EAN line
    // further down this page) — just wasn't wired into the schema.
    gtin: product.ean || undefined,
    offers: otherOffers.length > 0 ? aggregateOffer(product, otherOffers) : {
      "@type": "Offer",
      price: product.price,
      priceCurrency: "EUR",
      availability: product.in_stock
        ? "https://schema.org/InStock"
        : "https://schema.org/OutOfStock",
      url: product.url,
      priceValidUntil: new Date(Date.now() + 30 * 86400000).toISOString().split("T")[0],
      validFrom: product.active_from
        ? new Date(product.active_from).toISOString().split("T")[0]
        : new Date(product.created_at || Date.now()).toISOString().split("T")[0],
      seller: { "@type": "Organization", name: product.vendor || "Händler" },
    },
  };

  // Middle breadcrumb step used to duplicate the homepage URL (same as
  // position 1) for every single product — not a real intermediate page,
  // so it told Google two consecutive steps go to the identical URL. Use
  // the product's actual category page when known; only products with no
  // category_id (leftover top-level "Sonstiges"-style routing) fall back
  // to the old homepage-as-placeholder behavior.
  const breadcrumbItems = [
    { "@type": "ListItem", position: 1, name: "Startseite", item: "https://www.preisgucken.de" },
  ];
  if (product.category_slug) {
    breadcrumbItems.push({
      "@type": "ListItem",
      position: 2,
      name: product.category_name,
      item: `https://www.preisgucken.de/kategorie/${product.category_slug}`,
    });
  } else {
    breadcrumbItems.push({ "@type": "ListItem", position: 2, name: "Preisvergleich", item: "https://www.preisgucken.de" });
  }
  breadcrumbItems.push({
    "@type": "ListItem",
    position: breadcrumbItems.length + 1,
    name: product.title,
    item: `https://www.preisgucken.de/produkt/${product.id}`,
  });

  const breadcrumbSchema = {
    "@context": "https://schema.org",
    "@type": "BreadcrumbList",
    itemListElement: breadcrumbItems,
  };

  return (
    <>
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: safeJsonLd(productSchema) }} />
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: safeJsonLd(breadcrumbSchema) }} />

      <div className="container py-4" style={{ maxWidth: 860 }}>
        {/* Breadcrumb */}
        <nav aria-label="breadcrumb" className="mb-3">
          <ol className="breadcrumb" style={{ fontSize: "0.8rem" }}>
            <li className="breadcrumb-item"><Link href="/">Startseite</Link></li>
            <li className="breadcrumb-item"><Link href="/">Preisvergleich</Link></li>
            <li className="breadcrumb-item active" aria-current="page">{product.title}</li>
          </ol>
        </nav>

        <div className="row g-4">
          {/* Left: image */}
          <div className="col-12 col-md-4">
            <div style={{ background: "#f8faff", borderRadius: 12, padding: 16, textAlign: "center" }}>
              <img
                src={product.image || "/placeholder.png"}
                alt={product.title}
                onError={undefined}
                style={{ maxWidth: "100%", maxHeight: 300, objectFit: "contain", borderRadius: 8 }}
              />
            </div>
          </div>

          {/* Right: info */}
          <div className="col-12 col-md-8">
            {product.vendor && (
              <p className="text-muted mb-1" style={{ fontSize: "0.85rem" }}>
                Händler: <strong>{product.vendor}</strong>
              </p>
            )}

            <h1 className="h4 fw-bold mb-2" style={{ color: "#1A3A6B" }}>{product.title}</h1>

            {trend === "low" && (
              <span className="badge mb-2" style={{ background: "#2d7a3a", color: "#fff", fontSize: "0.75rem" }}>
                ↓ 30-Tage-Tief
              </span>
            )}
            {trend === "stable" && (
              <span className="badge mb-2 bg-light text-secondary border" style={{ fontSize: "0.75rem" }}>
                Preis zuletzt stabil
              </span>
            )}

            <div className="mb-1">
              <PriceDisplay price={product.price} oldPrice={product.old_price} size="lg" />
            </div>
            <p className="text-muted mb-3" style={{ fontSize: "0.78rem" }}>
              Inkl. MwSt. · Preis beim Händler prüfen
            </p>

            {!product.in_stock && (
              <p className="text-danger mb-2" style={{ fontSize: "0.82rem" }}>⚠️ Derzeit nicht verfügbar</p>
            )}

            <a
              href={isDirect(product.vendor_source) ? `/go/${product.id}` : buildAffiliateUrl(product.url, product.vendor)}
              target="_blank"
              rel={isDirect(product.vendor_source) ? "noopener sponsored nofollow" : "noopener sponsored"}
              className="btn fw-bold w-100 mb-2"
              style={{ background: "#F07D00", color: "#fff", borderRadius: 8, padding: "12px 0", fontSize: 16 }}
            >
              Zum Angebot beim Händler →
            </a>
            <p style={{ fontSize: "0.68rem", color: "#aaa", textAlign: "center" }}>
              Affiliate-Link · Preis kann abweichen
            </p>
          </div>
        </div>

        {/* Same product at other shops (matched by EAN) */}
        <OtherOffers product={product} offers={otherOffers} />

        {/* Price History Chart */}
        <div className="mt-4" style={{ background: "#f8faff", borderRadius: 12, padding: "16px 20px" }}>
          <PriceHistoryChart productId={product.id} />
        </div>

        {/* Preisalarm */}
        <div className="mt-3" style={{ background: "#f0f4fa", borderRadius: 12, padding: "16px 20px" }}>
          <p className="fw-bold mb-2" style={{ fontSize: "0.9rem", color: "#1A3A6B" }}>🔔 Preisalarm setzen</p>
          <p className="text-muted mb-3" style={{ fontSize: "0.8rem" }}>
            Wir benachrichtigen Sie per E-Mail, sobald der Preis auf Ihren Wunschpreis fällt.
          </p>
          <PriceAlarmFormClient product={product} />
        </div>

        {/* Product details */}
        {(product.description || product.ean) && (
          <div className="mt-4" style={{ background: "#fff", borderRadius: 12, border: "1px solid #eef0f8", padding: "16px 20px" }}>
            <h2 className="h6 fw-bold mb-3" style={{ color: "#1A3A6B" }}>Produktdetails</h2>
            {product.description && (
              <p style={{ fontSize: "0.85rem", color: "#555", lineHeight: 1.6 }}>{product.description}</p>
            )}
            {product.ean && (
              <p className="text-muted mb-0" style={{ fontSize: "0.78rem" }}>EAN: {product.ean}</p>
            )}
            {product.updated_at && (
              <p className="text-muted mb-0" style={{ fontSize: "0.78rem" }}>
                Zuletzt aktualisiert: {new Date(product.updated_at).toLocaleDateString("de-DE")}
              </p>
            )}
          </div>
        )}
      </div>
    </>
  );
}

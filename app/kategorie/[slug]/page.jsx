// app/kategorie/[slug]/page.jsx
// Server-rendered category landing page — fully indexable by Google
import { getCategoryTopProducts } from "@/lib/categoryTopProducts";
import { getRelatedCategories } from "@/lib/categoryCounts";
import { getCategoryComparisons } from "@/lib/categoryComparisons";
import { notFound } from "next/navigation";
import { query } from "@/lib/db";
import Navbar from "@/components/Navbar";
import Footer from "@/components/Footer";
import CategoryProductGrid from "@/components/CategoryProductGrid";
import { safeJsonLd } from "@/lib/jsonLd";
import { BLOG_GUIDES } from "@/lib/blogGuides";

const BASE_URL = "https://www.preisgucken.de";

// Revalidate hourly (ISR) instead of rendering fresh on every request —
// underlying data only actually changes once a day (2am AWIN sync, 4am
// price snapshot), so this costs no real freshness. Without this, every
// request (including Googlebot's) hit a live DB query with zero HTTP
// caching, which is what caused Google to throttle crawling of this site
// almost entirely (~460k pages stuck "Discovered - currently not indexed").
export const revalidate = 3600;

// Tell Next.js which slugs to pre-render at build time. Previously filtered
// to `parent_id IS NULL` (only the ~30 top-level categories) — every one of
// the ~186 subcategories (e.g. "Uhren", a child of Mode & Accessories) was
// missing from this list and fell through to fully dynamic per-request
// rendering. Fixed to cover every active category so ISR caching actually
// applies site-wide, not just to the top level.
export async function generateStaticParams() {
  try {
    const res = await query("SELECT slug FROM categories WHERE is_active = TRUE");
    return res.rows.map((r) => ({ slug: r.slug }));
  } catch {
    return [];
  }
}

// Per-category metadata for Google
export async function generateMetadata({ params }) {
  const { slug } = params;
  try {
    const catRes = await query(
      `SELECT c.id, c.name, parent.name AS parent_name
       FROM categories c
       LEFT JOIN categories parent ON parent.id = c.parent_id AND parent.is_active = TRUE
       WHERE c.slug = $1 AND c.is_active = TRUE`,
      [slug]
    );
    if (!catRes.rows.length) return {};
    const { id, name, parent_name: parentName } = catRes.rows[0];

    // Same recursive-descendant + linked-category aggregation the page body
    // below uses for its own product query — a plain `p.category_id = c.id`
    // match only counts products filed directly on this category, missing
    // everything under its subcategories. For a parent category that undercounts
    // massively: confirmed live, "Baby World" (39,951 products across its
    // subtree) was showing "1 Angebote für Baby World" in the actual Google/Bing
    // snippet, reading as an empty page and killing click-through regardless of
    // ranking. Same root cause noted in the body query's comment below (found
    // 2026-08-24), just missed here since this is a separate query.
    const descendantsRes = await query(
      `WITH RECURSIVE descendants AS (
         SELECT id FROM categories WHERE id = $1
         UNION ALL
         SELECT ch.id FROM categories ch JOIN descendants d ON ch.parent_id = d.id
       )
       SELECT id FROM descendants`,
      [id]
    );
    const linkedRes = await query(
      `SELECT lc.id FROM category_links cl
       JOIN categories lc ON lc.id = cl.linked_category_id AND lc.is_active = TRUE
       WHERE cl.category_id = $1`,
      [id]
    );
    const catIds = [...new Set([...descendantsRes.rows.map((r) => r.id), ...linkedRes.rows.map((r) => r.id)])];

    const countRes = await query(
      `SELECT COUNT(*) AS cnt FROM products WHERE category_id = ANY($1) AND is_active = TRUE AND in_stock = TRUE`,
      [catIds]
    );
    const count = parseInt(countRes.rows[0].cnt) || 0;

    // Real numbers for the snippet: lowest sensible price (same 1 EUR floor as the
    // grid, so a 0,02 EUR washer never becomes "ab 0,02 EUR") and how many shops
    // sell in this category.
    const statsRes = await query(
      `SELECT MIN(price) FILTER (WHERE price >= 1) AS min_price, COUNT(DISTINCT vendor_id)::int AS shops
       FROM products WHERE category_id = ANY($1) AND is_active = TRUE AND in_stock = TRUE`,
      [catIds]
    );
    const minPrice = statsRes.rows[0].min_price != null ? parseFloat(statsRes.rows[0].min_price) : null;
    const shops = statsRes.rows[0].shops || 0;
    const eur = (n) => new Intl.NumberFormat("de-DE", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(n);

    // Shorter than the old "{name} Preisvergleich – Günstige {name} kaufen" (which
    // repeated the category name twice and pushed the title tag past 100 chars
    // once the root layout's " | Preisgucken – Preisvergleich" suffix was added,
    // getting truncated in search results). Also switched to de-DE thousands
    // separators and more natural phrasing than the old "{count} {name} im..."
    // construction, which read awkwardly for plural/compound category names.
    const countText = count === 1 ? "1 Angebot" : count > 1 ? `${count.toLocaleString("de-DE")} Angebote` : "Aktuelle Angebote";
    const socialTitle = `${name} günstig kaufen – Preisvergleich`;
    const socialDescription = `${countText} für ${name} im direkten Preisvergleich auf Preisgucken.de.`;

    // Pattern confirmed live on idealo.de (market leader) for a search like
    // "Auto Beamer": "Auto Beamer | Preisvergleich bei idealo.de" / "14.887
    // Angebote zu Auto Beamer im Beamer Preisvergleich. Bei idealo.de
    // günstige Preise für Auto Beamer vergleichen." — the category name
    // appears twice (opening count + closing call-to-action) and the
    // parent category is folded into "im {Parent}-Preisvergleich" for
    // subcategories, instead of a single generic mention plus trust-only
    // filler like the old copy here had. Parent context only gets included
    // when it keeps the whole description at or under 155 chars (Google's
    // rough truncation point) — category names range from "Küche" to
    // "Verbandsmaterial & Erste Hilfe", so a long name + long parent name
    // can blow the budget where a short one wouldn't.
    const withParent = parentName
      ? `${countText} für ${name} im ${parentName}-Preisvergleich. Bei Preisgucken.de günstige Preise für ${name} vergleichen.`
      : null;
    const withoutParent = `${countText} für ${name} im Preisvergleich. Bei Preisgucken.de günstige Preise für ${name} vergleichen.`;
    const fallbackDescription = withParent && withParent.length <= 155 ? withParent : withoutParent;
    // Unique, number-led snippet (price + shops) when we have real data; first
    // variant that fits Google's ~155 characters wins, else the old pattern.
    const priced =
      minPrice != null && shops === 1
        ? // One shop only: no "compare" promise we cannot keep.
          [
            `${countText} für ${name} ab ${eur(minPrice)} € – aktuelle Preise im Preisvergleich, täglich aktualisiert.`,
            `${name} ab ${eur(minPrice)} €: ${countText} im Preisvergleich.`,
          ].find((t) => t.length <= 155)
        : minPrice != null && shops > 1
        ? [
            `${countText} für ${name} ab ${eur(minPrice)} € von ${shops} ${shops === 1 ? "Shop" : "Shops"}. Preise vergleichen und den günstigsten Anbieter finden – täglich aktualisiert.`,
            `${countText} für ${name} ab ${eur(minPrice)} €. Preise von ${shops} ${shops === 1 ? "Shop" : "Shops"} vergleichen – täglich aktualisiert.`,
            `${name} ab ${eur(minPrice)} €: ${countText}, Preise von ${shops} ${shops === 1 ? "Shop" : "Shops"} im Vergleich.`,
          ].find((t) => t.length <= 155)
        : null;
    const metaDescription = priced || fallbackDescription;

    // Title: keep the long suffix only where the whole title fits Google's ~60
    // characters (86 of 211 category titles were being cut off); otherwise a
    // shorter suffix, then the bare name. "absolute" bypasses the layout template.
    const pageTitle = [
      `${name} günstig kaufen | Preisgucken – Preisvergleich`,
      `${name} günstig kaufen | Preisgucken`,
      `${name} Preisvergleich | Preisgucken`,
      `${name} | Preisgucken`,
    ].find((t) => t.length <= 60) || `${name} | Preisgucken`;

    return {
      title: { absolute: pageTitle },
      description: metaDescription,
      alternates: { canonical: `${BASE_URL}/kategorie/${slug}` },
      // openGraph/twitter objects fully replace (not merge with) the root
      // layout's defaults once a page defines its own, so the image has to
      // be repeated here — omitting it silently drops the preview image on
      // Facebook/WhatsApp/LinkedIn shares even though Twitter still shows
      // one (twitter inherits separately since this page never redefined it).
      openGraph: {
        type: "website",
        locale: "de_DE",
        url: `${BASE_URL}/kategorie/${slug}`,
        title: socialTitle,
        description: socialDescription,
        images: [{ url: `${BASE_URL}/opengraph-image`, width: 1200, height: 630, alt: `${name} – Preisvergleich` }],
      },
      // Defining any twitter object here means the page's own values are
      // used verbatim, not merged with the root layout's — card has to be
      // repeated too or it silently reverts to Next's "summary" default
      // instead of "summary_large_image" (caught by checking the actual
      // rendered output, not just assuming inheritance would hold).
      twitter: {
        card: "summary_large_image",
        title: socialTitle,
        description: socialDescription,
      },
    };
  } catch {
    return {};
  }
}

export default async function KategoriePage({ params }) {
  const { slug } = params;

  // Fetch category + children from DB (server-side, crawlable)
  const catRes = await query(
    `SELECT c.id, c.name, c.slug, c.icon,
            child.id AS child_id, child.name AS child_name, child.slug AS child_slug
     FROM categories c
     LEFT JOIN categories child ON child.parent_id = c.id AND child.is_active = TRUE
     WHERE c.slug = $1 AND c.is_active = TRUE`,
    [slug]
  );

  if (!catRes.rows.length) notFound();

  // Build category object
  const first = catRes.rows[0];
  const directChildren = catRes.rows
    .filter((r) => r.child_id)
    .map((r) => ({ id: r.child_id, name: r.child_name, slug: r.child_slug }));

  // Linked categories: a category can pull in another category's products
  // without being re-parented under it (e.g. Hochzeit shows Brautkleider's
  // dresses, which stay filed under Damenmode too) — see category_links.
  // More can be added later with a plain INSERT, no code change needed.
  const linkedRes = await query(
    `SELECT lc.id, lc.name, lc.slug
     FROM category_links cl
     JOIN categories lc ON lc.id = cl.linked_category_id AND lc.is_active = TRUE
     WHERE cl.category_id = $1`,
    [first.id]
  );

  const category = {
    id: first.id,
    name: first.name,
    slug: first.slug,
    icon: first.icon,
    children: [...directChildren, ...linkedRes.rows],
  };

  // Fetch top 24 products server-side (gives Google real content to index).
  // Recursive because the tree can go 3+ levels deep (Möbel > Schlafen >
  // Betten) — direct children alone would miss products filed on the
  // grandchildren, same bug as the one fixed in app/api/products/route.js
  // (found 2026-08-24 right after creating the Möbel parent).
  const descendantsRes = await query(
    `WITH RECURSIVE descendants AS (
       SELECT id FROM categories WHERE id = $1
       UNION ALL
       SELECT ch.id FROM categories ch JOIN descendants d ON ch.parent_id = d.id
     )
     SELECT id FROM descendants`,
    [category.id]
  );
  const catIds = [
    ...new Set([...descendantsRes.rows.map((r) => r.id), ...category.children.map((c) => c.id)]),
  ];

  // Vendor filtering (e.g. useful when one vendor dominates a category) is
  // handled client-side by CategoryProductGrid via /api/products — this
  // page always fetches the default unfiltered view, which is what keeps it
  // eligible for ISR caching (reading searchParams here would force every
  // request back into fully-dynamic, uncached rendering).
  // Default view: cheapest first, but with a price floor, an image and a
  // per-vendor cap (see lib/categoryTopProducts.js).
  const products = await getCategoryTopProducts(catIds);

  // Vendor chips: every vendor selling in this category, regardless of
  // which one (if any) is currently selected, so a shopper can switch
  // between them freely.
  const vendorCountRes = await query(
    `SELECT v.name, COUNT(p.id)::int AS cnt
     FROM products p
     JOIN vendors v ON v.id = p.vendor_id
     WHERE p.category_id = ANY($1) AND p.is_active = TRUE AND p.in_stock = TRUE
     GROUP BY v.name
     ORDER BY cnt DESC`,
    [catIds]
  );
  const vendorCounts = vendorCountRes.rows;

  // Count per child category (direct children + linked categories) —
  // always the child's own products PLUS its own grandchildren, summed
  // via a single COUNT over the combined id set (not an either/or choice
  // between them — see lib/categoryTree.js for why: a small own-bucket
  // can coexist with much larger grandchild categories, and picking one
  // over the other either undercounts or hides real inventory).
  const childCountRes = category.children.length
    ? await query(
        `SELECT c.slug, (
           SELECT COUNT(*)::int FROM products p
           WHERE p.is_active = TRUE AND p.in_stock = TRUE
             AND p.category_id IN (
               SELECT c.id
               UNION
               SELECT gc.id FROM categories gc WHERE gc.parent_id = c.id
             )
         ) AS cnt
         FROM categories c
         WHERE c.id = ANY($1)`,
        [category.children.map((c) => c.id)]
      )
    : { rows: [] };
  const childCounts = Object.fromEntries(childCountRes.rows.map((r) => [r.slug, r.cnt]));

  // Parent + sibling categories: plain links so every category page is
  // reachable from its neighbours (the homepage sidebar uses buttons, and
  // before this a deep category like "Kabel & Adapter" had no crawl path
  // except the sitemap). Only siblings that really list products.
  const { parent: parentCategory, siblings } = await getRelatedCategories(category.id);
  const guides = BLOG_GUIDES[slug] ?? [];
  // Never blocks the page: a failure just means no comparison block.
  let comparisons = [];
  try { comparisons = await getCategoryComparisons(catIds); } catch (e) { console.error("category comparisons failed", e.message); }
  const eurFmt = (n) => new Intl.NumberFormat("de-DE", { style: "currency", currency: "EUR" }).format(n);

  // BreadcrumbList schema
  const breadcrumbSchema = {
    "@context": "https://schema.org",
    "@type": "BreadcrumbList",
    itemListElement: [
      { "@type": "ListItem", position: 1, name: "Startseite", item: BASE_URL },
      { "@type": "ListItem", position: 2, name: "Kategorien", item: `${BASE_URL}/kategorien` },
      ...(parentCategory
        ? [{ "@type": "ListItem", position: 3, name: parentCategory.name, item: `${BASE_URL}/kategorie/${parentCategory.slug}` }]
        : []),
      { "@type": "ListItem", position: parentCategory ? 4 : 3, name: category.name, item: `${BASE_URL}/kategorie/${slug}` },
    ],
  };

  // ItemList schema for the products
  const itemListSchema = {
    "@context": "https://schema.org",
    "@type": "ItemList",
    name: `${category.name} – Preisvergleich`,
    description: `Günstige ${category.name} im Preisvergleich auf Preisgucken.de`,
    numberOfItems: products.length,
    itemListElement: products.slice(0, 12).map((p, i) => ({
      "@type": "ListItem",
      position: i + 1,
      item: {
        "@type": "Product",
        name: p.title,
        image: p.image || `${BASE_URL}/placeholder.png`,
        url: p.url,
        offers: {
          "@type": "Offer",
          price: p.price,
          priceCurrency: "EUR",
          availability: "https://schema.org/InStock",
          priceValidUntil: new Date(Date.now() + 30 * 86400000).toISOString().split("T")[0],
          seller: { "@type": "Organization", name: p.vendor || "Händler" },
        },
      },
    })),
  };

  return (
    <>
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: safeJsonLd(breadcrumbSchema) }} />
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: safeJsonLd(itemListSchema) }} />

      <Navbar />

      {/* Server-rendered content Google can index without JS */}
      <header className="bg-light border-bottom py-4">
        <div className="container">
          <nav aria-label="breadcrumb">
            <ol className="breadcrumb mb-2 small">
              <li className="breadcrumb-item"><a href="/">Startseite</a></li>
              <li className="breadcrumb-item"><a href="/kategorien">Kategorien</a></li>
              {parentCategory && (
                <li className="breadcrumb-item"><a href={`/kategorie/${parentCategory.slug}`}>{parentCategory.name}</a></li>
              )}
              <li className="breadcrumb-item active">{category.name}</li>
            </ol>
          </nav>
          <h1 className="brand-heading mb-1 fw-bold">{category.icon && <i className={`bi ${category.icon} me-2`}></i>}{category.name} Preisvergleich</h1>
          <p className="text-muted mb-0">
            Vergleichen Sie {products.length > 0 ? `${products.length}+` : "alle"} {category.name}-Produkte
            aus deutschen Online-Shops – günstig, aktuell, kostenlos.
          </p>
        </div>
      </header>

      {/* Sub-category pills — server rendered, crawlable links */}
      {category.children.length > 0 && (
        <div className="container pt-3">
          <div className="d-flex flex-wrap gap-2">
            {category.children.map((child) => (
              <a
                key={child.slug}
                href={`/kategorie/${child.slug}`}
                className="btn btn-sm btn-outline-secondary"
              >
                {child.name}
                {childCounts[child.slug] > 0 && (
                  <span className="ms-1 text-muted">({childCounts[child.slug]})</span>
                )}
              </a>
            ))}
          </div>
        </div>
      )}

      {/* Vendor filter + product grid — client component so this page never
          reads searchParams (see CategoryProductGrid.jsx for why). Initial
          products/vendorCounts below still come from this server render, so
          Googlebot and no-JS clients see the full default product grid
          without needing the client component to run at all. */}
      <CategoryProductGrid
        slug={slug}
        categoryName={category.name}
        initialProducts={products}
        vendorCounts={vendorCounts}
        // Winterkollektion aggregates Herrenjacken + Jacken & Mäntel via
        // category_links (see comment above) -- those two happen to be a
        // clean Herren/Damen split, so this adds a gender filter on top of
        // the existing vendor filter. Each option is just a real category
        // slug already handled correctly by /api/products (same recursive +
        // category_links expansion as this page's own query), so selecting
        // one is a plain re-fetch with category=<that slug> instead of
        // category=winterkollektion -- no new backend logic needed.
        // Explicitly scoped to this one slug rather than inferred from
        // category_links generally: Hochzeit also uses category_links
        // (-> Brautkleider) but that's not a gender split at all.
        genderFilters={slug === "winterkollektion" ? [
          { label: "Herren", slug: "herrenjacken" },
          { label: "Damen", slug: "jacken-maentel" },
        ] : []}
      />

      {comparisons.length > 0 && (
        <div className="container mt-5">
          <section>
            <h2 className="h5 fw-bold">Aktuelle Preisvergleiche: {category.name} bei mehreren Shops</h2>
            <p className="text-muted small">
              Diese Produkte bieten mehrere Händler an – so viel Unterschied zwischen dem günstigsten und dem teuersten Angebot gibt es aktuell.
            </p>
            <ul className="list-unstyled mb-0">
              {comparisons.map((c) => (
                <li key={c.id} className="mb-2">
                  <a href={`/produkt/${c.id}`}>{c.title}</a>
                  <span className="text-muted small">
                    {" "}– ab {eurFmt(c.lo)}{c.hi > c.lo * 1.005 ? ` bis ${eurFmt(c.hi)}` : ""} bei {c.shops} Shops
                  </span>
                </li>
              ))}
            </ul>
          </section>
        </div>
      )}

      {(guides.length > 0 || siblings.length > 0) && (
        <div className="container mt-5">
          {guides.length > 0 && (
            <section className="mb-4">
              <h2 className="h5 fw-bold">Ratgeber: {category.name} richtig kaufen</h2>
              <ul className="mb-0">
                {guides.map((g) => (
                  <li key={g.url}>
                    <a href={g.url}>{g.title}</a>
                  </li>
                ))}
              </ul>
            </section>
          )}
          {siblings.length > 0 && (
            <section>
              <h2 className="h5 fw-bold">{parentCategory ? `Weitere Kategorien in ${parentCategory.name}` : "Weitere Kategorien"}</h2>
              <div className="d-flex flex-wrap gap-2">
                {siblings.map((r) => (
                  <a key={r.slug} href={`/kategorie/${r.slug}`} className="btn btn-sm btn-outline-secondary">{r.name}</a>
                ))}
                <a href="/kategorien" className="btn btn-sm btn-outline-primary">Alle Kategorien</a>
              </div>
            </section>
          )}
        </div>
      )}

      <div className="container">
        {/* SEO text block — was identical boilerplate (just {category.name}
            swapped in) across all ~200 category pages, which reads as
            near-duplicate thin content to Google at that scale. Now uses
            real per-category data this page already fetches (vendorCounts,
            products sorted ASC by price) so every page states genuine,
            differentiated facts instead — no new query, same data already
            proven correct by the rest of the page. */}
        <section className="mt-5 pt-4 border-top">
          <div className="row">
            <div className="col-12 col-md-8">
              <h2 className="h5 fw-bold">{category.name} günstig kaufen – Preisvergleich</h2>
              {products.length > 0 ? (
                <p className="text-muted small">
                  Auf Preisgucken.de vergleichen Sie aktuell <strong>{category.name}</strong>-Angebote von{" "}
                  {vendorCounts.length > 0 ? (
                    <>{vendorCounts.length} {vendorCounts.length === 1 ? "Händler" : "verschiedenen Händlern"}</>
                  ) : (
                    "mehreren deutschen Online-Shops"
                  )}
                  {" "}– bereits ab{" "}
                  <strong>{new Intl.NumberFormat("de-DE", { style: "currency", currency: "EUR" }).format(products[0].price)}</strong>.
                  Unsere Preissuchmaschine zeigt Ihnen tagesaktuelle Preise, damit Sie immer das
                  günstigste Angebot finden – kostenlos und ohne Anmeldung.
                </p>
              ) : (
                <p className="text-muted small">
                  Auf Preisgucken.de vergleichen Sie die Preise für <strong>{category.name}</strong> aus
                  hunderten deutschen Online-Shops. Unsere Preissuchmaschine zeigt Ihnen tagesaktuelle
                  Preise, damit Sie immer das günstigste Angebot finden – kostenlos und ohne Anmeldung.
                </p>
              )}
              <p className="text-muted small">
                Alle Preise verstehen sich inkl. MwSt. Preise können sich seit der letzten
                Aktualisierung geändert haben. Bitte prüfen Sie den aktuellen Preis beim
                jeweiligen Händler vor dem Kauf.
              </p>
            </div>
          </div>
        </section>
      </div>

      <Footer />
    </>
  );
}

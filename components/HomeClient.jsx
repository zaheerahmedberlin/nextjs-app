// components/HomeClient.jsx
"use client";

import { useState, useEffect, useRef, useMemo } from "react";
import Navbar from "@/components/Navbar";
import HeroSection from "@/components/HeroSection";
import Sidebar from "@/components/Sidebar";
import ProductGrid from "@/components/ProductGrid";
import Pagination from "@/components/Pagination";
import LastSeen from "@/components/LastSeen";
import LowestPriceSection from "@/components/LowestPriceSection";
import OffersSection from "@/components/OffersSection";
import NewsletterSection from "@/components/NewsletterSection";
import DealAlertBanner from "@/components/DealAlertBanner";
import Footer from "@/components/Footer";
import VendorStrip from "@/components/VendorStrip";
import ProductModal from "@/components/ProductModal";
import { safeJsonLd } from "@/lib/jsonLd";

// Resolve a category slug to its display name from the tree
function slugToName(tree, slug) {
  for (const parent of tree) {
    if (parent.slug === slug) return parent.name;
    for (const child of parent.children ?? []) {
      if (child.slug === slug) return child.name;
    }
  }
  return null;
}

// Finds a category node by slug at any depth (categories can nest deeper
// than one level, e.g. Mode & Accessories > Damenmode > Damenpullover).
function findCategoryNode(tree, slug) {
  for (const node of tree) {
    if (node.slug === slug) return node;
    const found = findCategoryNode(node.children ?? [], slug);
    if (found) return found;
  }
  return null;
}

export function formatPrice(value) {
  const n = parseFloat(value);
  if (isNaN(n)) return value;
  return new Intl.NumberFormat("de-DE", { style: "currency", currency: "EUR" }).format(n);
}

export function countdown(endDate) {
  const end = new Date(endDate);
  const diff = end - new Date();
  if (diff <= 0) return "Angebot beendet";
  const days = Math.floor(diff / (1000 * 60 * 60 * 24));
  const hours = Math.floor((diff / (1000 * 60 * 60)) % 24);
  return `Noch ${days}T ${hours}h`;
}

// Some feeds ship a generic "no photo" graphic as a normal image URL, so the
// database filter for empty images can't catch it. Known ones are listed here
// to keep them out of the curated homepage rows.
const PLACEHOLDER_IMAGES = ["0815.eu/ms-nav/media/656818926.jpg"];
const featured = (list = []) =>
  list.filter((p) => !PLACEHOLDER_IMAGES.some((x) => p.image?.includes(x))).slice(0, 6);

function buildItemListSchema(products) {
  return {
    "@context": "https://schema.org",
    "@type": "ItemList",
    name: "Günstigste Produkte – Preisvergleich Deutschland",
    description: "Die besten Preise im Vergleich auf Preisgucken.de",
    numberOfItems: products.length,
    itemListElement: products.slice(0, 20).map((p, i) => ({
      "@type": "ListItem",
      position: i + 1,
      item: {
        "@type": "Product",
        name: p.title,
        image: p.image || "https://www.preisgucken.de/placeholder.png",
        url: p.url,
        offers: {
          "@type": "Offer",
          price: p.price,
          priceCurrency: "EUR",
          availability: "https://schema.org/InStock",
          priceValidUntil: new Date(Date.now() + 7 * 86400000).toISOString().split("T")[0],
          seller: { "@type": "Organization", name: p.vendor || "Händler" },
        },
      },
    })),
  };
}

const breadcrumbSchema = {
  "@context": "https://schema.org",
  "@type": "BreadcrumbList",
  itemListElement: [
    { "@type": "ListItem", position: 1, name: "Startseite", item: "https://www.preisgucken.de" },
    { "@type": "ListItem", position: 2, name: "Preisvergleich", item: "https://www.preisgucken.de/preisvergleich" },
  ],
};

const faqSchema = {
  "@context": "https://schema.org",
  "@type": "FAQPage",
  mainEntity: [
    {
      "@type": "Question",
      name: "Wie funktioniert Preisgucken?",
      acceptedAnswer: {
        "@type": "Answer",
        text: "Preisgucken sammelt täglich Preise von großen deutschen Online-Shops und zeigt Ihnen auf einen Blick, wo ein Produkt gerade am günstigsten ist. Einfach Produkt suchen, Preise vergleichen und direkt zum günstigsten Anbieter klicken – kostenlos und ohne Anmeldung.",
      },
    },
    {
      "@type": "Question",
      name: "Ist Preisgucken kostenlos?",
      acceptedAnswer: {
        "@type": "Answer",
        text: "Ja, Preisgucken ist für Verbraucher vollständig kostenlos. Wir verdienen eine kleine Provision, wenn Sie über unsere Links einkaufen – für Sie entstehen dadurch keine Mehrkosten.",
      },
    },
    {
      "@type": "Question",
      name: "Wie aktuell sind die Preise?",
      acceptedAnswer: {
        "@type": "Answer",
        text: "Unsere Preise werden täglich automatisch aktualisiert. Da Preise sich kurzfristig ändern können, empfehlen wir, den aktuellen Preis vor dem Kauf noch einmal direkt beim Händler zu prüfen.",
      },
    },
    {
      "@type": "Question",
      name: "Kann ich benachrichtigt werden, wenn der Preis fällt?",
      acceptedAnswer: {
        "@type": "Answer",
        text: "Ja! Auf jeder Produktseite können Sie einen Preisalarm mit Ihrem Wunschpreis einrichten. Sobald der Preis auf oder unter Ihren Zielpreis fällt, informieren wir Sie automatisch per E-Mail.",
      },
    },
    {
      "@type": "Question",
      name: "Kann ich sehen, wie sich der Preis entwickelt hat?",
      acceptedAnswer: {
        "@type": "Answer",
        text: "Ja, zu jedem Produkt zeigen wir den Preisverlauf der letzten 30 Tage inklusive Tiefst-, Höchst- und aktuellem Preis – so erkennen Sie sofort, ob ein Angebot wirklich günstig ist.",
      },
    },
  ],
};

export default function HomeClient({ initialProducts = [], initialMaxPrice = 10000, initialAbsoluteMaxPrice = 10000, initialCategories = [], initialTotalProducts = 0 }) {
  const [products, setProducts]                         = useState(initialProducts);
  const [categories, setCategories]                     = useState(initialCategories);
  const [activeOffers, setActiveOffers]                 = useState([]);
  const [lowestPriceProducts, setLowestPriceProducts]   = useState([]);
  const [totalProducts, setTotalProducts]               = useState(initialTotalProducts);
  // Set only when a search+category combo returns 0 results but the same
  // search term matches something outside the active category filter —
  // lets the empty state explain *why* nothing showed up instead of
  // looking like the product just doesn't exist on the site at all.
  const [fallbackTotal, setFallbackTotal]                = useState(null);
  const [pageCount, setPageCount]                       = useState(1);
  const [lowestStartIndex, setLowestStartIndex]         = useState(0);
  const [isNavbarShrink, setIsNavbarShrink]             = useState(false);
  const [showAllProducts, setShowAllProducts]           = useState(false);
  const [newsletterToast, setNewsletterToast]           = useState("");
  const [elektronikProducts, setElektronikProducts]     = useState([]);
  const [gesundheitProducts, setGesundheitProducts]     = useState([]);
  const [moebelProducts, setMoebelProducts]             = useState([]);
  const [premiumProducts, setPremiumProducts]           = useState([]);
  const [modeProducts, setModeProducts]                 = useState([]);
  const [escooterProducts, setEscooterProducts]         = useState([]);
  const [selectedProduct, setSelectedProduct]           = useState(null);
  const [isLoading, setIsLoading]                       = useState(false);

  // Filters
  // ?q= and ?category= are read after mount (see the URL-filters effect below)
  // instead of through useSearchParams(). useSearchParams() makes Next.js bail
  // this whole component out to client-only rendering at build time, so the
  // server sent an empty shell: ~8 words, no <h1>, and no links at all (no
  // category links, no footer), which left Google with nothing to crawl.
  // Starting from empty filters keeps server and first client render identical.
  const [searchQuery, setSearchQuery]                   = useState("");
  const [selectedCategories, setSelectedCategories]     = useState([]);
  const [sortOption, setSortOption]                     = useState("relevance");
  const [maxPriceFilter, setMaxPriceFilter]             = useState(initialMaxPrice);
  const [defaultMaxPrice, setDefaultMaxPrice]           = useState(initialMaxPrice);
  const [absoluteMaxPrice, setAbsoluteMaxPrice]         = useState(initialAbsoluteMaxPrice);
  const [currentPage, setCurrentPage]                   = useState(1);
  const [showOutOfStock, setShowOutOfStock]             = useState(false);

  // Skip the first products fetch — we already have server-rendered initial products
  const isFirstMount = useRef(true);

  const visibleLowestCount = 6;

  // ── URL filters (?q=, ?category=) ───────────────────────────────
  // Comma-separated slugs match how the rest of the app builds category
  // query strings (e.g. "sofas,betten"). pendingUrlFilter tells the products
  // effect below to fetch immediately (no debounce) on the render that
  // follows, so a filtered deep link never flashes the unfiltered view.
  const pendingUrlFilter = useRef(false);
  // Set when the visitor lands on /?q=… — see compactHeader below.
  const [arrivedWithQuery, setArrivedWithQuery]         = useState(false);
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const q = params.get("q") ?? "";
    const cat = params.get("category");
    const cats = cat ? cat.split(",").map((x) => x.trim()).filter(Boolean) : [];
    if (!q && cats.length === 0) return;
    pendingUrlFilter.current = true;
    if (q) { setSearchQuery(q); setArrivedWithQuery(true); }
    if (cats.length) setSelectedCategories(cats);
  }, []);

  // ── Newsletter confirmation toast ──────────────────────────────
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const nl = params.get("newsletter");
    if (nl === "confirmed")         setNewsletterToast("confirmed");
    if (nl === "already-confirmed") setNewsletterToast("Du bist bereits angemeldet.");
    if (nl === "unsubscribed")      setNewsletterToast("Du wurdest erfolgreich abgemeldet.");
    if (nl === "unsubscribe-error") setNewsletterToast("Abmeldung fehlgeschlagen – bitte kontaktiere uns.");
    if (nl) window.history.replaceState({}, "", "/");
  }, []);

  // ── Init: fetch offers + featured category sections once ──────────
  useEffect(() => {
    // Featured category sections for homepage
    // Scoped to Laptops & Notebooks + PCs specifically, not the whole
    // Elektronik tree — that pulled in cheap cables/batteries ahead of the
    // laptops and gaming PCs this section is meant to showcase. minPrice
    // raised to 300 (from the sitewide-default 15) since real laptops/PCs
    // start around there — a lower floor just surfaces the cheapest
    // accessory that slipped into these categories, cheapest-first.
    // perVendorLimit=3 (not the usual 2) — only Acer DE and 0815 DE
    // currently sell in this category, so 2-per-vendor left the row at 4
    // items instead of 6, breaking the grid layout next to fuller sections.
    fetch("/api/products?category=laptops,pcs&sort=priceAsc&limit=8&inStockOnly=true&minPrice=300&perVendorLimit=4")
      .then((r) => r.json())
      .then((data) => setElektronikProducts(featured(data.products)))
      .catch(() => {});

    // minPrice raised to 200 (from the sitewide-default 15) — the two
    // cheapest items in this category are a handlebar bag and an
    // anti-theft lock, not scooters; a real scooter starts around 220.
    // perVendorLimit=3 — same reasoning as the Laptops+PCs section above,
    // only 2 vendors currently sell e-scooters.
    fetch("/api/products?category=e-scooter&sort=priceAsc&limit=6&inStockOnly=true&minPrice=200&perVendorLimit=3")
      .then((r) => r.json())
      .then((data) => setEscooterProducts(data.products || []))
      .catch(() => {});

    fetch("/api/products?category=gesundheit&sort=priceAsc&limit=6&inStockOnly=true&perVendorLimit=2")
      .then((r) => r.json())
      .then((data) => setGesundheitProducts(data.products || []))
      .catch(() => {});

    fetch("/api/products?category=sitzen&sort=priceAsc&limit=6&inStockOnly=true&perVendorLimit=2")
      .then((r) => r.json())
      .then((data) => setMoebelProducts(data.products || []))
      .catch(() => {});

    // perVendorLimit=3 — only 2 vendors are in premium_vendors right now
    // (Tsarbomba, SIRUI Optical), same 4-vs-6 row-layout issue as the
    // other sparse sections, found 2026-08-26.
    fetch("/api/products?premiumOnly=true&sort=priceDesc&limit=6&inStockOnly=true&perVendorLimit=3")
      .then((r) => r.json())
      .then((data) => setPremiumProducts(data.products || []))
      .catch(() => {});

    // Narrowed to exactly these 3 subcategories (not the whole Mode &
    // Accessories tree) — standard €15 floor is fine here since Blazer/
    // Damenhosen/Blusen don't include the jewelry/watch-parts/underwear
    // that made the broader category need a higher floor. Only 2 vendors
    // (Peter Hahn, LIKA) currently stock this exact combination —
    // perVendorLimit=3 (not the usual 2) to still fill a full 6-item row;
    // a 4-item row broke the desktop grid next to sections showing 6,
    // found 2026-08-26.
    fetch("/api/products?category=blazer,damenhosen,blusen&sort=priceAsc&limit=6&inStockOnly=true&minPrice=15&perVendorLimit=3")
      .then((r) => r.json())
      .then((data) => setModeProducts(data.products || []))
      .catch(() => {});

    // Offers from static file (optional)
    fetch("/offers.json")
      .then((r) => r.ok ? r.json() : [])
      .then((data) => {
        const today = new Date();
        setActiveOffers(
          data.filter((o) => {
            const start = new Date(o.offerStart);
            const end   = new Date(o.offerEnd);
            return start <= today && end >= today && o.type !== "Black Friday";
          })
        );
      })
      .catch(() => {});
  }, []);

  // ── Scroll: shrink navbar ──────────────────────────────────────
  // A single 150px threshold flips isNavbarShrink on every scroll event
  // that crosses it — since shrinking itself changes page layout (navbar
  // padding + the hero collapsing by up to 600px), a scroll position that
  // lands right near the boundary (trackpad momentum, slow wheel scroll)
  // can flip the state back and forth on consecutive events, visibly
  // blinking the hero/header search fields. A dead zone between the
  // collapse and expand thresholds gives it hysteresis so it can't flap.
  useEffect(() => {
    const handleScroll = () => {
      setIsNavbarShrink((prev) => {
        if (window.scrollY > 180) return true;
        if (window.scrollY < 120) return false;
        return prev;
      });
    };
    window.addEventListener("scroll", handleScroll);
    return () => window.removeEventListener("scroll", handleScroll);
  }, []);

  // ── Products: debounced fetch on any filter change ─────────────
  const debounceRef = useRef(null);
  useEffect(() => {
    if (isFirstMount.current) {
      isFirstMount.current = false;
      // The server-rendered initial products are always the generic
      // unfiltered homepage view (getInitialData() doesn't read the
      // request's URL) — only safe to reuse as-is when nothing from the
      // URL pre-populated a filter on load (e.g. /?category=elektronik or
      // /?q=sofa). Otherwise still need the real first fetch, or the page
      // shows the unfiltered SSR data while claiming to be filtered.
      if (!searchQuery && selectedCategories.length === 0) return;
      // Fetch immediately, skipping the debounce below — that debounce
      // exists to avoid firing on every keystroke while typing a search
      // query, which doesn't apply here: the filter arrived pre-set from
      // the URL (e.g. a category page's "Alle X-Angebote durchsuchen"
      // link), so delaying it just shows the generic SSR view for ~400ms
      // before snapping to the correct one — a visible flash of unrelated
      // products the debounce was never meant to cause.
      loadProducts();
      return;
    }
    if (pendingUrlFilter.current) {
      pendingUrlFilter.current = false;
      loadProducts();
      return;
    }
    clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(loadProducts, 400);
    return () => clearTimeout(debounceRef.current);
  }, [searchQuery, selectedCategories, maxPriceFilter, sortOption, currentPage,
      showOutOfStock, showAllProducts]);

  // Re-calibrate the price slider to whatever category is selected — a
  // single sitewide default is nearly useless for a category whose real
  // prices sit well above it (E-Scooter: products run €452-1499, but the
  // sitewide 95th percentile was €500, so moving the slider at all hid
  // every real scooter). Reads straight off the category tree already in
  // state (priceP95/priceMax, nightly-cron-computed — see
  // backfill_category_price_stats.py) — no network call, so this can just
  // run synchronously on every selection change, including the very first
  // render for a hard page-load of e.g. /?category=e-scooter. Free-text
  // search has no per-term precomputed stats (infinite possible terms), so
  // it keeps using the sitewide default rather than adding a live query.
  // With multiple categories selected, takes the max across their p95s/
  // maxes so the range covers whichever one needs the most headroom.
  useEffect(() => {
    if (selectedCategories.length === 0) {
      setDefaultMaxPrice(initialMaxPrice);
      setAbsoluteMaxPrice(initialAbsoluteMaxPrice);
      setMaxPriceFilter(initialMaxPrice);
      return;
    }
    const stats = selectedCategories
      .map((slug) => findCategoryNode(categories, slug))
      .filter(Boolean);
    if (stats.length === 0) return; // categories not loaded yet
    const p95s = stats.map((s) => s.priceP95).filter((v) => v != null);
    const maxes = stats.map((s) => s.priceMax).filter((v) => v != null);
    if (p95s.length === 0 && maxes.length === 0) return; // cron hasn't covered these yet
    const newMax = Math.ceil((Math.max(...p95s, ...maxes, 0) || initialMaxPrice) / 100) * 100;
    const newAbsoluteMax = Math.ceil((Math.max(...maxes, newMax) || newMax) / 100) * 100;
    setDefaultMaxPrice(newMax);
    setAbsoluteMaxPrice(newAbsoluteMax);
    // Reset to "untouched" for the new scope — same convention resetPage()
    // already applies to pagination on every filter change, so a leftover
    // price filter from a different category doesn't silently narrow this
    // one too.
    setMaxPriceFilter(newMax);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedCategories, categories]);

  // Equality, not >=, against defaultMaxPrice — the price box now accepts
  // values above the slider's default ceiling (e.g. filtering "under
  // €5000" for printers/servers), so ">= defaultMaxPrice" would wrongly
  // treat a deliberate high constraint as "untouched, no filter."
  const isDefaultView = !searchQuery && selectedCategories.length === 0 &&
    (maxPriceFilter === null || maxPriceFilter === defaultMaxPrice) &&
    !showOutOfStock && !showAllProducts;

  // Listings skip the large hero and show the header search straight away.
  // Deliberately not keyed on searchQuery: typing into the hero field would
  // then remove the field mid-word.
  const compactHeader = selectedCategories.length > 0 || arrivedWithQuery;

  async function loadProducts() {
    const params = new URLSearchParams({
      q:               searchQuery,
      sort:            isDefaultView ? "priceAsc" : sortOption,
      page:            currentPage,
      inStockOnly:     showOutOfStock ? "false" : "true",
      ...(isDefaultView && { limit: 12 }),
      // Floor for "Günstigste Angebote heute" — excludes trivially-priced
      // novelty items (greeting cards, vouchers, etc.) that are technically
      // cheapest but aren't genuine comparison-shopping deals.
      ...(isDefaultView && { minPrice: 15 }),
      // Cap each vendor to 2 of their own cheapest qualifying products
      // *before* ranking overall — done server-side via a window function,
      // since a client-side cap after fetching a small raw batch breaks
      // down once one vendor's catalog is large enough to fill that batch
      // almost entirely (as Voghion's 24k+ products did).
      ...(isDefaultView && { perVendorLimit: 2 }),
      // Keep this specific category out of the homepage's curated "cheapest
      // today" showcase — it stays fully browsable/searchable everywhere
      // else on the site, this only affects what gets featured here.
      ...(isDefaultView && { excludeCategory: "unterwaesche" }),
    });
    if (selectedCategories.length > 0) params.set("category", selectedCategories.join(","));
    if (maxPriceFilter > 0 && maxPriceFilter !== defaultMaxPrice) params.set("maxPrice", maxPriceFilter);


    setIsLoading(true);
    try {
      const res  = await fetch(`/api/products?${params}`);
      const data = await res.json();
      const displayed = data.products ?? [];
      setProducts(displayed);
      setTotalProducts(data.total ?? 0);
      setPageCount(data.pageCount ?? 1);
      setFallbackTotal(data.fallbackTotal ?? null);
    } catch (err) {
      console.error("loadProducts error:", err);
    } finally {
      setIsLoading(false);
    }
  }

  function resetPage() { setCurrentPage(1); setShowAllProducts(false); }

  async function openProduct(product) {
    try {
      if (window.gtag) {
        window.gtag("event", "select_item", {
          item_list_id: "price_compare",
          items: [{ item_id: product.id, item_name: product.title, price: product.price }],
        });
      }
      let seen = JSON.parse(localStorage.getItem("lastSeenProducts") || "[]");
      seen = seen.filter((p) => p.id !== product.id);
      seen.unshift({ id: product.id, title: product.title, image: product.image, price: product.price, vendor: product.vendor, url: product.url });
      if (seen.length > 12) seen = seen.slice(0, 12);
      localStorage.setItem("lastSeenProducts", JSON.stringify(seen));

      // Show modal with price history chart
      setSelectedProduct(product);
    } catch (e) {
      console.error(e);
    }
  }

  function handleBuy(product) {
    fetch("/api/track", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ productId: product.id, vendor: product.vendor, url: product.url }),
    }).catch(() => {});
  }

  const visibleLowestProducts = lowestPriceProducts.slice(lowestStartIndex, lowestStartIndex + visibleLowestCount);
  const itemListSchema = useMemo(() => buildItemListSchema(lowestPriceProducts), [lowestPriceProducts]);

  return (
    <>
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: safeJsonLd(itemListSchema) }} />
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: safeJsonLd(breadcrumbSchema) }} />
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: safeJsonLd(faqSchema) }} />

      {/* Newsletter confirmation toast */}
      {newsletterToast && (
        <div
          className="position-fixed bottom-0 end-0 m-3 shadow-lg"
          style={{ zIndex: 9999, maxWidth: 340 }}
        >
          {newsletterToast === "confirmed" ? (
            <div className="card border-0" style={{ background: "#1A3A6B", color: "#fff", borderRadius: 12 }}>
              <div className="card-body p-3">
                <button className="btn-close btn-close-white float-end" onClick={() => setNewsletterToast("")} />
                <p className="fw-bold mb-1" style={{ fontSize: 15 }}>✅ E-Mail bestätigt!</p>
                <p className="mb-3" style={{ fontSize: 13, opacity: 0.85 }}>
                  Du erhältst ab jetzt unseren Newsletter. Kennst du jemanden der auch sparen will?
                </p>
                <div className="d-flex gap-2">
                  <a
                    href={`https://wa.me/?text=${encodeURIComponent("Hey! 👋\n\nIch spare Geld mit preisgucken.de – kostenloser Preisvergleich für deutsche Online-Shops.\n\nMeld dich für den Newsletter an:\n👉 https://www.preisgucken.de/#newsletter\n\nKostenlos & kein Spam!")}`}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="btn btn-sm fw-semibold flex-fill"
                    style={{ background: "#25D366", color: "#fff", borderRadius: 8, fontSize: 13 }}
                  >
                    WhatsApp teilen
                  </a>
                  <a
                    href={`mailto:?subject=Preise%20vergleichen%20%26%20sparen%20–%20preisgucken.de&body=${encodeURIComponent("Hey!\n\nIch spare Geld mit preisgucken.de – kostenloser Preisvergleich für deutsche Online-Shops.\n\nMeld dich für den Newsletter an:\nhttps://www.preisgucken.de/#newsletter\n\nKostenlos & kein Spam!")}`}
                    className="btn btn-sm fw-semibold flex-fill"
                    style={{ background: "rgba(255,255,255,0.15)", color: "#fff", borderRadius: 8, fontSize: 13 }}
                  >
                    Per E-Mail
                  </a>
                </div>
              </div>
            </div>
          ) : (
            <div
              className="alert mb-0"
              style={{ borderRadius: 10 }}
              role="alert"
            >
              {newsletterToast}
              <button className="btn-close ms-3 float-end" onClick={() => setNewsletterToast("")} />
            </div>
          )}
        </div>
      )}

      <Navbar
        isNavbarShrink={isNavbarShrink || compactHeader}
        searchQuery={searchQuery}
        setSearchQuery={(v) => { setSearchQuery(v); resetPage(); }}
        setCurrentPage={setCurrentPage}
      />

      {!compactHeader && (
        <div style={{ maxHeight: isNavbarShrink ? "0" : "600px", overflow: "hidden", transition: "max-height 0.3s ease" }}>
          <HeroSection
            searchQuery={searchQuery}
            setSearchQuery={(v) => { setSearchQuery(v); resetPage(); }}
            setCurrentPage={setCurrentPage}
          />
        </div>
      )}

      <nav aria-label="breadcrumb" className="container-fluid px-3 pt-2">
        <ol className="breadcrumb mb-0 small" itemScope itemType="https://schema.org/BreadcrumbList">
          <li className="breadcrumb-item" itemProp="itemListElement" itemScope itemType="https://schema.org/ListItem">
            <a href="/" itemProp="item"><span itemProp="name">Startseite</span></a>
            <meta itemProp="position" content="1" />
          </li>
          <li className="breadcrumb-item active" itemProp="itemListElement" itemScope itemType="https://schema.org/ListItem">
            <span itemProp="name">
              {selectedCategories.length === 1 ? (slugToName(categories, selectedCategories[0]) ?? selectedCategories[0]) : "Preisvergleich"}
            </span>
            <meta itemProp="position" content="2" />
          </li>
        </ol>
      </nav>

      <div className="container-fluid p-3">
        <div className="row">
          {/* Desktop: sidebar sits beside the products, same as before. */}
          <div className="d-none d-md-block col-md-3 col-lg-2 mb-3 mb-md-0">
            <Sidebar
              categories={categories}
              selectedCategories={selectedCategories}
              setSelectedCategories={(v) => { setSelectedCategories(v); resetPage(); }}
              maxPriceFilter={maxPriceFilter ?? defaultMaxPrice}
              setMaxPriceFilter={(v) => { setMaxPriceFilter(v); resetPage(); }}
              defaultMaxPrice={defaultMaxPrice}
              absoluteMaxPrice={absoluteMaxPrice}
              formatPrice={formatPrice}
              showOutOfStock={showOutOfStock}
              setShowOutOfStock={(v) => { setShowOutOfStock(v); resetPage(); }}
            />
          </div>

          {/* Mobile: same filters, tucked behind a toggle instead of
              rendering full-width above every homepage section. */}
          <div className="offcanvas offcanvas-start d-md-none d-flex flex-column" tabIndex="-1" id="mobileFilterOffcanvas" aria-labelledby="mobileFilterOffcanvasLabel">
            <div className="offcanvas-header border-bottom">
              <h5 className="offcanvas-title fw-bold" id="mobileFilterOffcanvasLabel">Filter &amp; Kategorien</h5>
              <button type="button" className="btn-close" data-bs-dismiss="offcanvas" aria-label="Schließen"></button>
            </div>
            <div className="offcanvas-body p-0">
              <div className="p-3">
                <Sidebar
                  categories={categories}
                  selectedCategories={selectedCategories}
                  setSelectedCategories={(v) => { setSelectedCategories(v); resetPage(); }}
                  maxPriceFilter={maxPriceFilter ?? defaultMaxPrice}
                  setMaxPriceFilter={(v) => { setMaxPriceFilter(v); resetPage(); }}
                  defaultMaxPrice={defaultMaxPrice}
                  absoluteMaxPrice={absoluteMaxPrice}
                  formatPrice={formatPrice}
                  showOutOfStock={showOutOfStock}
                  setShowOutOfStock={(v) => { setShowOutOfStock(v); resetPage(); }}
                />
              </div>
            </div>
            {/* Sticky footer — the offcanvas covers the results behind it,
                so without this the count only becomes visible once the
                drawer is manually dismissed. Live count + one tap to apply. */}
            <div className="border-top p-3 bg-white">
              <button
                type="button"
                className="btn btn-brand w-100"
                data-bs-dismiss="offcanvas"
              >
                {isLoading
                  ? "Ergebnisse werden geladen…"
                  : isDefaultView
                    ? "Ergebnisse anzeigen"
                    : `${totalProducts.toLocaleString("de-DE")} Ergebnisse anzeigen`}
              </button>
            </div>
          </div>

          <main className="col-12 col-md-9 col-lg-10" role="main">
            {/* Exactly one h1 per state: the hero (HeroSection) renders the page's h1 in the
                default view; in the compact search/filter view the hero is hidden, so this
                heading is the h1 there and a plain h2 otherwise (it used to be a second h1). */}
            {(() => {
              const Heading = compactHeader ? "h1" : "h2";
              return (
            <Heading className="visually-hidden">
              Preisvergleich Deutschland – Günstige Preise für{" "}
              {selectedCategories.length > 0 ? selectedCategories.map((s) => slugToName(categories, s) ?? s).join(", ") : "alle Produkte"}
            </Heading>
              );
            })()}

            <button
              type="button"
              className="btn btn-outline-primary w-100 mb-3 d-md-none d-flex align-items-center justify-content-center gap-2"
              data-bs-toggle="offcanvas"
              data-bs-target="#mobileFilterOffcanvas"
              aria-controls="mobileFilterOffcanvas"
            >
              <i className="bi bi-sliders"></i>
              Filter &amp; Kategorien
              {selectedCategories.length > 0 && (
                <span className="badge rounded-pill" style={{ background: "var(--pg-blue)" }}>{selectedCategories.length}</span>
              )}
            </button>

            <div className="d-flex flex-wrap align-items-center gap-2 mb-3">
              {!isDefaultView && (
                <p className="text-muted small mb-0">
                  <strong>{totalProducts.toLocaleString("de-DE")}</strong> Produkte gefunden
                </p>
              )}
              <div className="ms-auto" style={{ display: isDefaultView ? "none" : undefined }}>
                <label htmlFor="sortSelect" className="visually-hidden">Sortierung</label>
                <select
                  id="sortSelect"
                  value={sortOption}
                  onChange={(e) => { setSortOption(e.target.value); resetPage(); }}
                  className="form-select"
                  style={{ minWidth: 200 }}
                  aria-label="Produkte sortieren"
                >
                  <option value="relevance">Sortieren nach: Relevanz</option>
                  <option value="priceAsc">Preis: Niedrig → Hoch</option>
                  <option value="priceDesc">Preis: Hoch → Niedrig</option>
                </select>
              </div>
            </div>

            {/* Filtered/search view: results grid goes right up top, same as always.
                Default view (nobody has searched or filtered yet): the curated
                category showcases below take this top slot instead — a wall of
                whatever's structurally cheapest across the whole catalog (mostly
                batteries, cables, toner right now) isn't a great first thing to
                show a new visitor. The cheapest-price grid still exists in
                default view, just demoted to the bottom of the curated stack
                instead of hidden behind a click — see the block further down. */}
            {!isDefaultView && (
              <>
                {!isLoading && products.length === 0 && fallbackTotal > 0 && (
                  <div className="alert alert-info d-flex flex-wrap align-items-center justify-content-between gap-2 mb-3">
                    <span>
                      <strong>0 Ergebnisse</strong> für „{searchQuery}" in{" "}
                      {selectedCategories.map((s) => slugToName(categories, s) ?? s).join(", ")} —{" "}
                      {fallbackTotal.toLocaleString("de-DE")} Treffer in anderen Kategorien.
                    </span>
                    <button
                      className="btn btn-sm btn-brand"
                      onClick={() => { setSelectedCategories([]); resetPage(); }}
                    >
                      Alle Kategorien durchsuchen →
                    </button>
                  </div>
                )}

                <ProductGrid products={products} onOpenProduct={openProduct} onBuy={handleBuy} formatPrice={formatPrice} isLoading={isLoading} />
              </>
            )}

            {isDefaultView && elektronikProducts.length > 0 && (
              <div className="mt-5">
                <div className="d-flex align-items-center justify-content-between mb-3">
                  <h2 className="h6 fw-bold mb-0">⚡ Top Elektronik-Deals</h2>
                  <button
                    className="btn btn-link btn-sm p-0 text-decoration-none"
                    onClick={() => { setSelectedCategories(["elektronik"]); resetPage(); }}
                  >
                    Alle Elektronik →
                  </button>
                </div>
                <ProductGrid products={elektronikProducts} onOpenProduct={openProduct} onBuy={handleBuy} formatPrice={formatPrice} isLoading={false} />
              </div>
            )}

            {isDefaultView && escooterProducts.length > 0 && (
              <div className="mt-5">
                <div className="d-flex align-items-center justify-content-between mb-3">
                  <h2 className="h6 fw-bold mb-0">🛴 Top E-Scooter Deals</h2>
                  <button
                    className="btn btn-link btn-sm p-0 text-decoration-none"
                    onClick={() => { setSelectedCategories(["e-scooter"]); resetPage(); }}
                  >
                    Alle E-Scooter →
                  </button>
                </div>
                <ProductGrid products={escooterProducts} onOpenProduct={openProduct} onBuy={handleBuy} formatPrice={formatPrice} isLoading={false} />
              </div>
            )}

            {isDefaultView && moebelProducts.length > 0 && (
              <div className="mt-5">
                <div className="d-flex align-items-center justify-content-between mb-3">
                  <h2 className="h6 fw-bold mb-0">🛋️ Sofas & Sessel</h2>
                  <button
                    className="btn btn-link btn-sm p-0 text-decoration-none"
                    onClick={() => { setSelectedCategories(["sitzen"]); resetPage(); }}
                  >
                    Alle ansehen →
                  </button>
                </div>
                <ProductGrid products={moebelProducts} onOpenProduct={openProduct} onBuy={handleBuy} formatPrice={formatPrice} isLoading={false} />
              </div>
            )}

            {isDefaultView && premiumProducts.length > 0 && (
              <div className="mt-5">
                <div className="d-flex align-items-center justify-content-between mb-3">
                  <h2 className="h6 fw-bold mb-0">💎 Premium Highlights</h2>
                </div>
                <ProductGrid products={premiumProducts} onOpenProduct={openProduct} onBuy={handleBuy} formatPrice={formatPrice} isLoading={false} />
              </div>
            )}

            {isDefaultView && gesundheitProducts.length > 0 && (
              <div className="mt-5">
                <div className="d-flex align-items-center justify-content-between mb-3">
                  <h2 className="h6 fw-bold mb-0">💊 Gesundheit & Pflege</h2>
                  <button
                    className="btn btn-link btn-sm p-0 text-decoration-none"
                    onClick={() => { setSelectedCategories(["gesundheit"]); resetPage(); }}
                  >
                    Alle Gesundheit →
                  </button>
                </div>
                <ProductGrid products={gesundheitProducts} onOpenProduct={openProduct} onBuy={handleBuy} formatPrice={formatPrice} isLoading={false} />
              </div>
            )}

            {isDefaultView && modeProducts.length > 0 && (
              <div className="mt-5">
                <div className="d-flex align-items-center justify-content-between mb-3">
                  <h2 className="h6 fw-bold mb-0">👗 Blazer, Hosen & Blusen</h2>
                  <button
                    className="btn btn-link btn-sm p-0 text-decoration-none"
                    onClick={() => { setSelectedCategories(["blazer", "damenhosen", "blusen"]); resetPage(); }}
                  >
                    Alle Damenmode →
                  </button>
                </div>
                <ProductGrid products={modeProducts} onOpenProduct={openProduct} onBuy={handleBuy} formatPrice={formatPrice} isLoading={false} />
              </div>
            )}

            {isDefaultView && (
              <div className="mt-5">
                <div className="mb-3">
                  <h2 className="h6 fw-bold text-muted mb-3">🔥 Günstigste Angebote heute</h2>
                </div>
                <ProductGrid products={products} onOpenProduct={openProduct} onBuy={handleBuy} formatPrice={formatPrice} isLoading={isLoading} />
              </div>
            )}

            {isDefaultView && !isLoading && (
              <div className="text-center my-5">
                {/* Category quick-links */}
                <div className="d-flex flex-wrap justify-content-center gap-2 mb-4">
                  {categories.filter(c => (c.children?.reduce((s,k)=>s+k.productCount,0)||c.productCount)>0).slice(0,8).map(cat => (
                    <button
                      key={cat.slug}
                      className="btn btn-outline-secondary btn-sm"
                      onClick={() => { setSelectedCategories([cat.slug]); resetPage(); setShowAllProducts(false); }}
                    >
                      {cat.name}
                    </button>
                  ))}
                </div>
                <button
                  className="btn btn-primary px-4"
                  onClick={() => setShowAllProducts(true)}
                >
                  Alle Produkte anzeigen →
                </button>
              </div>
            )}

            {!isDefaultView && (
              <Pagination currentPage={currentPage} pageCount={pageCount} setCurrentPage={setCurrentPage} />
            )}

            {/* Below the results on purpose: above them it pushed the first
                products off a phone screen. */}
            <DealAlertBanner
              searchQuery={searchQuery}
              categorySlug={selectedCategories[0] ?? null}
              categoryName={selectedCategories[0] ? slugToName(categories, selectedCategories[0]) : null}
              maxPrice={maxPriceFilter !== defaultMaxPrice ? maxPriceFilter : null}
            />

            <LastSeen onOpenProduct={openProduct} />

            <LowestPriceSection
              visibleLowestProducts={visibleLowestProducts}
              lowestStartIndex={lowestStartIndex}
              setLowestStartIndex={setLowestStartIndex}
              lowestPriceProductsLength={lowestPriceProducts.length}
              visibleLowestCount={visibleLowestCount}
              onOpenProduct={openProduct}
            />

            <OffersSection activeOffers={activeOffers} countdown={countdown} />

            {/* ── SEO editorial block ── */}
            <section className="mt-5 pt-4 border-top" aria-label="Über Preisgucken">
              <div className="row">
                <div className="col-12 col-md-4 mb-3">
                  <h2 className="h6 fw-bold">Preise vergleichen &amp; sparen</h2>
                  <p className="text-muted small">
                    Preisgucken<sup style={{ fontSize: "0.6em" }}>™</sup> ist Ihr kostenloser <strong>Preisvergleich für Deutschland</strong>.
                    Wir zeigen Ihnen tagesaktuelle Preise aus deutschen Online-Shops – damit Sie
                    immer den günstigsten Preis finden.
                  </p>
                </div>
                <div className="col-12 col-md-4 mb-3">
                  <h2 className="h6 fw-bold">Kategorien im Vergleich</h2>
                  <p className="text-muted small">
                    Von <a href="/kategorie/elektronik" className="text-muted">Elektronik</a> über{" "}
                    <a href="/kategorie/schlafen" className="text-muted">Möbel &amp; Schlafen</a> bis{" "}
                    <a href="/kategorie/sitzen" className="text-muted">Sitzen &amp; Liegen</a> –
                    vergleichen Sie Preise in allen Produktkategorien und sparen Sie beim
                    Online-Einkauf.
                  </p>
                </div>
                <div className="col-12 col-md-4 mb-3">
                  <h2 className="h6 fw-bold">Wie funktioniert der Preisvergleich?</h2>
                  <p className="text-muted small">
                    Einfach Produkt suchen, Preise vergleichen, zum günstigsten Anbieter
                    weiterklicken – fertig. Preisgucken ist kostenlos und ohne Anmeldung nutzbar.
                  </p>
                </div>
              </div>
            </section>

            {/* ── FAQ section (matches FAQPage schema above) ── */}
            <section className="mt-4 pt-4 border-top" aria-label="Häufige Fragen" itemScope itemType="https://schema.org/FAQPage">
              <h2 className="h5 fw-bold mb-3">Häufige Fragen zum Preisvergleich</h2>
              <div className="row g-3">
                {[
                  { q: "Wie funktioniert Preisgucken?",   a: "Preisgucken sammelt täglich Preise von großen deutschen Online-Shops und zeigt Ihnen auf einen Blick, wo ein Produkt gerade am günstigsten ist. Einfach Produkt suchen, Preise vergleichen und direkt zum günstigsten Anbieter klicken – kostenlos und ohne Anmeldung." },
                  { q: "Ist Preisgucken kostenlos?",      a: "Ja, Preisgucken ist für Verbraucher vollständig kostenlos. Wir verdienen eine kleine Provision, wenn Sie über unsere Links einkaufen – für Sie entstehen dadurch keine Mehrkosten." },
                  { q: "Wie aktuell sind die Preise?",    a: "Unsere Preise werden täglich automatisch aktualisiert. Da Preise sich kurzfristig ändern können, empfehlen wir, den aktuellen Preis vor dem Kauf noch einmal direkt beim Händler zu prüfen." },
                  { q: "Kann ich benachrichtigt werden, wenn der Preis fällt?", a: "Ja! Auf jeder Produktseite können Sie einen Preisalarm mit Ihrem Wunschpreis einrichten. Sobald der Preis auf oder unter Ihren Zielpreis fällt, informieren wir Sie automatisch per E-Mail." },
                  { q: "Kann ich sehen, wie sich der Preis entwickelt hat?", a: "Ja, zu jedem Produkt zeigen wir den Preisverlauf der letzten 30 Tage inklusive Tiefst-, Höchst- und aktuellem Preis – so erkennen Sie sofort, ob ein Angebot wirklich günstig ist." },
                ].map(({ q, a }) => (
                  <div key={q} className="col-12 col-md-6" itemScope itemType="https://schema.org/Question" itemProp="mainEntity">
                    <h3 className="h6 fw-semibold mb-1" itemProp="name">{q}</h3>
                    <div itemScope itemType="https://schema.org/Answer" itemProp="acceptedAnswer">
                      <p className="text-muted small mb-0" itemProp="text">{a}</p>
                    </div>
                  </div>
                ))}
              </div>
            </section>
          </main>
        </div>
      </div>

      <NewsletterSection />
      <Footer />
      <VendorStrip />

      <ProductModal
        product={selectedProduct}
        onClose={() => setSelectedProduct(null)}
        onBuy={handleBuy}
      />
    </>
  );
}

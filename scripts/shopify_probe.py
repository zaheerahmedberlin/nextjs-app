"""Read-only diagnostic: why does Shopify answer 429 to the server?

Since 2026-12-03 the nightly refresh_shopify_vendors.py gets HTTP 429 on the
very first page for Tsarbomba and Sparkle GmbH (the same URLs answer 200 from a
laptop), and 5 retries over 5 minutes never cleared it. This sends a handful of
single requests, a few seconds apart, in different shapes and prints only the
status code and non-sensitive response headers, so a rate limit can be told
apart from an address ban or a bot-protection page. Writes nothing; prints no
IP address (the Actions log of this repo is public).
"""
import time
import urllib.error
import urllib.request

SITES = {"Tsarbomba": "https://tsarbomba.com", "Sparkle GmbH": "https://www.heyhappiness.com"}
CHROME = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
SHOW = ("retry-after", "server", "cf-ray", "cf-cache-status", "x-shopify-stage", "x-sorting-hat-shopid",
        "x-shopid", "content-type", "x-request-id", "via", "x-cache", "x-frame-options", "set-cookie")

# (label, path, headers)
VARIANTS = [
    ("script request (page 1)", "/products.json?limit=250&page=1",
     {"User-Agent": CHROME, "Accept": "application/json"}),
    ("small page", "/products.json?limit=1", {"User-Agent": CHROME, "Accept": "application/json"}),
    ("other path /collections/all", "/collections/all/products.json?limit=1",
     {"User-Agent": CHROME, "Accept": "application/json"}),
    ("browser-like headers", "/products.json?limit=1",
     {"User-Agent": CHROME, "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
      "Accept-Language": "de-DE,de;q=0.9,en;q=0.8", "Accept-Encoding": "identity",
      "Referer": "https://www.google.com/"}),
    ("plain curl UA", "/products.json?limit=1", {"User-Agent": "curl/8.5.0", "Accept": "*/*"}),
    ("home page", "/", {"User-Agent": CHROME, "Accept": "text/html"}),
]


def probe(base, label, path, headers):
    req = urllib.request.Request(base + path, headers=headers)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            status, hdrs, body = resp.status, resp.headers, resp.read(200)
    except urllib.error.HTTPError as e:
        status, hdrs, body = e.code, e.headers, e.read(200)
    except Exception as e:
        print(f"  {label}: ERROR {type(e).__name__}: {e}")
        return
    shown = {k: (hdrs.get(k) or "")[:60] for k in SHOW if hdrs.get(k)}
    # cookies can carry ids; only say whether one was set
    if "set-cookie" in shown:
        shown["set-cookie"] = "(set)"
    snippet = body.decode("utf-8", "replace").replace("\n", " ")[:120]
    print(f"  {label}: HTTP {status} in {time.time() - t0:.1f}s | {shown} | body: {snippet!r}")


def main():
    for name, base in SITES.items():
        print(f"\n== {name}")
        for label, path, headers in VARIANTS:
            probe(base, label, path, headers)
            time.sleep(4)
        # once more the way the script asks, to see whether time alone changed anything
        probe(base, "script request again after the above", *VARIANTS[0][1:])


if __name__ == "__main__":
    main()

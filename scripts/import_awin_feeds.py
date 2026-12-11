#!/usr/bin/env python3
"""
Daily AWIN product feed importer.
Loops all vendors with a feed_url and upserts products into the DB.
"""
import csv
import gzip
import hashlib
import html
import io
import os
import re
import sys
import time
import urllib.error
import urllib.request
import psycopg2
from psycopg2.extras import execute_values

BATCH_SIZE = 500

DATABASE_URL = os.environ.get("RAILWAY_DATABASE_URL") or os.environ.get("DATABASE_URL")

CATEGORY_KEYWORDS = {
    # Checked before 4 ("tisch") — "Tischanschlussfeld" (a desk-mounted
    # cable/connectivity hub, an IT accessory) legitimately starts with the
    # word "Tisch", so the word-boundary check on the generic "tisch"
    # keyword still matches it and wrongly filed it as a table. Found
    # 2026-08-26 sitting in Laptops & Notebooks — a separate bug (below)
    # unrelated to this one, but both surfaced auditing the same homepage
    # section.
    122: ["notebookkühler", "notebook kühler", "dockingmodul", "tischanschlussfeld"],
    # Checked before 7 ("bad") — some vendors nest baby scales under their
    # own "Badezimmer"/"Badzubehör" merchandising path (e.g. DeubaXXL:
    # "Möbel & Wohnen > Badezimmer > Badzubehör > Baby- & Personenwaagen"),
    # and naive substring matching on "bad" would otherwise catch it before
    # this more specific rule gets a chance. Pointed at 52 (Baby World, the
    # *parent*) until 2026-08-26 — a parent category should never carry
    # direct product assignments; moved to the Pflege & Baden child.
    214: ["babywaage"],
    # Checked before 87 ("herren"/"hemd") — GERMENS titles like "Hemd Bluse
    # Damen ..." contain both "damen" and "hemd", so the more specific
    # gender needs first crack. GERMENS's merchant_category is blank for
    # every row, so title is the only signal available.
    61: ["damen"],
    # "hemd"/"hemden" alone (no explicit gender) is GERMENS's men's shirt
    # line under a different naming style (e.g. "Sommerhemden STOP NOW!",
    # "Langarmhemd ..." vs. the explicitly-labeled "Herrenhemden ...") —
    # same product family, just inconsistent titling from the vendor.
    # "langarmhemd"/"kurzarmhemd"/"sommerhemd" are listed separately
    # because _keyword_starts_a_word only matches "hemd" at the front of
    # a compound — these titles put it at the *end* (Langarm+hemd,
    # Kurzarm+hemd, Sommer+hemd), which German compounding does just as
    # often as the leading form. Found 2026-08-16: 180 GERMENS shirts
    # sitting in Sonstiges instead of Herrenmode because of this.
    # "t shirt" is GERMENS's gender-unlabeled artfashion T-shirt line
    # ("Coole T Shirts ...", "Bedruckte T Shirts ..."). Found 2026-08-16:
    # same gap as the Langarmhemd bug above — no keyword covered it at
    # all, so these fell straight through to Sonstiges.
    87: ["herren", "männer", "hemd", "langarmhemd", "kurzarmhemd", "sommerhemd", "t shirt"],
    # GERMENS silk scarves — wearable fashion accessories, but placed in
    # Wohntextilien (home textiles) per explicit user decision on
    # 2026-08-16 despite the mismatch, since no scarf-specific category
    # exists yet. No keyword covered these at all before, so they fell
    # through to Sonstiges and the nightly sync kept undoing the manual
    # DB fix that moved them.
    71: ["seidentuch", "seidenschal", "wolltuch"],
    # GERMENS socks — new dedicated category created 2026-08-16, same
    # no-keyword-at-all gap as the scarves above. "socken"/"socke " (not
    # the bare word "socke") because that's also a prefix of "Sockel"
    # ("CPU Sockel AM4", "Sockel-Eckstück") — caught before push by
    # checking real 0815 titles, not left to reset something new.
    169: ["socken", "socke "],
    # BlazeVideo (feed_url vendor) titles their trail/wildlife cameras and
    # solar-kit accessories under a generic "Elektronik" merchant_category,
    # and some solar-kit titles also say "Outdoor" — must be checked before
    # 8 below or "outdoor" wins first. Found 2026-08-17: 22 products
    # scattered across Elektronik/Outdoor/Gartenmöbel/Leuchten instead of
    # grouped with the site's existing Überwachungskameras (78) category
    # (ieGeek/Imou security cameras).
    78: ["wildkamera", "wildtierkamera", "jagdkamera", "fotofalle"],
    36: ["garten", "terrasse", "balkon", "sonnenschirm", "pflanzk", "gartenmöbel"],
    8:  ["pool", "outdoor", "sport", "fahrrad", "camping", "freizeit"],
    5:  ["leuchte", "lampe", "licht", "led"],
    6:  ["küche", "kochen", "grill", "backen"],
    4:  ["tisch", "esstisch", "couchtisch", "schreibtisch"],
    2:  ["sofa", "couch", "sessel", "stuhl", "sitzen"],
    1:  ["bett", "matratze", "schlafen", "kissen", "decke"],
    3:  ["schrank", "regal", "kommode", "sideboard", "aufbewahrung"],
    7:  ["bad", "dusche", "sanitär", "waschbecken"],
    41: ["vitamin", "nahrungsergänzung", "supplement", "gesundheit", "booster"],
    27: ["elektronik", "computer", "laptop", "smartphone", "tablet"],
}

def _keyword_starts_a_word(keyword, text):
    """True if `keyword` appears at the start of a word in `text` — i.e. not
    preceded by another letter. German compounds always lead with the
    category word (Damenhose, Gartenmöbelset), they never bury it mid-word,
    so a plain substring check has real false positives: "Fundament"
    contains "damen" ("fun-damen-t"), miscategorizing greenhouse-foundation
    products as Damenmode. No trailing boundary is required, since
    compound suffixes (the "hose" in "Damenhose") are exactly what a
    plain substring check is supposed to still catch."""
    return re.search(rf"(?:^|[^a-zäöüß]){re.escape(keyword)}", text) is not None

def guess_category(merchant_category, title):
    text = (merchant_category + " " + title).lower()
    for cat_id, keywords in CATEGORY_KEYWORDS.items():
        if any(_keyword_starts_a_word(kw, text) for kw in keywords):
            return cat_id
    return 9  # Sonstiges

# ── Vendor-specific overrides ────────────────────────────────────────────────
# The generic keyword guesser above is too coarse for some vendors — either
# it misclassifies them (e.g. "Armband" matches nothing, falls to Sonstiges)
# or the vendor needs content excluded (Voghion's marketplace feed includes
# Vape/Sex Products, not appropriate for a general-audience site and, for
# Vape specifically, a German advertising/age-verification regulatory risk).
# Ported from the one-off onboarding scripts in the scraper repo — keep in
# sync with import_voghion.py / import_smartwatcharmbaender.py there if the
# category taxonomy changes.

VOGHION_EXCLUDED_TOP_LEVEL = {"vape", "sex products"}

# Some explicit-content leaf categories hide under an otherwise normal
# top-level path (e.g. "Underwear & Sleepwears/Women's Intimates/Sexy
# lingerie") and would slip past the top-level check above. Matched
# against the full lowercased product_type string. "Plus Size Lingerie"
# under the same top-level was checked and is ordinary clothing, not
# excluded.
VOGHION_EXCLUDED_SUBSTRINGS = {"sexy lingerie"}

# Voghion's own product_type taxonomy is unreliable for flagging explicit
# content — the same explicit item can land under any ordinary-looking
# leaf category (seen so far: "Sexy lingerie" AND "Bra & Brief Sets" for
# equally explicit items). These title keywords were checked against the
# full feed and matched zero non-explicit products, unlike generic terms
# like "sexy" alone (also used on ordinary dresses/tops).
VOGHION_EXCLUDED_TITLE_SUBSTRINGS = {"porno", "erotisch", "ouvert", "ohne schritt", "offenem schritt"}

VOGHION_CATEGORY_RULES = [
    # Schuhe (90) subtree
    ("men's shoes", 91),
    ("women's shoes", 92),
    ("athletic shoes", 93),
    ("mother & kids/children's shoes", 166),  # Kinderschuhe — must precede the generic "shoes" fallback below
    ("shoes", 91),  # generic shoes fallback -> Herrenschuhe (majority of raw volume is men's)

    # Schmuck (80) subtree
    # "earring" MUST be checked before "rings": the string "earrings"
    # itself contains "rings" as a substring, so every single Earrings
    # leaf was matching "rings" first and landing in Ringe(84) instead
    # of Ohrringe(81). Found 2026-08-11 in the scraper-repo copy of this
    # logic; this embedded copy still had the old buggy order until
    # 2026-08-16, since nothing had kept the two in sync.
    ("earring", 81),
    ("rings", 84),
    ("necklace", 82),
    ("bracelet", 83),
    ("anklet", 85),
    ("jewelry sets", 86),  # leaf-only match — see LEAF_ONLY_KEYWORDS below
    ("jewelry", 80),

    # Uhren (79)
    ("watches", 79),

    # Baby World (52) — "Mother & Kids" bundles genuine infant-care with
    # children's clothing, shoes, and toys. These specific rules must
    # come first; the blanket "mother & kids" fallback below still
    # catches genuine infant-care items. Ported 2026-08-16 from the
    # scraper-repo fix (found 2026-08-15) — this embedded copy still had
    # only the blanket rule, so the nightly sync kept re-routing kids'
    # shoes/clothing/toys back into Baby World every night.
    ("mother & kids/baby girls' clothing", 165),      # Kinderbekleidung
    ("mother & kids/baby boys' clothing", 165),
    ("mother & kids/toddler boys clothing", 165),
    ("mother & kids/toddler girls clothing", 165),
    ("mother & kids/matching family outfits", 165),
    ("mother & kids/activity & entertainment", 137),  # Spielzeug
    ("mother & kids", 52),

    # Damenmode (61) subtree -- MUST precede Herrenmode below: "men's
    # clothing" is a literal substring of "women's clothing", so
    # checking it first (the original order) silently routed every
    # "Women's Clothing/..." product_type into Herrenmode(87). Same
    # substring-collision pattern as "earring" vs "rings" above; found
    # 2026-10-04 via 538 real "Damen..." titles sitting in Herrenmode
    # (124 of them jackets specifically), all Voghion Global.
    ("women's clothing/tops", 64),
    ("women's clothing/dress", 62),
    ("women's clothing/party wear", 62),
    ("women's clothing/sets/shorts", 67),
    ("women's clothing/sets", 62),
    ("women's clothing", 61),

    # Herrenmode (87) subtree
    ("suits & blazers", 88),
    ("hoodies", 89),
    ("men's sets", 89),
    ("men's clothing", 87),

    # Handyzubehör (94)
    ("cellphones & telecommunications", 94),
    ("computer & office", 94),

    # Taschen & Koffer (95)
    ("luggage & bags", 95),

    # Unterwäsche (96)
    ("underwear", 96),

    # Consumer electronics generic -> Elektronik
    ("consumer electronics", 27),

    # Home Appliances/* — despite the name, entirely personal-care/small
    # household electronics (hair trimmers/dryers/shavers, fans), not
    # kitchen gear. Personal Care items don't fit Gesundheit & Pflege
    # either (that's medical/mobility-aid focused, not beauty/grooming).
    ("home appliances/personal care", 9),   # Sonstiges
    ("home appliances", 27),                # Elektronik (generic fallback)
]

# Keywords that must match the taxonomy path's LEAF segment exactly, not
# just appear anywhere in the path. Voghion nests unrelated leaves like
# "Tie Clips & Cufflinks" under a parent GROUP labeled "Jewelry Sets &
# More", so a plain substring match on "jewelry sets" wrongly swept
# those into Schmucksets(86) too. Found 2026-08-11 in the scraper-repo
# copy; ported here 2026-08-16 since this embedded copy never had it.
VOGHION_LEAF_ONLY_KEYWORDS = {"jewelry sets"}

# Dowinx is a single-product-line vendor (gaming/office chairs) whose
# feed has no usable merchant_category and titles like "Cute Series
# LS-6655" or "Luxury Series LS-66D89D" that don't contain "chair" or
# "stuhl" at all — the generic keyword map defaulted every row to
# Sonstiges. Found 2026-08-16: this vendor has feed_url set, so the
# nightly sync was silently re-undoing a manual DB fix every night.
# A handful of titles really are accessories, not chairs, and stay in
# Sonstiges since there's no dedicated category for them yet.
# "desk footrest"/"underdesk footrest" (not the bare word "footrest")
# because real chairs like "Dowinx Chair LS-66D89C with Extended
# Footrest Brown" also contain "footrest" as a built-in feature —
# found 2026-08-16, the bare-word version excluded 10 genuine chairs.
DOWINX_NON_CHAIR_SUBSTRINGS = ("desk footrest", "underdesk footrest", "glasses", "chair mat", "chair castors")

def guess_dowinx_category(_category_text, title=None):
    title_lower = (title or "").lower()
    if "gaming desk" in title_lower:
        return 26  # Schreibtische — the "L-Shaped Cute Gaming Desk" line
    if any(s in title_lower for s in DOWINX_NON_CHAIR_SUBSTRINGS):
        return 9  # Sonstiges
    return 17  # Sessel

def guess_voghion_category(product_type, title=None):
    pt = product_type.lower()
    t = (title or "").lower()

    # Voghion's "cellphones & telecommunications" product_type is a single
    # blanket bucket covering phone cases, watch bands, chargers, AND (for
    # this marketplace-style feed) actual counterfeit/generic phone and
    # tablet listings all at once — title-level detail the product_type
    # field doesn't carry. Checked before the coarse product_type rule
    # below. Found 2026-08-25 while sorting Handy & Tablet sitewide: 1,878
    # of 3,003 non-ESR products in that category were plain cases/covers,
    # not accessories in the electronics sense (user: a case isn't
    # electronics). Reuses the same PHONE_CASE_KEYWORDS list — same product
    # type, same rule.
    if "band für apple watch" in t or re.search(r"apple watch \d+ \w+ m[gb] (s/m|m/l|m\b)", t):
        return 98  # Smartwatch-Armbänder
    if any(k in t for k in PHONE_CASE_KEYWORDS):
        return 200  # Handyhüllen
    # A handful of genuine complete-device listings (not accessories) hide
    # in this bucket too — deliberately exact-substring, not a broad
    # "smartphone"/"tablet" keyword, since those words appear constantly in
    # real accessory titles ("Halterung für Smartphones") and a loose
    # keyword match swallowed almost the entire category on the first pass.
    if "android-gaming-tablet" in t or "tablet-pc" in t or ("tablet computer" in t and "android" in t):
        return 32  # Tablets & Zubehör
    if re.search(r"\bsmartphone\b.*(neues modell|hd-display|dual-sim)", t) or "ultra 7,3-zoll-smartphone" in t:
        return 28  # Smartphones
    # Explicitly says "for older children" despite living in the Mother &
    # Kids taxonomy that would otherwise fall through to the blanket
    # ("mother & kids", 52) rule below — found 2026-08-26 sitting as a
    # direct product on the Baby World *parent*.
    if "für ältere kinder" in t or "ältere kinder" in t:
        return 165  # Kinderbekleidung
    # Scarves/wraps -- German-language titles ("Jersey-Schal für Damen",
    # "Kaschmirschal", "Muslimisches Kopftuch") with no matching
    # product_type rule below, found 2026-09-24 via a real user-reported
    # example sitting in Sonstiges. No dedicated scarf category exists
    # sitewide, so these route to the general Accessoires bucket (also
    # used by Peter Hahn's "accessoires" product_type).
    if any(k in t for k in ("schal", "kopftuch", "schleier")):
        return 70  # Accessoires

    leaf = pt.rsplit("/", 1)[-1].strip()
    for keyword, cat_id in VOGHION_CATEGORY_RULES:
        if keyword in VOGHION_LEAF_ONLY_KEYWORDS:
            if leaf == keyword:
                return cat_id
            continue
        if keyword in pt:
            return cat_id
    return 9  # Sonstiges

# Peter Hahn leaves the standard merchant_category column blank, but its
# feed supports AWIN's extended "product_type" field with a genuine
# "Damen > ..." / "Herren > ..." / "Wohnen > ..." hierarchy — the vendor
# sells both genders (not women's-only, despite the AWIN program being
# named "Hochwertige Damenmode"). Title keywords and brand names both
# proved unreliable here: most titles carry no gender word at all, and
# the same brands (including the "Peter Hahn" house label itself) sell
# both men's and women's lines under one name. product_type is real
# per-product ground truth, not a guess.
# Second-level product_type -> category id, built from the real distinct
# values found in the feed (not a guess). Reuses whatever subcategory
# already existed under Damenmode/Herrenmode/Mode & Accessories when the
# name matched closely enough (e.g. Damen "Hosen" -> existing Damenhosen),
# and adds new ones only where nothing fit.
PETERHAHN_DAMEN_SUBCATEGORY = {
    "hosen": 66,             # Damenhosen
    "pullover": 99,          # Damenpullover
    "blusen": 57,            # Blusen (top-level, shared)
    "shirts": 100,           # Damenshirts
    "schuhe": 92,            # Damenschuhe
    "jeans": 101,            # Damenjeans
    "wäsche": 96,            # Unterwäsche (top-level, shared)
    "strickjacken": 69,      # Strickwaren
    "jacken & mäntel": 68,   # Jacken & Mäntel (renamed from Mäntel)
    "kleider": 62,           # Kleider
    "röcke": 63,             # Röcke
    "blazer": 102,           # Blazer
    "accessoires": 70,       # Accessoires
    "twinsets": 103,         # Twinsets
    "westen": 104,           # Westen
    "bademode": 105,         # Bademode
    "lederbekleidung": 106,  # Lederbekleidung
}
PETERHAHN_HERREN_SUBCATEGORY = {
    "shirts": 58,             # T-Shirts
    "pullover": 107,          # Herrenpullover
    "hosen": 59,              # Hosen
    "wäsche": 96,             # Unterwäsche (top-level, shared)
    "jacken & mäntel": 108,   # Herrenjacken
    "strickjacken": 109,      # Herrenstrickjacken
    "hemden": 56,             # Hemden
    "jeans": 110,             # Herrenjeans
    "sakkos": 88,             # Anzüge (folded — both are formal jackets)
}

def guess_peterhahn_category(category_text, _title=None):
    parts = [p.strip() for p in category_text.split(">")]
    top_level = parts[0].lower() if parts else ""
    sub_level = parts[1].lower() if len(parts) > 1 else ""
    if top_level == "herren":
        return PETERHAHN_HERREN_SUBCATEGORY.get(sub_level, 87)  # fallback: Herrenmode
    if top_level == "damen":
        return PETERHAHN_DAMEN_SUBCATEGORY.get(sub_level, 61)  # fallback: Damenmode
    return 9  # Wohnen (home textiles) and anything unrecognized -> Sonstiges

# DeubaXXL has feed_url set but had no vendor override at all, so the
# nightly sync fell back to the generic guess_category() — which has no
# keyword covering Sessel(17), Spielzeug(137), Baby-Ausstattung(168), or
# Auto & Fahrzeugzubehör(144), so it defaulted everything to Sonstiges.
# Found 2026-08-16: every manual DB fix made to DeubaXXL products this
# session (chairs, toys, baby gear, car parts) was silently undone by
# the 2am run. Title-only, same approach as the pre-existing standalone
# fix_deubaxxx_categories.py in the scraper repo (merchant_category is
# not reliably populated for this vendor) — today's specific product
# lines are checked first since they're more precise than that script's
# broad keyword buckets, which stays as the fallback for everything else.
# Each entry: (category_id, [keywords]) — first match wins.
DEUBAXXL_CATEGORY_RULES = [
    # Root-cause fix (2026-08-17): this whole file had been running from a
    # months-stale `develop` branch — GitHub Actions schedule triggers use
    # the repo's default branch, which was `develop`, not `main` where every
    # fix in this file actually landed. Default branch switched to `main`;
    # this block is the backlog of DeubaXXL titles that piled up in
    # Sonstiges as a result, audited against all 456 real Sonstiges rows
    # for this vendor with zero left unmatched.
    (150, ["fenstergriff", "handlauf", "treppengeländer", "eingangsgeländer"]),  # Beschläge & Schlösser
    (144, ["auffahrrampe", "bremsscheibenschloss", "kofferraumtasche", "ölabsaugpumpe",
           "parkplatzsperre", "fahrradanhänger", "fahrrad-montageständer", "fahrradständer",
           "fahrradtasche", "felgen-reinigungsbürste", "rollentrainer fahrrad",
           "batterieladegerät", "fahrradschloss"]),  # Auto & Fahrzeugzubehör
    (95,  ["hartschalenkoffer", "reisetasche", "koffer set", "wasserdichte tasche",
           "einkaufstrolley"]),  # Taschen & Koffer
    (119, ["häcksler", "unkrautbrenner", "elektrischer hochentaster", "laubsauger",
           "rasensprenger", "rasenwalze", "schubkarre", "schubkarrenrad", "mähroboter garage",
           "doppel-fadenspule", "streuwagen", "freischneider"]),  # Gartengeräte
    (146, ["heringe", "festzelt"]),  # Zelte & Markisen
    (36,  ["rankhilfe", "rosenbogen", "rosensäule", "pflanzenschutzhaube",
           "ausgießer"]),  # Gartenmöbel
    (38,  ["ampelschirm", "schirmständer"]),  # Sonnenschirme
    (137, ["adventskalender", "sandkasten", "schaukeltier", "kindersitzgruppe", "schwibbogen",
           "weihnachtskugeln", "stuntscooter", "kinderdreirad"]),  # Spielzeug — ride-on toy, not baby gear
    (168, ["lernturm"]),  # Baby-Ausstattung — nursery/kitchen furniture aid
    (41,  ["digitale personenwaage", "elektrischer fußwärmer", "heimtrainer fahrrad",
           "erste hilfe-medizinschrank", "medizinschrank", "arzneischrank"]),  # Gesundheit
    (118, ["knieschoner"]),  # Arbeitskleidung & Arbeitsschutz
    (175, ["heizdecke", "kuscheldecke"]),  # Schlafen > Decken
    (3,   ["mülleimer", "elektrischer möbeltresor", "elektrischer tresor",
           "elektr möbeltresor"]),  # Aufbewahrung
    (6,   ["holzkohlebriketts", "nudelmaschine", "schüsselset", "teegläser", "teekanne",
           "wurstfüller", "spülmaschine"]),  # Küche
    (145, ["nass- trockensauger", "waschsauger", "staubsaugerbeutel",
           "staubwedel", "heizkörperbürste"]),  # Reinigung & Wäsche
    (140, ["funkwanduhr", "retrolook bahnhofsuhr", "wandhalter", "zugluftstopper"]),  # Wohnaccessoires
    (139, ["teleskopschublade"]),  # Möbelbeschläge
    (148, ["digitaler messschieber"]),  # Messwerkzeuge
    (115, ["beil", "spaltaxt", "spaltkeil", "arbeitsbock", "holzsägebock", "trockenbauschleifer",
           "farbsprühgerät", "automatik kabeltrommel", "dachrinnenschutzgitter",
           "stahl türspanner", "zargenspanner", "tauchpumpe", "ersatz-klingen", "cuttermesser",
           "doppel-stahlzylinder", "hochdruck luftpumpe", "trapezblech",
           "bodenanker"]),  # Werkzeug & Heimwerken
    (8,   ["abdeckplane", "pool", "schwimmliege", "schwimmring", "insektenhotel", "komposter",
           "feuerschale", "feuerstelle", "paravent", "gerätehaus", "geräteschuppen",
           "doppelstegplatten", "fahnenmast", "flagge", "holzfliese", "nordic walking",
           "schlauchstück", "schlauchverbinder", "tropfschlauch", "wasserschlauchaufroller",
           "wassertester", "wasser tester", "wasser messgerät", "druckwächter", "dosierschwimmer",
           "variolux schnellkupplung", "elektrische fliegenklatsche", "sackkarre",
           "sackkarrenrad", "seilwinde", "treppenkarre", "gummiauflage", "getränkekühler",
           "getränkehalter", "lay-z-spa", "sandfilter", "sandfilfteranlage", "eisspikes",
           "auflagenbox", "spanngummi", "pumpensteuerung"]),  # Outdoor
    # Today's session fixes (2026-08-16), most specific first.
    (144, ["wagenheber", "felgenbaum", "gummiauflage wagenheber", "kofferraumschutz",
           "autoschutzdecke", "autositzbezug", "kfz-montageliege", "metallkanister",
           "reifenregal", "starthilfekabel", "anhängerschloss"]),
    (17,  ["gaming stuhl", "gaming chair", "gaming-sessel", "gaming-stuhl",
           "bürostuhl", "büro-stuhl", "office chair", "rollhocker"]),
    # SPIELWERK kids' foam play mat — not the generic gym/floor mats below.
    (137, ["puzzlematte 86-tlg", "tipi spielzelt", "multifunktionales kinderdreirad",
           "spielküche", "aufblasbare weihnachtsdeko", "aufblasbarer weihnachtsmann",
           "plüschtier", "kuscheltier"]),
    (213, ["babyfußsack", "bollerwagen"]),  # Kinderwagen & Unterwegs
    (31,  ["mobile klimaanlage"]),  # Elektronik > Klima > Kühlen & Gefrieren
    (173, ["luftentfeuchter"]),     # Elektronik > Klima
    # Elektronik > Klima > Heizung — new category created 2026-08-16.
    (174, ["heizlüfter", "heizstrahler", "elektrischer kamin", "elektrischer wandkamin",
           "elektrischer doppeltür-kamin"]),
    (115, ["druckluft", "werkzeugkoffer", "schraubendreherset", "werkzeugwand", "crimpzange",
           "rohrreinigungsset", "pinselset", "sortimentskasten", "werkzeug", "nietzange",
           "magnetleiste", "drehmomentschlüssel", "heißluftpistole", "schlagtacker",
           "elektrotacker", "maßband", "abschleppstange", "tackerklammern",
           "abisolierzange"]),  # Werkzeug & Heimwerken
    (171, ["hundetransportbox", "hunderampe", "hundebox"]),  # Tierbedarf > Hunde
    (172, ["kratzbaum", "katzenhaus", "katzentransportbox", "katzenrucksack"]),  # Tierbedarf > Katzen
    (170, ["hasenstall", "kaninchenstall", "freilaufgehege", "hühnerstall"]),  # Tierbedarf (generic)
    # Must precede the generic "regal" -> Aufbewahrung(3) rule below,
    # which would otherwise catch these first and miss the more
    # specific Regale(22) subcategory.
    (22,  ["schwerlastregal", "schwerlasteckregal", "schwerlast- und eckregal"]),
    # Baseline, ported from fix_deubaxxx_categories.py (scraper repo) —
    # keep in sync there if the category taxonomy changes. Was one blanket
    # rule dumping everything (including "babywaage", caught by the bare
    # "baby" substring) straight onto the Baby World *parent* (52) — a
    # parent category should never carry direct product assignments.
    # Split by real content type across the subcategories created
    # 2026-08-25/26, 2026-08-26 cleanup.
    (214, ["babywaage"]),                        # Pflege & Baden — checked before bare "baby" below
    (213, ["kinderwagen", "buggy"]),              # Kinderwagen & Unterwegs
    (212, ["kinderbet", "babywiege"]),            # Kinderzimmer
    (137, ["kinderfahrrad", "laufrad"]),          # Spielzeug — ride-on toys
    (168, ["baby"]),                              # Baby-Ausstattung — generic catch-all
    (41,  ["puzzlematte", "bodenschutz", "basketballkorb", "hantelbank", "hanteln", "fitness",
           "massag", "blutdruck", "heizkissen", "rollator", "gehhilfe", "orthopäd"]),
    (36,  ["gartenmöbel", "gartenmoebel", "garten-lounge", "gartenset", "loungeset", "garten-set",
           "gartentisch", "gartenbank", "gartenliege", "liegestuhl", "sonnenlieg", "hängematte",
           "haengematte", "pavillon", "hollywoodschaukel", "pflanzkübel", "pflanzkasten", "hochbeet",
           "blumenkübel", "blumentopf", "blumenkasten", "beeteinfassung", "rankgitter", "sichtschutz",
           "wäschespinne", "briefkasten"]),
    (37,  ["gartenstuhl", "gartenstühle", "klappstuhl", "stapelstuhl"]),
    (8,   ["garten", "outdoor", "terrasse", "balkon", "sonnenschirm", "rasenm", "gewächshaus", "trampolin"]),
    (5,   ["leuchte", "lampe", "licht", "led", "stehlampe", "tischlampe", "wandlampe", "hängelampe",
           "deckenlampe", "lichterkette", "fluter", "solar"]),
    (3,   ["regal", "aufbewahrungsbox", "aufbewahrung", "sideboard", "truhe", "aktenschrank"]),
    (20,  ["kleiderschrank", "garderobe", "garderobenschrank"]),
    (21,  ["kommode", "schubladenkommode"]),
    (22,  ["standregal", "wandregal", "bücherregal", "schuhregal"]),
    (6,   ["küche", "kueche", "kaffeemaschine", "wasserkocher", "geschirrspüler", "kühlschrank",
           "kuehlschrank", "mikrowelle", "toaster", "mixer", "entsafter", "grill", "fritteuse",
           "backofen", "sandwichmaker"]),
    (1,   ["bett", "matratze", "kopfkissen", "bettdecke", "bettwäsche", "lattenrost", "klappbett", "schlafsof"]),
    (7,   ["bad", "dusche", "waschbecken", "badezimmer", "badmöbel", "badschrank", "wc", "toilette", "badewanne"]),
    (25,  ["couchtisch"]),
    (24,  ["esstisch"]),
    (4,   ["tisch", "beistelltisch", "schreibtisch", "klapptisch", "bartisch"]),
    (16,  ["sofa", "couch", "ecksofa", "schlafsofa"]),
    (17,  ["sessel", "relaxstuhl", "fernsehsessel"]),
    (2,   ["stuhl", "hocker", "sitzbank"]),
]

def guess_deubaxxl_category(_category_text, title=None):
    t = (title or "").lower()
    for cat_id, keywords in DEUBAXXL_CATEGORY_RULES:
        if any(kw in t for kw in keywords):
            return cat_id
    return 9  # Sonstiges

# Centa-Star DE is a bedding-only vendor. Blanket/duvet and pillow
# product lines are covered here — mattress toppers and covers found
# 2026-08-16 still need their own category and are left at the
# Sonstiges fallback for now.
CENTASTAR_DECKEN_KEYWORDS = ["winterdecke", "sommerdecke", "ganzjahresdecke",
                             "vierjahreszeitendecke", "wohndecke", "gesteppt"]
# "kissen" alone isn't used here — it's already a generic-classifier
# keyword, but only matches when it STARTS a word (see
# _keyword_starts_a_word), and "Kopfkissen"/"Nackenstützkissen" have it
# as a compound suffix instead — same bug class as Langarmhemd.
CENTASTAR_KISSEN_KEYWORDS = ["kopfkissen", "nackenstützkissen", "seitenschläferkissen",
                             "stillkissen", "kissenbezug", "kissenhülle", "seitenkissen",
                             "jerseybezug für recharge"]
# Product-line names with no "kissen" in the title at all — verified
# against each product's description (all confirmed Kopfkissen or
# Nackenstützkissen lines) before adding, 2026-08-16.
CENTASTAR_KISSEN_PRODUCT_LINES = ["classic supersoft", "comfort exquisit variabel",
                                  "comfort soft soft", "golf von alaska soft"]

def guess_centastar_category(category_text, title=None):
    t = (title or "").lower()
    if any(kw in t for kw in CENTASTAR_DECKEN_KEYWORDS):
        return 175  # Schlafen > Decken
    if any(kw in t for kw in CENTASTAR_KISSEN_KEYWORDS) or any(kw in t for kw in CENTASTAR_KISSEN_PRODUCT_LINES):
        return 176  # Schlafen > Kissen
    # Fall through to the generic classifier instead of hardcoding
    # Sonstiges — titles like "Bettwäsche ..." and "... Matratzenauflage"
    # already route correctly via its "bett"/"matratze"/"kissen" rules
    # (bucket 1). A hardcoded fallback here would have reset those
    # already-correct products on the next sync.
    return guess_category(category_text, title)

# ESR Tech (EU) — Darwin/Google Shopping feed, sells almost nothing but
# mobile/tablet accessories, but the generic guesser has no rule for that
# at all: English product_type text like "Electronics > Communications >
# Telephony > Mobile Phone Accessories > Mobile Phone Cases" never matches
# any German keyword in CATEGORY_KEYWORDS, so most rows fell through to
# Sonstiges (9), and the "Computer Accessories"-labeled rows (keyboards,
# PDA cases, mice) matched "computer" and landed on the bare Elektronik
# parent (27) instead of a real leaf category. Found 2026-08-25, one
# nightly sync after onboarding — it had already silently overwritten the
# hand-done categorization from the import.
#
# Cases/covers/wallets are routed to the standalone Handyhüllen category
# (200) rather than Handy & Tablet (94) — a protective case isn't
# electronics, per explicit user decision 2026-08-25. Genuine electronics
# accessories (screen/keyboard protectors, chargers, power banks, stylus
# pens, camera lens attachments) stay in Handy & Tablet.
PHONE_CASE_KEYWORDS = ["case", "wallet", "cover", "sleeve", "hülle"]

def guess_esr_category(category_text, title=None):
    text = ((category_text or "") + " " + (title or "")).lower()
    if "watch band" in text:
        return 98  # Smartwatch-Armbänder
    if "vehicle" in text:
        return 144  # Auto & Fahrzeugzubehör
    if any(kw in text for kw in PHONE_CASE_KEYWORDS):
        return 200  # Handyhüllen
    return 94  # Handy & Tablet

# Cosmetière — classic AWIN feed, merchant_category is a clean, well-
# organized German taxonomy (unlike ESR's English Darwin format), but the
# generic guesser's CATEGORY_KEYWORDS has no cosmetics rules at all, so
# every row would fall straight to Sonstiges on the next sync without an
# override — same failure mode as ESR, caught before it happened this time.
#
# "Erotik" (66 rows: lubricants, intimate items) is skipped outright, not
# routed anywhere — same German-advertising-law call as Voghion's Vape/Sex
# Products exclusion, not appropriate for a general-audience site.
#
# "Make-up" and "Kinder & Babys" are single blanket merchant_category
# buckets covering several genuinely different product types each — split
# by title keyword (incl. Spanish terms — the feed's product names mix
# English/German/Spanish). "Kinder & Babys" items with "Case"/"Bag" in the
# title looked like a backpack-vs-toiletries split at first glance, but
# they're all cosmetic gift sets *packaged in* a themed bag/case (e.g.
# "Mustela Baby-Boy Jungle Toiletry Bag Case 5 Pcs"), not standalone
# luggage — confirmed by full-title review before shipping, not left as
# an assumption. All of it stays in Baby-Ausstattung.
COSMETIERE_NAIL_KW = ["nail", "nagel", "esmalte"]
COSMETIERE_LIP_KW = ["lip", "lippen", "labial", "barra de labios", "lápiz de labios"]
COSMETIERE_EYE_KW = ["mascara", "eyeliner", "eyeshadow", "lidschatten", "wimperntusche",
                      "eye brow", "eyebrow", "augenbrauen", "eye ", "eyelash", "false lash",
                      "wimper", "delineador", "pestañas", "sombra de ojos", "rimel"]
COSMETIERE_FACE_KW = ["foundation", "concealer", "puder", "powder", "rouge", "blush",
                       "bronzer", "contour", "primer", "make-up base", "bb cream",
                       "cc cream", "colorete"]

COSMETIERE_CATEGORY_MAP = {
    "Haare": 157,            # Haarpflege
    "Hygiene": 156,          # Körperpflege
    "Körperkosmetik": 156,   # Körperpflege
    "Gesundheit": 41,        # Gesundheit & Pflege
    "Ernährung": 41,
    "Sporternährung": 41,
    "Haustiere": 170,        # Tierbedarf
    "Homecare": 145,         # Reinigung & Wäsche — household paper/cleaning, not cosmetics
    "Gesichtskosmetik": 155, # Gesichtspflege
    "Parfums": 201,          # Parfüm (new)
    "Sonnenpflege": 203,     # Sonnenschutz (new)
    "Brillen": 204,          # Brillen (new, under Mode & Accessories)
}

def guess_cosmetiere_category(merchant_category, title=None):
    if merchant_category in COSMETIERE_CATEGORY_MAP:
        return COSMETIERE_CATEGORY_MAP[merchant_category]
    if merchant_category == "Make-up":
        t = (title or "").lower()
        if any(k in t for k in COSMETIERE_NAIL_KW):
            return 202  # Nägel (new)
        if any(k in t for k in COSMETIERE_LIP_KW):
            return 154  # Lippen
        if any(k in t for k in COSMETIERE_EYE_KW):
            return 153  # Make-up Augen
        return 152  # Make-up Gesicht (also the default for unmatched Make-up)
    if merchant_category == "Kinder & Babys":
        return 168  # Baby-Ausstattung
    return 9  # Mode/Wines/Sport stray rows (1 each) + anything unexpected

# isinwheel.DE — classic AWIN feed, but merchant_category is a single
# uniform value ("Cycling") on every row with zero discriminating power,
# so this override is title-only. The feed mixes three genuinely
# different product lines under that one label: adult street-legal
# e-scooters, children's electric ride-on toys (ages 3-12), and e-bikes
# — plus, unrelated to any of those, a small run of home-fitness walking
# pads. Researched against idealo.de's live category structure before
# creating new categories, 2026-08-25: idealo files e-bikes under
# Fahrräder > E-Bikes (a bicycle subtype, not grouped with scooters) and
# treadmills under Fitness & Krafttraining > Laufbänder (its own
# vertical, unrelated to e-mobility) — this site's new categories (205-208)
# mirror that structure.
def guess_isinwheel_category(_merchant_category, title=None):
    t = (title or "").lower()
    if "kinder" in t or "jungen" in t or "minispider" in t or ("s4" in t and "roller" in t) or ("s7" in t and "roller" in t):
        return 137  # Spielzeug — ages 3-12, not the adult E-Scooter category
    if "laufband" in t:
        return 208  # Laufbänder
    if "e-bike" in t or "e-mountainbike" in t or "e-fatbike" in t or "fatbike" in t:
        return 206  # E-Bikes
    return 180  # E-Scooter (incl. the E-Scooter battery spare part)

def guess_toputure_category(_merchant_category, title=None):
    # Toputure US — single-brand home-fitness vendor (treadmills, walking
    # pads, exercise bikes). 'teb'/'exercise bike'/'cycle' catches the
    # TEB-series bikes (new Heimtrainer category, 265); everything else
    # (TP-series treadmills/walking pads, EU-plug accessory packs,
    # lubricant, mats, bundles) goes to the existing Laufbänder (208).
    t = (title or "").lower()
    if "teb" in t or "exercise bike" in t or "cycle" in t:
        return 265  # Heimtrainer (new)
    return 208  # Laufbänder

def guess_ihoverboard_category(_merchant_category, title=None):
    # iHoverboard DE — had no vendor override at all before, so it ran on
    # the generic guess_category() fallback, which matched 'LED' inside
    # titles like 'iHoverboard H8 LED Hoverboard' and routed most of the
    # catalog into Leuchten (Lighting). Fixed once as a one-off manual
    # UPDATE (2026-09-17/18), but the next nightly awin-fast sync
    # silently undid it by re-running the same generic guesser on every
    # row -- same durability gap as the Aliva pharmacy categorization.
    # This makes the fix durable: it's now the vendor's own category_fn,
    # so every future sync re-applies it instead of overwriting it.
    t = (title or "").lower()
    if "e-scooter" in t:
        return 180  # E-Scooter
    if "hoverboard" in t:
        return 243  # Hoverboards
    if "e-bike" in t:
        return 206  # E-Bikes
    return 180  # E-Scooter (accessories/spares with no clear keyword)

# Aliva Apotheke DE — had no vendor override at all (35,962 products, by
# far the largest vendor without one). A 23-rule keyword classifier was
# validated across 3 dry-run iterations and applied as a one-off manual
# UPDATE moving 18,105 products out of the generic Sonstiges bucket
# (2026-09-14ish). Confirmed 2026-09-19 that it had almost completely
# reverted: the next few nightly awin-fast syncs re-ran the generic
# guess_category() fallback on every row and scattered thousands of
# pharmacy products into completely unrelated categories (2,803 into
# Elektronik, 349 into Bad, 320 into Outdoor, 196 into Herrenmode) —
# same durability gap as iHoverboard, just two orders of magnitude
# larger. This makes the validated rules the vendor's own category_fn
# so every future sync re-applies them instead of overwriting them.
ALIVA_RULES = [
    (256, ['katheter', 'beinbeutel', 'inkontinenz', 'urinbeutel', 'vorlage', 'stoma', 'windelhose', 'tribag', 'urinalkond', 'sekretbeutel', ' seni ']),
    (244, ['globuli', 'dilution', 'weleda', 'wala ', 'urtinktur', 'schüssler', 'komplexmittel', ' d6 ', ' d12 ', ' d30 ', ' d4 ', ' d200 ', 'ledum', 'arnica', 'nux vomica', 'bachblüten', 'homaccord', 'injeel', 'spenglersan']),
    (261, ['kondom', 'gleitgel', 'verhütung', 'femidom', 'intimwaschlotion', 'sagella', 'vaginal']),
    (248, ['pflaster', 'kompresse', 'verband', 'binde', 'mullbinde', 'elastomull', 'fixierbinde', 'wundschnellverband', 'zinkleimbinde', 'tg fix', 'es-kompressen', 'wund pad', 'wundpad', 'wundverb', 'tamponade', 'alkoholtupfer', 'tupfer', 'wundfolie']),
    (246, ['erkältung', 'hustensaft', 'grippal', 'immunsystem', 'halsschmerz', 'lutschtabletten', 'hustenstiller', 'bronchial', 'coldex']),
    (253, ['schmerzgel', 'bandage', 'bort ', 'gelenkschmerz', 'rückenschmerz', 'orthese', 'bandagen', 'kniebandage', 'sprunggelenk', 'schmerztablette', 'ibuprofen', 'unterarmkrücke', 'krücke']),
    (251, ['augentropfen', 'nasenspray', 'ohrentropfen', 'kontaktlinsen', 'augencreme', 'augensalbe', 'nasenpflege']),
    (247, ['abführ', 'verstopfung', 'durchfall', 'magensäure', 'reflux', 'darmflora', 'probiotika', 'blähung', 'sodbrennen', 'galletropfen', 'galle']),
    (250, ['zahnpasta', 'mundspülung', 'zahnbürste', 'zahncreme', 'mundwasser', 'zahnfleisch']),
    (254, ['blutdruck', 'cholesterin', 'diabetes', 'blutzucker']),
    (252, ['schwangerschaft', 'menstruation', 'wechseljahre']),
    (255, ['baby', 'säugling', 'schnuller', 'nutrini', 'kinderwaage', 'windeln']),
    (259, [' hund ', ' katze ', 'hunde-', 'katzen-', 'tierarznei']),
    (260, ['handschuhe', 'desinfektion', 'einmalhandschuhe', 'mundschutz', 'kanüle', 'spritze steril', 'ampuwa', 'infusionslösung', 'injektionslösung']),
    (257, ['shampoo', 'fußcreme', 'fußpflege', 'nagelpflege', 'hornhaut']),
    (249, ['creme', 'gesichtscreme', 'lotion', 'salbe', 'balsam', ' gel ', 'serum', 'handcreme', 'hautschutzschaum']),
    (245, ['kapseln', 'vitamin', 'calcium', 'magnesi', 'zink ', 'multivitamin', 'omega-3', 'eisen ', 'nahrungsergänzung', 'gerstengras', 'sanddorn', 'fresubin', 'jonosteril']),
    (258, [' tee ', 'filterbeutel', 'kräutertee', 'früchtetee']),
    (47, ['blutdruckmessgerät', 'visomat', 'manschette']),
    (48, ['heizkissen']),
    (49, ['rollator']),
    (50, ['massagegerät']),
    (46, ['massagesessel']),
]

def guess_aliva_category(_merchant_category, title=None):
    t = ' ' + (title or '').lower() + ' '
    for cid, kws in ALIVA_RULES:
        if any(kw in t for kw in kws):
            return cid
    return 41  # Gesundheit & Pflege (parent) -- stays broadly correct instead of falling through to unrelated categories

AUTOFULL_ACCESSORY_SUBSTRINGS = ("battery", "akku", "replacement", "armrest", "cushion", "castor", "caster", "chair mat", "cover for", "remote")

def guess_autofull_category(_merchant_category, title=None):
    # Autofull EU — never had an override at all (flagged as a known gap
    # in an earlier read-only check, never actually fixed). Gaming
    # chairs/desks, same product type as Dowinx -- reusing its
    # categories rather than creating new ones. 'desk' catches the one
    # gaming desk; everything else (all AutoFull M6/G7 chair variants)
    # goes to Sessel.
    t = (title or '').lower()
    if 'desk' in t:
        return 26  # Schreibtische
    # Accessories/spare parts are not chairs (found 2026-12-10: the 79 EUR
    # "Extra Power Battery for M6 Ultra + 2.0" was listed among the chairs).
    # Same convention as Dowinx: non-chair items go to Sonstiges. Phrases are
    # narrow on purpose, and anything titled as a chair stays a chair -- a bare
    # keyword once excluded genuine Dowinx chairs that merely mention a feature.
    if any(k in t for k in ('chair mat', 'chair castor', 'chair caster')):
        return 9  # Sonstiges (titles that contain the word 'chair' but are not one)
    if 'chair' not in t and any(k in t for k in AUTOFULL_ACCESSORY_SUBSTRINGS):
        return 9  # Sonstiges
    return 17  # Sessel

# Sportspar DE — never had a durable override. A one-off SQL fix on
# 2026-09-09 moved ~1,262 football/tennis/golf/basketball boots into
# Sportschuhe, but with no VENDOR_OVERRIDES entry the next nightly sync
# silently reverted all of it — found 2026-09-24 when a HEELYS roller-shoe
# turned up back in Sonstiges (3,642 products stuck there total) and a
# separate weightlifting glove turned up under Leuchten. Full audit that
# day also caught a real substring-collision bug in the generic
# guess_category() keyword map: it matches "bad" inside "Badehose"/
# "Badeshorts" and routes swimwear into the Bath category — same class of
# bug as the "grillz"/"Grillzange" collision fixed for another vendor
# earlier in this project. The sample also showed the biggest single
# cluster in Sonstiges wasn't shoes or equipment at all -- it was plain
# jerseys/kits/shorts/training wear (Zeus Kit, Trikot-Set, Trainingshose,
# ...) that the generic guesser has no keyword for. Those get an explicit
# apparel tier here, routed by gender/age cue when present and defaulting
# to Herrenmode (the vendor's own existing dominant bucket) otherwise.
# Genuine miscellany with none of these signals (collectible figurines,
# flags, neck pillows) still falls through to the generic guesser rather
# than being forced into a category it doesn't belong in.
def guess_sportspar_category(merchant_category, title=None):
    t = (title or '').lower()

    # Equipment / protective gear -- checked before the shoe rule below,
    # since "Handschuhe" (gloves) contains "schuhe" (shoes) as a substring
    # and several of these titles are exactly that (Torwarthandschuhe,
    # Gewichtheber-...-Handschuhe).
    # 'fußball ' with a trailing space matches the standalone product
    # ("Trainings Fußball", "Match Ball Fußball") without also matching
    # "Fußballschuhe"/"Fußballtor", neither of which has a space after
    # "fußball" in the real titles.
    if any(k in t for k in ('gewichtheber', 'hindernishürde', 'rebounder',
                             'faszienrolle', 'foam roller', 'kniebandage',
                             'knieschoner', 'torwarthandschuhe', 'yoga kissen',
                             'tischtennisnetz', 'tischtennisplatte', 'tischkicker',
                             'netzanlage', 'volleyball', 'gymnastikball',
                             'schiedsrichterpfeife', 'fußball ', 'football')):
        return 207  # Fitness & Krafttraining

    # Footwear -- 'handschuh' excluded as a second guard for any glove
    # item not already caught above (found via "Zeus Guanto Space
    # Torwarthandschuhe" false-matching Sportschuhe in testing).
    if 'heelys' in t or (any(k in t for k in ('schuhe', 'sneaker', 'stiefel')) and 'handschuh' not in t):
        return 93  # Sportschuhe

    # Bags & luggage
    if any(k in t for k in ('koffer', 'rucksack', 'laptoptasche', 'shopper')):
        return 95  # Taschen & Koffer

    # General sportswear apparel -- the largest real cluster in Sonstiges.
    # Swimwear folds in here too (fixes the Bath-category collision).
    if any(k in t for k in ('trikot', 'kit', 'shorts', 'hose', 'jacke',
                             'trainingsanzug', 'anzug', 'leggings', 'tights',
                             'mütze', 'stutzen', 'polo', 'pantaloncino', 'tuta',
                             'regenjacke', 'calza', 'bikini', 'badehose',
                             'badeshorts', 'bademode', 'badeanzug', 'shirt',
                             'jersey', 'hoodie', 'schal')):
        if any(k in t for k in ('jungen', 'mädchen', 'kinder', 'baby', 'kleinkind')):
            return 165  # Kinderbekleidung
        if 'damen' in t:
            return 61  # Damenmode
        return 87  # Herrenmode

    return guess_category(merchant_category, title)

# Amazgifts DE — never had an override at all. Photo jewelry vendor
# (Halsketten/Armbänder/Ringe/Schlüsselanhänger already the dominant
# buckets), but a small cluster of jewelry-*making* supply — necklace
# wire, sold as "Perlenkettenzubehör" — has no matching keyword in the
# generic guesser and sits in Sonstiges. Found 2026-09-24 via a real
# user-reported example. The other real Sonstiges cluster here
# ("Personalisierte Foto Holz Puzzle" gift puzzles) is genuinely not
# jewelry and has no better-fitting category, so it's left alone rather
# than forced somewhere wrong.
def guess_amazgifts_category(merchant_category, title=None):
    """Amazgifts (personalised jewellery): by title keywords; returns a category
    NAME that import_vendor resolves to an id. Re-written 2026-12-08: the old
    version fell back to the generic guess_category, which put 2,825 of 2,933
    products into Sonstiges when the vendor was connected to its feed."""
    t = (title or '').lower()
    if re.search(r"schlüsselanhänger|schluesselanhaenger|keychain|schlüsselring|autoschlüssel", t):
        return "Schlüsselanhänger"
    if re.search(r"\b(nachtlicht|nachtlichter|lampe|lampen|linienlicht)", t) and not re.search(r"kette|ring\b|armband", t):
        return "Leuchten"
    if re.search(r"armbänd|armband|armreif|bracelet|manschette|fußkette|fusskette", t):
        return "Armbänder"
    if re.search(r"ring\b|ringe\b|ehering|verlobungsring|fingerring|partnerring", t) and "halskette" not in t:
        return "Ringe"
    if re.search(r"halskette|kette|anhänger|collier|medaillon|necklace|pendant|perlen", t):
        return "Halsketten"
    return "Sonstiges"

# Kohl DE — 5 combined AWIN data feeds (Harley-Davidson, BMW Motorrad,
# a multi-brand touring feed, AC Schnitzer, and Wunderlich) under one
# vendor, all sharing a blank merchant_category, so this override is
# title-only. The BMW feed mixes genuine motorcycle parts and genuine
# BMW/MINI car-tuning parts together; AC Schnitzer likewise sells both
# BMW car tuning AND BMW motorcycle parts (verified via real model names
# like R nineT/K1600/S1000RR appearing inside its car-tuning-branded
# feed), so a per-feed split would have been wrong — this classifies
# every row by title content instead. Several early keyword attempts
# false-positived badly before this version: a bare "gs" matched inside
# "LeiSTUNGSteigerung" (292 AC Schnitzer items), "bremsbelä" and
# "auspuffblende" are generic terms Harley uses too, "mini " matched
# "BatWing Mini Ape Hanger" (a small handlebar, not the MINI car brand),
# bare "1er"-"7er" matched pack-quantity notation ("Ölwechsel Kit 4er")
# and model years ("1962er"), and a bare "m performance" substring
# matched inside "Cam Performance" / "Goldstorm Performance" (Harley
# items). Caught and fixed before import, 2026-08-25, via full
# cross-tabulation by data_feed_id against the real 18,323-row feed.
KOHL_MOTO_MODEL_KW = ['rninet', 'r ninet', 'r nine', 'k1600', 'k 1600', 'k1200', 'k1300', 'k70', 'k72',
                      's1000xr', 's1000rr', 's 1000', 'r1200', 'r1250', 'f800', 'f850', 'f750', 'f700', 'f650']
KOHL_MOTO_GENERIC_KW = ['motorrad', 'topcase', 'koffersystem', 'windschutzscheibe', 'sturzbügel', 'fußrasten',
                        'fussraste', 'satteltasche', 'hecktasche', 'kettenschutz', 'kardanantrieb',
                        'schutzblech', 'enduro', 'systemkoffer', 'kofferhalter', 'sena', 'zega', 'touratech',
                        'akrapovic', 'spiegelglas', 'windabweiser', 'sportschalldämpfer', 'schalldämpfer',
                        'hp carbon', 'airbox', 'höckerabdeckung', 'seitentasche', 'sozius', 'kupplungshebel',
                        'bremshebel', 'tankrucksack', 'sitzbank', 'ventildeckelschutz', 'rückenpolster',
                        'montageständer', 'motorschutzbügel', 'handschutz', 'handprotektor', 'innentasche',
                        'für koffer', 'für tourenkoffer', 'rahmenschutz', 'gabelfedern', 'federbein',
                        'tieferlegung', 'radabdeckung vorne', 'rallye-sitzbank', 'schließzylinder',
                        'gepäckplatte', 'harley', ' hd ', 'wunderlich', 'ape hanger', 'lenker',
                        'gepäckträger', 'ölwechsel kit']
KOHL_CAR_CHASSIS_RE = re.compile(r'\b(e46|e60|e8[1278]|e9[0123]|f2[0123]|f2[56]|f3[0136]|f8[0235-7]|f90|g3[01])\b', re.I)
KOHL_M_PERFORMANCE_RE = re.compile(r'\bm performance\b', re.I)
KOHL_CAR_BRAND_KW = ['ac schnitzer', 'frontziergitter', 'ladeluftkühler', 'seitenschweller', 'heckdiffusor',
                     'heckspoiler', 'schaltknauf', 'wählhebel', 'fahrradhalter', 'schlüsseletui',
                     'alu-pedale', 'scheibenwischer', 'wischerblatt']

def guess_kohl_category(_merchant_category, title=None):
    t = (title or "").lower()
    if any(k in t for k in KOHL_MOTO_MODEL_KW):
        return 209  # Motorradzubehör
    if (KOHL_CAR_CHASSIS_RE.search(t) or KOHL_M_PERFORMANCE_RE.search(t) or any(k in t for k in KOHL_CAR_BRAND_KW)
            or t.strip().startswith('mini ') or t.startswith('i3 ')):
        return 210  # Tuning
    if any(k in t for k in KOHL_MOTO_GENERIC_KW):
        return 209
    return 209  # default: the vendor is overwhelmingly motorcycle parts

# babymarkt DE — 2 combined AWIN feeds, classic format with real,
# discriminating merchant_category values (unlike most vendors this
# override list handles). The clothing bucket ("Mode") covers the
# vendor's own stated 0-6-year range with no per-item size data in the
# feed (description "size-looking" numbers turned out to be fabric
# composition percentages, not garment sizes) — the vendor's own
# homepage says they run one unified "Mode"/"Babymode" line rather than
# splitting baby vs. kids clothing themselves, so per explicit user
# decision (2026-08-25) the whole non-maternity clothing bucket routes
# to Baby-Ausstattung(168) rather than the general Kinderbekleidung(165).
def guess_babymarkt_category(merchant_category, title=None):
    t = (title or "").lower()
    mc = merchant_category or ""
    if mc == "Mode":
        if "umstand" in t or "maternity" in t:
            return 75 if "kleid" in t else 211  # Umstandskleider / Umstandsmode (new)
        return 168  # Baby-Ausstattung
    if mc == "Kinderzimmer":
        return 212  # Kinderzimmer (new)
    if mc == "Spielzeug":
        # A handful of kindergarten backpacks/toiletry bags get filed by
        # the vendor under Toys, not clothing/accessories.
        if "rucksack" in t or "kulturbeutel" in t:
            return 95  # Taschen & Koffer
        return 137  # Spielzeug
    if mc == "Unterwegs":
        return 213  # Kinderwagen & Unterwegs (new)
    if mc == "Pflegeprodukte":
        return 214  # Pflege & Baden (new)
    if mc == "Ernährung":
        return 215  # Ernährung (new)
    if mc == "Kindersitze":
        # 2 genuine bicycle child seats hide in the car-seat bucket.
        return 205 if "fahrrad" in t else 216  # Fahrräder / Kindersitze (new)
    return 9  # unexpected merchant_category — none seen in the real feed

# 0815 DE has no override at all — relies entirely on the generic
# guess_category() keyword map, which returns Sonstiges(9) for a specific
# cluster of baby product lines (teethers/rattles/mobiles, ABUS's "JC"
# child-safety series, NUK feeding items) since none of their titles hit
# any existing generic keyword. Found 2026-08-26: these products were
# nonetheless sitting correctly-ish in the DB from a past one-off import,
# meaning the next nightly sync would have silently reset all of them to
# Sonstiges. This override targets just that cluster and falls through to
# the generic guesser for 0815 DE's other ~179,000 products, which are
# already handled correctly there.
def guess_0815_category(merchant_category, title=None):
    t = (title or "").lower()
    if "sonnenschutz für kinderwagen" in t or "sicher unterwegs" in t:
        return 213  # Kinderwagen & Unterwegs
    if "led nachtlicht" in t or "baby organizer" in t or "philips scd" in t:
        return 212  # Kinderzimmer (nightlight, nursery storage, baby monitor)
    if any(k in t for k in ["badewannenaufkleber", "badethermometer", "duschthermometer",
                             "baden & dusch"]):
        return 214  # Pflege & Baden
    if "abus jc" in t or "sicher zuhause" in t:
        return 223  # Kindersicherung (new) — ABUS's home-childproofing line
    if any(k in t for k in ["beißring", "greifling", "rassel", "musik-mobile",
                             "traumbärchen mobile"]):
        return 222  # Babyspielzeug (new)
    if any(k in t for k in ["babykostwärmer", "trinklernset", "trinkbecher",
                             "flaschenwärmer", "thermotasche", "philips scf"]):
        return 215  # Ernährung
    return guess_category(merchant_category, title)

# Acer DE — 3 combined AWIN feeds. merchant_category is unusable: one
# feed has real "Elektroartikel > ..." paths, the other two are
# promotional/bundle campaign names ("Accessories", "Gaming",
# "10% OFF PROMO", "AI PC Bundle", ...) that mix every product type
# together, or blank entirely — so this is title-only, matching
# existing category types (not brand-line names like Predator/Swift/
# Aspire, which each span multiple product types). No refurbished/
# renewed line exists in this feed or on Acer's live DE storefront as
# of 2026-08-26 — checked before onboarding, per explicit user request
# to eventually give one its own top-level menu once it actually exists.
def guess_acer_category(_merchant_category, title=None):
    t = (title or "").lower()
    if "schreibtisch" in t:
        return 4    # Tische
    if "gaming-stuhl" in t or "gaming chair" in t:
        return 17   # Sessel
    if "grafikkarte" in t:
        return 127  # PC-Komponenten
    if "usb-stick" in t or "cd/dvd writer" in t or "portable cd" in t:
        return 126  # Speicher & Laufwerke
    if "gaming-controller" in t or "gaming controller" in t:
        return 190  # Gaming-Controller
    if "headset" in t:
        return 34   # Kopfhörer
    if "webcam" in t or "3d camera" in t:
        return 194  # Webcams & Videokonferenz
    if "koffer" in t or "gepäck" in t:
        return 95   # Taschen & Koffer
    if ("hotspot" in t or "mobiles wifi" in t or "mobiler wifi" in t
            or "mobiler wi-fi" in t or "router" in t):
        return 128  # Netzwerktechnik
    if "vesa-halterung" in t:
        return 177  # Monitore & Beamer Zubehör
    if "ladegerät" in t or "dongle" in t:
        return 121  # Kabel & Adapter
    if "mousepad" in t or "mauspad" in t or "aethon" in t:
        return 125  # Tastatur & Maus — "Aethon" is Acer's gaming-keyboard line
    # Checked before the "notebook"/"tablet" device-type rules below — bag/
    # case/stylus titles read "Tasche für ... Notebooks" or "Schutzhülle für
    # ... Tablets", so the device word inside the accessory's own title was
    # matching the device rule first. Found 2026-08-26: 9 laptop bags/sleeves
    # landed in Laptops & Notebooks instead of accessories.
    if any(k in t for k in ["dockingstation", "docking station", "notebook-ständer",
                             "stylus", "stift", "tasche", "schutzhülle", "rucksack", "sleeve"]):
        return 122  # Notebook & Desktop Zubehör
    if any(k in t for k in ["notebook", "laptop", "ultrabook", "chromebook", "convertible"]):
        return 29   # Laptops & Notebooks
    if ("mini pc" in t or "all-in-one" in t or "desktop pc" in t or "veriton" in t
            or re.search(r"\bdesktop\b", t)):
        return 33   # PCs
    if ("projector" in t or "projektor" in t or "beamer" in t or "heimkino" in t
            or re.search(r"\d+\s*lm\b", t) or "lumen" in t):
        return 179  # Beamer
    if "monitor" in t or "curved" in t:
        return 178  # Monitore
    if "tablet" in t:
        return 32   # Tablets & Zubehör
    if "maus" in t or "tastatur" in t:
        return 125  # Tastatur & Maus
    if "ssd" in t:
        return 126  # Speicher & Laufwerke
    return 130      # Sonstiges IT-Zubehör (fallback)

# Pinolino DE (AWIN 129719) — German wooden children's-furniture brand, 390
# products, 100% EUR. merchant_category is a clean, reliable taxonomy here:
# every one of the feed's ~48 distinct values was checked against real
# titles before writing this (not just the top ones) — it's a straight
# category-name map rather than title-keyword guessing. Fits entirely into
# existing categories (babymarkt's Baby World tree, plus generic Spielzeug/
# Tische/Schlafen/Möbelbeschläge/Gartenmöbel) — no new categories needed.
PINOLINO_FURNITURE_CATEGORIES = {
    "Kinderzimmer", "Wickelkommoden", "Einlegeböden", "Kinderbetten",
    "Kleiderschränke", "Kindersitzgruppen", "Kindersitzgruppen Indoor",
    "Jugendbetten", "Regale", "Wandregale", "Matratzen", "Bettschutzgitter",
    "Lerntürme", "Truhen & Spielzeugkisten", "Hochstühle", "Wickeltische",
    "Schminktische", "Himmelstangen", "Laufgitter", "Anstellbettchen",
}
PINOLINO_TOY_CATEGORIES = {
    "Motorikspiele", "Hobby Horsing", "Zelte & Spielhäuser", "Kaufläden",
    "Puppenmöbel", "Puppenwagen", "Puppenaccessoires",
    "Laufräder und -dreiräder", "Mini-Laufdreiräder", "Sandkästen",
    "Lauflernwagen", "Schaukelpferde", "Rutschen", "Kugelbahnen",
    "Werkbänke", "Puppenhäuser & Spielwelten", "Rollenspiele", "Schlitten",
    "Matschküchen", "Küchen & Haushalt", "Outdoorspiele", "Parkhäuser & Co.",
}
PINOLINO_CARE_CATEGORIES = {"Wickelmulden", "Wickelauflagen"}
PINOLINO_BEDDING_CATEGORIES = {"Spannbetttücher", "Bettdecken & Kopfkissen"}

def guess_pinolino_category(merchant_category, title=None):
    mc = merchant_category or ""
    if mc in PINOLINO_FURNITURE_CATEGORIES:
        return 212  # Kinderzimmer
    if mc in PINOLINO_TOY_CATEGORIES:
        return 137  # Spielzeug
    if mc in PINOLINO_CARE_CATEGORIES:
        return 214  # Pflege & Baden
    if mc in PINOLINO_BEDDING_CATEGORIES:
        return 1    # Schlafen (bett/matratze/bettwäsche bucket)
    if mc == "Bollerwagen":
        return 213  # Kinderwagen & Unterwegs — used for walks, incl. rain covers
    if mc == "Liegestühle":
        return 36   # Gartenmöbel — outdoor lounge chairs (also sold "für Erwachsene")
    if mc == "Schreibtische":
        return 212  # Kinderzimmer — kids' desk, part of the same furniture line
    if mc == "Rollensätze":
        return 139  # Möbelbeschläge — replacement caster/wheel sets, furniture hardware
    return guess_category(merchant_category, title)

# Britts Superfoods DE (AWIN 102005) — tiny 4-product D2C brand, single
# product line (wheatgrass juice + juice-detox programs), merchant_category
# is always "Diet" for all of it. Reuses the existing Nahrungsergänzung &
# Vitamine category (245, under Gesundheit & Pflege) rather than creating a
# new one for 4 products — same precedent as braingood (5 products).
def guess_brittsuperfoods_category(_merchant_category, _title=None):
    return 245  # Nahrungsergänzung & Vitamine

# Manhenke DE (AWIN 129923) — German lingerie specialist (Triumph, Mey,
# Lascana, Anita — 73% of the 2,666-product catalog is bras/slips/
# undergarment tops) plus a long tail of "Marken > BrandName" buckets
# where merchant_category alone doesn't carry product-type info at all —
# only the brand name does, confirmed by sampling every one of the feed's
# 41 real merchant_category values before writing this (not guessed).
# Fits entirely into 10 existing categories, no new ones needed.
MANHENKE_UNTERWAESCHE_SUFFIXES = ("BH&#039;s", "Slips", "Tagwäsche > Oberteile", "Morgenmäntel")  # feed sends the apostrophe HTML-entity-encoded, not a real "'" — confirmed via the raw CSV (repr() showed "BH&#039;s" verbatim), not decoded by this feed anywhere else
MANHENKE_UNTERWAESCHE_BRANDS = {"Triumph", "Mey", "Lascana", "Anita"}
MANHENKE_HERRENJACKEN_BRANDS = {"Barbour", "Wellensteyn"}  # titles explicitly say "Herren" (Wellensteyn) / menswear heritage brand (Barbour)
MANHENKE_DAMENJACKEN_BRANDS = {"Rino & Pelle", "Mos mosh"}  # women's-only coat/jacket labels
MANHENKE_DAMENJEANS_BRANDS = {"Mac", "Buena Vista", "Red Button", "Future People", "Marc O'Polo Denim", "Esprit"}
MANHENKE_DAMENMODE_BRANDS = {"Only", "Vero Moda", "Hailys", "Zero", "Marc Cain"}
MANHENKE_HERRENMODE_BRANDS = {"Ragman", "PME Legend", "Lacoste"}
MANHENKE_SOCKEN_BRANDS = {"Happy Socks", "Camano"}
MANHENKE_ACCESSOIRES_BRANDS = {"Clarina", "Pieces", "Street One", "Cecil"}

def guess_manhenke_category(merchant_category, title=None):
    mc = merchant_category or ""
    t = (title or "").lower()
    if mc.startswith("root-catalog > root > Kinder"):
        return 165  # Kinderbekleidung — every Kinder bucket (Wäsche, Strümpfe, Accessoires) alike
    if any(mc.endswith(suffix) for suffix in MANHENKE_UNTERWAESCHE_SUFFIXES):
        return 96   # Unterwäsche
    if mc == "root-catalog > root > Herren > Bekleidung > Jacken":
        return 108  # Herrenjacken
    brand = mc.rsplit("> Marken > ", 1)[-1] if "> Marken > " in mc else None
    if brand:
        if brand in MANHENKE_UNTERWAESCHE_BRANDS:
            return 96   # Unterwäsche
        if brand in MANHENKE_HERRENJACKEN_BRANDS:
            return 108  # Herrenjacken
        if brand in MANHENKE_DAMENJACKEN_BRANDS:
            return 68   # Jacken & Mäntel
        if brand in MANHENKE_DAMENJEANS_BRANDS:
            return 101  # Damenjeans
        if brand == "Jack & Jones":
            return 96 if "trunks" in t else 110  # Unterwäsche (men's briefs) vs Herrenjeans (denim) — this one brand sells both
        if brand in MANHENKE_DAMENMODE_BRANDS:
            return 61   # Damenmode
        if brand == "Monari":
            return 70 if "schal" in t else 61  # Accessoires (scarves) vs Damenmode (everything else, e.g. "T-Shirt")
        if brand in MANHENKE_HERRENMODE_BRANDS:
            return 87   # Herrenmode
        if brand in MANHENKE_SOCKEN_BRANDS:
            return 169  # Socken
        if brand in MANHENKE_ACCESSOIRES_BRANDS:
            return 70   # Accessoires
    return guess_category(merchant_category, title)

# Wietholt DE — 35,379-product German B2B Bürobedarf/Betriebsausstattung
# wholesaler. Its merchant_category breadcrumbs are NOT a clean top-down
# tree: the same specific token ("Büromöbel & Einrichten", "Tinte & Toner",
# etc.) shows up at different breadcrumb depths/positions across rows
# (e.g. "Bewirtung > Home > Produkte > Bewirtung" vs. "Home > Büromöbel &
# Einrichten > Produkte > Regale"), so positional parsing silently
# misclassified rows. This instead treats the breadcrumb as an unordered
# bag of tokens and matches against known specific tokens in priority
# order (narrowest/rarest first), ignoring pure-noise wrapper tokens
# ("Home", "Produkte", "Bürobedarf", "Aktuelle Aktionen", internal admin
# tags like "Kundenkategorien"/"WGKD Demo Home"). Verified against the
# full feed before shipping: 99.8% of rows match a specific rule, the
# remaining ~0.2% long tail falls to the generic Papier & Schreibwaren
# bucket rather than left uncategorized.
WIETHOLT_RULES = [
    # --- reuse existing categories for product types that genuinely overlap ---
    ({"Tinte & Toner"}, 124),  # Toner & Tinte
    ({"Arbeitskleidung", "Arbeitssicherheit und Schutz", "Hosen", "Oberteile", "Accessoires"}, 118),  # Arbeitskleidung & Arbeitsschutz
    ({"Werkzeug", "Sonstige Werkzeuge"}, 116),  # Handwerkzeug
    ({"Tastaturen & Mäuse"}, 125),  # Tastatur & Maus
    ({"Batterien & Akkus"}, 197),  # Batterien
    ({"Erste Hilfe", "Wundversorgung"}, 248),  # Verbandsmaterial & Erste Hilfe
    ({"Basteln & Kreativ", "Malen & Basteln"}, 224),  # Basteln & Kreativbedarf
    ({"Kabel & Adapter"}, 121),  # Kabel & Adapter
    ({"Leuchten"}, 5),  # Leuchten
    ({"Taschen & Koffer"}, 95),  # Taschen & Koffer
    ({"Aufbewahrung"}, 3),  # Aufbewahrung
    ({"Wellness & Fitness"}, 253),  # Schmerzen & Bewegungsapparat
    # --- new "Büro- & Betriebsausstattung" subcategories (ids from 2026-12-04 onboarding) ---
    ({"Büromöbel & Einrichten", "Tische & Zubehör", "Sitzmöbel & Zubehör", "Schränke", "Bürostühle",
      "Besucherstühle", "Rollcontainer", "Regale", "Arbeitstische", "Garderoben", "Bodenschutzmatten",
      "Fußmatten", "Deko & Accessoires", "Eingang & Empfang"}, 269),  # Büromöbel & Einrichten
    ({"Stifte & Zubehör", "Schreiben & Zeichnen", "Kugelschreiber", "Tintenroller & Gelschreiber",
      "Tinten- & Gelschreiber", "Bleistifte", "Tinte, Minen & Zubehör", "Papiere", "Kopier- & Druckerpapiere",
      "Rollenpapiere", "Haftnotizen & Notizzettel", "Haftnotizen & -streifen", "Notizblöcke & Bücher",
      "Formulare & Verträge", "Formulare", "Papeterie", "Stempel", "Spitzer", "Füller",
      "Kleber & Befestigung", "Utensilien", "Visitenkarten & Zubehör", "Korrigieren", "Lineale",
      "Etuis & Mäppchen", "Farben", "Schulbedarf", "Mal- & Zeichenzubehör", "Wandkalender",
      "Cutter & Scheren", "Radierer"}, 270),  # Papier & Schreibwaren
    ({"Ordner & Ablage", "Mappen", "Hefte, Blöcke & Ordner", "Hefter", "Heftgeräte",
      "Ordner, Ringbücher & Hefter", "Ablage", "Registraturen", "Register", "Sichthüllen",
      "Karteiablage", "Locher", "Bindegeräte", "Klammern", "Prospekthalter", "Dokumentenhalter",
      "Taschen & Zubehör"}, 271),  # Ordner & Ablage
    ({"Whiteboards", "Magnettafeln", "Moderationswände", "Pinnwände", "Infotafeln", "Schaukästen",
      "Namensschilder & Zubehör", "Hinweisschilder & Orientierung", "Plantafeln", "Glastafeln",
      "Flipcharts", "Präsentation & Planung", "Kundenstopper", "Kreidetafeln", "Präsentationsfolien",
      "Leinwand", "Aufhängungssystem", "Landkarten", "Planhalter"}, 272),  # Präsentation & Beschilderung
    ({"Lager- & Betriebsausstattung", "Transportwagen", "Sackkarren", "Tresore", "Leitern"}, 273),  # Lager- & Betriebsausstattung
    ({"Reinigung & Hygiene", "Reinigung", "Hygiene", "Reinigungsmittel", "Reinigungsgeräte",
      "Papiertücher & -spender", "Seifen & -spender", "Schwämme & Tücher", "Toilettenpapiere & -spender",
      "Müllbeutel & -säcke", "Abfallentsorgung", "DM"}, 274),  # Reinigung & Hygiene
    ({"Bewirtung", "Kaffee & Tee", "Lebensmittel", "Süßwaren", "Kekse & Gebäck", "Geschirr & Besteck",
      "Gläser & Tassen", "Besteck", "Küchengeräte", "Küchengeräte & Zubehör", "Nespresso",
      "Nespresso Professional Kapseln", "Küchenutensilien", "Brotdosen"}, 275),  # Bewirtung & Pausenraum
    ({"Versand & Verpackung", "Versenden", "Verpackungsmaterial", "Etiketten",
      "Umschläge & Versandtaschen"}, 276),  # Versand & Verpackung
    ({"Technik", "Bürotechnik", "Computer & Kommunikation", "Beschriftungsgeräte",
      "Tisch- & Taschenrechner", "Energieversorgung", "Drucker", "Etikettendrucker",
      "Steffers Drucker und Zuberhör", "Laserpointer", "Projektoren"}, 277),  # Bürotechnik & Zubehör
]
WIETHOLT_NOISE = {"Home", "Produkte", "Bürobedarf", "Home & Living", "Aktuelle Aktionen", "",
                  "Haushaltsbedarf", "Kundenkategorien", "Auswahlseite Init", "WGKD Demo Home",
                  "Steffers Hausmarke"}
WIETHOLT_GARDEN_KEYWORDS = ("garten", "hochbeet", "blumenerde", "rasenmäher", "sonnenschirm",
                            "pflanzkübel", "rankhilfe")

def guess_wietholt_category(merchant_category, title=None):
    mc = merchant_category or ""
    if not mc.strip():
        return 118  # blank merchant_category is 100% workwear, confirmed by manual sample check
    segs = {p.strip() for p in mc.split(">")}
    for tokens, category_id in WIETHOLT_RULES:
        if segs & tokens:
            return category_id
    t = (title or "").lower()
    if "Home & Living" in segs:
        if any(k in t for k in WIETHOLT_GARDEN_KEYWORDS):
            return 8  # Outdoor -- garden furniture smuggled into the generic "Home & Living" bucket
        return 269  # Büromöbel & Einrichten -- the rest (gaming chairs, storage boxes, desk decor)
    if "Bürobedarf" in segs:
        return 270  # Papier & Schreibwaren -- final generic-office-supplies fallback
    return 270  # same fallback for the true long tail with no useful token at all

def guess_stanray_category_name(_category_text, title=None):
    """Stan Ray (workwear): category by title keywords; returns a category NAME
    that import_vendor resolves to an id (None = vendor's most common category)."""
    t = (title or "").lower()
    if re.search(r"\bshorts?\b", t):
        return "Herrenshorts"
    if re.search(r"jacket|\bcoat\b|anorak|parka|blouson|overshirt jac", t):
        return "Herrenjacken"
    if re.search(r"hoodie|hooded|sweatshirt|crew sweat|\bsweat\b", t):
        return "Hoodies"
    if re.search(r"cardigan|\bknit|sweater|jumper", t):
        return "Herrenstrickjacken"
    if re.search(r"\btee\b|t-shirt|\bt shirt|pocket tee|\blong sleeve tee", t):
        return "T-Shirts"
    if re.search(r"shirt", t):
        return "Hemden"
    if re.search(r"pant|jean|denim|trouser|chino|cargo|\bwide 5\b|big job|\bfatigue|\bcord\b", t):
        return "Hosen"
    if re.search(r"\bcap\b|\bhat\b|belt|sock|beanie|\bbag\b|scarf|glove|bandana|apron", t):
        return "Herrenaccessoires"
    return None


VENDOR_OVERRIDES = {
    # Toputure US — feed prices are labeled USD, but confirmed 2026-09-17
    # that toputure.com/en-de charges the identical face-value number in
    # EUR (TP5 "389.00 USD" here == "389,00 EUR" on their own EU
    # storefront) -- currency-agnostic parity pricing, common for DTC
    # brands. skip_currency_check treats the number as-is instead of
    # rejecting every row as non-EUR. Excludes gift cards, the generic
    # "Custom Payment" placeholder, and UK/US-plug accessory variants
    # (physically wrong plug for the German market — only the EU-plug
    # variant is a real, sellable product here).
    "Toputure US": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": {"gift card", "custom payment", "uk plug", "us plug"},
        "category_fn": guess_toputure_category,
        "skip_currency_check": True,
    },
    # Wietholt DE — see guess_wietholt_category above. No durable override
    # before meant the generic guesser (which only sees the last breadcrumb
    # segment) would have mis-routed most of this vendor's 35k+ products on
    # the very next nightly sync.
    # Vendors connected to a feed in 2026-12 after months without any refresh.
    # Their products were categorised by hand when onboarded, so an update must
    # not recategorise them ("keep_category"); new rows get the vendor's most
    # common existing category.
    "100% Pure DE/AT": {
        "excluded_top_level": set(), "excluded_substrings": set(), "excluded_title_substrings": set(),
        "category_fn": lambda _category_text, _title=None: None, "keep_category": True,
    },
    "Imou DE": {
        "excluded_top_level": set(), "excluded_substrings": set(), "excluded_title_substrings": set(),
        "category_fn": lambda _category_text, _title=None: None, "keep_category": True,
    },
    "Stan Ray EU": {
        "excluded_top_level": set(), "excluded_substrings": set(), "excluded_title_substrings": set(),
        "category_fn": guess_stanray_category_name, "keep_category": True,
    },
    "Venchi DE": {
        "excluded_top_level": set(), "excluded_substrings": set(), "excluded_title_substrings": set(),
        "category_fn": lambda _category_text, _title=None: None, "keep_category": True,
    },
    "ieGeek DE": {
        "excluded_top_level": set(), "excluded_substrings": set(), "excluded_title_substrings": set(),
        "category_fn": lambda _category_text, _title=None: None, "keep_category": True,
    },
    "Indevolt DE": {
        "excluded_top_level": set(), "excluded_substrings": set(), "excluded_title_substrings": set(),
        "category_fn": lambda _category_text, _title=None: None, "keep_category": True,
    },
    "Happy Lamps DE": {
        "excluded_top_level": set(), "excluded_substrings": set(), "excluded_title_substrings": set(),
        "category_fn": lambda _category_text, _title=None: None, "keep_category": True,
    },
    "SIRUI Optical": {
        "excluded_top_level": set(), "excluded_substrings": set(), "excluded_title_substrings": set(),
        "category_fn": lambda _category_text, _title=None: None, "keep_category": True,
    },
    "Van Tjalle en Jasper NL": {
        "excluded_top_level": set(), "excluded_substrings": set(), "excluded_title_substrings": set(),
        "category_fn": lambda _category_text, _title=None: None, "keep_category": True,
    },
    "Wietholt DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_wietholt_category,
    },
    # iHoverboard DE — had no override at all, so 'LED' inside titles
    # like 'iHoverboard H8 LED Hoverboard' kept getting caught by the
    # generic guesser's Leuchten (Lighting) match on every nightly sync,
    # undoing a manual fix repeatedly. See guess_ihoverboard_category.
    "iHoverboard DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_ihoverboard_category,
    },
    # Aliva Apotheke DE — see guess_aliva_category above for why this
    # exists (35,962 products, the categorization had almost completely
    # reverted without an override).
    "Aliva Apotheke DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_aliva_category,
    },
    # Anthbot DE — no override before, so nothing stopped the next sync
    # from reactivating the 102 non-product listings (a shipping-
    # insurance price ladder, a billing-adjustment line, gift cards)
    # that were manually deactivated during onboarding, or from
    # scattering the 59 genuine robot-mower products away from the
    # Mähroboter category via the generic guesser. Excluding the junk
    # here means a future sync skips those rows entirely (leaves them
    # at whatever is_active state they're in) instead of reinserting
    # them as active.
    "Anthbot DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": {"shipping protection", "differenzgebühr", "anthbot geschenkkarte"},
        "category_fn": lambda _category_text, _title=None: 266,  # Mähroboter
    },
    # Outin Germany — small, single-focus vendor (portable espresso
    # machines + accessories, all genuine, 0 junk), routed into the
    # existing Kaffeemaschinen category same as EarFun's single-brand
    # pattern. Had no override before -- user reported a product back in
    # Sonstiges after a nightly sync, confirming the same durability gap
    # as every other vendor fixed via a one-off manual UPDATE this
    # session.
    "Outin Germany": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": lambda _category_text, _title=None: 42,  # Kaffeemaschinen
    },
    # Autofull EU — user reported a gaming chair in Sonstiges. Confirmed:
    # 15 genuine chairs + 1 gaming desk, all in Sonstiges, plus 9 non-
    # product checkout line items ("Accessory Price Supplement" x8,
    # "Exclusive use of the difference in price") scattered into
    # Gesundheit & Pflege by the generic guesser matching some unrelated
    # keyword -- same junk pattern as Anthbot's Shipping Protection.
    "Autofull EU": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": {"accessory price supplement", "exclusive use of the difference in price"},
        "category_fn": guess_autofull_category,
    },
    # Sportspar DE — see guess_sportspar_category above for the full story
    # (3,642 products stuck in Sonstiges with no override, plus a real
    # "Badehose" -> Bath substring-collision bug in the generic guesser).
    "Sportspar DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_sportspar_category,
    },
    # Amazgifts DE — see guess_amazgifts_category above.
    "Amazgifts DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_amazgifts_category,
    },
    # EarFun — single-brand audio vendor (earbuds, speakers, a USB-DAC,
    # 3 headphone case covers). merchant_category splits into
    # HEADPHONES/SPEAKERS/ACCESSORIES, but the site's real active category
    # for this vertical is the combined Kopfhörer & Lautsprecher(141) —
    # the standalone Kopfhörer(34)/Lautsprecher(35) categories are barely
    # used (60/53 products vs. 1,877), so everything routes to 141 rather
    # than fragmenting this small 34-product vendor across three buckets.
    "Earfun, Inc": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": lambda _category_text, _title=None: 141,
    },
    "Acer DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        # Extended-warranty/repair-service add-ons aren't a comparable
        # physical product.
        "excluded_title_substrings": {"einsende", "rücksendeservice"},
        "category_fn": guess_acer_category,
    },
    "0815 DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_0815_category,
    },
    "babymarkt DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        # Gift vouchers aren't a comparable product.
        "excluded_title_substrings": {"geschenkgutschein"},
        "category_fn": guess_babymarkt_category,
    },
    "Kohl DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_kohl_category,
    },
    "isinwheel.DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_isinwheel_category,
    },
    "ESR Tech (EU)": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_esr_category,
    },
    "Cosmetière": {
        # "Erotik" (66 rows: lubricants, intimate items) — German
        # advertising law risk for a general-audience site, same call as
        # Voghion's Vape/Sex Products exclusion. merchant_category has no
        # "/" hierarchy for this vendor, so the whole value is the "top
        # level" — an exact-match exclusion here, not a substring one.
        "excluded_top_level": {"erotik"},
        "excluded_substrings": set(),
        # Condoms (9 rows) are filed under "Gesundheit", not "Erotik" —
        # the merchant_category exclusion above doesn't catch them.
        # User explicitly asked to apply the same conservative standard
        # here as Erotik, 2026-08-25.
        "excluded_title_substrings": {"condom"},
        "category_fn": guess_cosmetiere_category,
    },
    "Centa-Star DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_centastar_category,
    },
    "DeubaXXL": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_deubaxxl_category,
    },
    "Voghion Global": {
        "excluded_top_level": VOGHION_EXCLUDED_TOP_LEVEL,
        "excluded_substrings": VOGHION_EXCLUDED_SUBSTRINGS,
        "excluded_title_substrings": VOGHION_EXCLUDED_TITLE_SUBSTRINGS,
        "category_fn": guess_voghion_category,
    },
    "Smartwatcharmbaender DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": lambda _category_text, _title=None: 98,  # Smartwatch-Armbänder
    },
    "GERMENS DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        # Explicitly excluded by request — the daily sync would otherwise
        # keep re-adding it every run since it's still in GERMENS's live
        # feed; deleting the row alone doesn't stick.
        "excluded_title_substrings": {"rückenabnäher"},
        "category_fn": guess_category,
        # GERMENS's current AWIN feed lists every shirt once per SIZE (12k
        # rows) and ~92% of them out of stock. The importer used to treat
        # every row as in stock; for this vendor: out-of-stock rows are not
        # inserted as new products, and the in_stock flag of rows already on
        # the site follows the feed. Needs the `in_stock` column in feed_url.
        "track_stock": True,
    },
    "Dowinx": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        # Checkout add-ons that AWIN's feed lists as if they were real,
        # separately-orderable products. Found 2026-08-16: 103 rows.
        "excluded_title_substrings": {"shipping protection", "gift wrap"},
        "category_fn": guess_dowinx_category,
    },
    "Peter Hahn": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_peterhahn_category,
        # Every size/color variant is its own feed row with a distinct
        # aw_deep_link even though they share one real product page —
        # merchant_deep_link is the actual per-product identity here.
        "url_field": "merchant_deep_link",
        # See guess_peterhahn_category — the vendor's stored feed_url must
        # request the "product_type" column for this to be populated.
        "category_field": "product_type",
        # Multi-brand feed (Peter Hahn's own label plus Brax, BOSS, GANT,
        # Bugatti, ...) — prepend the actual brand so it's the first thing
        # a shopper reads, not buried in free-text description copy.
        "brand_field": "brand_name",
    },
    "Pinolino DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_pinolino_category,
    },
    "Britts Superfoods DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_brittsuperfoods_category,
    },
    "Manhenke DE": {
        "excluded_top_level": set(),
        "excluded_substrings": set(),
        "excluded_title_substrings": set(),
        "category_fn": guess_manhenke_category,
    },
}

# Some vendors are deliberately capped at a pilot size rather than their full
# feed (e.g. Smartwatcharmbaender DE: ~91,620 raw rows, business decision to
# import only 2,000). Without this, the daily sync would silently re-import
# the full feed on its first run. Step-sampled (not a plain head-cut) so the
# capped subset stays representative of the feed's overall distribution.
VENDOR_ROW_LIMITS = {
    "Smartwatcharmbaender DE": 2000,
}

def sample_rows(rows, limit):
    # Keyed on aw_deep_link (stable per product/SKU across days) rather than
    # position in the feed. A positional/step sample looked stable in testing
    # but broke on the very next real run: the vendor's raw row count shifted
    # day to day, which shifted every sampled index, selecting a mostly
    # *different* set of products and leaving the previous day's selection
    # in place too — capped-2000 grew to ~3,938 after a single re-run.
    # Hashing the URL means the same subset of products gets selected every
    # time regardless of how the feed reorders or grows/shrinks elsewhere.
    if not limit or limit >= len(rows):
        return rows
    def stable_key(row):
        url = row.get("aw_deep_link", "")
        return hashlib.md5(url.encode()).hexdigest()
    return sorted(rows, key=stable_key)[:limit]

def parse_row(row, is_darwin, url_field="aw_deep_link", category_field="merchant_category", brand_field=None, skip_currency_check=False):
    """Normalize a CSV row from either the classic AWIN format (product_name,
    search_price, aw_image_url, merchant_category) or the Darwin/Google
    Shopping format (title, price, image_link, product_type) — Dowinx uses
    Darwin, GERMENS/BlazeVideo/DeubaXXL use classic. Returns None to skip
    the row (missing data, or non-EUR price in Darwin feeds).

    url_field defaults to aw_deep_link (AWIN's own pclick.php tracking
    redirect, unique per feed row) since that's what most vendors' url
    column stores directly as the outbound affiliate link. Some feeds
    (Peter Hahn) list every size/color as its own row with a distinct
    aw_deep_link even though they share one real product page — for those,
    the vendor override passes url_field="merchant_deep_link" instead, and
    lib/affiliate.js wraps that raw URL into a proper AWIN tracking link
    at render time via its merchant-id map."""
    if is_darwin:
        title = (row.get("title") or "").strip()
        url = (row.get(url_field) or "").strip()
        price_raw = (row.get("price") or "").strip()
        parts = price_raw.split()
        if len(parts) == 2 and parts[1] != "EUR" and not skip_currency_check:
            return None  # non-EUR entry, skip rather than misreport currency
        # skip_currency_check is for vendors confirmed to price at
        # currency-agnostic parity (Toputure: verified 2026-09-17 that
        # toputure.com/en-de charges the identical face-value number in
        # EUR as this feed lists in USD -- e.g. TP5 "389.00 USD" here is
        # literally "389,00 EUR" on their own EU storefront). The number
        # itself is still correct; only the currency label is wrong for
        # this feed's market.
        try:
            price = float(parts[0]) if parts else 0.0
        except ValueError:
            price = 0.0
        image = row.get("image_link", "")
        category_text = row.get("product_type") or row.get("google_product_category", "")
        desc = (row.get("description", "") or "")[:1000]
    else:
        title = (row.get("product_name") or "").strip()
        url = (row.get(url_field) or "").strip()
        try:
            price = float(row.get("search_price", "0") or 0)
        except ValueError:
            price = 0.0
        image = row.get("aw_image_url") or row.get("merchant_image_url", "")
        category_text = row.get(category_field, "")
        desc = (row.get("description", "") or "")[:1000]

    if not title or not url:
        return None

    # Some merchant feeds (DeubaXXL, LIKA, ...) export title/description
    # already HTML-entity-encoded (e.g. "&" -> "&amp;"/"&#038;") — unescape
    # so stored text matches what a shopper actually reads.
    title = html.unescape(title)
    desc = html.unescape(desc)

    if brand_field:
        brand = (row.get(brand_field) or "").strip()
        if brand and not desc.lower().startswith(brand.lower()):
            desc = f"{brand}. {desc}" if desc else brand

    return {"title": title, "url": url, "price": price, "image": image,
            "category_text": category_text, "description": desc}

# Pilot for the offer comparison: store the EAN for the shops whose catalogues
# overlap most, so the same product can later be matched across shops.
# EAN storage (offer comparison). Enabled 2026-12-07 for every feed whose rows
# carry a valid EAN for at least ~40% of the products on the site (ean-coverage
# report). Left out: feeds with no EANs (Voghion, Kohl, Centa-Star, Toputure,
# Britts), mostly empty ones (Anthbot, Outin, Autofull, GERMENS) and Peter Hahn
# (one EAN per size on rows that share one product page).
EAN_VENDORS = {
    "0815 DE", "Contorion DE", "Wietholt DE",
    "babymarkt DE", "Cosmetière", "Sportspar DE", "Baker Ross DE", "Tink DE", "Pinolino DE",
    "Acer DE", "DeubaXXL", "Smartwatcharmbaender DE", "ESR Tech (EU)", "Dowinx", "BlazeVideo DE",
    "Earfun, Inc", "iHoverboard DE", "isinwheel.DE",
    "100% Pure DE/AT", "Imou DE", "Van Tjalle en Jasper NL", "Happy Lamps DE", "SIRUI Optical",
    "Stan Ray EU", "Venchi DE", "ieGeek DE", "Amazgifts DE", "Indevolt DE",
}
_CATEGORY_IDS = {}  # category name -> id cache (per run)
EAN_SEEN = {}  # EAN_REPORT run: ean -> {vendor names}


def with_ean_columns(feed_url):
    """Ask AWIN for the EAN columns too -- stored feed URLs don't list them."""
    m = re.search(r"/columns/([^/]+)/", feed_url)
    if not m:
        return feed_url
    cols = m.group(1).split(",")
    cols += [c for c in ("ean", "product_GTIN") if c not in cols]
    return feed_url[:m.start(1)] + ",".join(cols) + feed_url[m.end(1):]


def normalize_ean(value):
    """Return a checksum-valid EAN (13 digits, or 14 for a true GTIN-14),
    else None. A wrong EAN would put two different products side by side."""
    v = (value or "").strip()
    if not re.fullmatch(r"[0-9]{8,14}", v) or int(v) == 0:
        return None
    d = v.zfill(14)
    total = sum(int(c) * (3 if i % 2 == 0 else 1) for i, c in enumerate(d[:13]))
    if (10 - total % 10) % 10 != int(d[13]):
        return None
    return d[1:] if d[0] == "0" else d


def row_ean(row):
    return (normalize_ean(row.get("ean")) or normalize_ean(row.get("product_GTIN"))
            or normalize_ean(row.get("gtin")))


def fetch_bytes(url, timeout=60, retries=2, waits=(10, 30)):
    """Download a whole feed. A timeout, a dropped connection or a 5xx/429
    answer is retried (10 s, then 30 s); 4xx such as 404 is not -- that is a
    real problem. Found 2026-12-06: one 'read operation timed out' on a feed
    that had synced fine hours earlier turned the nightly sync red."""
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if not (e.code == 429 or e.code >= 500):
                raise
            last = e
        except Exception as e:  # timeouts, resets, DNS, truncated reads
            last = e
        if attempt < retries:
            print(f"  download failed ({type(last).__name__}: {str(last)[:80]}), retry {attempt + 1}/{retries} in {waits[attempt]}s", flush=True)
            time.sleep(waits[attempt])
    raise last


def probe_stale_sample(vendor_name, stale_urls, n):
    """Evidence for the retire decision: request a random sample of the missing
    products' pages (through the AWIN redirect, like check_dead_links.py) and
    count what comes back. 404/410 = page is gone; 2xx = page still exists (it
    may just be sold out); anything else = unclear."""
    import random
    import urllib.error
    from concurrent.futures import ThreadPoolExecutor
    sample = random.Random(42).sample(stale_urls, min(n, len(stale_urls)))
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}

    def check(item):
        _, url = item
        for method in ("HEAD", "GET"):
            try:
                req = urllib.request.Request(url, headers=headers, method=method)
                with urllib.request.urlopen(req, timeout=15) as r:
                    return r.status
            except urllib.error.HTTPError as e:
                if method == "HEAD" and e.code in (403, 405, 501):
                    continue  # some shops reject HEAD: ask again with GET
                return e.code
            except Exception:
                return None
        return None

    with ThreadPoolExecutor(max_workers=6) as ex:
        codes = list(ex.map(check, sample))
    gone = sum(c in (404, 410) for c in codes)
    alive = sum(c is not None and 200 <= c < 300 for c in codes)
    other = len(codes) - gone - alive
    print(f"    probe of {len(codes)} missing products: {gone} gone (404/410), {alive} page still reachable (2xx), {other} other/unreachable")


def feed_row_out_of_stock(row):
    """True when the feed itself flags the row as not available: classic feeds
    use in_stock (0/false), Darwin/Google feeds use availability (out_of_stock)."""
    if (row.get("in_stock") or "").strip().lower() in ("0", "false", "no"):
        return True
    a = (row.get("availability") or "").strip().lower().replace(" ", "_").replace("-", "_")
    return a in ("out_of_stock", "outofstock", "sold_out", "discontinued")


# Vendors whose retired products come back in stock when the feed lists them again
RESTORE_IN_STOCK_VENDORS = {
    "babymarkt DE",
    # Connected to feeds 2026-12-07: stock (in_stock / availability) follows the
    # feed every night, not only in retire runs.
    "100% Pure DE/AT", "Imou DE", "Van Tjalle en Jasper NL", "Happy Lamps DE", "SIRUI Optical",
    "Stan Ray EU", "Venchi DE", "ieGeek DE", "Amazgifts DE", "Indevolt DE",
}


def find_stale(cur, vendor_id, vendor_name, parsed_by_url, row_limit):
    """Active in-stock products whose link is not among the rows this import
    accepts. Returns (ids to retire or None, note). Prints the counts.
    Refuses (ids None) when the picture looks wrong: a capped/sampled vendor,
    or fewer than 30% of the stored products found in the feed at all (links
    changed, as with GERMENS 2026-12 -- retiring then would hide everything)."""
    cur.execute("SELECT id, url, title FROM products WHERE vendor_id = %s AND is_active AND in_stock", (vendor_id,))
    live = cur.fetchall()
    stale = [(i, t) for i, u, t in live if u not in parsed_by_url]
    probe_n = int(os.environ.get("RETIRE_PROBE", "0") or 0)
    if probe_n and stale:
        probe_stale_sample(vendor_name, [(i, u) for i, u, t in live if u not in parsed_by_url], probe_n)
    matched = len(live) - len(stale)
    share = len(stale) / len(live) if live else 0.0
    print(f"  retire-check {vendor_name}: {len(live)} active in-stock, {matched} in the feed, "
          f"{len(stale)} NOT in the feed ({share:.0%})")
    for i, t in stale[:3]:
        print(f"    e.g. id {i}: {t[:70]}")
    if row_limit:
        return None, "vendor is imported as a capped sample, products outside the sample are not 'missing'"
    if live and matched < 0.3 * len(live):
        return None, f"only {matched} of {len(live)} stored products are in the feed (looks like changed links)"
    return [i for i, _ in stale], None


def gap_report(cur, vendor_id, vendor_name, rows, is_darwin, url_field, category_field, brand_field,
               skip_currency_check, override, parsed_by_url):
    """Read-only: why are active in-stock products not among the rows this import
    accepts? Per stored product: not in the raw feed at all / dropped by the row
    parser (price, currency, missing data) / no image / excluded by the vendor
    rules. Prints counts, top categories of the filtered ones and sample titles.
    EXTRA_FEEDS="46331,..." also checks classic feeds with those ids."""
    import collections
    cur.execute("SELECT id, url, title FROM products WHERE vendor_id = %s AND is_active AND in_stock", (vendor_id,))
    stale = [(i, u, t) for i, u, t in cur.fetchall() if u not in parsed_by_url]
    raw = {}
    for row in rows:
        u = (row.get(url_field) or "").strip()
        if u:
            raw[u] = row
    reasons = collections.defaultdict(list)
    for i, u, t in stale:
        row = raw.get(u)
        if row is None:
            reasons["not in the raw feed"].append((i, t, ""))
            continue
        parsed = parse_row(row, is_darwin, url_field, category_field, brand_field, skip_currency_check)
        cat = (row.get(category_field) or "")[:60]
        if not parsed:
            reasons["dropped by the row parser (price/currency/missing data)"].append((i, t, cat))
        elif not parsed["image"] or "noimage" in parsed["image"].lower():
            reasons["no image"].append((i, t, cat))
        elif override and (
            parsed["category_text"].lower().split("/")[0].strip() in override["excluded_top_level"]
            or any(x in parsed["category_text"].lower() for x in override["excluded_substrings"])
            or any(x in parsed["title"].lower() for x in override["excluded_title_substrings"])
        ):
            reasons["excluded by the vendor rules"].append((i, t, cat))
        else:
            reasons["other"].append((i, t, cat))
    print(f"  gap-report {vendor_name}: feed has {len(raw)} raw rows, {len(parsed_by_url)} accepted; "
          f"{len(stale)} active in-stock products not accepted:")
    for why, items in sorted(reasons.items(), key=lambda kv: -len(kv[1])):
        print(f"    {len(items):>6}  {why}")
        cats = collections.Counter(c.split('/')[0].strip() or "?" for _, _, c in items).most_common(5)
        if any(c for _, _, c in items):
            print("            top categories: " + "; ".join(f"{c} ({n})" for c, n in cats))
        for i, t, _ in items[:3]:
            print(f"            e.g. id {i}: {t[:70]}")
    extra_ids = [x.strip() for x in os.environ.get("EXTRA_FEEDS", "").split(",") if x.strip()]
    apikey = os.environ.get("AWIN_FEED_APIKEY", "")
    missing_urls = {u for i, u, t in stale if u not in raw}
    for fid in extra_ids:
        url = ("https://productdata.awin.com/datafeed/download/apikey/" + apikey + "/language/de/fid/" + fid +
               "/columns/aw_deep_link,product_name,aw_image_url,description,merchant_category,search_price,currency,in_stock/"
               "format/csv/delimiter/%2C/compression/gzip/adultcontent/1/")
        try:
            data = fetch_bytes(url)
            try:
                data = gzip.decompress(data)
            except Exception:
                pass
            extra = list(csv.DictReader(io.StringIO(data.decode("utf-8", "replace"))))
            links = {(r.get("aw_deep_link") or "").strip() for r in extra}
            print(f"    extra feed {fid}: {len(extra)} rows, {len(missing_urls & links)} of the "
                  f"{len(missing_urls)} products missing from the main feed are in it")
        except Exception as e:
            print(f"    extra feed {fid}: could not be read ({type(e).__name__})")


def import_vendor(cur, vendor_id, vendor_name, feed_url):
    print(f"  Downloading feed for {vendor_name}...")
    # Vendors onboarded after 2026-12 store a {AWIN_FEED_APIKEY} placeholder
    # instead of the real apikey, so the account-wide AWIN datafeed key never
    # ends up in a git-tracked file or the (public) repo's commit history.
    # Older vendors still have the literal key baked into their stored
    # feed_url -- left as-is for now, not retroactively changed here.
    if "{AWIN_FEED_APIKEY}" in feed_url:
        apikey = os.environ.get("AWIN_FEED_APIKEY")
        if not apikey:
            print("  ERROR: feed_url needs AWIN_FEED_APIKEY but it's not set")
            return None  # None = this vendor failed (0 = fine, nothing changed)
        feed_url = feed_url.replace("{AWIN_FEED_APIKEY}", apikey)
    ean_report = os.environ.get("EAN_REPORT") == "1"
    want_ean = vendor_name in EAN_VENDORS or ean_report
    if want_ean:
        feed_url = with_ean_columns(feed_url)
    try:
        raw = fetch_bytes(feed_url)
    except Exception as e:
        print(f"  ERROR downloading feed: {e}")
        return None  # None = this vendor failed; main() reports it and exits 1

    inserted = updated = skipped = 0

    try:
        f = gzip.decompress(raw)
        reader = csv.DictReader(io.StringIO(f.decode("utf-8")))
    except Exception:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8")))

    is_darwin = reader.fieldnames and "title" in reader.fieldnames and "product_name" not in reader.fieldnames
    if is_darwin:
        print(f"  Detected Darwin/Google Shopping feed format for {vendor_name}")

    override = VENDOR_OVERRIDES.get(vendor_name)

    rows = list(reader)
    row_limit = VENDOR_ROW_LIMITS.get(vendor_name)
    if row_limit:
        rows = sample_rows(rows, row_limit)
        print(f"  Capped to {len(rows)} rows (pilot limit for {vendor_name})")

    # Parse + categorize every row first, deduping by url within this batch
    # (keep the last occurrence, matching the old row-by-row loop's natural
    # self-correcting behavior when a feed lists the same url twice).
    parsed_by_url = {}
    url_field = override.get("url_field", "aw_deep_link") if override else "aw_deep_link"
    category_field = override.get("category_field", "merchant_category") if override else "merchant_category"
    brand_field = override.get("brand_field") if override else None
    skip_currency_check = override.get("skip_currency_check", False) if override else False
    track_stock = bool(override and override.get("track_stock"))
    if track_stock and rows and "in_stock" not in rows[0]:
        print("  ERROR: feed has no in_stock column, refusing to import (would mark everything in stock)")
        return None
    stock_by_url = {}
    feed_oos = set()  # urls the feed itself flags as out of stock (when it has the column)
    for row in rows:
        parsed = parse_row(row, is_darwin, url_field, category_field, brand_field, skip_currency_check)
        if not parsed:
            skipped += 1
            continue

        title, url, price = parsed["title"], parsed["url"], parsed["price"]
        image, desc = parsed["image"], parsed["description"]
        if feed_row_out_of_stock(row):
            feed_oos.add(url)

        # AWIN's own "no image available" placeholder is a real URL, not
        # an empty string — this script had no image check at all before,
        # so it silently imported it as if it were a real product photo.
        # Found 2026-08-14: 36,132 live products site-wide (727 of them
        # Peter Hahn, synced nightly by this exact script) were showing
        # this broken placeholder instead of being skipped.
        if not image or "noimage" in image.lower():
            skipped += 1
            continue

        if override:
            pt_lower = parsed["category_text"].lower()
            top_level = pt_lower.split("/")[0].strip()
            title_lower = title.lower()
            if (
                top_level in override["excluded_top_level"]
                or any(s in pt_lower for s in override["excluded_substrings"])
                or any(s in title_lower for s in override["excluded_title_substrings"])
            ):
                skipped += 1
                continue
            category_id = override["category_fn"](parsed["category_text"], title)
            if isinstance(category_id, str):  # a category NAME: resolve once per run
                if category_id not in _CATEGORY_IDS:
                    cur.execute("SELECT id FROM categories WHERE name = %s ORDER BY id LIMIT 1", (category_id,))
                    r = cur.fetchone()
                    _CATEGORY_IDS[category_id] = r[0] if r else None
                category_id = _CATEGORY_IDS[category_id]
        else:
            category_id = guess_category(parsed["category_text"], title)

        ean = row_ean(row) if want_ean else None
        parsed_by_url[url] = (title, desc, image, price, category_id, ean)
        if track_stock:
            stock_by_url[url] = (row.get("in_stock") or "").strip().lower() in ("1", "true", "yes")

    # One round-trip for every existing row instead of one SELECT per feed
    # row — this (plus batching the writes below) is the whole fix: ~24,000
    # individual round-trips to Railway from a GitHub runner is what pushed
    # Voghion past the 60-minute job timeout, even though the same script
    # finished in minutes when run locally.
    cur.execute("SELECT url, id FROM products WHERE vendor_id = %s", (vendor_id,))
    existing_by_url = dict(cur.fetchall())

    # --- products the feed no longer lists (never touched by the upserts below)
    # RETIRE_REPORT=1: print counts per vendor and write NOTHING (read-only run).
    # RETIRE_APPLY="Vendor A,Vendor B": after the normal import, mark these
    # vendors' stale products out of stock (reversible, never deleted).
    stale_ids, stale_note = None, None
    retire_report = os.environ.get("RETIRE_REPORT") == "1"
    retire_apply = vendor_name in {v.strip() for v in os.environ.get("RETIRE_APPLY", "").split(",") if v.strip()}
    if retire_report or retire_apply:
        stale_ids, stale_note = find_stale(cur, vendor_id, vendor_name, parsed_by_url, row_limit)
        if retire_report:
            return 0  # read-only: nothing below runs
    if ean_report:
        # Read-only: how many of the products already on the site would get a
        # valid EAN from this feed, and how many of those EANs other shops share.
        on_site = [(u, v[5]) for u, v in parsed_by_url.items() if u in existing_by_url]
        with_ean = [(u, e) for u, e in on_site if e]
        for u, e in with_ean:
            EAN_SEEN.setdefault(e, set()).add(vendor_name)
        print(f"  ean-coverage {vendor_name}: {len(existing_by_url)} products on site, {len(on_site)} in the feed, "
              f"{len(with_ean)} of those with a valid EAN ({len(with_ean) / max(len(on_site), 1):.0%}), "
              f"{len({e for _, e in with_ean})} distinct EANs")
        return 0
    if os.environ.get("GAP_REPORT") == "1":
        gap_report(cur, vendor_id, vendor_name, rows, is_darwin, url_field, category_field, brand_field,
                   skip_currency_check, override, parsed_by_url)
        return 0  # read-only
    keep_category = bool(override and override.get("keep_category"))
    default_category = None
    if keep_category:
        cur.execute("""SELECT category_id FROM products WHERE vendor_id = %s AND category_id IS NOT NULL
                       GROUP BY category_id ORDER BY count(*) DESC LIMIT 1""", (vendor_id,))
        r = cur.fetchone()
        default_category = r[0] if r else None
    url_of = {i: u for u, i in existing_by_url.items()}
    to_update = []  # (id, price, title, image, category_id, desc, ean)
    to_insert = []  # (title, desc, image, price, url, vendor_id, category_id, ean, title, desc)
    for url, (title, desc, image, price, category_id, ean) in parsed_by_url.items():
        existing_id = existing_by_url.get(url)
        if existing_id:
            to_update.append((existing_id, price, title, image, category_id, desc, ean))
        elif track_stock and not stock_by_url.get(url):
            skipped += 1  # out of stock and not on the site yet: do not add it
        else:
            to_insert.append((title, desc, image, price, url, vendor_id,
                              category_id if category_id is not None else default_category, ean, title, desc))

    if to_update:
        execute_values(cur, """
            UPDATE products AS p SET
                price = v.price, title = v.title, image = v.image, category_id = """ + ("p.category_id" if keep_category else "v.category_id") + """,
                description = v.descr, ean = COALESCE(v.ean, p.ean),
                search_vector = to_tsvector('german', unaccent(coalesce(v.title,'')||' '||coalesce(v.descr,'')))
            FROM (VALUES %s) AS v(id, price, title, image, category_id, descr, ean)
            WHERE p.id = v.id
        """, to_update, template="(%s,%s,%s,%s,%s,%s,%s::text)", page_size=BATCH_SIZE)
        updated = len(to_update)
        if track_stock:
            execute_values(cur, """
                UPDATE products AS p SET in_stock = v.s
                FROM (VALUES %s) AS v(id, s) WHERE p.id = v.id
            """, [(u[0], stock_by_url.get(url_of[u[0]], False)) for u in to_update],
                template="(%s,%s::boolean)", page_size=BATCH_SIZE)
        cur.connection.commit()

    # Products that were retired as "not in the feed" and then show up in it
    # again are back on sale: put them back in stock. Only for vendors where
    # retiring is used, only active rows, and never when the feed itself says
    # the row is out of stock.
    if vendor_name in RESTORE_IN_STOCK_VENDORS or retire_apply:
        back = [existing_by_url[u] for u in parsed_by_url
                if u in existing_by_url and u not in feed_oos]
        if back:
            cur.execute("UPDATE products SET in_stock = TRUE WHERE id = ANY(%s) AND is_active AND NOT in_stock", (back,))
            if cur.rowcount:
                print(f"  restored: {cur.rowcount} products back in the feed marked in stock again")
            cur.connection.commit()
        # ...and rows the feed itself flags out of stock follow the feed
        oos = [existing_by_url[u] for u in feed_oos if u in existing_by_url]
        if oos:
            cur.execute("UPDATE products SET in_stock = FALSE WHERE id = ANY(%s) AND in_stock", (oos,))
            if cur.rowcount:
                print(f"  marked out of stock: {cur.rowcount} products the feed flags as out of stock")
            cur.connection.commit()

    if to_insert:
        # A deactivated vendor's new products start paused (and marked as
        # paused by the vendor, so reactivating the vendor restores them).
        cur.execute("SELECT is_active FROM vendors WHERE id = %s", (vendor_id,))
        vrow = cur.fetchone()
        vendor_active = True if vrow is None else bool(vrow[0])
        execute_values(cur, """
            INSERT INTO products (title, description, image, price, url, vendor_id, category_id, ean, in_stock, is_active, paused_by_vendor, search_vector)
            VALUES %s
        """, to_insert, template=(
            "(%s,%s,%s,%s,%s,%s,%s,%s,true," + ("true,false" if vendor_active else "false,true") + ","
            "to_tsvector('german', unaccent(coalesce(%s,'')||' '||coalesce(%s,''))))"
        ), page_size=BATCH_SIZE)
        inserted = len(to_insert)
        cur.connection.commit()

    print(f"  {vendor_name}: {inserted} inserted, {updated} updated, {skipped} skipped")
    if retire_apply:
        if stale_ids:
            cur.execute("UPDATE products SET in_stock = FALSE WHERE id = ANY(%s)", (stale_ids,))
            cur.connection.commit()
            print(f"  retired: {len(stale_ids)} products no longer in the feed marked out of stock")
        else:
            print(f"  retire skipped: {stale_note or 'nothing to retire'}")
    return inserted + updated

def flush_redis_cache():
    redis_url = os.environ.get("REDIS_URL")
    if not redis_url:
        print("No REDIS_URL set — skipping cache flush")
        return
    try:
        import urllib.parse
        parsed = urllib.parse.urlparse(redis_url)
        import socket, ssl as ssl_mod
        host, port = parsed.hostname, parsed.port or 6379
        use_ssl = parsed.scheme == "rediss"
        sock = socket.create_connection((host, port), timeout=10)
        if use_ssl:
            sock = ssl_mod.wrap_socket(sock)
        if parsed.password:
            sock.sendall(f"AUTH {parsed.password}\r\n".encode())
            sock.recv(100)
        sock.sendall(b"FLUSHDB\r\n")
        resp = sock.recv(100)
        sock.close()
        print(f"Redis FLUSHDB: {resp.decode().strip()}")
    except Exception as e:
        print(f"Redis flush skipped: {e}")

def connect():
    return psycopg2.connect(
        DATABASE_URL,
        keepalives=1,
        keepalives_idle=60,
        keepalives_interval=10,
        keepalives_count=5,
        connect_timeout=30,
    )

def main():
    print("Connecting to database...")
    conn = connect()
    conn.autocommit = False
    with conn.cursor() as cur:
        cur.execute("SELECT id, name, feed_url FROM vendors WHERE feed_url IS NOT NULL AND feed_url != ''")
        vendors = cur.fetchall()
    conn.close()

    # Optional comma-separated allow/deny lists so the workflow can split
    # vendors across parallel jobs (e.g. Voghion's large feed alone vs.
    # everyone else) — a single job processing everything sequentially
    # risks the 60-minute timeout, which silently skips every step after
    # it (including the separate Shopify-vendor refresh) rather than just
    # that one vendor. VENDOR_EXCLUDE is preferred for the "everyone else"
    # bucket since it auto-adapts when a new vendor gets a feed_url later.
    vendor_filter = os.environ.get("VENDOR_FILTER", "").strip()
    if vendor_filter:
        allowed = {v.strip() for v in vendor_filter.split(",") if v.strip()}
        vendors = [v for v in vendors if v[1] in allowed]
        print(f"VENDOR_FILTER active: {sorted(allowed)}")

    vendor_exclude = os.environ.get("VENDOR_EXCLUDE", "").strip()
    if vendor_exclude:
        excluded = {v.strip() for v in vendor_exclude.split(",") if v.strip()}
        vendors = [v for v in vendors if v[1] not in excluded]
        print(f"VENDOR_EXCLUDE active: {sorted(excluded)}")

    print(f"Found {len(vendors)} vendor(s) with feed URLs")

    total = 0
    failed = []
    for vendor_id, vendor_name, feed_url in vendors:
        print(f"\nProcessing {vendor_name} (id={vendor_id})...")
        # Fresh connection per vendor — a connection drop or crash on one
        # vendor no longer kills the rest of the run.
        try:
            vendor_conn = connect()
            vendor_conn.autocommit = False
            with vendor_conn.cursor() as vendor_cur:
                count = import_vendor(vendor_cur, vendor_id, vendor_name, feed_url)
            vendor_conn.commit()
            vendor_conn.close()
            if count is None:
                # Download failed: used to be counted as success, so a dead
                # feed (HTTP 404) stayed hidden behind a green workflow.
                failed.append(vendor_name)
                continue
            total += count
        except Exception as e:
            print(f"  ERROR processing {vendor_name}: {e}")
            failed.append(vendor_name)

    if os.environ.get("EAN_REPORT") == "1":
        import collections
        # vendors that are not feed vendors (0815, Contorion) already have EANs stored
        try:
            c2 = connect()
            with c2.cursor() as cur2:
                cur2.execute("""SELECT p.ean, v.name FROM products p JOIN vendors v ON v.id = p.vendor_id
                                WHERE p.ean IS NOT NULL AND p.is_active AND p.in_stock
                                  AND (v.feed_url IS NULL OR v.feed_url = '')""")
                for e, n in cur2.fetchall():
                    EAN_SEEN.setdefault(e, set()).add(n)
            c2.close()
        except Exception as ex:
            print(f"  (could not add stored EANs: {ex})")
        shared = {e: v for e, v in EAN_SEEN.items() if len(v) > 1}
        per = collections.Counter(n for v in shared.values() for n in v)
        print(f"\n  EAN overlap: {len(EAN_SEEN)} distinct EANs across the feeds, {len(shared)} sold by 2+ shops")
        for n, c in per.most_common():
            print(f"    {n:<28} {c} shared EANs")
        pairs = collections.Counter(tuple(sorted(v)) for v in shared.values())
        for pair, c in pairs.most_common(8):
            print(f"    pair {' + '.join(pair)}: {c}")
    print(f"\nDone — {total} products imported/updated across {len(vendors) - len(failed)}/{len(vendors)} vendors")
    if failed:
        print(f"Failed vendors (not updated this run): {', '.join(failed)}")
    flush_redis_cache()

    if failed:
        sys.exit(1)

if __name__ == "__main__":
    main()

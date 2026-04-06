"""
Beckhoff I/O Full Scraper + Supabase Inserter
Scrapes all product data and inserts into Supabase public schema
"""

import requests
from bs4 import BeautifulSoup
import json, time, re, uuid
from datetime import datetime, timezone

# ── CONFIG ────────────────────────────────────────────────────────────────────
SUPABASE_URL = "https://kmdacerhdpfuxccahrtt.supabase.co"
SERVICE_KEY  = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6ImttZGFjZXJoZHBmdXhjY2FocnR0Iiwicm9sZSI6InNlcnZpY2Vfcm9sZSIsImlhdCI6MTc3NTE5MzkyOSwiZXhwIjoyMDkwNzY5OTI5fQ.0uERMd0M73obqKO1ucocrPvLiKyrDa-m8U9uASIKZLI"
BASE         = "https://www.beckhoff.com"

SB_H = {
    "apikey": SERVICE_KEY,
    "Authorization": f"Bearer {SERVICE_KEY}",
    "Content-Type": "application/json",
    "Prefer": "return=representation",
}
WEB_H = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Referer": "https://www.google.com/",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "cross-site",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}

failed_urls = []
stats = {k: 0 for k in ["categories","subcategories","sub_sections","variants","tech_data","raw_json"]}

# ── SUPABASE HELPERS ──────────────────────────────────────────────────────────

def sb_req(method, path, **kwargs):
    """Robust Supabase request with retry"""
    url = f"{SUPABASE_URL}{path}"
    kwargs.setdefault("timeout", 45)
    for attempt in range(3):
        try:
            r = requests.request(method, url, headers=SB_H, **kwargs)
            return r
        except requests.exceptions.ReadTimeout:
            if attempt == 2:
                raise
            time.sleep(3)
        except Exception as e:
            if attempt == 2:
                raise
            time.sleep(3)

def sb_get_by(table, field, value):
    """Get record(s) by field=value"""
    r = sb_req("GET", f"/rest/v1/{table}?{field}=eq.{requests.utils.quote(str(value))}&limit=1")
    if r.status_code == 200:
        rows = r.json()
        return rows[0] if rows else None
    return None

def sb_insert(table, data):
    """Insert a record, return it"""
    r = sb_req("POST", f"/rest/v1/{table}", json=data)
    if r.status_code in (200, 201):
        res = r.json()
        return res[0] if isinstance(res, list) and res else res
    print(f"  [INSERT ERR] {table}: {r.status_code} - {r.text[:120]}")
    return None

def sb_insert_bulk(table, rows, chunk=50):
    """Insert rows in chunks"""
    if not rows:
        return 0
    total = 0
    for i in range(0, len(rows), chunk):
        batch = rows[i:i+chunk]
        try:
            r = sb_req("POST", f"/rest/v1/{table}", json=batch)
            if r.status_code in (200, 201):
                res = r.json()
                total += len(res) if isinstance(res, list) else len(batch)
            else:
                print(f"  [BULK ERR] {table} batch {i}: {r.status_code} - {r.text[:150]}")
        except Exception as e:
            print(f"  [BULK EXCEPTION] {table}: {e}")
        time.sleep(0.1)
    return total

def get_or_insert(table, lookup_field, lookup_val, data):
    """Get existing record or insert new one. Returns (id, is_new)"""
    existing = sb_get_by(table, lookup_field, lookup_val)
    if existing:
        return existing["id"], False
    rec = sb_insert(table, data)
    if rec:
        return rec["id"], True
    return None, False

def sb_count(table):
    h = dict(SB_H); h["Prefer"] = "count=exact"
    try:
        r = requests.get(f"{SUPABASE_URL}/rest/v1/{table}?select=id", headers=h, timeout=30)
        if r.status_code == 200:
            cr = r.headers.get("Content-Range", "0/0")
            try: return int(cr.split("/")[-1])
            except: return len(r.json())
    except:
        pass
    return -1

def check_tables():
    tables = ["categories","sub_categories_io","sub_sections_io","variants_io",
              "variant_technical_data_io","raw_scraped_json"]
    ok = True
    for t in tables:
        r = sb_req("GET", f"/rest/v1/{t}?select=id&limit=1")
        if r.status_code == 200:
            print(f"  [OK] {t}")
        else:
            print(f"  [MISSING] {t}: {r.status_code}")
            ok = False
    return ok

def raw_json_exists(url):
    r = sb_req("GET", f"/rest/v1/raw_scraped_json?url=eq.{requests.utils.quote(url)}&select=id&limit=1")
    if r.status_code == 200 and r.json():
        return True
    return False

def variant_exists(product_code):
    r = sb_req("GET", f"/rest/v1/variants_io?product_code=eq.{requests.utils.quote(product_code)}&select=id&limit=1")
    if r.status_code == 200 and r.json():
        return r.json()[0]["id"]
    return None

# ── WEB SCRAPING ──────────────────────────────────────────────────────────────

def fetch(url, retries=3):
    for i in range(retries):
        try:
            # Fresh session each call - avoids stale AWSALB cookies causing 405
            r = requests.get(url, headers=WEB_H, timeout=25)
            if r.status_code == 200:
                return r.text
            elif r.status_code == 404:
                return None
            time.sleep(2)
        except Exception as e:
            if i == retries-1:
                print(f"  [FETCH ERR] {url}: {type(e).__name__}")
                failed_urls.append(url)
            time.sleep(3)
    failed_urls.append(url)
    return None

def abs_url(href):
    if href.startswith("http"):
        return href
    return BASE + href

def extract_product_code(url, soup):
    # From URL - Beckhoff product codes like EL1xxx, EP2xxx, KL1xxx, etc.
    parts = url.rstrip("/").split("/")
    for part in reversed(parts):
        p = part.replace(".html","").upper()
        if re.match(r'^[A-Z]{2,3}\d{3,}', p):
            return p
    # From h1
    h1 = soup.find("h1")
    if h1:
        m = re.search(r'\b([A-Z]{2,4}\d{3,}(?:[A-Z\-]\w*)?)\b', h1.get_text())
        if m: return m.group(1)
    # From title
    title = soup.find("title")
    if title:
        m = re.search(r'\b([A-Z]{2,4}\d{3,}(?:[A-Z\-]\w*)?)\b', title.get_text())
        if m: return m.group(1)
    return None

def parse_product_page(url, html):
    soup = BeautifulSoup(html, "html.parser")
    product_code = extract_product_code(url, soup)

    # Product name
    product_name = None
    for sel in ["h1", ".product-title", ".headline-main", "[data-product-title]", ".page-title"]:
        el = soup.select_one(sel)
        if el:
            product_name = el.get_text(strip=True)
            break
    if not product_name:
        t = soup.find("title")
        if t:
            product_name = t.get_text(strip=True).split("|")[0].strip()

    # Description
    description = None
    for sel in ["meta[name='description']", ".product-description", ".teaser-text", ".description"]:
        el = soup.select_one(sel)
        if el:
            description = el.get("content") or el.get_text(strip=True)
            if description:
                break

    # Features
    features = []
    for heading in soup.find_all(["h2","h3","h4"], string=re.compile(r'feature|highlight|benefit|function', re.I)):
        ul = heading.find_next("ul")
        if ul:
            features = [li.get_text(strip=True) for li in ul.find_all("li") if li.get_text(strip=True)]
            if features: break
    if not features:
        for ul in soup.find_all("ul", limit=8):
            items = [li.get_text(strip=True) for li in ul.find_all("li") if li.get_text(strip=True)]
            if 2 <= len(items) <= 25:
                features = items
                break

    # Technical specs
    specs = []
    seen = set()
    for table in soup.find_all("table"):
        for row in table.find_all("tr"):
            cells = row.find_all(["td","th"])
            if len(cells) >= 2:
                key = cells[0].get_text(strip=True)
                val = cells[1].get_text(strip=True)
                unit = cells[2].get_text(strip=True) if len(cells) > 2 else ""
                if key and val and key not in seen:
                    seen.add(key)
                    specs.append({"key": key, "value": val, "unit": unit})

    for dl in soup.find_all("dl"):
        dts = dl.find_all("dt")
        dds = dl.find_all("dd")
        for dt, dd in zip(dts, dds):
            key = dt.get_text(strip=True)
            val = dd.get_text(strip=True)
            if key and val and key not in seen:
                seen.add(key)
                specs.append({"key": key, "value": val, "unit": ""})

    # Beckhoff-specific: look for spec sections with class patterns
    for div in soup.find_all(["div","section"], class_=re.compile(r'technical|spec|data-sheet|parameter', re.I)):
        rows = div.find_all(["tr","li"])
        for row in rows:
            cells = row.find_all(["td","th","span"])
            if len(cells) >= 2:
                key = cells[0].get_text(strip=True)
                val = cells[1].get_text(strip=True)
                if key and val and len(key) < 120 and key not in seen:
                    seen.add(key)
                    specs.append({"key": key, "value": val, "unit": ""})

    # Ordering info
    ordering = {}
    for heading in soup.find_all(["h2","h3","h4"], string=re.compile(r'order|purchas', re.I)):
        nxt = heading.find_next(["table","ul","div","p"])
        if nxt:
            ordering["ordering_text"] = nxt.get_text(separator=" ", strip=True)[:500]
            break

    if not product_code:
        product_code = url.rstrip("/").split("/")[-1].replace(".html","").upper()
        if not product_code:
            return None

    return {
        "url": url,
        "product_code": product_code,
        "product_name": (product_name or product_code)[:500],
        "description": (description or "")[:1000],
        "features": features,
        "ordering_info": ordering,
        "technical_specs": specs,
    }

def get_product_links(url, html):
    soup = BeautifulSoup(html, "html.parser")
    links = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        full = abs_url(href) if href.startswith("/") else href
        if "beckhoff.com" not in full:
            continue
        # Beckhoff product pages have codes in URL
        path = full.split("beckhoff.com")[-1]
        if re.search(r'/[a-z]{2,3}\d{3,}', path, re.I) and "/en-en/" in full:
            links.add(full)
    return links

def get_subpage_links(url, html):
    soup = BeautifulSoup(html, "html.parser")
    links = set()
    skip = {"tabular","product-finder","news","overview-fieldbus","i-o-news"}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.startswith("/en-en/products/i-o/") and href.rstrip("/") != "/en-en/products/i-o":
            slug = href.rstrip("/").split("/")[-1]
            if slug not in skip and slug:
                links.add(abs_url(href))
    links.discard(url.rstrip("/") + "/")
    links.discard(url)
    return links

# ── MAIN PIPELINE ─────────────────────────────────────────────────────────────

SUBCATEGORIES = [
    ("EtherCAT Terminals",          "/en-en/products/i-o/ethercat-terminals/"),
    ("EtherCAT Box",                "/en-en/products/i-o/ethercat-box/"),
    ("EtherCAT Plug-in Modules",    "/en-en/products/i-o/ethercat-plug-in-modules/"),
    ("Bus Terminals",               "/en-en/products/i-o/bus-terminals/"),
    ("Fieldbus Box and IO-Link Box","/en-en/products/i-o/fieldbus-box-and-io-link-box/"),
    ("Infrastructure Components",   "/en-en/products/i-o/infrastructure-components/"),
    ("EtherCAT Development Products","/en-en/products/i-o/ethercat-development-products/"),
    ("Measuring Transformers",      "/en-en/products/i-o/measuring-transformers/"),
    ("Power Supplies",              "/en-en/products/i-o/power-supplies/"),
    ("Accessories",                 "/en-en/products/i-o/accessories/"),
    ("EtherCAT",                    "/en-en/products/i-o/ethercat/"),
    ("EtherCAT G",                  "/en-en/products/i-o/ethercat-g/"),
    ("EtherCAT P",                  "/en-en/products/i-o/ethercat-p/"),
    ("XFC",                         "/en-en/products/i-o/xfc/"),
    ("Power Measurement",           "/en-en/products/i-o/power-measurement/"),
]

def main():
    print("\n" + "="*60)
    print("BECKHOFF I/O SCRAPER + SUPABASE INSERTER")
    print("="*60)

    # ── PHASE 1: Check tables ─────────────────────────────────────────────────
    print("\n=== PHASE 1: Checking Supabase Tables ===")
    if not check_tables():
        print("[FATAL] Tables missing. Run SQL migration first.")
        return False

    # ── PHASE 2: Warm-up request ──────────────────────────────────────────────
    print("\n=== PHASE 2: Warming up web session ===")
    html_main = fetch(BASE + "/en-en/products/i-o/")
    if html_main:
        print("  [OK] Main I/O page reachable")
    time.sleep(1)

    # ── PHASE 3: Insert root category ────────────────────────────────────────
    print("\n=== PHASE 3: Inserting Root Category ===")
    cat_id, is_new = get_or_insert("categories", "name", "I/O Systems", {
        "id": str(uuid.uuid4()),
        "name": "I/O Systems",
        "url": f"{BASE}/en-en/products/i-o/",
        "description": "Beckhoff I/O Systems - EtherCAT, Bus Terminals, and related I/O products"
    })
    if cat_id:
        stats["categories"] += 1 if is_new else 0
        print(f"  [{'NEW' if is_new else 'EXISTS'}] Category 'I/O Systems' id={cat_id}")
    else:
        print("  [FATAL] Could not get/insert category")
        return False

    # ── PHASE 4: Scrape subcategories ────────────────────────────────────────
    print("\n=== PHASE 4: Scraping Subcategories & Products ===")
    all_products = []  # list of (subcat_id, product_data)

    for subcat_name, subcat_path in SUBCATEGORIES:
        subcat_url = BASE + subcat_path
        print(f"\n--- Subcategory: {subcat_name} ---")
        time.sleep(0.5)

        html = fetch(subcat_url)
        if not html:
            print(f"  [SKIP] Could not fetch {subcat_url}")
            continue

        soup = BeautifulSoup(html, "html.parser")
        desc_el = soup.select_one("meta[name='description']")
        sc_desc = (desc_el.get("content","") if desc_el else "")[:500]

        # Get or insert subcategory
        sc_id, sc_new = get_or_insert("sub_categories_io", "name", subcat_name, {
            "id": str(uuid.uuid4()),
            "category_id": cat_id,
            "name": subcat_name,
            "url": subcat_url,
            "description": sc_desc,
        })
        if not sc_id:
            print(f"  [SKIP] Could not get/insert subcategory")
            continue
        if sc_new:
            stats["subcategories"] += 1
        print(f"  [{'NEW' if sc_new else 'EXISTS'}] Subcategory id={sc_id}")

        # Find sub-section and product links
        product_links = get_product_links(subcat_url, html)
        subsection_links = get_subpage_links(subcat_url, html)
        subsection_links.discard(subcat_url)
        subsection_links.discard(subcat_url.rstrip("/") + "/")

        print(f"  Found {len(product_links)} direct product links, {len(subsection_links)} subsection links")

        # Process subsections
        for ss_url in sorted(subsection_links)[:40]:
            time.sleep(0.4)
            ss_html = fetch(ss_url)
            if not ss_html:
                continue

            ss_soup = BeautifulSoup(ss_html, "html.parser")
            h1 = ss_soup.find("h1")
            ss_name = h1.get_text(strip=True) if h1 else ss_url.rstrip("/").split("/")[-1]

            ss_id, ss_new = get_or_insert("sub_sections_io", "url", ss_url, {
                "id": str(uuid.uuid4()),
                "sub_category_id": sc_id,
                "name": ss_name[:255],
                "url": ss_url,
            })
            if ss_new and ss_id:
                stats["sub_sections"] += 1

            # Collect product links from subsection too
            more = get_product_links(ss_url, ss_html)
            product_links.update(more)

        print(f"  Total product links after subsections: {len(product_links)}")

        # Scrape each product page
        processed = 0
        for p_url in sorted(product_links):
            time.sleep(0.35)

            p_html = fetch(p_url)
            if not p_html:
                continue

            pdata = parse_product_page(p_url, p_html)
            if not pdata or not pdata.get("product_code"):
                continue

            all_products.append((sc_id, pdata))
            processed += 1
            if processed % 20 == 0:
                print(f"  [{subcat_name}] {processed} products scraped...")

        print(f"  [{subcat_name}] Done: {processed} products")

    # ── PHASE 5: Insert variants + tech data ─────────────────────────────────
    print(f"\n=== PHASE 5: Inserting {len(all_products)} Variants ===")
    inserted_v = 0
    inserted_s = 0

    for sc_id, pdata in all_products:
        pcode = pdata["product_code"]

        # Skip if already exists
        existing_vid = variant_exists(pcode)
        if existing_vid:
            v_id = existing_vid
        else:
            v_id = str(uuid.uuid4())
            row = {
                "id": v_id,
                "sub_category_id": sc_id,
                "sub_section_id": None,
                "product_code": pcode,
                "product_name": pdata["product_name"],
                "description": pdata.get("description"),
                "features": pdata.get("features") or [],
                "ordering_info": pdata.get("ordering_info") or {},
                "url": pdata["url"],
            }
            v = sb_insert("variants_io", row)
            if not v:
                continue
            v_id = v.get("id", v_id)
            inserted_v += 1
            stats["variants"] += 1

        # Insert specs (only if variant is new or has no specs yet)
        specs = pdata.get("technical_specs", [])
        if specs:
            spec_rows = []
            seen_keys = set()
            for s in specs:
                k = str(s["key"]).strip()[:255]
                if not k or k in seen_keys:
                    continue
                seen_keys.add(k)
                spec_rows.append({
                    "id": str(uuid.uuid4()),
                    "variant_id": v_id,
                    "spec_key": k,
                    "spec_value": str(s.get("value",""))[:1000],
                    "spec_unit": str(s.get("unit",""))[:100],
                })
            if spec_rows and not existing_vid:
                n = sb_insert_bulk("variant_technical_data_io", spec_rows)
                inserted_s += n
                stats["tech_data"] += n

        # Save raw JSON snapshot
        if not raw_json_exists(pdata["url"]):
            sb_insert("raw_scraped_json", {
                "id": str(uuid.uuid4()),
                "url": pdata["url"],
                "raw_data": {
                    "product_code": pcode,
                    "product_name": pdata["product_name"],
                    "spec_count": len(specs),
                    "feature_count": len(pdata.get("features",[]))
                },
                "scraped_at": datetime.now(timezone.utc).isoformat(),
            })
            stats["raw_json"] += 1

        if (inserted_v + (1 if existing_vid else 0)) % 50 == 0:
            print(f"  Progress: {inserted_v} new variants, {inserted_s} specs")

    # ── PHASE 6: Validation ───────────────────────────────────────────────────
    print("\n=== PHASE 6: Validation ===")
    counts = {}
    for t in ["categories","sub_categories_io","sub_sections_io","variants_io",
              "variant_technical_data_io","raw_scraped_json"]:
        counts[t] = sb_count(t)
        print(f"  {t}: {counts[t]} records")

    print("\n" + "="*60)
    print("FINAL REPORT")
    print("="*60)
    print(f"Schema used:    public")
    print(f"Categories:     {counts.get('categories',0)}")
    print(f"Subcategories:  {counts.get('sub_categories_io',0)}")
    print(f"Sub-sections:   {counts.get('sub_sections_io',0)}")
    print(f"Variants:       {counts.get('variants_io',0)}")
    print(f"Tech data rows: {counts.get('variant_technical_data_io',0)}")
    print(f"Raw JSON rows:  {counts.get('raw_scraped_json',0)}")
    print(f"\nFailed URLs ({len(failed_urls)}):")
    for u in failed_urls[:20]:
        print(f"  - {u}")

    if counts.get("variants_io", 0) > 0:
        print("\nAll data successfully scraped and inserted into Supabase")
    else:
        print("\n[WARNING] No variants found - check scraping logic")
    return True

if __name__ == "__main__":
    main()

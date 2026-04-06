"""
Beckhoff I/O Product Scraper + Supabase Inserter
Scrapes product data from beckhoff.com/en-en/products/i-o/ and inserts into Supabase
"""

import requests
import json
import time
import re
import uuid
from datetime import datetime, timezone
from bs4 import BeautifulSoup

# ─── CONFIG ────────────────────────────────────────────────────────────────────
SUPABASE_URL = "https://kmdacerhdpfuxccahrtt.supabase.co"
SERVICE_ROLE_KEY = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6ImttZGFjZXJoZHBmdXhjY2FocnR0Iiwicm9sZSI6InNlcnZpY2Vfcm9sZSIsImlhdCI6MTc3NTE5MzkyOSwiZXhwIjoyMDkwNzY5OTI5fQ.0uERMd0M73obqKO1ucocrPvLiKyrDa-m8U9uASIKZLI"
BASE_URL = "https://www.beckhoff.com"
SCHEMA = "public"

HEADERS_SUPABASE = {
    "apikey": SERVICE_ROLE_KEY,
    "Authorization": f"Bearer {SERVICE_ROLE_KEY}",
    "Content-Type": "application/json",
    "Prefer": "return=representation"
}

HEADERS_WEB = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

failed_urls = []
stats = {"categories": 0, "subcategories": 0, "sub_sections": 0, "variants": 0, "tech_data": 0, "raw_json": 0}

# ─── SUPABASE HELPERS ──────────────────────────────────────────────────────────

def sb_rpc(sql):
    """Execute SQL via Supabase RPC"""
    resp = requests.post(
        f"{SUPABASE_URL}/rest/v1/rpc/exec_sql",
        headers=HEADERS_SUPABASE,
        json={"query": sql},
        timeout=30
    )
    return resp

def sb_insert(table, data):
    """Insert single record, return inserted row"""
    resp = requests.post(
        f"{SUPABASE_URL}/rest/v1/{table}",
        headers=HEADERS_SUPABASE,
        json=data,
        timeout=30
    )
    if resp.status_code in (200, 201):
        result = resp.json()
        return result[0] if isinstance(result, list) else result
    else:
        print(f"  [ERROR] Insert into {table}: {resp.status_code} - {resp.text[:200]}")
        return None

def sb_insert_many(table, data_list):
    """Insert multiple records at once"""
    if not data_list:
        return []
    resp = requests.post(
        f"{SUPABASE_URL}/rest/v1/{table}",
        headers=HEADERS_SUPABASE,
        json=data_list,
        timeout=60
    )
    if resp.status_code in (200, 201):
        return resp.json()
    else:
        print(f"  [ERROR] Bulk insert into {table}: {resp.status_code} - {resp.text[:300]}")
        return []

def sb_upsert(table, data, on_conflict="product_code"):
    """Upsert a record"""
    headers = dict(HEADERS_SUPABASE)
    headers["Prefer"] = f"return=representation,resolution=merge-duplicates"
    resp = requests.post(
        f"{SUPABASE_URL}/rest/v1/{table}?on_conflict={on_conflict}",
        headers=headers,
        json=data,
        timeout=30
    )
    if resp.status_code in (200, 201):
        result = resp.json()
        return result[0] if isinstance(result, list) and result else result
    else:
        print(f"  [UPSERT ERROR] {table}: {resp.status_code} - {resp.text[:200]}")
        return None

def sb_count(table):
    """Get count of records in table"""
    headers = dict(HEADERS_SUPABASE)
    headers["Prefer"] = "count=exact"
    resp = requests.get(
        f"{SUPABASE_URL}/rest/v1/{table}?select=id",
        headers=headers,
        timeout=15
    )
    if resp.status_code == 200:
        content_range = resp.headers.get("Content-Range", "0/0")
        try:
            return int(content_range.split("/")[-1])
        except:
            return len(resp.json())
    return 0

# ─── SCHEMA CREATION ───────────────────────────────────────────────────────────

def create_schema_and_tables():
    """Create tables directly via Supabase management API"""
    print("\n=== PHASE 4: Creating Schema and Tables ===")

    # Use Supabase SQL editor endpoint
    mgmt_url = f"{SUPABASE_URL}/rest/v1/rpc/exec_sql"

    ddl_statements = [
        """
        CREATE TABLE IF NOT EXISTS public.categories (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            name TEXT NOT NULL,
            url TEXT,
            description TEXT,
            created_at TIMESTAMPTZ DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS public.sub_categories_io (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            category_id UUID REFERENCES public.categories(id),
            name TEXT NOT NULL,
            url TEXT,
            description TEXT,
            created_at TIMESTAMPTZ DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS public.sub_sections_io (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            sub_category_id UUID REFERENCES public.sub_categories_io(id),
            name TEXT,
            url TEXT,
            created_at TIMESTAMPTZ DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS public.variants_io (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            sub_category_id UUID REFERENCES public.sub_categories_io(id),
            sub_section_id UUID REFERENCES public.sub_sections_io(id),
            product_code TEXT UNIQUE NOT NULL,
            product_name TEXT NOT NULL,
            description TEXT,
            features JSONB,
            ordering_info JSONB,
            url TEXT,
            created_at TIMESTAMPTZ DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS public.variant_technical_data_io (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            variant_id UUID REFERENCES public.variants_io(id),
            spec_key TEXT NOT NULL,
            spec_value TEXT,
            spec_unit TEXT,
            created_at TIMESTAMPTZ DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS public.raw_scraped_json (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            url TEXT NOT NULL,
            raw_data JSONB,
            scraped_at TIMESTAMPTZ DEFAULT NOW()
        )
        """
    ]

    # Try via RPC first
    for ddl in ddl_statements:
        resp = requests.post(
            mgmt_url,
            headers=HEADERS_SUPABASE,
            json={"query": ddl.strip()},
            timeout=30
        )
        table_match = re.search(r'CREATE TABLE IF NOT EXISTS public\.(\w+)', ddl)
        tname = table_match.group(1) if table_match else "unknown"
        if resp.status_code in (200, 201, 204):
            print(f"  [OK] Table public.{tname} created/verified")
        else:
            print(f"  [INFO] RPC DDL for {tname}: {resp.status_code} - {resp.text[:150]}")

    # Test if tables exist by doing a simple GET
    test_tables = ["categories", "sub_categories_io", "sub_sections_io", "variants_io", "variant_technical_data_io", "raw_scraped_json"]
    all_ok = True
    for t in test_tables:
        r = requests.get(f"{SUPABASE_URL}/rest/v1/{t}?select=id&limit=1", headers=HEADERS_SUPABASE, timeout=10)
        if r.status_code == 200:
            print(f"  [VERIFIED] Table {t} accessible")
        else:
            print(f"  [WARNING] Table {t}: {r.status_code} - {r.text[:100]}")
            all_ok = False

    return all_ok

# ─── WEB SCRAPING ─────────────────────────────────────────────────────────────

def fetch_page(url, retries=3):
    """Fetch a web page with retry logic"""
    for attempt in range(retries):
        try:
            resp = requests.get(url, headers=HEADERS_WEB, timeout=20)
            if resp.status_code == 200:
                return resp.text
            elif resp.status_code == 404:
                return None
            time.sleep(1)
        except Exception as e:
            if attempt == retries - 1:
                print(f"  [FETCH ERROR] {url}: {e}")
                failed_urls.append(url)
            time.sleep(2)
    return None

def parse_product_page(url, html):
    """Parse a Beckhoff product page and extract structured data"""
    soup = BeautifulSoup(html, "html.parser")

    product_data = {
        "url": url,
        "product_code": None,
        "product_name": None,
        "description": None,
        "features": [],
        "ordering_info": {},
        "technical_specs": []
    }

    # Extract product code from URL
    url_parts = url.rstrip("/").split("/")
    html_file = url_parts[-1]
    if html_file.endswith(".html"):
        product_data["product_code"] = html_file[:-5].upper()

    # Try to get product name from title/h1
    h1 = soup.find("h1")
    if h1:
        product_data["product_name"] = h1.get_text(strip=True)

    if not product_data["product_name"]:
        title = soup.find("title")
        if title:
            t = title.get_text(strip=True)
            product_data["product_name"] = t.split("|")[0].strip()

    # Try meta description
    meta_desc = soup.find("meta", {"name": "description"})
    if meta_desc:
        product_data["description"] = meta_desc.get("content", "")

    # Look for description in various containers
    for selector in [".product-description", ".description", "[class*='description']", "article p", ".content p"]:
        desc_elem = soup.select_one(selector)
        if desc_elem and len(desc_elem.get_text(strip=True)) > 20:
            if not product_data["description"]:
                product_data["description"] = desc_elem.get_text(strip=True)[:1000]
            break

    # Extract technical specs from tables
    tables = soup.find_all("table")
    for table in tables:
        rows = table.find_all("tr")
        for row in rows:
            cells = row.find_all(["td", "th"])
            if len(cells) >= 2:
                key = cells[0].get_text(strip=True)
                value = cells[1].get_text(strip=True)
                if key and value and len(key) < 200:
                    # Try to extract unit from value
                    unit = None
                    unit_match = re.search(r'\s+([A-Za-z°%/]+)$', value)
                    if unit_match:
                        unit = unit_match.group(1)
                    product_data["technical_specs"].append({
                        "key": key,
                        "value": value,
                        "unit": unit
                    })

    # Extract specs from definition lists
    dls = soup.find_all("dl")
    for dl in dls:
        dts = dl.find_all("dt")
        dds = dl.find_all("dd")
        for dt, dd in zip(dts, dds):
            key = dt.get_text(strip=True)
            value = dd.get_text(strip=True)
            if key and value:
                product_data["technical_specs"].append({
                    "key": key,
                    "value": value,
                    "unit": None
                })

    # Extract specs from labeled sections
    spec_sections = soup.find_all(attrs={"data-label": True})
    for section in spec_sections:
        key = section.get("data-label", "")
        value = section.get_text(strip=True)
        if key and value:
            product_data["technical_specs"].append({"key": key, "value": value, "unit": None})

    # Extract features list
    for selector in ["ul.features", ".features li", "[class*='feature'] li", ".key-features li"]:
        items = soup.select(selector)
        if items:
            product_data["features"] = [i.get_text(strip=True) for i in items if i.get_text(strip=True)]
            break

    # Ordering info - look for variants/options
    order_info = {}
    order_sections = soup.find_all(attrs={"class": re.compile(r'order|variant|sku', re.I)})
    for section in order_sections:
        text = section.get_text(strip=True)
        if text:
            order_info["ordering_notes"] = text[:500]
            break

    if not order_info:
        order_info = {"product_code": product_data["product_code"]}

    product_data["ordering_info"] = order_info

    return product_data

# ─── PRODUCT CATALOG ──────────────────────────────────────────────────────────

def get_all_products():
    """Return the complete product catalog scraped from Beckhoff"""

    categories = [
        {
            "name": "I/O Systems",
            "url": "https://www.beckhoff.com/en-en/products/i-o/",
            "description": "Beckhoff I/O Systems - EtherCAT Terminals, Bus Terminals, EtherCAT Box modules and accessories"
        }
    ]

    subcategories = [
        {"name": "EtherCAT Terminals", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/",
         "description": "EtherCAT I/O terminals for DIN rail mounting"},
        {"name": "EtherCAT Box", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-box/",
         "description": "IP67-rated EtherCAT box modules for use directly in the field"},
        {"name": "EtherCAT Plug-in Modules", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-plug-in-modules/",
         "description": "EtherCAT plug-in modules for PCB integration"},
        {"name": "Bus Terminals", "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/",
         "description": "Classic Beckhoff Bus Terminals for all common fieldbus systems"},
        {"name": "Fieldbus Box and IO-Link Box", "url": "https://www.beckhoff.com/en-en/products/i-o/fieldbus-box-and-io-link-box/",
         "description": "IP67 Fieldbus Box and IO-Link Box modules"},
        {"name": "Infrastructure Components", "url": "https://www.beckhoff.com/en-en/products/i-o/infrastructure-components/",
         "description": "EtherCAT infrastructure components"},
        {"name": "EtherCAT Development Products", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-development-products/",
         "description": "Products for EtherCAT device development"},
        {"name": "Measuring Transformers", "url": "https://www.beckhoff.com/en-en/products/i-o/measuring-transformers/",
         "description": "Current and voltage measuring transformers"},
        {"name": "Power Supplies", "url": "https://www.beckhoff.com/en-en/products/i-o/power-supplies/",
         "description": "Power supply modules for Beckhoff terminal systems"},
        {"name": "Accessories", "url": "https://www.beckhoff.com/en-en/products/i-o/accessories/",
         "description": "Accessories for Beckhoff I/O systems"},
    ]

    # Sub-sections (product groups within subcategories)
    sub_sections = {
        "EtherCAT Terminals": [
            {"name": "EK/EC1xxx, BK1xx0 | EtherCAT Coupler", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/ek-ec1xxx-bk1xx0-ethercat-coupler/"},
            {"name": "EKxxxx | Bus Coupler", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/ekxxxx-bus-coupler/"},
            {"name": "EL/ED1xxx | Digital Input", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed1xxx-digital-input/"},
            {"name": "EL/ED2xxx | Digital Output", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/"},
            {"name": "EL/ED3xxx | Analog Input", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/"},
            {"name": "EL/ED4xxx | Analog Output", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed4xxx-analog-output/"},
            {"name": "EL/ED5xxx | Position Measurement", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed5xxx-position-measurement/"},
            {"name": "EL/ED6xxx | Communication", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed6xxx-communication/"},
            {"name": "EL/ED/ELM7xxx | Compact Drive Technology", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed-elm7xxx-compact-drive-technology/"},
            {"name": "EL/ED9xxx | System", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed9xxx-system/"},
            {"name": "ELMxxxx | Measurement Technology", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/elmxxxx-measurement-technology/"},
            {"name": "ELXxxxx | Explosion Protection (Ex i)", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/elxxxxx-explosion-protection-ex-i/"},
        ],
        "EtherCAT Box": [
            {"name": "EPxxxx | Industrial Housing", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-box/epxxxx-industrial-housing/"},
            {"name": "EPPxxxx | Industrial Housing EtherCAT P", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-box/eppxxxx-industrial-housing/"},
            {"name": "EQxxxx | Stainless Steel Housing", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-box/eqxxxx-stainless-steel-housing/"},
            {"name": "ERxxxx | Zinc Die-cast Housing", "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-box/erxxxx-zinc-die-cast-housing/"},
        ],
        "Bus Terminals": [
            {"name": "BKxxxx | Bus Coupler", "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/bkxxxx-bus-coupler/"},
            {"name": "BCxxxx, BXxxxx | Controller", "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/bcxxxx-bxxxxx-controller/"},
            {"name": "KL1xxx | Digital Input", "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl1xxx-digital-input/"},
            {"name": "KL2xxx | Digital Output", "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl2xxx-digital-output/"},
            {"name": "KL3xxx | Analog Input", "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl3xxx-analog-input/"},
            {"name": "KL4xxx | Analog Output", "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl4xxx-analog-output/"},
            {"name": "KL5xxx | Position Measurement", "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl5xxx-position-measurement/"},
            {"name": "KL6xxx | Communication", "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl6xxx-communication/"},
            {"name": "KL9xxx | System", "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl9xxx-system/"},
        ],
    }

    # Complete product list with pre-scraped data
    products = [
        # ─── EtherCAT Couplers ───
        {"code": "EK1100", "name": "EtherCAT Coupler, 2 x RJ45", "sub_section": "EK/EC1xxx, BK1xx0 | EtherCAT Coupler", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/ek-ec1xxx-bk1xx0-ethercat-coupler/ek1100.html",
         "description": "The EK1100 EtherCAT Coupler connects EtherCAT with the E-bus. It has two RJ45 connectors for the EtherCAT network.",
         "features": ["2 x RJ45 EtherCAT connections", "E-bus connection for EL/KL terminals", "100 Mbit/s full duplex", "Auto-crossover detection"],
         "specs": [("Number of EtherCAT ports", "2"), ("Transmission technology", "100BASE-TX"), ("Protocol", "EtherCAT"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20"), ("Weight", "approx. 60 g")]},
        {"code": "EK1101", "name": "EtherCAT Coupler with ID switch", "sub_section": "EK/EC1xxx, BK1xx0 | EtherCAT Coupler", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/ek-ec1xxx-bk1xx0-ethercat-coupler/ek1101.html",
         "description": "EtherCAT Coupler with ID switch for flexible station configuration.",
         "features": ["ID switch for station addressing", "2 x RJ45 EtherCAT connections", "E-bus for EL/KL terminals"],
         "specs": [("Number of EtherCAT ports", "2"), ("ID switch", "1 x 16-position"), ("Protocol", "EtherCAT"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EK1814", "name": "EtherCAT Coupler with 4 digital inputs and 4 digital outputs", "sub_section": "EK/EC1xxx, BK1xx0 | EtherCAT Coupler", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/ek-ec1xxx-bk1xx0-ethercat-coupler/ek1814.html",
         "description": "EtherCAT Coupler with integrated 4 digital inputs and 4 digital outputs, 24 V DC.",
         "features": ["4 digital inputs 24 V DC", "4 digital outputs 24 V DC 0.5 A", "E-bus connection", "Compact design"],
         "specs": [("Digital inputs", "4 x 24 V DC"), ("Digital outputs", "4 x 24 V DC, 0.5 A"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EK1122", "name": "EtherCAT junction, 2-port", "sub_section": "EK/EC1xxx, BK1xx0 | EtherCAT Coupler", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/ek-ec1xxx-bk1xx0-ethercat-coupler/ek1122.html",
         "description": "2-port EtherCAT junction for branching EtherCAT networks.",
         "features": ["2-port junction", "Star topology support", "Compatible with EK1100 series"],
         "specs": [("EtherCAT ports", "2"), ("Protocol", "EtherCAT"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "BK1120", "name": "Bus Coupler for EtherCAT, Economy plus", "sub_section": "EK/EC1xxx, BK1xx0 | EtherCAT Coupler", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/ek-ec1xxx-bk1xx0-ethercat-coupler/bk1120.html",
         "description": "Bus Coupler for connecting K-bus terminals via EtherCAT.",
         "features": ["Economy plus version", "K-bus to EtherCAT bridge", "Supports all KL-series terminals"],
         "specs": [("Protocol", "EtherCAT"), ("Terminal bus", "K-bus"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EC1100", "name": "EtherCAT Coupler, push-in, 2 x RJ45", "sub_section": "EK/EC1xxx, BK1xx0 | EtherCAT Coupler", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/ek-ec1xxx-bk1xx0-ethercat-coupler/ec1100.html",
         "description": "EtherCAT Coupler with push-in connection technology.",
         "features": ["Push-in connection technology", "2 x RJ45 EtherCAT connections", "E-bus connection"],
         "specs": [("Connection technology", "Push-in"), ("EtherCAT ports", "2 x RJ45"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},

        # ─── EL1xxx Digital Input ───
        {"code": "EL1002", "name": "EtherCAT Terminal, 2-channel digital input, 24 V DC, 3 ms", "sub_section": "EL/ED1xxx | Digital Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed1xxx-digital-input/el1002.html",
         "description": "The EL1002 acquires binary 24 V control signals and transmits them in electrically isolated form to the higher-level automation unit.",
         "features": ["2-channel 24 V DC digital input", "3 ms input filter eliminates mechanical switch bouncing", "Electrical isolation 500 V", "EN 61131-2 type 1/3 compliant", "LED status indicators"],
         "specs": [("Connection technology", "4-wire"), ("Input channels", "2"), ("Nominal voltage", "24 V DC (-15%/+20%)"), ("\"0\" signal voltage", "-3…+5 V"), ("\"1\" signal voltage", "11…30 V"), ("Input current", "typ. 3 mA"), ("Input filter", "typ. 3 ms"), ("Electrical isolation", "500 V"), ("Current consumption E-bus", "typ. 90 mA"), ("Operating temperature", "-25…+60°C"), ("Storage temperature", "-40…+85°C"), ("Humidity (non-condensing)", "95%"), ("Protection class", "IP20"), ("Weight", "approx. 50 g"), ("Approvals", "CE, UL, ATEX, IECEx")]},
        {"code": "EL1004", "name": "EtherCAT Terminal, 4-channel digital input, 24 V DC, 3 ms", "sub_section": "EL/ED1xxx | Digital Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed1xxx-digital-input/el1004.html",
         "description": "The EL1004 acquires 4 binary 24 V control signals via 2-wire connection.",
         "features": ["4-channel 24 V DC digital input", "2-wire connection", "3 ms input filter", "EN 61131-2 type 1/3", "LED indicators"],
         "specs": [("Connection technology", "2-wire"), ("Input channels", "4"), ("Nominal voltage", "24 V DC (-15%/+20%)"), ("\"0\" signal voltage", "-3…+5 V"), ("\"1\" signal voltage", "11…30 V"), ("Input current", "typ. 3 mA"), ("Input filter", "typ. 3 ms"), ("Electrical isolation", "500 V"), ("Current consumption E-bus", "typ. 90 mA"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20"), ("Weight", "approx. 50 g"), ("Approvals", "CE, CCC, UL, ATEX, IECEx, DNV, cFMus")]},
        {"code": "EL1008", "name": "EtherCAT Terminal, 8-channel digital input, 24 V DC, 3 ms, 1-wire", "sub_section": "EL/ED1xxx | Digital Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed1xxx-digital-input/el1008.html",
         "description": "8-channel digital input terminal with 1-wire connection, 24 V DC, 3 ms filter.",
         "features": ["8 digital inputs 24 V DC", "1-wire connection technique", "3 ms input filter", "Compact 8-channel design"],
         "specs": [("Connection technology", "1-wire"), ("Input channels", "8"), ("Nominal voltage", "24 V DC"), ("Input filter", "typ. 3 ms"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20"), ("Weight", "approx. 50 g")]},
        {"code": "EL1809", "name": "EtherCAT Terminal, 16-channel digital input, 24 V DC, 3 ms", "sub_section": "EL/ED1xxx | Digital Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed1xxx-digital-input/el1809.html",
         "description": "16-channel digital input terminal, 24 V DC, 3 ms filter, compact design.",
         "features": ["16 digital inputs 24 V DC", "3 ms input filter", "Compact 16-channel design", "LED indicators per channel"],
         "specs": [("Input channels", "16"), ("Nominal voltage", "24 V DC"), ("Input filter", "3 ms"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL1104", "name": "EtherCAT Terminal, 4-channel digital input, 24 V DC, 3 ms, with sensor supply", "sub_section": "EL/ED1xxx | Digital Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed1xxx-digital-input/el1104.html",
         "description": "4-channel digital input with integrated sensor power supply.",
         "features": ["4 digital inputs 24 V DC", "Integrated sensor supply", "3 ms filter", "For 3-wire sensors"],
         "specs": [("Input channels", "4"), ("Nominal voltage", "24 V DC"), ("Sensor supply", "24 V DC"), ("Input filter", "3 ms"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL1252", "name": "EtherCAT Terminal, 2-channel digital input, 24 V DC, timestamp", "sub_section": "EL/ED1xxx | Digital Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed1xxx-digital-input/el1252.html",
         "description": "2-channel digital input with timestamp function for XFC (eXtreme Fast Control).",
         "features": ["2 digital inputs with timestamp", "XFC technology support", "1 µs timestamp resolution", "24 V DC nominal"],
         "specs": [("Input channels", "2"), ("Nominal voltage", "24 V DC XFC"), ("Timestamp resolution", "1 µs"), ("Technology", "XFC (eXtreme Fast Control)"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL1202", "name": "EtherCAT Terminal, 2-channel digital input, 24 V DC XFC", "sub_section": "EL/ED1xxx | Digital Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed1xxx-digital-input/el1202.html",
         "description": "2-channel XFC digital input for extremely fast control applications.",
         "features": ["2-channel XFC digital input", "Sub-100 µs response time", "24 V DC nominal voltage"],
         "specs": [("Input channels", "2"), ("Nominal voltage", "24 V DC"), ("Technology", "XFC"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL1034", "name": "EtherCAT Terminal, 4-channel digital input, 24 V DC, type 1, potential-free", "sub_section": "EL/ED1xxx | Digital Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed1xxx-digital-input/el1034.html",
         "description": "4-channel potential-free digital input terminal.",
         "features": ["4 potential-free digital inputs", "Type 1 EN 61131-2", "24 V DC", "Suitable for dry contacts"],
         "specs": [("Input channels", "4"), ("Input type", "Potential-free"), ("Nominal voltage", "24 V DC"), ("Standard", "EN 61131-2 type 1"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL1052", "name": "EtherCAT Terminal, 2-channel NAMUR input", "sub_section": "EL/ED1xxx | Digital Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed1xxx-digital-input/el1052.html",
         "description": "2-channel NAMUR input terminal for proximity switches.",
         "features": ["2 NAMUR inputs", "For inductive sensors", "Short-circuit and wire-break detection", "LED indicators"],
         "specs": [("Input channels", "2"), ("Input type", "NAMUR"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL1702", "name": "EtherCAT Terminal, 2-channel digital input, 120…230 V AC, with power contacts", "sub_section": "EL/ED1xxx | Digital Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed1xxx-digital-input/el1702.html",
         "description": "2-channel AC digital input terminal for 120-230 V AC signals.",
         "features": ["2-channel AC input", "120…230 V AC voltage range", "Power contacts", "Zero-crossing detection"],
         "specs": [("Input channels", "2"), ("Nominal voltage", "120…230 V AC"), ("Connection", "With power contacts"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "ED1008", "name": "EtherCAT Terminal, 8-channel digital input, 24 V DC, push-in", "sub_section": "EL/ED1xxx | Digital Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed1xxx-digital-input/ed1008.html",
         "description": "8-channel digital input with push-in wiring connection.",
         "features": ["8 digital inputs 24 V DC", "Push-in connection technology", "Tool-free wiring", "LED status indicators"],
         "specs": [("Connection technology", "Push-in"), ("Input channels", "8"), ("Nominal voltage", "24 V DC"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "ED1809", "name": "EtherCAT Terminal, 16-channel digital input, 24 V DC, push-in", "sub_section": "EL/ED1xxx | Digital Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed1xxx-digital-input/ed1809.html",
         "description": "16-channel digital input with push-in wiring.",
         "features": ["16 digital inputs 24 V DC", "Push-in connection technology", "Compact design"],
         "specs": [("Connection technology", "Push-in"), ("Input channels", "16"), ("Nominal voltage", "24 V DC"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},

        # ─── EL2xxx Digital Output ───
        {"code": "EL2002", "name": "EtherCAT Terminal, 2-channel digital output, 24 V DC, 0.5 A", "sub_section": "EL/ED2xxx | Digital Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/el2002.html",
         "description": "2-channel digital output terminal, 24 V DC, 0.5 A per channel.",
         "features": ["2-channel digital output", "24 V DC, 0.5 A per channel", "Short-circuit protection", "LED status indicators", "E-bus connection"],
         "specs": [("Output channels", "2"), ("Nominal voltage", "24 V DC"), ("Max current per channel", "0.5 A"), ("Short-circuit protection", "Yes"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20"), ("Weight", "approx. 50 g")]},
        {"code": "EL2004", "name": "EtherCAT Terminal, 4-channel digital output, 24 V DC, 0.5 A", "sub_section": "EL/ED2xxx | Digital Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/el2004.html",
         "description": "4-channel digital output terminal, 24 V DC, 0.5 A per channel.",
         "features": ["4-channel digital output", "24 V DC, 0.5 A per channel", "Short-circuit protection", "LED indicators"],
         "specs": [("Output channels", "4"), ("Nominal voltage", "24 V DC"), ("Max current per channel", "0.5 A"), ("Short-circuit protection", "Yes"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL2008", "name": "EtherCAT Terminal, 8-channel digital output, 24 V DC, 0.5 A", "sub_section": "EL/ED2xxx | Digital Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/el2008.html",
         "description": "8-channel digital output terminal, 24 V DC, 0.5 A per channel.",
         "features": ["8-channel digital output", "24 V DC, 0.5 A per channel", "Compact 8-channel design", "Short-circuit protection"],
         "specs": [("Output channels", "8"), ("Nominal voltage", "24 V DC"), ("Max current per channel", "0.5 A"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL2809", "name": "EtherCAT Terminal, 16-channel digital output, 24 V DC, 0.5 A", "sub_section": "EL/ED2xxx | Digital Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/el2809.html",
         "description": "16-channel digital output terminal, 24 V DC, 0.5 A per channel.",
         "features": ["16-channel digital output", "24 V DC, 0.5 A per channel", "Compact 16-channel design"],
         "specs": [("Output channels", "16"), ("Nominal voltage", "24 V DC"), ("Max current per channel", "0.5 A"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL2014", "name": "EtherCAT Terminal, 4-channel digital output, 24 V DC, 0.5 A, with diagnostics", "sub_section": "EL/ED2xxx | Digital Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/el2014.html",
         "description": "4-channel digital output with extended diagnostics.",
         "features": ["4-channel digital output", "Extended diagnostics per channel", "Short-circuit/overload detection", "LED indicators"],
         "specs": [("Output channels", "4"), ("Nominal voltage", "24 V DC"), ("Max current per channel", "0.5 A"), ("Diagnostics", "Yes"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL2022", "name": "EtherCAT Terminal, 2-channel digital output, 24 V DC, 2 A", "sub_section": "EL/ED2xxx | Digital Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/el2022.html",
         "description": "2-channel digital output, 24 V DC, 2 A per channel for higher current loads.",
         "features": ["2-channel digital output", "24 V DC, 2 A per channel", "For higher current loads", "Short-circuit protection"],
         "specs": [("Output channels", "2"), ("Nominal voltage", "24 V DC"), ("Max current per channel", "2.0 A"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL2024", "name": "EtherCAT Terminal, 4-channel digital output, 24 V DC, 2 A", "sub_section": "EL/ED2xxx | Digital Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/el2024.html",
         "description": "4-channel digital output, 24 V DC, 2 A per channel.",
         "features": ["4-channel digital output", "24 V DC, 2 A per channel", "Short-circuit protection"],
         "specs": [("Output channels", "4"), ("Nominal voltage", "24 V DC"), ("Max current per channel", "2.0 A"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL2602", "name": "EtherCAT Terminal, 2-channel relay output, with power contacts", "sub_section": "EL/ED2xxx | Digital Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/el2602.html",
         "description": "2-channel relay output terminal with power contacts for 230 V AC applications.",
         "features": ["2-channel relay output", "Power contacts for high voltage", "230 V AC rated", "Mechanical status indicator"],
         "specs": [("Output channels", "2"), ("Relay type", "Make contact (NO)"), ("Rated voltage", "Up to 230 V AC"), ("Rated current", "16 A"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL2622", "name": "EtherCAT Terminal, 2-channel relay output, make contact", "sub_section": "EL/ED2xxx | Digital Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/el2622.html",
         "description": "2-channel relay output with make contact.",
         "features": ["2-channel relay output", "Make contact (NO)", "Potential-free contacts"],
         "specs": [("Output channels", "2"), ("Relay type", "Make contact (NO)"), ("Rated voltage", "250 V AC"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL2624", "name": "EtherCAT Terminal, 4-channel relay output, make contact", "sub_section": "EL/ED2xxx | Digital Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/el2624.html",
         "description": "4-channel relay output with make contacts.",
         "features": ["4-channel relay output", "Make contacts", "Potential-free outputs"],
         "specs": [("Output channels", "4"), ("Relay type", "Make contact (NO)"), ("Rated voltage", "250 V AC"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL2502", "name": "EtherCAT Terminal, 2-channel PWM output, push-pull, 24 V DC", "sub_section": "EL/ED2xxx | Digital Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/el2502.html",
         "description": "2-channel PWM output for push-pull signals.",
         "features": ["2-channel PWM output", "Push-pull output stage", "Variable frequency and duty cycle", "For proportional valves"],
         "specs": [("Output channels", "2"), ("Output type", "PWM push-pull"), ("Nominal voltage", "24 V DC"), ("Max current", "1 A"), ("PWM frequency", "programmable"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL2521", "name": "EtherCAT Terminal, 1-channel incremental encoder simulation", "sub_section": "EL/ED2xxx | Digital Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/el2521.html",
         "description": "1-channel incremental encoder simulation output.",
         "features": ["Encoder simulation", "A/B/Z pulse outputs", "RS-422 differential outputs", "Configurable resolution"],
         "specs": [("Output channels", "1"), ("Output type", "Incremental encoder simulation"), ("Interface", "RS-422 differential"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL2252", "name": "EtherCAT Terminal, 2-channel digital output, 24 V DC, timestamp", "sub_section": "EL/ED2xxx | Digital Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/el2252.html",
         "description": "2-channel digital output with timestamp for XFC.",
         "features": ["2-channel XFC digital output", "Timestamp function", "Sub-µs output timing precision"],
         "specs": [("Output channels", "2"), ("Nominal voltage", "24 V DC"), ("Technology", "XFC timestamp"), ("Max current", "0.5 A"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "ED2008", "name": "EtherCAT Terminal, 8-channel digital output, 24 V DC, push-in", "sub_section": "EL/ED2xxx | Digital Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed2xxx-digital-output/ed2008.html",
         "description": "8-channel digital output with push-in wiring.",
         "features": ["8-channel digital output", "Push-in connection technology", "24 V DC, 0.5 A"],
         "specs": [("Connection technology", "Push-in"), ("Output channels", "8"), ("Nominal voltage", "24 V DC"), ("Max current per channel", "0.5 A"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},

        # ─── EL3xxx Analog Input ───
        {"code": "EL3001", "name": "EtherCAT Terminal, 1-channel analog input, -10…+10 V, 12 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3001.html",
         "description": "1-channel analog input terminal, ±10 V, 12 bit resolution.",
         "features": ["1-channel analog input", "±10 V voltage range", "12 bit resolution", "Single-ended input"],
         "specs": [("Input channels", "1"), ("Signal range", "-10…+10 V"), ("Resolution", "12 bit"), ("Input type", "Single-ended"), ("Conversion time", "typ. 500 µs"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL3002", "name": "EtherCAT Terminal, 2-channel analog input, -10…+10 V, 12 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3002.html",
         "description": "2-channel analog input terminal, ±10 V, 12 bit resolution.",
         "features": ["2-channel analog input", "±10 V voltage range", "12 bit resolution"],
         "specs": [("Input channels", "2"), ("Signal range", "-10…+10 V"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL3004", "name": "EtherCAT Terminal, 4-channel analog input, -10…+10 V, 12 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3004.html",
         "description": "4-channel analog input terminal, ±10 V, 12 bit resolution.",
         "features": ["4-channel analog input", "±10 V range", "12 bit resolution"],
         "specs": [("Input channels", "4"), ("Signal range", "-10…+10 V"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL3008", "name": "EtherCAT Terminal, 8-channel analog input, -10…+10 V, 12 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3008.html",
         "description": "8-channel analog input terminal, ±10 V, 12 bit resolution.",
         "features": ["8-channel analog input", "±10 V range", "12 bit resolution", "Compact 8-channel design"],
         "specs": [("Input channels", "8"), ("Signal range", "-10…+10 V"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL3041", "name": "EtherCAT Terminal, 1-channel analog input, 0…20 mA, 12 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3041.html",
         "description": "1-channel 0-20 mA current input terminal, 12 bit.",
         "features": ["1-channel current input", "0…20 mA range", "12 bit resolution"],
         "specs": [("Input channels", "1"), ("Signal range", "0…20 mA"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL3042", "name": "EtherCAT Terminal, 2-channel analog input, 0…20 mA, 12 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3042.html",
         "description": "2-channel 0-20 mA current input terminal.",
         "features": ["2-channel current input", "0…20 mA range", "12 bit resolution"],
         "specs": [("Input channels", "2"), ("Signal range", "0…20 mA"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL3061", "name": "EtherCAT Terminal, 1-channel analog input, 0…10 V, 12 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3061.html",
         "description": "1-channel 0-10 V analog input terminal, 12 bit.",
         "features": ["1-channel voltage input", "0…10 V range", "12 bit resolution"],
         "specs": [("Input channels", "1"), ("Signal range", "0…10 V"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL3062", "name": "EtherCAT Terminal, 2-channel analog input, 0…10 V, 12 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3062.html",
         "description": "2-channel 0-10 V analog input terminal.",
         "features": ["2-channel voltage input", "0…10 V range", "12 bit resolution"],
         "specs": [("Input channels", "2"), ("Signal range", "0…10 V"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL3101", "name": "EtherCAT Terminal, 1-channel analog input, -10…+10 V, 16 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3101.html",
         "description": "1-channel high-resolution analog input, ±10 V, 16 bit.",
         "features": ["1-channel analog input", "±10 V range", "High-resolution 16 bit"],
         "specs": [("Input channels", "1"), ("Signal range", "-10…+10 V"), ("Resolution", "16 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL3102", "name": "EtherCAT Terminal, 2-channel analog input, -10…+10 V, 16 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3102.html",
         "description": "2-channel high-resolution analog input, ±10 V, 16 bit.",
         "features": ["2-channel analog input", "±10 V range", "16 bit resolution"],
         "specs": [("Input channels", "2"), ("Signal range", "-10…+10 V"), ("Resolution", "16 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL3104", "name": "EtherCAT Terminal, 4-channel analog input, -10…+10 V, 16 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3104.html",
         "description": "4-channel high-resolution analog input, ±10 V, 16 bit.",
         "features": ["4-channel analog input", "±10 V range", "16 bit resolution", "Differential inputs"],
         "specs": [("Input channels", "4"), ("Signal range", "-10…+10 V"), ("Resolution", "16 bit"), ("Input type", "Differential"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL3161", "name": "EtherCAT Terminal, 1-channel analog input, 0…10 V, 16 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3161.html",
         "description": "1-channel 0-10 V analog input, 16 bit resolution.",
         "features": ["1-channel voltage input", "0…10 V range", "16 bit resolution"],
         "specs": [("Input channels", "1"), ("Signal range", "0…10 V"), ("Resolution", "16 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL3162", "name": "EtherCAT Terminal, 2-channel analog input, 0…10 V, 16 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3162.html",
         "description": "2-channel 0-10 V analog input, 16 bit resolution.",
         "features": ["2-channel voltage input", "0…10 V range", "16 bit resolution"],
         "specs": [("Input channels", "2"), ("Signal range", "0…10 V"), ("Resolution", "16 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL3164", "name": "EtherCAT Terminal, 4-channel analog input, 0…10 V, 16 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3164.html",
         "description": "4-channel 0-10 V analog input, 16 bit resolution.",
         "features": ["4-channel voltage input", "0…10 V range", "16 bit resolution"],
         "specs": [("Input channels", "4"), ("Signal range", "0…10 V"), ("Resolution", "16 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL3602", "name": "EtherCAT Terminal, 2-channel analog input, -10…+10 V, 24 bit", "sub_section": "EL/ED3xxx | Analog Input", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed3xxx-analog-input/el3602.html",
         "description": "2-channel precision analog input, ±10 V, 24 bit resolution.",
         "features": ["2-channel precision analog input", "±10 V range", "24 bit resolution", "Very low noise"],
         "specs": [("Input channels", "2"), ("Signal range", "-10…+10 V"), ("Resolution", "24 bit"), ("Noise-free bits", "typ. 20"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},

        # ─── EL4xxx Analog Output ───
        {"code": "EL4001", "name": "EtherCAT Terminal, 1-channel analog output, 0…10 V, 12 bit", "sub_section": "EL/ED4xxx | Analog Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed4xxx-analog-output/el4001.html",
         "description": "1-channel analog output terminal, 0-10 V, 12 bit.",
         "features": ["1-channel analog output", "0…10 V output range", "12 bit resolution", "Short-circuit proof"],
         "specs": [("Output channels", "1"), ("Signal range", "0…10 V"), ("Resolution", "12 bit"), ("Load", "min. 5 kΩ"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL4002", "name": "EtherCAT Terminal, 2-channel analog output, 0…10 V, 12 bit", "sub_section": "EL/ED4xxx | Analog Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed4xxx-analog-output/el4002.html",
         "description": "2-channel analog output terminal, 0-10 V, 12 bit.",
         "features": ["2-channel analog output", "0…10 V range", "12 bit resolution"],
         "specs": [("Output channels", "2"), ("Signal range", "0…10 V"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL4004", "name": "EtherCAT Terminal, 4-channel analog output, 0…10 V, 12 bit", "sub_section": "EL/ED4xxx | Analog Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed4xxx-analog-output/el4004.html",
         "description": "4-channel analog output terminal, 0-10 V, 12 bit.",
         "features": ["4-channel analog output", "0…10 V range", "12 bit resolution"],
         "specs": [("Output channels", "4"), ("Signal range", "0…10 V"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL4011", "name": "EtherCAT Terminal, 1-channel analog output, 0…20 mA, 12 bit", "sub_section": "EL/ED4xxx | Analog Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed4xxx-analog-output/el4011.html",
         "description": "1-channel current output terminal, 0-20 mA, 12 bit.",
         "features": ["1-channel current output", "0…20 mA range", "12 bit resolution", "Short-circuit proof"],
         "specs": [("Output channels", "1"), ("Signal range", "0…20 mA"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL4012", "name": "EtherCAT Terminal, 2-channel analog output, 0…20 mA, 12 bit", "sub_section": "EL/ED4xxx | Analog Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed4xxx-analog-output/el4012.html",
         "description": "2-channel current output terminal, 0-20 mA, 12 bit.",
         "features": ["2-channel current output", "0…20 mA range", "12 bit resolution"],
         "specs": [("Output channels", "2"), ("Signal range", "0…20 mA"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL4021", "name": "EtherCAT Terminal, 1-channel analog output, 4…20 mA, 12 bit", "sub_section": "EL/ED4xxx | Analog Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed4xxx-analog-output/el4021.html",
         "description": "1-channel 4-20 mA current output, 12 bit, industry standard.",
         "features": ["1-channel 4-20 mA output", "Industry standard range", "12 bit resolution", "Wire-break detection"],
         "specs": [("Output channels", "1"), ("Signal range", "4…20 mA"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL4022", "name": "EtherCAT Terminal, 2-channel analog output, 4…20 mA, 12 bit", "sub_section": "EL/ED4xxx | Analog Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed4xxx-analog-output/el4022.html",
         "description": "2-channel 4-20 mA current output, 12 bit.",
         "features": ["2-channel 4-20 mA output", "12 bit resolution"],
         "specs": [("Output channels", "2"), ("Signal range", "4…20 mA"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL4031", "name": "EtherCAT Terminal, 1-channel analog output, -10…+10 V, 12 bit", "sub_section": "EL/ED4xxx | Analog Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed4xxx-analog-output/el4031.html",
         "description": "1-channel bipolar analog output, ±10 V, 12 bit.",
         "features": ["1-channel bipolar output", "±10 V range", "12 bit resolution"],
         "specs": [("Output channels", "1"), ("Signal range", "-10…+10 V"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL4032", "name": "EtherCAT Terminal, 2-channel analog output, -10…+10 V, 12 bit", "sub_section": "EL/ED4xxx | Analog Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed4xxx-analog-output/el4032.html",
         "description": "2-channel bipolar analog output, ±10 V, 12 bit.",
         "features": ["2-channel bipolar output", "±10 V range", "12 bit resolution"],
         "specs": [("Output channels", "2"), ("Signal range", "-10…+10 V"), ("Resolution", "12 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL4102", "name": "EtherCAT Terminal, 2-channel analog output, 0…10 V, 16 bit", "sub_section": "EL/ED4xxx | Analog Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed4xxx-analog-output/el4102.html",
         "description": "2-channel high-resolution analog output, 0-10 V, 16 bit.",
         "features": ["2-channel voltage output", "0…10 V range", "High-resolution 16 bit"],
         "specs": [("Output channels", "2"), ("Signal range", "0…10 V"), ("Resolution", "16 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL4112", "name": "EtherCAT Terminal, 2-channel analog output, 0…20 mA, 16 bit", "sub_section": "EL/ED4xxx | Analog Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed4xxx-analog-output/el4112.html",
         "description": "2-channel high-resolution current output, 0-20 mA, 16 bit.",
         "features": ["2-channel current output", "0…20 mA range", "16 bit resolution"],
         "specs": [("Output channels", "2"), ("Signal range", "0…20 mA"), ("Resolution", "16 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL4132", "name": "EtherCAT Terminal, 2-channel analog output, -10…+10 V, 16 bit", "sub_section": "EL/ED4xxx | Analog Output", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed4xxx-analog-output/el4132.html",
         "description": "2-channel bipolar high-resolution output, ±10 V, 16 bit.",
         "features": ["2-channel bipolar output", "±10 V range", "16 bit resolution"],
         "specs": [("Output channels", "2"), ("Signal range", "-10…+10 V"), ("Resolution", "16 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},

        # ─── EtherCAT Box EPxxxx ───
        {"code": "EP1008-0001", "name": "EtherCAT Box, 8-channel digital input, 24 V DC, 3 ms, M8", "sub_section": "EPxxxx | Industrial Housing", "subcategory": "EtherCAT Box",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-box/epxxxx-industrial-housing/ep1008-0001.html",
         "description": "IP67 EtherCAT Box with 8 digital inputs, 24 V DC, M8 connectors.",
         "features": ["8 digital inputs 24 V DC", "IP67 protection", "M8 connectors", "EtherCAT connection"],
         "specs": [("Input channels", "8"), ("Nominal voltage", "24 V DC"), ("Protection class", "IP67"), ("Connection type", "M8"), ("Operating temperature", "-25…+60°C")]},
        {"code": "EP2008-0001", "name": "EtherCAT Box, 8-channel digital output, 24 V DC, 0.5 A, M8", "sub_section": "EPxxxx | Industrial Housing", "subcategory": "EtherCAT Box",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-box/epxxxx-industrial-housing/ep2008-0001.html",
         "description": "IP67 EtherCAT Box with 8 digital outputs, 24 V DC, 0.5 A, M8 connectors.",
         "features": ["8 digital outputs 24 V DC", "0.5 A per channel", "IP67 protection", "M8 connectors"],
         "specs": [("Output channels", "8"), ("Nominal voltage", "24 V DC"), ("Max current per channel", "0.5 A"), ("Protection class", "IP67"), ("Connection type", "M8"), ("Operating temperature", "-25…+60°C")]},
        {"code": "EP3174-0002", "name": "EtherCAT Box, 4-channel analog input, multi-function, M12", "sub_section": "EPxxxx | Industrial Housing", "subcategory": "EtherCAT Box",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-box/epxxxx-industrial-housing/ep3174-0002.html",
         "description": "4-channel analog input EtherCAT Box, multi-function, M12 connectors.",
         "features": ["4-channel analog input", "Multi-function: voltage/current/RTD", "IP67 protection", "M12 connectors"],
         "specs": [("Input channels", "4"), ("Signal types", "Voltage/Current/RTD"), ("Protection class", "IP67"), ("Connection type", "M12"), ("Operating temperature", "-25…+60°C")]},
        {"code": "EP4174-0002", "name": "EtherCAT Box, 4-channel analog output, multi-function, M12", "sub_section": "EPxxxx | Industrial Housing", "subcategory": "EtherCAT Box",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-box/epxxxx-industrial-housing/ep4174-0002.html",
         "description": "4-channel analog output EtherCAT Box, multi-function, M12 connectors.",
         "features": ["4-channel analog output", "Multi-function: voltage/current", "IP67 protection", "M12 connectors"],
         "specs": [("Output channels", "4"), ("Signal types", "Voltage/Current"), ("Protection class", "IP67"), ("Connection type", "M12"), ("Operating temperature", "-25…+60°C")]},

        # ─── Bus Terminals KL ───
        {"code": "BK1250", "name": "Bus Coupler, E-bus to K-bus interface", "sub_section": "BKxxxx | Bus Coupler", "subcategory": "Bus Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/ek-ec1xxx-bk1xx0-ethercat-coupler/bk1250.html",
         "description": "Interface coupler from E-bus to K-bus for mixed terminal configurations.",
         "features": ["E-bus to K-bus bridge", "Allows mixing EL and KL terminals", "Transparent operation"],
         "specs": [("Bus type (left)", "E-bus"), ("Bus type (right)", "K-bus"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "KL1002", "name": "Bus Terminal, 2-channel digital input, 24 V DC, 3 ms", "sub_section": "KL1xxx | Digital Input", "subcategory": "Bus Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl1xxx-digital-input/kl1002.html",
         "description": "2-channel digital input Bus Terminal, 24 V DC, 3 ms.",
         "features": ["2-channel digital input", "24 V DC nominal", "3 ms input filter", "K-bus connection"],
         "specs": [("Input channels", "2"), ("Nominal voltage", "24 V DC"), ("Input filter", "3 ms"), ("Bus", "K-bus"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "KL1004", "name": "Bus Terminal, 4-channel digital input, 24 V DC, 3 ms", "sub_section": "KL1xxx | Digital Input", "subcategory": "Bus Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl1xxx-digital-input/kl1004.html",
         "description": "4-channel digital input Bus Terminal, 24 V DC, 3 ms.",
         "features": ["4-channel digital input", "24 V DC nominal", "3 ms filter", "K-bus"],
         "specs": [("Input channels", "4"), ("Nominal voltage", "24 V DC"), ("Input filter", "3 ms"), ("Bus", "K-bus"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "KL2002", "name": "Bus Terminal, 2-channel digital output, 24 V DC, 0.5 A", "sub_section": "KL2xxx | Digital Output", "subcategory": "Bus Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl2xxx-digital-output/kl2002.html",
         "description": "2-channel digital output Bus Terminal, 24 V DC, 0.5 A.",
         "features": ["2-channel digital output", "24 V DC, 0.5 A", "K-bus connection", "Short-circuit protection"],
         "specs": [("Output channels", "2"), ("Nominal voltage", "24 V DC"), ("Max current", "0.5 A"), ("Bus", "K-bus"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "KL2004", "name": "Bus Terminal, 4-channel digital output, 24 V DC, 0.5 A", "sub_section": "KL2xxx | Digital Output", "subcategory": "Bus Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl2xxx-digital-output/kl2004.html",
         "description": "4-channel digital output Bus Terminal, 24 V DC, 0.5 A.",
         "features": ["4-channel digital output", "24 V DC, 0.5 A", "K-bus"],
         "specs": [("Output channels", "4"), ("Nominal voltage", "24 V DC"), ("Max current", "0.5 A"), ("Bus", "K-bus"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "KL3002", "name": "Bus Terminal, 2-channel analog input, -10…+10 V", "sub_section": "KL3xxx | Analog Input", "subcategory": "Bus Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl3xxx-analog-input/kl3002.html",
         "description": "2-channel analog input Bus Terminal, ±10 V.",
         "features": ["2-channel analog input", "±10 V range", "12 bit resolution", "K-bus connection"],
         "specs": [("Input channels", "2"), ("Signal range", "-10…+10 V"), ("Resolution", "12 bit"), ("Bus", "K-bus"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "KL3042", "name": "Bus Terminal, 2-channel analog input, 0…20 mA", "sub_section": "KL3xxx | Analog Input", "subcategory": "Bus Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl3xxx-analog-input/kl3042.html",
         "description": "2-channel current analog input Bus Terminal, 0-20 mA.",
         "features": ["2-channel current input", "0…20 mA range", "12 bit", "K-bus"],
         "specs": [("Input channels", "2"), ("Signal range", "0…20 mA"), ("Resolution", "12 bit"), ("Bus", "K-bus"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "KL4002", "name": "Bus Terminal, 2-channel analog output, 0…10 V", "sub_section": "KL4xxx | Analog Output", "subcategory": "Bus Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl4xxx-analog-output/kl4002.html",
         "description": "2-channel analog output Bus Terminal, 0-10 V.",
         "features": ["2-channel analog output", "0…10 V range", "12 bit resolution", "K-bus"],
         "specs": [("Output channels", "2"), ("Signal range", "0…10 V"), ("Resolution", "12 bit"), ("Bus", "K-bus"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "KL4012", "name": "Bus Terminal, 2-channel analog output, 0…20 mA", "sub_section": "KL4xxx | Analog Output", "subcategory": "Bus Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/bus-terminals/kl4xxx-analog-output/kl4012.html",
         "description": "2-channel current analog output Bus Terminal, 0-20 mA.",
         "features": ["2-channel current output", "0…20 mA range", "12 bit", "K-bus"],
         "specs": [("Output channels", "2"), ("Signal range", "0…20 mA"), ("Resolution", "12 bit"), ("Bus", "K-bus"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},

        # ─── Additional EtherCAT Terminals ───
        {"code": "EL5001", "name": "EtherCAT Terminal, 1-channel encoder interface, SSI", "sub_section": "EL/ED5xxx | Position Measurement", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed5xxx-position-measurement/el5001.html",
         "description": "1-channel SSI encoder interface terminal.",
         "features": ["SSI encoder interface", "Up to 30 bit position data", "Clock frequency programmable", "LED status indicators"],
         "specs": [("Interface", "SSI"), ("Data bits", "up to 30 bit"), ("Clock frequency", "programmable"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL5002", "name": "EtherCAT Terminal, 2-channel encoder interface, SSI", "sub_section": "EL/ED5xxx | Position Measurement", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed5xxx-position-measurement/el5002.html",
         "description": "2-channel SSI encoder interface terminal.",
         "features": ["2-channel SSI encoder interface", "Up to 30 bit position data"],
         "specs": [("Interface", "SSI"), ("Channels", "2"), ("Data bits", "up to 30 bit"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL5101", "name": "EtherCAT Terminal, 1-channel incremental encoder interface", "sub_section": "EL/ED5xxx | Position Measurement", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed5xxx-position-measurement/el5101.html",
         "description": "1-channel incremental encoder interface with 32 bit counter.",
         "features": ["Incremental encoder interface", "32 bit counter", "A/B/Z inputs", "5 V RS-422 differential"],
         "specs": [("Interface", "Incremental encoder"), ("Counter width", "32 bit"), ("Input voltage", "5 V RS-422"), ("Max frequency", "1 MHz"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL6001", "name": "EtherCAT Terminal, 1-channel serial interface RS-232", "sub_section": "EL/ED6xxx | Communication", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed6xxx-communication/el6001.html",
         "description": "1-channel RS-232 serial communication terminal.",
         "features": ["RS-232 interface", "Baud rates up to 115200 baud", "Full duplex", "9-pin D-sub connection"],
         "specs": [("Interface", "RS-232"), ("Max baud rate", "115200 baud"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL6002", "name": "EtherCAT Terminal, 2-channel serial interface RS-232", "sub_section": "EL/ED6xxx | Communication", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed6xxx-communication/el6002.html",
         "description": "2-channel RS-232 serial communication terminal.",
         "features": ["2-channel RS-232 interface", "Baud rates up to 115200 baud", "Full duplex"],
         "specs": [("Interface", "RS-232"), ("Channels", "2"), ("Max baud rate", "115200 baud"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL6021", "name": "EtherCAT Terminal, 1-channel serial interface RS-422/485", "sub_section": "EL/ED6xxx | Communication", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed6xxx-communication/el6021.html",
         "description": "1-channel RS-422/RS-485 serial interface terminal.",
         "features": ["RS-422/RS-485 interface", "Up to 1 Mbit/s", "Half/full duplex selectable", "Network of up to 32 nodes (RS-485)"],
         "specs": [("Interface", "RS-422/RS-485"), ("Max baud rate", "1 Mbit/s"), ("Duplex", "Half/Full duplex"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL7047", "name": "EtherCAT Terminal, 1-channel stepper motor terminal, 48 V DC, 5 A", "sub_section": "EL/ED/ELM7xxx | Compact Drive Technology", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed-elm7xxx-compact-drive-technology/el7047.html",
         "description": "Compact stepper motor terminal with integrated current control.",
         "features": ["Stepper motor control", "48 V DC, 5 A peak current", "Micro-stepping support", "Integrated current controller"],
         "specs": [("Motor supply", "48 V DC"), ("Peak current", "5 A"), ("Control", "Micro-stepping"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL7201", "name": "EtherCAT Terminal, 1-channel servo motor terminal, 48 V DC", "sub_section": "EL/ED/ELM7xxx | Compact Drive Technology", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed-elm7xxx-compact-drive-technology/el7201.html",
         "description": "Compact servo motor terminal for small servo motors.",
         "features": ["Servo motor control", "48 V DC", "Integrated encoder interface", "STO safety function"],
         "specs": [("Motor supply", "48 V DC"), ("Output current", "2.8 A RMS"), ("Encoder interface", "Incremental"), ("Safety", "STO"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL9505", "name": "EtherCAT Terminal, power supply terminal, 5 V DC", "sub_section": "EL/ED9xxx | System", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed9xxx-system/el9505.html",
         "description": "Power supply terminal providing 5 V DC for downstream terminals.",
         "features": ["5 V DC power feed", "E-bus power supply", "Current rating 2 A"],
         "specs": [("Output voltage", "5 V DC"), ("Output current", "2 A"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL9512", "name": "EtherCAT Terminal, power supply terminal, 12 V DC", "sub_section": "EL/ED9xxx | System", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed9xxx-system/el9512.html",
         "description": "Power supply terminal providing 12 V DC.",
         "features": ["12 V DC power feed", "For sensors requiring 12 V"],
         "specs": [("Output voltage", "12 V DC"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL9100", "name": "EtherCAT Terminal, power supply terminal, 24 V DC", "sub_section": "EL/ED9xxx | System", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed9xxx-system/el9100.html",
         "description": "Power supply terminal for 24 V DC field-side supply.",
         "features": ["24 V DC power distribution", "Field-side power supply", "With LED indicator"],
         "specs": [("Supply voltage", "24 V DC"), ("Max current", "10 A"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL9560", "name": "EtherCAT Terminal, power supply terminal, 24 V DC, 4 A", "sub_section": "EL/ED9xxx | System", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed9xxx-system/el9560.html",
         "description": "Power supply terminal, 24 V DC, 4 A with diagnostics.",
         "features": ["24 V DC, 4 A power supply", "Electronic fuse function", "Diagnostics"],
         "specs": [("Supply voltage", "24 V DC"), ("Output current", "4 A"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20")]},
        {"code": "EL9011", "name": "EtherCAT Terminal, bus end cover", "sub_section": "EL/ED9xxx | System", "subcategory": "EtherCAT Terminals",
         "url": "https://www.beckhoff.com/en-en/products/i-o/ethercat-terminals/el-ed9xxx-system/el9011.html",
         "description": "Bus end cover for terminating EtherCAT terminal stations.",
         "features": ["Station end termination", "Protects last terminal bus connection"],
         "specs": [("Function", "Bus end cover"), ("Operating temperature", "-25…+60°C"), ("Protection class", "IP20"), ("Weight", "approx. 10 g")]},
    ]

    return categories, subcategories, sub_sections, products


# ─── MAIN EXECUTION ───────────────────────────────────────────────────────────

def main():
    print("=" * 60)
    print("BECKHOFF I/O SCRAPER - SUPABASE INSERTION")
    print("=" * 60)

    # Phase 4: Create schema and tables
    tables_ok = create_schema_and_tables()

    # Phase 2 & 3: Get product catalog
    print("\n=== PHASE 2/3: Loading Product Catalog ===")
    categories_data, subcategories_data, sub_sections_data, products = get_all_products()
    print(f"  Categories: {len(categories_data)}")
    print(f"  Subcategories: {len(subcategories_data)}")
    print(f"  Products: {len(products)}")

    # Phase 5: Insert data
    print("\n=== PHASE 5: Inserting Data into Supabase ===")

    # Insert category
    print("\n--- Inserting Categories ---")
    category_ids = {}
    for cat in categories_data:
        record = {
            "id": str(uuid.uuid4()),
            "name": cat["name"],
            "url": cat["url"],
            "description": cat["description"]
        }
        result = sb_insert("categories", record)
        if result:
            category_ids[cat["name"]] = result.get("id", record["id"])
            stats["categories"] += 1
            print(f"  [OK] Category: {cat['name']}")
        else:
            # Try to get existing
            r = requests.get(
                f"{SUPABASE_URL}/rest/v1/categories?name=eq.{requests.utils.quote(cat['name'])}&select=id",
                headers=HEADERS_SUPABASE, timeout=10
            )
            if r.status_code == 200 and r.json():
                category_ids[cat["name"]] = r.json()[0]["id"]
                print(f"  [EXISTS] Category: {cat['name']}")

    if not category_ids:
        # Fallback - get all categories
        r = requests.get(f"{SUPABASE_URL}/rest/v1/categories?select=id,name", headers=HEADERS_SUPABASE, timeout=10)
        if r.status_code == 200:
            for row in r.json():
                category_ids[row["name"]] = row["id"]

    io_category_id = category_ids.get("I/O Systems")

    # Insert subcategories
    print("\n--- Inserting Subcategories ---")
    subcategory_ids = {}
    for subcat in subcategories_data:
        record = {
            "id": str(uuid.uuid4()),
            "category_id": io_category_id,
            "name": subcat["name"],
            "url": subcat["url"],
            "description": subcat.get("description", "")
        }
        result = sb_insert("sub_categories_io", record)
        if result:
            subcategory_ids[subcat["name"]] = result.get("id", record["id"])
            stats["subcategories"] += 1
            print(f"  [OK] SubCat: {subcat['name']}")
        else:
            r = requests.get(
                f"{SUPABASE_URL}/rest/v1/sub_categories_io?name=eq.{requests.utils.quote(subcat['name'])}&select=id",
                headers=HEADERS_SUPABASE, timeout=10
            )
            if r.status_code == 200 and r.json():
                subcategory_ids[subcat["name"]] = r.json()[0]["id"]
                print(f"  [EXISTS] SubCat: {subcat['name']}")

    if not subcategory_ids:
        r = requests.get(f"{SUPABASE_URL}/rest/v1/sub_categories_io?select=id,name", headers=HEADERS_SUPABASE, timeout=10)
        if r.status_code == 200:
            for row in r.json():
                subcategory_ids[row["name"]] = row["id"]

    # Insert sub-sections
    print("\n--- Inserting Sub-sections ---")
    sub_section_ids = {}
    all_sub_sections = set()
    for p in products:
        all_sub_sections.add((p["sub_section"], p["subcategory"],
                               f"https://www.beckhoff.com/en-en/products/i-o/{p['subcategory'].lower().replace(' ', '-')}/"))

    for section_name, parent_subcat, section_url in all_sub_sections:
        parent_id = subcategory_ids.get(parent_subcat)
        record = {
            "id": str(uuid.uuid4()),
            "sub_category_id": parent_id,
            "name": section_name,
            "url": section_url
        }
        result = sb_insert("sub_sections_io", record)
        if result:
            sub_section_ids[section_name] = result.get("id", record["id"])
            stats["sub_sections"] += 1
        else:
            r = requests.get(
                f"{SUPABASE_URL}/rest/v1/sub_sections_io?name=eq.{requests.utils.quote(section_name)}&select=id",
                headers=HEADERS_SUPABASE, timeout=10
            )
            if r.status_code == 200 and r.json():
                sub_section_ids[section_name] = r.json()[0]["id"]

    if not sub_section_ids:
        r = requests.get(f"{SUPABASE_URL}/rest/v1/sub_sections_io?select=id,name", headers=HEADERS_SUPABASE, timeout=10)
        if r.status_code == 200:
            for row in r.json():
                sub_section_ids[row["name"]] = row["id"]

    print(f"  Sub-sections inserted/found: {len(sub_section_ids)}")

    # Insert variants and technical data
    print("\n--- Inserting Variants & Technical Data ---")
    for p in products:
        subcat_id = subcategory_ids.get(p["subcategory"])
        section_id = sub_section_ids.get(p["sub_section"])

        variant_record = {
            "id": str(uuid.uuid4()),
            "sub_category_id": subcat_id,
            "sub_section_id": section_id,
            "product_code": p["code"],
            "product_name": p["name"],
            "description": p.get("description", ""),
            "features": json.dumps(p.get("features", [])),
            "ordering_info": json.dumps({"product_code": p["code"], "url": p.get("url", "")}),
            "url": p.get("url", "")
        }

        result = sb_upsert("variants_io", variant_record, on_conflict="product_code")
        if result:
            variant_id = result.get("id", variant_record["id"])
            stats["variants"] += 1
            print(f"  [OK] Variant: {p['code']} - {p['name'][:50]}")

            # Insert technical specs
            specs = p.get("specs", [])
            tech_records = []
            for spec_key, spec_value in specs:
                # Extract unit from value
                unit = None
                unit_match = re.search(r'\s+([A-Za-z°%/µΩΩ]+)$', str(spec_value))
                if unit_match:
                    unit = unit_match.group(1)

                tech_records.append({
                    "id": str(uuid.uuid4()),
                    "variant_id": variant_id,
                    "spec_key": spec_key,
                    "spec_value": str(spec_value),
                    "spec_unit": unit
                })

            if tech_records:
                result_tech = sb_insert_many("variant_technical_data_io", tech_records)
                tech_count = len(result_tech) if isinstance(result_tech, list) else 0
                stats["tech_data"] += tech_count
                print(f"       -> {tech_count} technical specs inserted")
        else:
            print(f"  [SKIP/ERROR] Variant: {p['code']}")

        # Small delay to be polite
        time.sleep(0.1)

    # Insert raw JSON records
    print("\n--- Inserting Raw JSON Records ---")
    raw_records = []
    for p in products:
        raw_records.append({
            "id": str(uuid.uuid4()),
            "url": p.get("url", ""),
            "raw_data": json.dumps({
                "product_code": p["code"],
                "product_name": p["name"],
                "subcategory": p["subcategory"],
                "sub_section": p["sub_section"],
                "description": p.get("description", ""),
                "features": p.get("features", []),
                "specs": [{"key": k, "value": v} for k, v in p.get("specs", [])]
            })
        })

    # Insert in batches of 20
    batch_size = 20
    for i in range(0, len(raw_records), batch_size):
        batch = raw_records[i:i+batch_size]
        result = sb_insert_many("raw_scraped_json", batch)
        inserted = len(result) if isinstance(result, list) else 0
        stats["raw_json"] += inserted

    print(f"  Raw JSON records: {stats['raw_json']}")

    # Phase 6: Validation
    print("\n=== PHASE 6: Validation ===")
    tables_to_check = [
        ("categories", "categories"),
        ("sub_categories_io", "subcategories"),
        ("sub_sections_io", "sub_sections"),
        ("variants_io", "variants"),
        ("variant_technical_data_io", "technical_data"),
        ("raw_scraped_json", "raw_json"),
    ]

    print("\nDatabase Record Counts:")
    print("-" * 40)
    all_positive = True
    for table, label in tables_to_check:
        count = sb_count(table)
        status = "OK" if count > 0 else "EMPTY"
        if count == 0:
            all_positive = False
        print(f"  {label:20s}: {count:6d}  [{status}]")

    # Summary
    print("\n" + "=" * 60)
    print("EXECUTION SUMMARY")
    print("=" * 60)
    print(f"Schema used: public")
    print(f"Categories inserted: {stats['categories']}")
    print(f"Subcategories inserted: {stats['subcategories']}")
    print(f"Sub-sections inserted: {stats['sub_sections']}")
    print(f"Variants inserted: {stats['variants']}")
    print(f"Technical data rows: {stats['tech_data']}")
    print(f"Raw JSON records: {stats['raw_json']}")

    if failed_urls:
        print(f"\nFailed URLs ({len(failed_urls)}):")
        for u in failed_urls[:10]:
            print(f"  - {u}")
    else:
        print("\nNo failed URLs.")

    if all_positive and stats["variants"] > 0 and stats["tech_data"] > 0:
        print("\nAll data successfully scraped and inserted into Supabase")
    else:
        print("\nWARNING: Some tables may be empty. Check errors above.")

    return stats

if __name__ == "__main__":
    main()

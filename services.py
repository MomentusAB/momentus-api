"""Affärslogik för API:t.

Allt här är en direkt spegling av vad skrivbordsprogrammet (ui_lager.py,
ui_artikelnummer.py, ui_export.py) gör mot databasen. Samma tabeller, samma
transaktioner, samma historikposter - så att det inte spelar någon roll om en
ändring gjordes från datorn eller telefonen.

Anslutningarna som skickas in kommer från en psycopg-pool med autocommit=True
och row_factory=dict_row (se main.py), precis som db.get_connection(use_dict_row=True).
"""

import io
import os
import re
import tempfile
from datetime import date, datetime

import psycopg
from psycopg.rows import dict_row, tuple_row

import db
import lager_export
from constants import (
    ALL_COLUMN_KEYS,
    COLUMN_BY_KEY,
    CURRENCIES,
    FIELD_LABELS,
    ITEM_COLUMNS,
    ALL_VEHICLE_BRANDS,
    MAIN_CATEGORIES,
    MAIN_LABEL_TO_KEY,
    VEHICLE_BRAND_TO_CODE,
    VEHICLE_BRANDS,
    VEHICLE_TYPES,
    vehicle_brands_for_type,
)


class AppError(Exception):
    """Fel som ska visas för användaren med en given HTTP-status."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- lager (warehouse)

# Appen skickar alltid med vilket lager den jobbar i ("lager" = nya,
# "legacy" = gamla). Anrop utan lager går mot det gamla, precis som innan
# det nya lagret fanns.
DEFAULT_WAREHOUSE = "legacy"

# "all" = båda lagren i en och samma lista, som i skrivbordsprogrammet. Gäller
# listor och sökningar. Allt som rör EN artikel (visa, spara, räkna, saldo)
# anropas med artikelns eget lager - id är bara unikt inom ett lager.
ALL_WAREHOUSES = "all"
# Nya artiklar läggs alltid i nya lagret.
NEW_ITEM_WAREHOUSE = "lager"


def _warehouse_keys(warehouse):
    """Lagren ett anrop gäller: ett, eller alla för "all"."""
    if warehouse == ALL_WAREHOUSES:
        return list(db.WAREHOUSES)
    key = warehouse or DEFAULT_WAREHOUSE
    if key not in db.WAREHOUSES:
        raise AppError("Okänt lager.")
    return [key]


def _tables(warehouse):
    """(artikeltabell, historiktabell, transaktionstabell, inställningar) för
    ett lager. Namnen kommer från db.WAREHOUSES, aldrig från anropet."""
    if warehouse == ALL_WAREHOUSES:
        raise AppError("Ange vilket lager artikeln ligger i.")
    cfg = db.WAREHOUSES.get(warehouse or DEFAULT_WAREHOUSE)
    if not cfg:
        raise AppError("Okänt lager.")
    return cfg["items"], cfg["history"], cfg["transactions"], cfg


# ---------------------------------------------------------------- meta

def get_meta(conn):
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT k, uu, name FROM sub_categories ORDER BY k, uu")
        subs = [{"k": str(r["k"]), "uu": str(r["uu"]), "name": r["name"]} for r in cur.fetchall()]
    return {
        "main_categories": MAIN_CATEGORIES,
        "vehicle_types": VEHICLE_TYPES,
        # Alla märken (filtren) och märkena per fordonstyp (editorn).
        "vehicle_brands": ALL_VEHICLE_BRANDS,
        "vehicle_brands_by_type": {
            letter: list(vehicle_brands_for_type(letter)) for letter in [""] + list(VEHICLE_TYPES)
        },
        "product_brands": known_product_brands(conn),
        "vehicle_brand_codes": VEHICLE_BRAND_TO_CODE,
        "currencies": CURRENCIES,
        "sub_categories": subs,
        "column_definitions": [list(c) for c in COLUMN_BY_KEY.values()],
        "field_labels": FIELD_LABELS,
        "warehouses": [
            {
                "key": key,
                "name": cfg["menu"],
                "number_by": cfg.get("number_by", "brand"),
                "number_prefix": cfg.get("number_prefix", ""),
            }
            for key, cfg in db.WAREHOUSES.items()
        ],
        "suppliers": [{"code": code, "name": name} for code, name in db.ARTICLE_NUMBER_SUPPLIERS],
    }


def load_subcategory_map(conn):
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT k, uu, name FROM sub_categories")
        return {(str(r["k"]), str(r["uu"])): r["name"] for r in cur.fetchall()}


# ---------------------------------------------------------------- gruppering (som listan i Lager)

def parse_article_number(article_number, prefix=""):
    """(huvudkategorinyckel, underkategori) ur ett artikelnummer, annars
    (None, None). Nyckeln är alltid i dagens form ("L5", "T2", "B0", "A1"):
    gamla nummer som "5-01-…" och "M5-01-…" räknas som Lastbil, precis som i
    skrivbordsprogrammet (normalize_category_key i db.py)."""
    if not article_number:
        return None, None
    parts = article_number.split("-")
    if len(parts) < 4:
        return None, None
    k = db.normalize_category_key(parts[0])
    uu = parts[1].strip()
    if k is None or not uu.isdigit():
        return None, None
    return k, uu


def category_for_row(row):
    """Kategorin läses ur artikelnumret; saknar artikeln nummer används den
    som är sparad på artikeln. (None, None) om ingen finns."""
    k, uu = parse_article_number((row.get("article_number") or "").strip())
    if k is not None and uu is not None:
        return k, uu
    k = db.normalize_category_key(row.get("category_k") or "")
    uu = (row.get("category_uu") or "").strip()
    if k is not None and uu.isdigit():
        return k, uu
    return None, None


def group_labels_for_row(row, subcat_map, prefix=""):
    """(huvudrubrik, underrubrik, underkategorinamn) - samma som ui_lager."""
    k, uu = category_for_row(row)

    if k is not None and uu is not None:
        main_label = MAIN_CATEGORIES.get(k, f"{k}. OKÄND HUVUDKATEGORI")
        code = f"{k}-{uu}"
        name = subcat_map.get((k, uu))
        sub_label = f"{code} {name}" if name else code
        return main_label, sub_label, name or ""

    fallback_main = db.normalize_main_category_label(row.get("main_category") or "")
    return "Okategoriserade", fallback_main if fallback_main else "Ingen huvudkategori", ""


def supplier_code_for(article_number, saved_code) -> str:
    """Leverantörskoden för en artikel: den i artikelnumret (L5-01-SMP-000001
    -> SMP) om det är en känd leverantör, annars den som är sparad."""
    known = {code for code, _name in db.ARTICLE_NUMBER_SUPPLIERS}
    parts = (article_number or "").split("-")
    if len(parts) >= 4 and parts[2].strip().upper() in known:
        return parts[2].strip().upper()
    saved_code = (saved_code or "").strip().upper()
    return saved_code if saved_code in known else ""


def known_product_brands(conn):
    """Alla "Märke Produkt" som finns på artiklarna i båda lagren, i
    bokstavsordning. Används som förslag i editorn."""
    brands = {}
    try:
        with conn.cursor(row_factory=dict_row) as cur:
            for cfg in db.WAREHOUSES.values():
                cur.execute(
                    f"""
                    SELECT DISTINCT product_brand FROM {cfg["items"]}
                    WHERE product_brand IS NOT NULL AND TRIM(product_brand) <> ''
                    """
                )
                for row in cur.fetchall():
                    name = (row["product_brand"] or "").strip()
                    brands.setdefault(name.upper(), name)
    except Exception:
        return []
    return [brands[key] for key in sorted(brands)]


def _decorate(row, subcat_map, cfg):
    item = dict(row)
    if item.get("unit_cost") is not None:
        item["unit_cost"] = float(item["unit_cost"])
    main_label, sub_label, sub_name = group_labels_for_row(item, subcat_map, cfg.get("number_prefix", ""))
    item["main_label"] = main_label
    item["sub_label"] = sub_label
    item["subcategory"] = sub_name
    # Vilket lager artikeln ligger i - behövs för att kunna öppna och ändra
    # den när båda lagren visas i samma lista.
    item["warehouse"] = next((k for k, c in db.WAREHOUSES.items() if c is cfg), "")
    item["warehouse_name"] = cfg.get("menu", "")

    # Kategorin som gäller (ur artikelnumret, annars den sparade). Saknas
    # båda används huvudkategorin som står på artikeln.
    k, uu = category_for_row(item)
    if k is None:
        k = MAIN_LABEL_TO_KEY.get(db.normalize_main_category_label(item.get("main_category") or ""), "")
    item["category_k"] = k or ""
    item["category_uu"] = uu or ""

    code = supplier_code_for(item.get("article_number"), item.get("supplier_code"))
    item["supplier_code"] = code
    item["supplier_name"] = dict(db.ARTICLE_NUMBER_SUPPLIERS).get(code, "")

    # Märke och OE uppdelade som i artikelfönstret: det primära för sig och
    # resten under "kan även passa".
    primary, other = db.dela_marken(item.get("vehicle_brand") or "", item.get("vehicle_brand_primary"))
    item["vehicle_brand_primary"] = primary
    item["vehicle_brand_other"] = other
    oe_primary, oe_other = db.dela_oe(item.get("oem") or "", item.get("oem_primary"))
    item["oem_primary"] = oe_primary
    item["oem_other"] = oe_other
    # OE-numren utan skiljetecken, för att samla artiklar som delar OE-nummer
    # (ett gemensamt nummer räcker), och det första numret som det är skrivet.
    item["oe_keys"] = sorted({db.oe_nyckel(n) for n in db.dela_oe_nummer(item.get("oem") or "")} - {""})
    item["oe_first"] = db.forsta_oe_nummer(item.get("oem") or "")
    return item


def _summary(rows):
    totals = {}
    total_qty = 0
    for row in rows:
        total_qty += int(row.get("quantity") or 0)
        currency = (row.get("currency") or "").strip()
        unit_cost = row.get("unit_cost")
        quantity = row.get("quantity")
        if not currency or unit_cost is None or quantity is None:
            continue
        totals[currency] = totals.get(currency, 0.0) + float(unit_cost) * int(quantity)

    ordered = [c for c in CURRENCIES if c in totals] + [c for c in totals if c not in CURRENCIES]
    return {
        "count": len(rows),
        "total_qty": total_qty,
        "value_by_currency": {c: round(totals[c], 2) for c in ordered},
    }


# ---------------------------------------------------------------- artiklar: läsa

def _matches_search(item, search_text):
    """Alla ord i sökningen ska finnas på artikeln. OE-nummer, artikelnummer
    och streckkod hittas även utan skiljetecken, så att "81271206220" hittar
    "81.27120-6220" (och tvärtom)."""
    if not search_text:
        return True
    haystack = " ".join(
        str(item.get(key) or "")
        for key in (
            "product_name", "main_category", "vehicle_brand", "product_brand",
            "barcode", "org_article_no", "oem", "article_number", "shelf_location",
            "supplier_name",
        )
    ).lower()
    if all(word in haystack for word in search_text.split()):
        return True
    wanted = db.oe_nyckel(search_text).lower()
    if len(wanted) < 3:
        return False
    numbers = [db.oe_nyckel(n) for n in db.dela_oe_nummer(item.get("oem") or "")]
    numbers += [db.oe_nyckel(str(item.get(key) or "")) for key in ("org_article_no", "article_number", "barcode")]
    return any(wanted in n.lower() for n in numbers if n)


SORTABLE = set(ALL_COLUMN_KEYS) | {"product_name", "main_label", "sub_label", "updated_at", "id"}


def list_items(conn, search=None, main_category=None, vehicle_brand=None,
               shelf_location=None, item_ids=None, sort="product_name", descending=False,
               warehouse=None, in_stock=False):
    subcat_map = load_subcategory_map(conn)
    items = []
    for key in _warehouse_keys(warehouse):
        items_t, hist_t, tx_t, cfg = _tables(key)
        with conn.cursor(row_factory=dict_row) as cur:
            # Arkiverade artiklar visas bara i Arkiv i skrivbordsprogrammet.
            cur.execute(f"SELECT {ITEM_COLUMNS} FROM {items_t} WHERE NOT archived")
            items += [_decorate(r, subcat_map, cfg) for r in cur.fetchall()]

    if in_stock:
        # "Dölj saldo 0"
        items = [i for i in items if int(i.get("quantity") or 0) > 0]
    search_text = (search or "").strip().lower()
    if search_text:
        items = [i for i in items if _matches_search(i, search_text)]
    if main_category:
        # Accepterar nyckeln ("L5", eller gamla "5") och hela etiketten.
        key = main_category.strip()
        label = MAIN_CATEGORIES.get(db.normalize_category_key(key) or key) or db.normalize_main_category_label(key)
        items = [
            i for i in items
            if i["main_label"] == label
            or db.normalize_main_category_label(i.get("main_category") or "") == label
        ]
    if vehicle_brand:
        vb = vehicle_brand.strip().upper()
        items = [i for i in items if vb in [b.strip().upper() for b in (i.get("vehicle_brand") or "").split("/")]]
    if shelf_location:
        sl = shelf_location.strip().lower()
        items = [i for i in items if (i.get("shelf_location") or "").strip().lower() == sl]
    if item_ids:
        # Antingen id (ett lager) eller "lager:12" när båda lagren visas.
        wanted = {str(x) for x in item_ids}
        items = [i for i in items if str(i["id"]) in wanted or f"{i['warehouse']}:{i['id']}" in wanted]

    sort_key = sort if sort in SORTABLE else "product_name"

    def sort_value(i):
        v = i.get(sort_key)
        if sort_key == "shelf_location":
            # Hyllorna i den ordning man går: A1-2 före A1-10. Artiklar utan
            # hyllplats hamnar sist.
            text = (v or "").strip().lower()
            if not text:
                return (1, [])
            return (0, [(0, int(part), "") if part.isdigit() else (1, 0, part)
                        for part in re.split(r"(\d+)", text) if part])
        if v is None:
            return (1, "")
        if isinstance(v, (int, float)):
            return (0, v)
        if isinstance(v, (date, datetime)):
            return (0, v.isoformat())
        return (0, str(v).lower())

    items.sort(key=sort_value, reverse=descending)
    return items, _summary(items)


def get_item(conn, item_id: int, warehouse=None):
    items_t, hist_t, tx_t, cfg = _tables(warehouse)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {ITEM_COLUMNS} FROM {items_t} WHERE id = %s", (item_id,))
        row = cur.fetchone()
    if not row:
        raise AppError("Artikeln kunde inte hittas.", 404)
    return _decorate(row, load_subcategory_map(conn), cfg)


def find_by_barcode(conn, barcode: str, warehouse=None):
    barcode = (barcode or "").strip()
    if not barcode:
        raise AppError("Streckkod saknas.")
    subcat_map = load_subcategory_map(conn)
    found = []
    for key in _warehouse_keys(warehouse):
        items_t, hist_t, tx_t, cfg = _tables(key)
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                SELECT {ITEM_COLUMNS}
                FROM {items_t}
                WHERE UPPER(TRIM(barcode)) = UPPER(%s)
                  AND NOT archived
                """,
                (barcode,),
            )
            matches = cur.fetchall()
        if len(matches) > 1:
            raise AppError(
                f"Flera artiklar har streckkod {barcode} i {cfg.get('menu', key)}. Rätta dubletten.", 409
            )
        found += [_decorate(m, subcat_map, cfg) for m in matches]
    if not found:
        raise AppError(f"Ingen artikel hittades för streckkod: {barcode}", 404)
    # Samma artikel kan finnas i båda lagren: den som har saldo visas, och
    # finns det i båda går gamla lagret först (det ska tömmas först).
    found.sort(key=lambda i: (int(i.get("quantity") or 0) <= 0, i["warehouse"] != "legacy"))
    return found[0]


# ---------------------------------------------------------------- artiklar: skriva

# Version av editorn i appen. En äldre app (utan versionsnummer) kände inte
# till dagens kategorier, leverantörer och uppdelade märken, och skulle skriva
# över dem med tomma eller fel värden - därför får den inte spara artiklar.
EDITOR_VERSION = 2

# Kolumnerna som editorn sparar, i den ordning de skrivs.
SAVE_COLUMNS = [
    "product_name", "main_category", "vehicle_brand", "product_brand", "barcode",
    "org_article_no", "oem", "quantity", "unit_cost", "currency", "article_number",
    "shelf_location", "last_inventory_check", "category_k", "category_uu",
    "supplier_code", "vehicle_brand_primary", "oem_primary",
]


def _clean_item_input(data: dict, old: dict = None):
    """Kontrollerar det editorn skickar och gör om det till kolumnvärden,
    med samma regler som Spara i skrivbordsprogrammets artikelfönster.
    old = artikeln som den står i databasen (None för en ny artikel)."""
    if int(data.get("editor_version") or 0) < EDITOR_VERSION:
        raise AppError(
            "Appen behöver uppdateras innan artiklar kan sparas. "
            "Stäng appen helt och öppna den igen.",
            409,
        )

    product_name = (data.get("product_name") or "").strip()
    if not product_name:
        raise AppError("Produktnamn måste fyllas i.")

    currency = (data.get("currency") or "").strip()
    if currency not in CURRENCIES:
        raise AppError("Ogiltig valuta.")

    # Huvudkategori: nyckeln ("L5") eller hela etiketten. Gamla etiketter
    # ("5. BROMSSYSTEM") sparas som dagens ("L5. BROMSSYSTEM").
    main_category = (data.get("main_category") or "").strip()
    if main_category in MAIN_CATEGORIES:
        main_category = MAIN_CATEGORIES[main_category]
    else:
        main_category = db.normalize_main_category_label(main_category)
        if main_category and main_category not in MAIN_LABEL_TO_KEY:
            raise AppError("Ogiltig huvudkategori.")
    # Kategorin sparas på artikeln, så att den finns kvar även utan artikelnummer.
    category_k = MAIN_LABEL_TO_KEY.get(main_category, "")
    category_uu = (data.get("category_uu") or "").strip()
    if category_uu:
        if not category_uu.isdigit():
            raise AppError("Ogiltig underkategori.")
        category_uu = f"{int(category_uu):02d}"
    if not category_k:
        category_uu = ""

    supplier_code = (data.get("supplier_code") or "").strip().upper()
    if supplier_code and supplier_code not in {code for code, _name in db.ARTICLE_NUMBER_SUPPLIERS}:
        raise AppError("Ogiltig leverantör.")

    # "Märke" och "OEM" sparas med allt i ett fält (det primära först); det
    # primära sparas dessutom för sig. None = artikeln är inte uppdelad än.
    old_brand_primary = old.get("vehicle_brand_primary") if old else None
    old_oem_primary = old.get("oem_primary") if old else None
    brand_primary = (data.get("vehicle_brand_primary") or "").strip().upper()
    vehicle_brand = db.sla_ihop_marken(brand_primary, (data.get("vehicle_brand_other") or "").upper())
    if vehicle_brand == "UNIVERSAL":
        brand_primary = "UNIVERSAL"
    if not brand_primary and old_brand_primary is None:
        brand_primary = None
    oem_primary = (data.get("oem_primary") or "").strip()
    oem = db.sla_ihop_oe(oem_primary, data.get("oem_other") or "")
    if not oem and old_oem_primary is None:
        oem_primary = None

    try:
        quantity = int(data.get("quantity") or 0)
    except (TypeError, ValueError):
        raise AppError("Antal måste vara ett heltal.")

    unit_cost = data.get("unit_cost")
    if unit_cost in ("", None):
        unit_cost = None
    else:
        try:
            unit_cost = float(str(unit_cost).replace(",", "."))
        except ValueError:
            raise AppError("Inköpspris måste vara ett nummer.")

    lic = data.get("last_inventory_check")
    if isinstance(lic, str):
        lic = lic.strip()
        if lic:
            try:
                lic = datetime.strptime(lic, "%Y-%m-%d").date()
            except ValueError:
                raise AppError("Senast inventerad måste vara i formatet ÅÅÅÅ-MM-DD.")
        else:
            lic = None

    return {
        "product_name": product_name,
        "main_category": main_category,
        "vehicle_brand": vehicle_brand,
        "product_brand": (data.get("product_brand") or "").strip(),
        "barcode": (data.get("barcode") or "").strip().upper(),
        "org_article_no": (data.get("org_article_no") or "").strip(),
        "oem": oem,
        "quantity": quantity,
        "unit_cost": unit_cost,
        "currency": currency,
        "article_number": (data.get("article_number") or "").strip(),
        "shelf_location": (data.get("shelf_location") or "").strip(),
        "last_inventory_check": lic,
        "category_k": category_k,
        "category_uu": category_uu,
        "supplier_code": supplier_code,
        "vehicle_brand_primary": brand_primary,
        "oem_primary": oem_primary,
    }


def _komplettera_oe(conn, warehouse, item_id):
    """Ny eller ändrad Maurelli-artikel: lägg till de OE-nummer ur katalogen
    som saknas (som skrivbordsprogrammet gör efter Spara). Hoppas över vid fel."""
    try:
        db.komplettera_oe_fran_katalog(conn, warehouse or DEFAULT_WAREHOUSE, item_id=item_id)
    except Exception:
        pass


def _check_org_article_no_free(conn, org_article_no, exclude_id=None, warehouse=None):
    items_t, hist_t, tx_t, cfg = _tables(warehouse)
    if not org_article_no:
        return
    with conn.cursor(row_factory=tuple_row) as cur:
        if exclude_id is None:
            cur.execute(
                f"SELECT id FROM {items_t} WHERE TRIM(org_article_no) = %s",
                (org_article_no,),
            )
        else:
            cur.execute(
                f"SELECT id FROM {items_t} WHERE TRIM(org_article_no) = %s AND id <> %s",
                (org_article_no, exclude_id),
            )
        if cur.fetchone():
            raise AppError("Det finns redan en artikel med detta Org.Artikelnummer.", 409)


def _history_changes(old: dict, new: dict):
    """Samma jämförelse som editorn i ui_lager - ger identiska historikposter."""
    changes = []
    for field, label in FIELD_LABELS.items():
        old_val = old.get(field)
        new_val = new.get(field)

        if field == "unit_cost":
            try:
                old_num = float(old_val) if old_val not in (None, "") else None
            except (TypeError, ValueError):
                old_num = None
            if old_num != new_val:
                old_str = "" if old_num is None else f"{old_num:.2f}"
                new_str = "" if new_val is None else f"{new_val:.2f}"
                changes.append((label, old_str, new_str))
            continue

        if field == "last_inventory_check":
            old_str = old_val.strftime("%Y-%m-%d") if isinstance(old_val, date) else (old_val or "")
            new_str = new_val.strftime("%Y-%m-%d") if isinstance(new_val, date) else (new_val or "")
        else:
            old_str = "" if old_val is None else str(old_val)
            new_str = "" if new_val is None else str(new_val)

        if old_str != new_str:
            changes.append((label, old_str, new_str))
    return changes


def create_item(conn, data: dict, warehouse=None):
    if warehouse == ALL_WAREHOUSES:
        warehouse = NEW_ITEM_WAREHOUSE
    items_t, hist_t, tx_t, cfg = _tables(warehouse)
    values = _clean_item_input(data)
    _check_org_article_no_free(conn, values["org_article_no"], warehouse=warehouse)

    try:
        with conn.transaction():
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f"""
                    INSERT INTO {items_t}
                    ({", ".join(SAVE_COLUMNS)}, updated_at)
                    VALUES ({", ".join(["%s"] * len(SAVE_COLUMNS))}, CURRENT_TIMESTAMP)
                    RETURNING id
                    """,
                    tuple(values[c] for c in SAVE_COLUMNS),
                )
                new_id = cur.fetchone()["id"]
            db.log_item_changes(conn, new_id, [("Artikel", "", "Skapad")], table=hist_t)
    except psycopg.errors.UniqueViolation:
        raise AppError("Det finns redan en artikel med detta Org.Artikelnummer eller Artikelnummer.", 409)
    except psycopg.errors.CheckViolation:
        raise AppError("Ogiltig huvudkategori.")

    _komplettera_oe(conn, warehouse, new_id)
    return get_item(conn, new_id, warehouse)


def update_item(conn, item_id: int, data: dict, expected_updated_at=None, warehouse=None):
    items_t, hist_t, tx_t, cfg = _tables(warehouse)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT {ITEM_COLUMNS} FROM {items_t} WHERE id = %s", (item_id,))
        old = cur.fetchone()
    if not old:
        raise AppError("Artikeln kunde inte hittas.", 404)

    values = _clean_item_input(data, old)
    _check_org_article_no_free(conn, values["org_article_no"], exclude_id=item_id, warehouse=warehouse)

    # Om appen inte skickar expected_updated_at används det värde vi just läste
    # - då skyddar vi i alla fall mot ändringar under själva sparandet.
    lock_ts = expected_updated_at if expected_updated_at is not None else old["updated_at"]
    if lock_ts is not None and getattr(lock_ts, "tzinfo", None) is not None:
        lock_ts = lock_ts.replace(tzinfo=None)

    # De två "primärt"-fälten och leverantören jämförs mot det som visades
    # när artikeln öppnades, så att en artikel som inte var uppdelad inte får
    # en historikrad bara för att den sparas.
    shown = dict(old)
    shown["vehicle_brand_primary"] = db.dela_marken(old.get("vehicle_brand") or "", old.get("vehicle_brand_primary"))[0]
    shown["oem_primary"] = db.dela_oe(old.get("oem") or "", old.get("oem_primary"))[0]
    shown["supplier_code"] = supplier_code_for(old.get("article_number"), old.get("supplier_code"))
    changes = _history_changes(shown, values)

    try:
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    UPDATE {items_t}
                    SET {", ".join(c + " = %s" for c in SAVE_COLUMNS)},
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                      AND updated_at IS NOT DISTINCT FROM %s::timestamp
                    """,
                    tuple(values[c] for c in SAVE_COLUMNS) + (item_id, lock_ts),
                )
                if cur.rowcount == 0:
                    raise AppError(
                        "Artikeln har ändrats eller tagits bort av någon annan sedan du öppnade den. "
                        "Ladda om artikeln och försök igen.",
                        409,
                    )
            db.log_item_changes(conn, item_id, changes, table=hist_t)
    except psycopg.errors.UniqueViolation:
        raise AppError("Det finns redan en artikel med detta Org.Artikelnummer eller Artikelnummer.", 409)
    except psycopg.errors.CheckViolation:
        raise AppError("Ogiltig huvudkategori.")

    _komplettera_oe(conn, warehouse, item_id)
    return get_item(conn, item_id, warehouse)


def delete_item(conn, item_id: int, warehouse=None):
    items_t, hist_t, tx_t, cfg = _tables(warehouse)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(f"SELECT product_name, article_number FROM {items_t} WHERE id = %s", (item_id,))
        row = cur.fetchone()
    if not row:
        raise AppError("Artikeln kunde inte hittas.", 404)
    with conn.cursor() as cur:
        cur.execute(f"DELETE FROM {items_t} WHERE id = %s", (item_id,))
    return row


def mark_inventoried(conn, item_id: int, today: date = None, warehouse=None):
    items_t, hist_t, tx_t, cfg = _tables(warehouse)
    # Datumet kommer från telefonen (dagens datum där användaren står), inte
    # från databasservern - samma tanke som Idag-knappen i skrivbordsprogrammet.
    today = today or date.today()
    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"SELECT last_inventory_check FROM {items_t} WHERE id = %s FOR UPDATE",
                (item_id,),
            )
            row = cur.fetchone()
            if not row:
                raise AppError("Artikeln kunde inte hittas.", 404)
            cur.execute(
                f"""
                UPDATE {items_t}
                SET last_inventory_check = %s, updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (today, item_id),
            )
        old_value = row["last_inventory_check"]
        old_str = old_value.strftime("%Y-%m-%d") if old_value else ""
        new_str = today.strftime("%Y-%m-%d")
        if old_str != new_str:
            db.log_item_changes(conn, item_id, [("Senast inventerad", old_str, new_str)], table=hist_t)
    return get_item(conn, item_id, warehouse)


def count_item(conn, item_id: int, counted: int, today: date = None, shelf_location: str = None, warehouse=None):
    """Inventeringsläget: registrera räknat antal för en artikel.

    Skiljer sig det räknade antalet från saldot bokförs skillnaden som en
    in/ut-händelse med noteringen "Inventering" (samma spår som en scan), och
    artikeln märks sedan som inventerad dagens datum. Skickas shelf_location
    med sätts även hyllplatsen (loggas i historiken som "Hylla"). Allt sker i
    en transaktion så att saldot och inventeringsdatumet alltid hör ihop."""
    items_t, hist_t, tx_t, cfg = _tables(warehouse)
    if counted < 0:
        raise AppError("Räknat antal kan inte vara negativt.")
    today = today or date.today()
    tx = None

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"SELECT {ITEM_COLUMNS} FROM {items_t} WHERE id = %s FOR UPDATE",
                (item_id,),
            )
            locked = cur.fetchone()
            if not locked:
                raise AppError("Artikeln kunde inte hittas.", 404)

            qty_before = int(locked["quantity"] or 0)
            delta = counted - qty_before
            if delta != 0:
                cur.execute(
                    f"""
                    INSERT INTO {tx_t}
                    (item_id, barcode, action_type, qty_change, qty_before, qty_after, note)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING id, item_id, barcode, action_type, qty_change, qty_before, qty_after, note,
                              created_at AT TIME ZONE current_setting('TimeZone') AS created_at
                    """,
                    (
                        item_id, locked["barcode"] or "",
                        "IN" if delta > 0 else "OUT", delta, qty_before, counted, "Inventering",
                    ),
                )
                tx = dict(cur.fetchone())

            changes = []
            old_shelf = (locked.get("shelf_location") or "").strip()
            new_shelf = old_shelf if shelf_location is None else shelf_location.strip()
            if new_shelf != old_shelf:
                changes.append((FIELD_LABELS["shelf_location"], old_shelf, new_shelf))

            cur.execute(
                f"""
                UPDATE {items_t}
                SET quantity = %s, last_inventory_check = %s, shelf_location = %s,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (counted, today, new_shelf, item_id),
            )

        old_value = locked["last_inventory_check"]
        old_str = old_value.strftime("%Y-%m-%d") if old_value else ""
        new_str = today.strftime("%Y-%m-%d")
        if old_str != new_str:
            changes.append(("Senast inventerad", old_str, new_str))
        db.log_item_changes(conn, item_id, changes, table=hist_t)

    item = get_item(conn, item_id, warehouse)
    if tx:
        tx["product_name"] = item["product_name"]
        tx["article_number"] = item.get("article_number")
        sign = "+" if delta > 0 else ""
        message = f"{item['product_name']}: {qty_before} → {counted} ({sign}{delta})"
    else:
        message = f"{item['product_name']}: {counted} st, stämmer."
    return {"item": item, "transaction": tx, "qty_before": qty_before, "delta": delta, "message": message}


# ---------------------------------------------------------------- saldo / scan

def adjust_quantity(conn, item_id: int, delta: int, barcode: str = None, note: str = "Scan", warehouse=None):
    items_t, hist_t, tx_t, cfg = _tables(warehouse)
    if delta == 0:
        raise AppError("Ändringen måste vara skild från noll.")
    action_type = "IN" if delta > 0 else "OUT"

    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"SELECT {ITEM_COLUMNS} FROM {items_t} WHERE id = %s FOR UPDATE",
                (item_id,),
            )
            locked = cur.fetchone()
            if not locked:
                raise AppError("Artikeln kunde inte låsas för uppdatering.", 404)

            qty_before = int(locked["quantity"] or 0)
            qty_after = qty_before + delta
            if qty_after < 0:
                raise AppError(
                    f"Kan inte ta ut {abs(delta)} st. "
                    f"Nuvarande saldo för {locked['product_name']} är {qty_before}."
                )

            cur.execute(
                f"UPDATE {items_t} SET quantity = %s, updated_at = CURRENT_TIMESTAMP WHERE id = %s",
                (qty_after, item_id),
            )
            cur.execute(
                f"""
                INSERT INTO {tx_t}
                (item_id, barcode, action_type, qty_change, qty_before, qty_after, note)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id, item_id, barcode, action_type, qty_change, qty_before, qty_after, note,
                          created_at AT TIME ZONE current_setting('TimeZone') AS created_at
                """,
                (
                    item_id,
                    barcode if barcode is not None else (locked["barcode"] or ""),
                    action_type, delta, qty_before, qty_after, note or "Scan",
                ),
            )
            tx = cur.fetchone()

    item = get_item(conn, item_id, warehouse)
    tx = dict(tx)
    tx["product_name"] = item["product_name"]
    tx["article_number"] = item.get("article_number")
    return item, tx


def scan(conn, barcode: str, mode: str, qty: int, warehouse=None):
    item = find_by_barcode(conn, barcode, warehouse)

    if mode == "lookup":
        return {
            "item": item,
            "transaction": None,
            "message": f"Hittade: {item['product_name']} | saldo: {item['quantity']}",
        }

    delta = qty if mode == "in" else -qty
    item, tx = adjust_quantity(conn, item["id"], delta, barcode=barcode.strip(), note="Scan", warehouse=item["warehouse"])
    sign = "+" if delta > 0 else ""
    return {
        "item": item,
        "transaction": tx,
        "message": f"{item['product_name']}: {sign}{delta} | nytt saldo: {item['quantity']}",
    }


def undo_transaction(conn, tx_id: int, warehouse=None):
    items_t, hist_t, tx_t, cfg = _tables(warehouse)
    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                SELECT id, item_id, action_type, qty_change, qty_before, qty_after
                FROM {tx_t}
                WHERE id = %s
                FOR UPDATE
                """,
                (tx_id,),
            )
            tx = cur.fetchone()
            if not tx:
                raise AppError("Scan-händelsen kunde inte hittas.", 404)
            if tx["action_type"] not in ("IN", "OUT"):
                raise AppError("Endast in/ut-scan kan ångras.")

            cur.execute(
                f"SELECT {ITEM_COLUMNS} FROM {items_t} WHERE id = %s FOR UPDATE",
                (tx["item_id"],),
            )
            item = cur.fetchone()
            if not item:
                raise AppError("Artikeln för scan-händelsen finns inte längre.", 404)

            current_qty = int(item["quantity"] or 0)
            if current_qty != int(tx["qty_after"]):
                raise AppError(
                    "Lagret har ändrats sedan denna scan. Ångra stoppad för att undvika fel saldo.",
                    409,
                )

            reverse_delta = -int(tx["qty_change"])
            new_qty = current_qty + reverse_delta
            if new_qty < 0:
                raise AppError("Ångra skulle ge negativt saldo.")

            cur.execute(
                f"UPDATE {items_t} SET quantity = %s, updated_at = CURRENT_TIMESTAMP WHERE id = %s",
                (new_qty, tx["item_id"]),
            )
            reverse_action = "UNDO_IN" if tx["action_type"] == "IN" else "UNDO_OUT"
            cur.execute(
                f"""
                INSERT INTO {tx_t}
                (item_id, barcode, action_type, qty_change, qty_before, qty_after, note)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id, item_id, barcode, action_type, qty_change, qty_before, qty_after, note,
                          created_at AT TIME ZONE current_setting('TimeZone') AS created_at
                """,
                (
                    tx["item_id"], item["barcode"] or "", reverse_action,
                    reverse_delta, current_qty, new_qty, f"Undo av tx {tx['id']}",
                ),
            )
            undo_tx = dict(cur.fetchone())

    refreshed = get_item(conn, tx["item_id"], warehouse)
    undo_tx["product_name"] = refreshed["product_name"]
    undo_tx["article_number"] = refreshed.get("article_number")
    return {
        "item": refreshed,
        "transaction": undo_tx,
        "message": f"Ångrade scan för {refreshed['product_name']}. Nytt saldo: {new_qty}",
    }


def list_transactions(conn, item_id: int = None, limit: int = 100, warehouse=None):
    limit = max(1, min(int(limit), 1000))
    rows = []
    for key in _warehouse_keys(warehouse):
        items_t, hist_t, tx_t, cfg = _tables(key)
        sql = f"""
            SELECT t.id, t.item_id, t.barcode, t.action_type, t.qty_change, t.qty_before,
                   t.qty_after, t.note,
                   t.created_at AT TIME ZONE current_setting('TimeZone') AS created_at,
                   i.product_name, i.article_number
            FROM {tx_t} t
            LEFT JOIN {items_t} i ON i.id = t.item_id
        """
        params = []
        if item_id is not None:
            sql += " WHERE t.item_id = %s"
            params.append(item_id)
        sql += " ORDER BY t.created_at DESC, t.id DESC LIMIT %s"
        params.append(limit)
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            for row in cur.fetchall():
                row = dict(row)
                row["warehouse"] = key
                rows.append(row)
    rows.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
    return rows[:limit]


# ---------------------------------------------------------------- pågående inventering

# En inventering som pågår ligger i databasen, inte i telefonen: den som
# öppnar Inventera ser den och kan fortsätta, oavsett vem som startade den.
# Vilka artiklar som är klara avgörs som förut av "Senast inventerad" på
# artikeln (>= inventeringens startdatum), så det är också gemensamt.

def ensure_count_schema(conn):
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS inventering (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                start_date DATE NOT NULL,
                shelf TEXT NOT NULL DEFAULT '',
                main_category TEXT NOT NULL DEFAULT '',
                started_by TEXT NOT NULL DEFAULT '',
                started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                ended_at TIMESTAMP,
                ended_by TEXT,
                ended_how TEXT
            )
            """
        )
        # Bara en inventering kan pågå åt gången.
        cur.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_inventering_pagaende ON inventering ((TRUE)) WHERE ended_at IS NULL"
        )


def _user_name(user) -> str:
    return ((user or {}).get("display_name") or (user or {}).get("username") or "").strip()


def _count_diffs(conn, started_at):
    """Avvikelserna sedan inventeringen startade: artiklar vars saldo ändrades
    när de räknades. Per artikel visas saldot före första räkningen och efter
    den sista; räknades den tillbaka till samma antal är det ingen avvikelse."""
    diffs = []
    for key, cfg in db.WAREHOUSES.items():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                SELECT t.item_id, t.qty_before, t.qty_after, i.product_name
                FROM {cfg["transactions"]} t
                LEFT JOIN {cfg["items"]} i ON i.id = t.item_id
                WHERE t.note = 'Inventering' AND t.created_at >= %s
                ORDER BY t.created_at, t.id
                """,
                (started_at,),
            )
            per_item = {}
            for row in cur.fetchall():
                d = per_item.setdefault(row["item_id"], {
                    "id": f"{key}:{row['item_id']}", "name": row["product_name"] or "",
                    "before": row["qty_before"],
                })
                d["after"] = row["qty_after"]
            diffs += [d for d in per_item.values() if d["before"] != d["after"]]
    return diffs


def _count_session_out(conn, row):
    if not row:
        return None
    return {
        "id": row["id"],
        "start_date": row["start_date"],
        "shelf": row["shelf"] or "",
        "main_category": row["main_category"] or "",
        "started_by": row["started_by"] or "",
        "started_at": row["started_at"],
        "diffs": _count_diffs(conn, row["started_at"]),
    }


def get_count_session(conn):
    """Inventeringen som pågår, eller None."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT * FROM inventering WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1")
        return _count_session_out(conn, cur.fetchone())


def count_changes(conn, since: datetime = None):
    """Det som ändrats sedan "since" - ett litet svar som appen kan hämta
    ofta medan flera räknar samtidigt: vilken inventering som pågår, och
    antal / hylla / inventeringsdatum för de artiklar som ändrats.
    "now" skickas tillbaka som since i nästa anrop."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT CURRENT_TIMESTAMP::timestamp AS now")
        now = cur.fetchone()["now"]
        cur.execute("SELECT id FROM inventering WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1")
        row = cur.fetchone()
        items = []
        if since is not None:
            for key, cfg in db.WAREHOUSES.items():
                cur.execute(
                    f"""
                    SELECT id, quantity, shelf_location, last_inventory_check
                    FROM {cfg["items"]}
                    WHERE updated_at > %s::timestamp - INTERVAL '3 seconds'
                    """,
                    (since,),
                )
                items += [dict(r, warehouse=key) for r in cur.fetchall()]
    return {"session_id": row["id"] if row else None, "now": now, "items": items}


def start_count_session(conn, user, start_date: date = None, shelf: str = "", main_category: str = "",
                        resumed: bool = False):
    """Startar en inventering. Pågår det redan en returneras den i stället -
    två telefoner som startar samtidigt hamnar i samma inventering.
    resumed = en inventering som påbörjats i en äldre version av appen (då
    låg den bara i telefonen): avvikelserna räknas från startdagen."""
    current = get_count_session(conn)
    if current:
        return current
    start_date = start_date or date.today()
    try:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                INSERT INTO inventering (start_date, shelf, main_category, started_by, started_at)
                VALUES (%s, %s, %s, %s,
                        CASE WHEN %s THEN %s::timestamp - INTERVAL '3 hours' ELSE CURRENT_TIMESTAMP END)
                RETURNING *
                """,
                ((start_date), (shelf or "").strip(), (main_category or "").strip(), _user_name(user),
                 bool(resumed), start_date),
            )
            return _count_session_out(conn, cur.fetchone())
    except psycopg.errors.UniqueViolation:
        return get_count_session(conn)


def end_count_session(conn, session_id: int, user, how: str = "finished"):
    """Avslutar (eller avbryter) inventeringen. Det som räknats är redan
    sparat på artiklarna; här stängs bara den gemensamma listan."""
    if how not in ("finished", "aborted"):
        raise AppError("Ogiltigt sätt att avsluta.")
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE inventering
            SET ended_at = CURRENT_TIMESTAMP, ended_by = %s, ended_how = %s
            WHERE id = %s AND ended_at IS NULL
            """,
            (_user_name(user), how, session_id),
        )
    return {"ok": True}


# ---------------------------------------------------------------- historik

def item_history(conn, item_id: int, warehouse=None):
    items_t, hist_t, tx_t, cfg = _tables(warehouse)
    return db.get_item_history(conn, item_id, table=hist_t)


def delete_history_entry(conn, history_id: int, warehouse=None):
    items_t, hist_t, tx_t, cfg = _tables(warehouse)
    db.delete_history_entry(conn, history_id, table=hist_t)


# ---------------------------------------------------------------- dubbletter

def duplicates(conn, warehouse=None):
    """Dubbletter söks inom varje lager för sig: samma artikel får finnas i
    både Lager och Gamla lagret."""
    result = {"org_article_no": [], "article_number": [], "barcode": []}
    for key in _warehouse_keys(warehouse):
        items_t, hist_t, tx_t, cfg = _tables(key)
        extra = {"warehouse": key, "warehouse_name": cfg.get("menu", key)}
        for column in ("org_article_no", "article_number"):
            result[column] += [dict(g, **extra) for g in db.find_duplicate_values(conn, column, items_t)]
        # Streckkod är inte unik i databasen, men scan-läget kräver att den är det.
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                SELECT UPPER(BTRIM(barcode)) AS value, COUNT(*) AS cnt, ARRAY_AGG(id ORDER BY id) AS ids
                FROM {items_t}
                WHERE barcode IS NOT NULL AND BTRIM(barcode) <> '' AND NOT archived
                GROUP BY UPPER(BTRIM(barcode))
                HAVING COUNT(*) > 1
                ORDER BY value
                """
            )
            result["barcode"] += [
                dict(value=r["value"], count=r["cnt"], ids=r["ids"], **extra) for r in cur.fetchall()
            ]
    return result


# ---------------------------------------------------------------- artikelnummer

def _validate_subcategory(conn, k: str, uu: str):
    """Ger (huvudkategorinyckel, underkategori), t.ex. ("L5", "01")."""
    key = db.normalize_category_key(k)
    if key is None:
        raise AppError("Välj huvudkategori.")
    if not uu.isdigit():
        raise AppError("Välj underkategori.")
    uu = f"{int(uu):02d}"
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute("SELECT 1 FROM sub_categories WHERE k = %s AND uu = %s", (key, uu))
        if not cur.fetchone():
            raise AppError(f"Underkategori {uu} är inte giltig för vald huvudkategori.")
    return key, uu


def _brand_code(vehicle_brands, multifit):
    if multifit:
        return "UNI"
    selected = [b.strip().upper() for b in vehicle_brands if b and b.strip()]
    if "UNIVERSAL" in selected:
        return "UNI"
    codes = sorted({VEHICLE_BRAND_TO_CODE[b] for b in selected if b in VEHICLE_BRAND_TO_CODE})
    if not codes:
        raise AppError(
            'Fyll i "Märke" (vilka fordonsmärken den passar) innan du genererar, '
            "eller markera Multi-fit (UNI)."
        )
    return "".join(codes)


def _supplier_code(supplier):
    """Leverantörskoden i artikelnumret (nya lagret). Tomt = den första i listan."""
    codes = [code for code, _name in db.ARTICLE_NUMBER_SUPPLIERS]
    code = (supplier or "").strip().upper()
    if not code:
        if not codes:
            raise AppError("Välj leverantör innan du genererar ett artikelnummer.")
        return codes[0]
    if code not in codes:
        raise AppError("Ogiltig leverantör.")
    return code


def generate_article_number(conn, k: str, uu: str, vehicle_brands, multifit: bool,
                            item_id=None, org_article_no=None, overwrite=False,
                            supplier=None, warehouse=None):
    items_t, hist_t, tx_t, cfg = _tables(warehouse)
    k, uu = _validate_subcategory(conn, (k or "").strip(), (uu or "").strip())
    by_supplier = cfg.get("number_by") == "supplier"
    if by_supplier:
        # Leverantör istället för fordonsmärke, och fordonstypen som bokstav
        # framför huvudkategorin - t.ex. L5-02-SMP-000001.
        mmm = _supplier_code(supplier)
    else:
        mmm = _brand_code(vehicle_brands or [], multifit)

    # Hitta artikeln som numret ska kopplas till (om någon).
    target = None
    if item_id is not None:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(f"SELECT id, product_name, article_number FROM {items_t} WHERE id = %s", (item_id,))
            target = cur.fetchone()
        if not target:
            raise AppError("Artikeln kunde inte hittas.", 404)
    elif org_article_no:
        org = org_article_no.strip()
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"SELECT id, product_name, article_number FROM {items_t} "
                "WHERE TRIM(org_article_no) = %s AND NOT archived",
                (org,),
            )
            rows = cur.fetchall()
        if not rows:
            raise AppError(f"Ingen artikel i lagret hittades med Org.Artikelnummer: {org}", 404)
        if len(rows) > 1:
            raise AppError(
                f"Flera lagerartiklar har samma Org.Artikelnummer: {org}. Rensa dubletter i lagret först.",
                409,
            )
        target = rows[0]

    if target and (target["article_number"] or "").strip() and not overwrite:
        raise AppError(
            f"Den här artikeln har redan artikelnummer: {target['article_number']}. "
            "Skicka overwrite=true för att ersätta det.",
            409,
        )

    try:
        nr = db.generate_article_number(conn, k, uu, mmm)
    except ValueError as e:
        raise AppError(str(e))

    item = None
    if target:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE {items_t}
                SET article_number = %s, category_k = %s, category_uu = %s,
                    supplier_code = CASE WHEN %s THEN %s ELSE supplier_code END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (nr, k, uu, by_supplier, mmm, target["id"]),
            )
        db.log_item_changes(
            conn, target["id"],
            [("Artikelnummer", (target["article_number"] or "").strip(), nr)],
            table=hist_t,
        )
        item = get_item(conn, target["id"], warehouse)

    return nr, item


def latest_used_numbers(conn, search: str = None, limit: int = 200,
                        sort: str = "created_at", descending: bool = True):
    params = []
    where_sql = ""
    if search and search.strip():
        where_sql = """
            WHERE CAST(article_number AS TEXT) ILIKE %s
               OR CAST(created_at AS TEXT) ILIKE %s
        """
        params += [f"%{search.strip()}%", f"%{search.strip()}%"]
    order_col = sort if sort in ("article_number", "created_at") else "created_at"
    order_dir = "DESC" if descending else "ASC"
    params.append(max(1, min(int(limit), 1000)))
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"""
            SELECT article_number,
                   CAST(created_at AS TEXT) AS created_at
            FROM used_numbers
            {where_sql}
            ORDER BY {order_col} {order_dir}
            LIMIT %s
            """,
            params,
        )
        return cur.fetchall()


def delete_used_number(conn, article_number: str):
    """Tar bort ett genererat nummer ur used_numbers (som skrivbordsprogrammet).
    Stoppar om numret fortfarande sitter på en lagerartikel."""
    article_number = (article_number or "").strip()
    with conn.cursor(row_factory=tuple_row) as cur:
        # Numren delas av båda lagren - kolla att inget av dem använder det.
        for wh_cfg in db.WAREHOUSES.values():
            cur.execute(f"SELECT id FROM {wh_cfg['items']} WHERE article_number = %s", (article_number,))
            if cur.fetchone():
                raise AppError("Numret används av en lagerartikel och kan inte tas bort.", 409)
        cur.execute("DELETE FROM used_numbers WHERE article_number = %s", (article_number,))
        if cur.rowcount == 0:
            raise AppError("Numret kunde inte hittas.", 404)


# ---------------------------------------------------------------- vyer

def saved_views(conn):
    return db.load_saved_views(conn)


def save_view(conn, name: str, columns):
    name = (name or "").strip()
    if not name:
        raise AppError("Vyn måste ha ett namn.")
    cols = [c for c in columns if c in ALL_COLUMN_KEYS]
    if not cols:
        raise AppError("Vyn måste innehålla minst en giltig kolumn.")
    db.save_view(conn, name, cols)
    return {"name": name, "columns": cols}


def delete_view(conn, name: str):
    db.delete_view(conn, name)


# ---------------------------------------------------------------- export

MEDIA_TYPES = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def build_export(conn, req: dict, warehouse=None):
    """Bygger en ExportSpec exakt som exportdialogen och skriver filen med
    lager_export.py. Returnerar (bytes, filnamn, media type)."""
    fmt = req.get("format", "xlsx")
    if fmt not in MEDIA_TYPES:
        raise AppError("Okänt filformat.")

    column_keys = [c for c in (req.get("columns") or []) if c in ALL_COLUMN_KEYS] or ALL_COLUMN_KEYS
    columns = [COLUMN_BY_KEY[k] for k in column_keys]

    items, summary = list_items(
        conn,
        search=req.get("search"),
        main_category=req.get("main_category"),
        vehicle_brand=req.get("vehicle_brand"),
        shelf_location=req.get("shelf_location"),
        item_ids=req.get("item_ids"),
        warehouse=warehouse,
        in_stock=bool(req.get("in_stock")),
    )
    # Samma ordning som listan: huvudkategori, underkategori, produktnamn.
    items.sort(key=lambda i: (i["main_label"], i["sub_label"], (i["product_name"] or "").lower()))

    rows = []
    for i in items:
        row = {"_main": i["main_label"], "_sub": i["sub_label"], "product_name": i["product_name"]}
        for key in column_keys:
            row[key] = i.get(key)
        rows.append(row)

    subtitle = []
    if req.get("search"):
        subtitle.append(f"Sökning: {req['search']}")
    if req.get("main_category"):
        subtitle.append(f"Huvudkategori: {MAIN_CATEGORIES.get(req['main_category'], req['main_category'])}")
    if req.get("vehicle_brand"):
        subtitle.append(f"Märke: {req['vehicle_brand']}")
    if req.get("shelf_location"):
        subtitle.append(f"Hylla: {req['shelf_location']}")
    if req.get("item_ids"):
        subtitle.append(f"Urval: {len(req['item_ids'])} markerade artiklar")
    if not subtitle:
        subtitle.append("Hela lagret")

    spec = lager_export.ExportSpec(
        title=req.get("title") or "Lagerlista",
        subtitle_lines=subtitle,
        columns=columns,
        rows=rows,
        grouped=bool(req.get("grouped", True)),
        landscape=bool(req.get("landscape", True)),
        page_break_per_main=bool(req.get("page_break_per_main", False)),
        summary=summary if req.get("include_summary", True) else None,
    )

    fd, path = tempfile.mkstemp(suffix=f".{fmt}")
    os.close(fd)
    try:
        try:
            lager_export.export_to_file(path, spec)
        except lager_export.MissingDependency as e:
            raise AppError(str(e), 501)
        with open(path, "rb") as f:
            data = f.read()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass

    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    filename = f"lager_{stamp}.{fmt}"
    return data, filename, MEDIA_TYPES[fmt]

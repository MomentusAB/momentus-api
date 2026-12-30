"""Konstanter som speglar ui_lager.py / ui_artikelnummer.py.

Hålls här så att API:t och den mobila appen använder exakt samma listor som
skrivbordsprogrammet. Ändras något i skrivbordsprogrammet ska det ändras här också.
"""

import db

# Huvudkategorier och fordonstyper definieras i db.py (samma fil som i
# skrivbordsprogrammet). Nyckeln är fordonstyp + siffra: "L5", "T2", "B0", "A1".
MAIN_CATEGORIES = db.MAIN_CATEGORIES
VEHICLE_TYPES = db.VEHICLE_TYPES
MAIN_LABEL_TO_KEY = {v: k for k, v in MAIN_CATEGORIES.items()}

# Lastbilsmärken (Lastbil och Trailer).
VEHICLE_BRANDS = [
    "VOLVO",
    "SCANIA",
    "MAN",
    "MERCEDES",
    "DAF",
    "RENAULT",
    "IVECO",
    "UNIVERSAL",
]

# Bilmärken - visas i stället för lastbilsmärkena när fordonstypen är Bil.
# Samma lista som CAR_BRANDS i ui_lager.py.
CAR_BRANDS = [
    "AUDI", "BMW", "CITROËN", "DACIA", "FIAT", "FORD", "HONDA", "HYUNDAI", "JEEP",
    "KIA", "MAZDA", "MERCEDES", "MITSUBISHI", "NISSAN", "OPEL", "PEUGEOT", "RENAULT",
    "SAAB", "SEAT", "SKODA", "SUBARU", "SUZUKI", "TESLA", "TOYOTA", "VOLKSWAGEN",
    "VOLVO", "UNIVERSAL",
]

# Fordonstypens bokstav -> märkena som går att välja. Typer som inte står
# här (Lastbil, Trailer) får VEHICLE_BRANDS. Allmänt hör inte till något märke.
VEHICLE_BRANDS_BY_TYPE = {
    "B": CAR_BRANDS,
    "A": ["UNIVERSAL"],
}

# Alla märken oavsett fordonstyp (märkesfiltren).
ALL_VEHICLE_BRANDS = (
    [b for b in VEHICLE_BRANDS if b != "UNIVERSAL"]
    + [b for b in CAR_BRANDS if b not in VEHICLE_BRANDS]
    + ["UNIVERSAL"]
)


def vehicle_brands_for_type(letter):
    return VEHICLE_BRANDS_BY_TYPE.get((letter or "").upper(), VEHICLE_BRANDS)


# UNI är reserverat för riktigt universella delar och sätts bara när
# Multi-fit är ikryssat eller märket är UNIVERSAL - aldrig automatiskt.
VEHICLE_BRAND_TO_CODE = {
    "VOLVO": "VO",
    "SCANIA": "SC",
    "MAN": "MA",
    "MERCEDES": "ME",
    "DAF": "DA",
    "RENAULT": "RE",
    "IVECO": "IV",
}

CURRENCIES = ["SEK", "EUR", "PLN"]

# Kolumnnycklar/rubriker - samma som COLUMN_DEFINITIONS i ui_lager.py.
COLUMN_DEFINITIONS = [
    ("shelf_location", "Hylla", 90, "center"),
    ("subcategory", "Underkategori", 130, "w"),
    ("article_number", "Artikelnummer", 120, "w"),
    ("vehicle_brand", "Märke", 75, "w"),
    ("product_brand", "Märke Produkt", 110, "w"),
    ("supplier_name", "Leverantör", 110, "w"),
    ("org_article_no", "Org.Artikelnummer", 120, "w"),
    ("oem", "OEM", 130, "w"),
    ("barcode", "Streckkod", 120, "w"),
    ("quantity", "Antal", 60, "center"),
    ("unit_cost", "Inköpspris", 80, "e"),
    ("currency", "Valuta", 60, "center"),
    ("last_inventory_check", "Senast inventerad", 110, "center"),
    # Vilket lager artikeln ligger i (Lager / Gamla lagret).
    ("warehouse_name", "Lager", 100, "w"),
]
ALL_COLUMN_KEYS = [key for key, *_ in COLUMN_DEFINITIONS]
COLUMN_BY_KEY = {key: (key, label, width, anchor) for key, label, width, anchor in COLUMN_DEFINITIONS}

# Fältetiketter i historiken - måste vara identiska med skrivbordsprogrammet
# så att historikposter ser likadana ut oavsett var ändringen gjordes.
FIELD_LABELS = {
    "product_name": "Produktnamn",
    "main_category": "Huvudkategori",
    "vehicle_brand": "Märke",
    "product_brand": "Märke Produkt",
    "barcode": "Streckkod",
    "org_article_no": "Org.Artikelnummer",
    "oem": "OEM",
    "quantity": "Antal",
    "unit_cost": "Inköpspris",
    "currency": "Valuta",
    "article_number": "Artikelnummer",
    "shelf_location": "Hylla",
    "last_inventory_check": "Senast inventerad",
    "supplier_code": "Leverantör",
    "vehicle_brand_primary": "Primärt för",
    "oem_primary": "OE primärt",
}

ITEM_COLUMNS = """
    id,
    product_name,
    main_category,
    vehicle_brand,
    product_brand,
    barcode,
    org_article_no,
    oem,
    quantity,
    unit_cost,
    currency,
    article_number,
    shelf_location,
    last_inventory_check,
    created_at,
    updated_at,
    category_k,
    category_uu,
    supplier_code,
    vehicle_brand_primary,
    oem_primary
"""

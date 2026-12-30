import os
import re
import sys
from pathlib import Path
from dotenv import load_dotenv
import psycopg
from psycopg.rows import dict_row, tuple_row


def _app_dir() -> Path:
    # När programmet är byggt till en .exe (PyInstaller) pekar sys.executable
    # på .exe-filen själv - vi vill leta efter .env bredvid DEN, oavsett
    # varifrån programmet råkar startas (t.ex. en genväg med annan
    # "Start in"-mapp). Körs det som vanlig .py-fil används skriptets
    # egen mapp istället.
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


APP_DIR = _app_dir()
_ENV_PATH = APP_DIR / ".env"
load_dotenv(dotenv_path=_ENV_PATH)

DATABASE_URL = os.environ.get("DATABASE_URL")


# ---------------------------------------------------------------------------
# Kategorier
#
# Överst delas allt i fordonstyp: L = Lastbil, T = Trailer, B = Bil,
# A = Allmänt (sådant som inte hör till ett fordon, t.ex. skyddsutrustning). Nyckeln för en
# huvudkategori är bokstaven + siffran ("L5", "T2") och det är den som står
# först i artikelnumret: L5-01-SMP-000001, T2-01-SMP-000001.
#
# Gamla artikelnummer utan bokstav (5-01-MA-000001) och det nya lagrets
# tidigare M-nummer (M5-01-SMP-000001) rörs inte - de tolkas som Lastbil.
# ---------------------------------------------------------------------------
VEHICLE_TYPES = {
    "L": "LASTBIL",
    "T": "TRAILER",
    "B": "BIL",
    "A": "ALLMÄNT",
}

# Fordonstyp + huvudkategorier i visningsordning.
MAIN_CATEGORY_NAMES = [
    ("L0", "MOTOR"),
    ("L1", "BRÄNSLE/AVGASSYSTEM"),
    ("L2", "ELSYSTEM/INDIKERINGSSYSTEM"),
    ("L3", "DRIVLINA"),
    ("L4", "CHASSI"),
    ("L5", "BROMSSYSTEM"),
    ("L6", "KAROSS"),
    ("L7", "ALLMÄNNA KOMPONENTER"),
    ("L8", "VÄTSKA"),
    ("L9", "HJUL"),
    ("T0", "AXLAR"),
    ("T1", "FJÄDRING"),
    ("T2", "BROMSSYSTEM"),
    ("T3", "ELSYSTEM"),
    ("T4", "CHASSI"),
    ("T5", "LASTUTRYMME"),
    ("T6", "DÖRRAR & BESLAG"),
    ("T7", "HJUL"),
    ("T8", "KOPPLINGAR & ANSLUTNINGAR"),
    ("T9", "ÖVRIGT"),
    ("B0", "MOTOR"),
    ("B1", "BRÄNSLE/AVGASSYSTEM"),
    ("B2", "ELSYSTEM/INDIKERINGSSYSTEM"),
    ("B3", "DRIVLINA"),
    ("B4", "CHASSI"),
    ("B5", "BROMSSYSTEM"),
    ("B6", "KAROSS"),
    ("B7", "ALLMÄNNA KOMPONENTER"),
    ("B8", "VÄTSKA"),
    ("B9", "HJUL"),
    ("A0", "SKYDDSUTRUSTNING"),
    ("A1", "FÖRBRUKNINGSMATERIAL"),
    ("A2", "VERKTYG"),
    ("A3", "KEMI & RENGÖRING"),
    ("A4", "EL & BELYSNING"),
    ("A5", "EMBALLAGE & ETIKETTER"),
    ("A9", "ÖVRIGT"),
]

# "L5" -> "L5. BROMSSYSTEM" (det som sparas i main_category och visas i listan)
MAIN_CATEGORIES = {k: f"{k}. {name}" for k, name in MAIN_CATEGORY_NAMES}

# De gamla etiketterna ("5. BROMSSYSTEM") finns kvar på äldre artiklar och
# måste fortsätta vara giltiga i databasen.
LEGACY_MAIN_CATEGORIES = {k[1:]: f"{k[1:]}. {name}" for k, name in MAIN_CATEGORY_NAMES if k.startswith("L")}

ALL_MAIN_CATEGORY_LABELS = list(MAIN_CATEGORIES.values()) + list(LEGACY_MAIN_CATEGORIES.values())


def normalize_category_key(k: str):
    """Gör om det som står först i ett artikelnummer till en kategorinyckel.
    "5" -> "L5", "M5" -> "L5" (nya lagrets gamla M-prefix), "L5"/"T2" -> oförändrat.
    Returnerar None om det inte är en giltig nyckel."""
    k = (k or "").strip().upper()
    if not k:
        return None
    if k.isdigit():
        k = "L" + k
    elif k.startswith("M") and k[1:].isdigit():
        k = "L" + k[1:]
    if len(k) == 2 and k[0] in VEHICLE_TYPES and k[1].isdigit():
        return k
    return None


def normalize_main_category_label(label: str) -> str:
    """"5. BROMSSYSTEM" -> "L5. BROMSSYSTEM". Redan nya etiketter lämnas som de är."""
    label = (label or "").strip()
    if label in MAIN_CATEGORIES.values():
        return label
    for old_key, old_label in LEGACY_MAIN_CATEGORIES.items():
        if label == old_label:
            return MAIN_CATEGORIES["L" + old_key]
    return label


def _main_category_check_sql() -> str:
    labels = ",\n                ".join("'" + l.replace("'", "''") + "'" for l in ALL_MAIN_CATEGORY_LABELS)
    return f"""
        CHECK (
            main_category IS NULL
            OR BTRIM(main_category) = ''
            OR main_category IN (
                {labels}
            )
        )
    """


def _database_url() -> str:
    # Kontrollen görs här, vid anslutning, istället för vid import. Då kan den
    # som öppnar fönstret visa felet i en vanlig dialogruta, istället för att
    # programmet kraschar innan något fönster ens finns.
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError(
            f"Hittade ingen DATABASE_URL. Kontrollera att filen '.env' finns i: {_app_dir()}"
        )
    return url


def get_connection(use_dict_row: bool = False):
    # autocommit=True: varje sats committas direkt när den är klar, så en
    # anslutning som bara väntar (t.ex. ett öppet Lager-fönster) håller inga
    # lås i databasen. Det som måste ske "allt eller inget" lindas in i
    # "with conn.transaction():" - se t.ex. generate_article_number.
    url = _database_url()
    if use_dict_row:
        return psycopg.connect(url, autocommit=True, row_factory=dict_row)
    return psycopg.connect(url, autocommit=True)


def ensure_alive(conn, use_dict_row: bool = False):
    try:
        conn.execute("SELECT 1")
        return conn
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        return get_connection(use_dict_row=use_dict_row)


def ensure_schema(conn):
    # ALTER TABLE nedan behöver exklusivt lås på tabellen. Om någon annan
    # håller ett lås vill vi hellre få ett tydligt fel efter några sekunder
    # än ett program som hänger sig. Anslutningen kör med autocommit, så
    # inställningen gäller sessionen tills RESET längst ner i funktionen.
    conn.execute("SET lock_timeout = '5s'")

    with conn.cursor() as cur:
        cur.execute("""
        CREATE TABLE IF NOT EXISTS counters (
            prefix TEXT PRIMARY KEY,
            last INTEGER NOT NULL
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS used_numbers (
            article_number TEXT PRIMARY KEY,
            prefix TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_used_prefix
        ON used_numbers(prefix)
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS sub_categories (
            k TEXT NOT NULL,
            uu TEXT NOT NULL,
            name TEXT NOT NULL,
            PRIMARY KEY (k, uu)
        )
        """)

        # Migrering (körs bara en gång, ofarlig därefter): k var tidigare
        # INTEGER 0-9 (lastbil) och 10-19 (trailer). Nu är k TEXT med
        # fordonstypen i: "L0".."L9" och "T0".."T9".
        cur.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'sub_categories'
                  AND column_name = 'k'
                  AND data_type = 'integer'
            ) THEN
                ALTER TABLE sub_categories ALTER COLUMN k TYPE TEXT USING k::text;
            END IF;
            UPDATE sub_categories SET k = 'L' || k WHERE k ~ '^[0-9]$';
            UPDATE sub_categories SET k = 'T' || (k::int - 10)::text WHERE k ~ '^1[0-9]$';
        END $$;
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS inventory_items (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            product_name TEXT NOT NULL,
            main_category TEXT,
            vehicle_brand TEXT,
            product_brand TEXT,
            barcode TEXT,
            org_article_no TEXT,
            oem TEXT,
            quantity INTEGER NOT NULL DEFAULT 0,
            unit_cost DOUBLE PRECISION,
            currency TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP,
            article_number TEXT,
            shelf_location TEXT
        )
        """)

        cur.execute("""
        ALTER TABLE inventory_items
        ADD COLUMN IF NOT EXISTS shelf_location TEXT
        """)

        cur.execute("""
        ALTER TABLE inventory_items
        ADD COLUMN IF NOT EXISTS last_inventory_check DATE
        """)

        # Arkiv: en arkiverad artikel ligger kvar i tabellen (med sin historik)
        # men visas inte längre i lagerlistan, bara i Arkiv-fönstret.
        cur.execute("""
        ALTER TABLE inventory_items
        ADD COLUMN IF NOT EXISTS archived BOOLEAN NOT NULL DEFAULT FALSE
        """)

        cur.execute("""
        ALTER TABLE inventory_items
        ADD COLUMN IF NOT EXISTS archived_at TIMESTAMP
        """)

        # Kategori och leverantör sparas på artikeln, så att de finns kvar
        # även när artikeln saknar artikelnummer (tidigare gick de bara att
        # läsa ut ur artikelnumret).
        for kolumn in ("category_k", "category_uu", "supplier_code"):
            cur.execute("ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS " + kolumn + " TEXT")

        # "Primärt för" och "OE primärt" (se avsnittet Primärt / kan även
        # passa längre ned). NULL = artikeln är inte uppdelad än.
        for kolumn in ("vehicle_brand_primary", "oem_primary"):
            cur.execute("ALTER TABLE inventory_items ADD COLUMN IF NOT EXISTS " + kolumn + " TEXT")

        cur.execute("""
        DO $$
        DECLARE
            seq_name TEXT := 'inventory_items_id_seq';
            has_default BOOLEAN := FALSE;
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM information_schema.columns
                WHERE table_name = 'inventory_items'
                  AND column_name = 'id'
            ) THEN
                SELECT column_default IS NOT NULL
                INTO has_default
                FROM information_schema.columns
                WHERE table_name = 'inventory_items'
                  AND column_name = 'id';

                IF NOT has_default THEN
                    EXECUTE 'CREATE SEQUENCE IF NOT EXISTS ' || seq_name;
                    EXECUTE 'SELECT setval(''' || seq_name || ''', COALESCE((SELECT MAX(id) FROM inventory_items), 0) + 1, false)';
                    EXECUTE 'ALTER TABLE inventory_items ALTER COLUMN id SET DEFAULT nextval(''' || seq_name || ''')';
                    EXECUTE 'ALTER SEQUENCE ' || seq_name || ' OWNED BY inventory_items.id';
                END IF;
            END IF;
        END $$;
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_inventory_article_number
        ON inventory_items(article_number)
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_inventory_org_article_no
        ON inventory_items(org_article_no)
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_inventory_shelf_location
        ON inventory_items(shelf_location)
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS inventory_transactions (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            item_id BIGINT NOT NULL,
            barcode TEXT,
            action_type TEXT NOT NULL,
            qty_change INTEGER NOT NULL,
            qty_before INTEGER NOT NULL,
            qty_after INTEGER NOT NULL,
            note TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_inventory_transactions_item_id
        ON inventory_transactions(item_id)
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_inventory_transactions_created_at
        ON inventory_transactions(created_at DESC)
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS saved_views (
            name TEXT PRIMARY KEY,
            columns TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS item_history (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            item_id BIGINT NOT NULL,
            field_name TEXT NOT NULL,
            old_value TEXT,
            new_value TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_item_history_item_id
        ON item_history(item_id)
        """)

        # Sparade exportmallar (urval/kolumner/utseende som JSON-text).
        cur.execute("""
        CREATE TABLE IF NOT EXISTS export_presets (
            name TEXT PRIMARY KEY,
            settings TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP
        )
        """)

        # Kunder som skrivits in på en plocklista. Sparas när listan skrivs
        # ut och visas sedan som förslag i fältet "Kund".
        cur.execute("""
        CREATE TABLE IF NOT EXISTS plocklista_kunder (
            id SERIAL PRIMARY KEY,
            namn TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)
        cur.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_plocklista_kunder_namn
        ON plocklista_kunder (UPPER(namn))
        """)

    # Dessa två index kan misslyckas om det redan finns dubbletter i datan.
    # Vi vill INTE att det stoppar appen från att starta - vi försöker bara
    # skapa dem tyst, och om det inte går just nu försöker vi igen nästa
    # gång programmet startar (t.ex. efter att dubbletten städats bort).
    _try_execute(
        conn,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_inventory_article_number_not_blank
        ON inventory_items(article_number)
        WHERE article_number IS NOT NULL AND BTRIM(article_number) <> ''
        """
    )

    _try_execute(
        conn,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_inventory_org_article_no_not_blank
        ON inventory_items(org_article_no)
        WHERE org_article_no IS NOT NULL AND BTRIM(org_article_no) <> ''
        """
    )

    # Samma självläkande mönster som ovan: om det redan finns ett ogiltigt
    # main_category-värde i datan misslyckas detta tyst, och vi försöker
    # igen nästa gång programmet startar (t.ex. efter att datan städats).
    _try_execute(
        conn,
        """
        ALTER TABLE inventory_items
        DROP CONSTRAINT IF EXISTS chk_inventory_main_category_valid
        """
    )
    _try_execute(
        conn,
        """
        ALTER TABLE inventory_items
        ADD CONSTRAINT chk_inventory_main_category_valid
        """ + _main_category_check_sql()
    )

    _ensure_lager_tables(conn)
    _ensure_bestallning_tables(conn)

    conn.execute("RESET lock_timeout")


# Lagren i programmet. Varje lager har helt egna tabeller, så artiklar,
# historik och transaktioner blandas aldrig mellan dem.
#   "legacy" = det gamla lagret (artiklarna som fasas ut) - tabellerna som
#              alltid funnits, orörda.
#   "lager"  = det nya lagret.
# "number_by" styr vad Generera sätter i artikelnumret efter kategorierna:
#   "brand"    = fordonsmärke, t.ex. 5-01-MA-000001 (gamla lagrets gamla nummer)
#   "supplier" = leverantör,   t.ex. L5-01-SMP-000001
# Båda lagren genererar numera per leverantör.
# "number_prefix" är den bokstav som TIDIGARE sattes framför huvudkategorin i
# nya lagret ("M"). Nya nummer får i stället fordonstypen (L/T) som bokstav -
# prefixet finns bara kvar för att gamla M-nummer ska tolkas rätt.
WAREHOUSES = {
    "lager": {
        "menu": "Lager",
        "title": "Momentus Lager",
        "items": "lager_items",
        "history": "lager_item_history",
        "transactions": "lager_transactions",
        "number_by": "supplier",
        "number_prefix": "M",
    },
    "legacy": {
        "menu": "Gamla lagret",
        "title": "Momentus Gamla lagret",
        "items": "inventory_items",
        "history": "item_history",
        "transactions": "inventory_transactions",
        "number_by": "supplier",
        "number_prefix": "",
    },
}

_KNOWN_TABLES = {
    cfg[key] for cfg in WAREHOUSES.values() for key in ("items", "history", "transactions")
}


def _check_table(name: str) -> str:
    # Tabellnamn kan inte skickas som %s-parameter, så de sätts in i SQL-texten.
    # Därför släpps bara namn som finns i WAREHOUSES igenom.
    if name not in _KNOWN_TABLES:
        raise ValueError(f"Okänd tabell: {name}")
    return name


def _ensure_lager_tables(conn):
    """Tabellerna för det nya lagret. Samma uppbyggnad som det gamla lagrets
    tabeller, men helt fristående från dem."""
    with conn.cursor() as cur:
        cur.execute("""
        CREATE TABLE IF NOT EXISTS lager_items (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            product_name TEXT NOT NULL,
            main_category TEXT,
            vehicle_brand TEXT,
            product_brand TEXT,
            barcode TEXT,
            org_article_no TEXT,
            oem TEXT,
            quantity INTEGER NOT NULL DEFAULT 0,
            unit_cost DOUBLE PRECISION,
            currency TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP,
            article_number TEXT,
            shelf_location TEXT,
            last_inventory_check DATE
        )
        """)

        # Arkiv-kolumnerna (se ensure_schema för gamla lagret). CREATE TABLE
        # IF NOT EXISTS lägger inte till kolumner i en tabell som redan finns,
        # därför läggs de till separat.
        cur.execute("""
        ALTER TABLE lager_items
        ADD COLUMN IF NOT EXISTS archived BOOLEAN NOT NULL DEFAULT FALSE
        """)

        cur.execute("""
        ALTER TABLE lager_items
        ADD COLUMN IF NOT EXISTS archived_at TIMESTAMP
        """)

        # Kategori och leverantör sparas på artikeln, så att de finns kvar
        # även när artikeln saknar artikelnummer (tidigare gick de bara att
        # läsa ut ur artikelnumret).
        for kolumn in ("category_k", "category_uu", "supplier_code"):
            cur.execute("ALTER TABLE lager_items ADD COLUMN IF NOT EXISTS " + kolumn + " TEXT")

        # "Primärt för" och "OE primärt". NULL = artikeln är inte uppdelad än.
        for kolumn in ("vehicle_brand_primary", "oem_primary"):
            cur.execute("ALTER TABLE lager_items ADD COLUMN IF NOT EXISTS " + kolumn + " TEXT")

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_lager_items_article_number
        ON lager_items(article_number)
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_lager_items_org_article_no
        ON lager_items(org_article_no)
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_lager_items_shelf_location
        ON lager_items(shelf_location)
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS lager_transactions (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            item_id BIGINT NOT NULL,
            barcode TEXT,
            action_type TEXT NOT NULL,
            qty_change INTEGER NOT NULL,
            qty_before INTEGER NOT NULL,
            qty_after INTEGER NOT NULL,
            note TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_lager_transactions_item_id
        ON lager_transactions(item_id)
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_lager_transactions_created_at
        ON lager_transactions(created_at DESC)
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS lager_item_history (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            item_id BIGINT NOT NULL,
            field_name TEXT NOT NULL,
            old_value TEXT,
            new_value TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_lager_item_history_item_id
        ON lager_item_history(item_id)
        """)

    # Samma självläkande mönster som för det gamla lagret (se ensure_schema).
    _try_execute(
        conn,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_lager_items_article_number_not_blank
        ON lager_items(article_number)
        WHERE article_number IS NOT NULL AND BTRIM(article_number) <> ''
        """
    )

    _try_execute(
        conn,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_lager_items_org_article_no_not_blank
        ON lager_items(org_article_no)
        WHERE org_article_no IS NOT NULL AND BTRIM(org_article_no) <> ''
        """
    )

    _try_execute(
        conn,
        """
        ALTER TABLE lager_items
        DROP CONSTRAINT IF EXISTS chk_lager_items_main_category_valid
        """
    )
    _try_execute(
        conn,
        """
        ALTER TABLE lager_items
        ADD CONSTRAINT chk_lager_items_main_category_valid
        """ + _main_category_check_sql()
    )


# ---------------------------------------------------------------------------
# Arkiv
#
# En artikel arkiveras genom att flaggan "archived" sätts - raden flyttas inte
# och historiken följer med. Arkiv-fönstret visar arkiverade artiklar från
# båda lagren, lagerfönstren visar bara de som inte är arkiverade.
# ---------------------------------------------------------------------------

def archive_item(conn, table: str, item_id: int, history_table: str = None):
    """Flyttar en artikel till arkivet. Saldot behålls - en artikel kan
    arkiveras även om den finns på hyllan (t.ex. när den visat sig inte passa
    de OE-nummer den är registrerad på) och återställas senare.
    Kastar ValueError med ett läsbart meddelande om det inte går."""
    table = _check_table(table)
    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                SELECT product_name, quantity, archived
                FROM {table}
                WHERE id = %s
                FOR UPDATE
                """,
                (item_id,)
            )
            row = cur.fetchone()
            if not row:
                raise ValueError("Artikeln kunde inte hittas.")
            if row["archived"]:
                raise ValueError("Artikeln ligger redan i arkivet.")

            cur.execute(
                f"""
                UPDATE {table}
                SET archived = TRUE,
                    archived_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (item_id,)
            )

        if history_table:
            log_item_changes(conn, item_id, [("Arkiv", "Nej", "Ja")], table=history_table)

    return row["product_name"] or ""


def restore_item(conn, table: str, item_id: int, history_table: str = None):
    """Återställer en arkiverad artikel till sitt lager igen."""
    table = _check_table(table)
    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                f"""
                SELECT product_name, archived
                FROM {table}
                WHERE id = %s
                FOR UPDATE
                """,
                (item_id,)
            )
            row = cur.fetchone()
            if not row:
                raise ValueError("Artikeln kunde inte hittas.")
            if not row["archived"]:
                raise ValueError("Artikeln ligger inte i arkivet.")

            cur.execute(
                f"""
                UPDATE {table}
                SET archived = FALSE,
                    archived_at = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (item_id,)
            )

        if history_table:
            log_item_changes(conn, item_id, [("Arkiv", "Ja", "Nej")], table=history_table)

    return row["product_name"] or ""


def fetch_archived_items(conn):
    """Alla arkiverade artiklar från samtliga lager. Varje rad får dessutom
    "warehouse" (nyckeln i WAREHOUSES) och "warehouse_name" (menynamnet),
    så att Arkiv-fönstret vet var en artikel kom ifrån."""
    parts = []
    params = []
    for key, cfg in WAREHOUSES.items():
        table = _check_table(cfg["items"])
        parts.append(f"""
            SELECT
                %s AS warehouse,
                %s AS warehouse_name,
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
                archived_at,
                updated_at
            FROM {table}
            WHERE archived
        """)
        params.extend([key, cfg["menu"]])

    query = " UNION ALL ".join(parts) + " ORDER BY archived_at DESC NULLS LAST, id DESC"
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query, params)
        return cur.fetchall()


def _try_execute(conn, sql):
    # Anslutningen kör med autocommit, så ett misslyckat kommando lämnar
    # inget halvfärdigt efter sig - felet kan bara sväljas.
    try:
        conn.execute(sql)
    except Exception:
        pass


def find_duplicate_values(conn, column: str, table: str = "inventory_items"):
    """Hittar värden som förekommer flera gånger i en given kolumn
    (t.ex. 'org_article_no' eller 'article_number'), utan att ändra något.
    Returnerar en lista av dicts: [{"value": ..., "count": ..., "ids": [...]}]
    """
    if column not in ("org_article_no", "article_number"):
        raise ValueError("Ogiltig kolumn för dubblettkontroll.")

    query = f"""
        SELECT BTRIM({column}) AS value, COUNT(*) AS cnt, ARRAY_AGG(id ORDER BY id) AS ids
        FROM {_check_table(table)}
        WHERE {column} IS NOT NULL AND BTRIM({column}) <> ''
        GROUP BY BTRIM({column})
        HAVING COUNT(*) > 1
        ORDER BY value
    """

    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(query)
        rows = cur.fetchall()

    return [{"value": r["value"], "count": r["cnt"], "ids": r["ids"]} for r in rows]


def load_saved_views(conn):
    """Returnerar alla sparade vyer som en lista av dicts: [{"name": ..., "columns": [...]}]"""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT name, columns FROM saved_views ORDER BY name")
        rows = cur.fetchall()
    return [{"name": r["name"], "columns": r["columns"].split(",") if r["columns"] else []} for r in rows]


def save_view(conn, name: str, column_keys: list):
    columns_csv = ",".join(column_keys)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO saved_views (name, columns, updated_at)
            VALUES (%s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (name) DO UPDATE
            SET columns = EXCLUDED.columns,
                updated_at = CURRENT_TIMESTAMP
            """,
            (name, columns_csv)
        )


def delete_view(conn, name: str):
    with conn.cursor() as cur:
        cur.execute("DELETE FROM saved_views WHERE name = %s", (name,))


def load_export_presets(conn):
    """Returnerar [(name, settings_json), ...] sorterat på namn."""
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute("SELECT name, settings FROM export_presets ORDER BY name")
        return [(r[0], r[1]) for r in cur.fetchall()]


def save_export_preset(conn, name: str, settings_json: str):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO export_presets (name, settings, updated_at)
            VALUES (%s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (name) DO UPDATE
            SET settings = EXCLUDED.settings,
                updated_at = CURRENT_TIMESTAMP
            """,
            (name, settings_json)
        )


def delete_export_preset(conn, name: str):
    with conn.cursor() as cur:
        cur.execute("DELETE FROM export_presets WHERE name = %s", (name,))


def load_plocklista_kunder(conn):
    """Alla sparade kunder för plocklistan, i bokstavsordning."""
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute("SELECT namn FROM plocklista_kunder ORDER BY UPPER(namn)")
        return [r[0] for r in cur.fetchall()]


def save_plocklista_kund(conn, namn: str):
    """Sparar kunden om den inte redan finns. Samma namn skrivet med olika
    stora/små bokstäver räknas som samma kund."""
    namn = " ".join((namn or "").split())
    if not namn:
        return
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO plocklista_kunder (namn)
            VALUES (%s)
            ON CONFLICT (UPPER(namn)) DO NOTHING
            """,
            (namn,)
        )


# Samma 3-bokstavskoder som används i Artikelnummer Generatorn, tillgängliga
# härifrån så att andra delar av programmet (t.ex. Lager) kan generera
# artikelnummer utan att duplicera logiken på fler ställen.
ARTICLE_NUMBER_BRANDS = [
    ("VO", "Volvo"),
    ("SC", "Scania"),
    ("MA", "MAN"),
    ("ME", "Mercedes"),
    ("DA", "DAF"),
    ("RE", "Renault"),
    ("IV", "Iveco"),
]


# Leverantörskoder för artikelnummer i det nya lagret: (kod, namn).
# Ny leverantör = lägg till en rad här. Den första är förvald i editorn.
ARTICLE_NUMBER_SUPPLIERS = [
    ("SMP", "SAMPA"),
    ("MAU", "MAURELLI"),
    # Sprzedaż Artykułów Przemysłowych Zoran Balov - leverantören av
    # artiklarna som kommer från gamla lagret.
    ("ZOR", "ZORAN BALOV"),
    ("FIX", "FIXPARTS"),
    ("AUT", "AUTOKADA"),
    ("EUR", "EUROPART"),
    ("ZEP", "ZEPARTS"),
]


def _extract_seq_from_article(article_number: str) -> int:
    try:
        return int(article_number.rsplit("-", 1)[1])
    except Exception:
        return 0


def _find_first_free_sequence(used_article_numbers, last_value: int) -> int:
    used_set = set()

    for article_number in used_article_numbers:
        seq = _extract_seq_from_article(article_number)
        if seq > 0:
            used_set.add(seq)

    for seq in range(1, last_value + 1):
        if seq not in used_set:
            return seq

    return last_value + 1


def generate_article_number(conn, k: str, uu: str, mmm: str) -> str:
    prefix = f"{k}-{uu}-{mmm}"

    # Allt nedan sker i en transaktion: FOR UPDATE-låset på countern hålls
    # tills blocket är klart, så två användare kan inte få samma nummer.
    # Vid fel rullas allt tillbaka automatiskt och felet skickas vidare.
    with conn.transaction():
        with conn.cursor(row_factory=tuple_row) as cur:
            cur.execute("""
            INSERT INTO counters(prefix, last)
            VALUES (%s, %s)
            ON CONFLICT (prefix) DO NOTHING
            """, (prefix, 0))

            cur.execute("""
            SELECT last
            FROM counters
            WHERE prefix = %s
            FOR UPDATE
            """, (prefix,))
            row = cur.fetchone()

            if not row:
                raise ValueError(f"Kunde inte låsa counter för prefix {prefix}.")

            last_value = int(row[0])

            cur.execute("""
            SELECT article_number
            FROM used_numbers
            WHERE prefix = %s
            ORDER BY article_number
            """, (prefix,))
            used_rows = cur.fetchall()
            used_article_numbers = [r[0] for r in used_rows]

            next_seq = _find_first_free_sequence(used_article_numbers, last_value)

            if next_seq > 999999:
                raise ValueError("Slut på löpnummer för denna kombination.")

            candidate = f"{prefix}-{next_seq:06d}"

            cur.execute("""
            INSERT INTO used_numbers(article_number, prefix)
            VALUES (%s, %s)
            """, (candidate, prefix))

            cur.execute("""
            UPDATE counters
            SET last = GREATEST(last, %s)
            WHERE prefix = %s
            """, (next_seq, prefix))

    return candidate


# ---------------------------------------------------------------------------
# OE-nummer
# ---------------------------------------------------------------------------

# Leverantören vars katalog används för att komplettera OE-nummer i lagret:
# (leverantörskod i artikelnumret, leverantörskod i katalogen). Bara Maurelli -
# deras egna GAM-produkter går inte att slå upp någon annanstans.
OE_KATALOG_LEVERANTOR = ("MAU", "MAURELLI")


def oe_nyckel(nummer: str) -> str:
    """Ett OE-nummer utan skiljetecken, för jämförelse: "81.22222-2222",
    "81 22222 2222" och "81222222222" ger alla "81222222222"."""
    return re.sub(r"[^A-Za-z0-9]", "", nummer or "").upper()


def dela_oe_nummer(text: str) -> list:
    """OE-numren i ett fält, som de är skrivna. Flera nummer skiljs åt med
    komma, semikolon eller snedstreck."""
    return [d.strip() for d in re.split(r"[,;/]", text or "") if oe_nyckel(d)]


def forsta_oe_nummer(text: str) -> str:
    """Det första OE-numret i fältet - det som skrivs ut på etikett och
    plocklista, där hela raden av nummer inte får plats."""
    nummer = dela_oe_nummer(text)
    return nummer[0] if nummer else ""


def _skriv_oe_nummer(nummer: str) -> str:
    """MAN-nummer skrivs i MAN:s eget format (81.22222-2222) även om
    katalogen har dem som elva siffror i rad. Övriga nummer lämnas som de är."""
    nummer = nummer.strip()
    if re.fullmatch(r"(51|81)\d{9}", nummer):
        return f"{nummer[:2]}.{nummer[2:7]}-{nummer[7:]}"
    return nummer


def komplettera_oe_nummer(befintligt: str, fran_katalog: str) -> str:
    """Lägger till de OE-nummer ur katalogen som saknas i fältet. Det som
    redan står i fältet ändras aldrig och står kvar först; nummer som redan
    finns (oavsett hur de är skrivna) läggs inte till en gång till.
    Returnerar fältets nya text - oförändrad om inget saknades."""
    finns = {oe_nyckel(n) for n in dela_oe_nummer(befintligt)}
    nya = []
    for nummer in dela_oe_nummer(fran_katalog):
        nyckel = oe_nyckel(nummer)
        if nyckel not in finns:
            finns.add(nyckel)
            nya.append(_skriv_oe_nummer(nummer))
    if not nya:
        return befintligt or ""
    kvar = (befintligt or "").strip()
    return ", ".join(([kvar] if kvar else []) + nya)


# ---------------------------------------------------------------------------
# Primärt / kan även passa
#
# En artikel är primärt till för ETT fordonsmärke och kan även passa andra.
# På samma sätt delas OE-numren i de som artikeln är till för och de som den
# även kan passa.
#
# Kolumnerna vehicle_brand och oem innehåller som förut ALLT (det primära
# först), så sökning, plocklista, Servicefilter, etiketter och export
# fungerar oförändrat. Det primära sparas dessutom för sig i
# vehicle_brand_primary och oem_primary; resten räknas fram som "det som
# står i den fulla kolumnen men inte i den primära". NULL i den primära
# kolumnen betyder att artikeln inte är uppdelad än.
# ---------------------------------------------------------------------------

def _marken(text: str) -> list:
    return [m.strip() for m in (text or "").split("/") if m.strip()]


def dela_marken(vehicle_brand: str, primart) -> tuple:
    """(primärt märke, övriga märken som "A/B") för artikelfönstret.
    Inte uppdelad än: ett ensamt märke visas som primärt, flera märken
    lämnas orörda under "kan även passa" tills någon väljer det primära."""
    alla = _marken(vehicle_brand)
    if primart is None:
        if len(alla) == 1:
            return alla[0], ""
        return "", "/".join(alla)
    primart = primart.strip()
    return primart, "/".join(m for m in alla if m != primart)


def sla_ihop_marken(primart: str, ovriga: str) -> str:
    """Det som sparas i vehicle_brand: det primära märket först, sedan de
    övriga. UNIVERSAL ersätter som förut alla andra märken."""
    primart = (primart or "").strip()
    alla = ([primart] if primart else []) + [m for m in _marken(ovriga) if m != primart]
    if "UNIVERSAL" in alla:
        return "UNIVERSAL"
    return "/".join(alla)


def dela_oe(oem: str, primart) -> tuple:
    """(OE primärt, OE kan även passa) för artikelfönstret. Inte uppdelad
    än: alla nummer står kvar under "OE primärt"."""
    if primart is None:
        return (oem or "").strip(), ""
    primara = {oe_nyckel(n) for n in dela_oe_nummer(primart)}
    ovriga = [n for n in dela_oe_nummer(oem) if oe_nyckel(n) not in primara]
    return primart.strip(), ", ".join(ovriga)


def sla_ihop_oe(primart: str, ovriga: str) -> str:
    """Det som sparas i oem: de primära numren som de är skrivna, följda av
    de övriga. Ett nummer som står i båda fälten räknas som primärt."""
    primart = (primart or "").strip()
    primara = {oe_nyckel(n) for n in dela_oe_nummer(primart)}
    extra, sedda = [], set()
    for n in dela_oe_nummer(ovriga):
        nyckel = oe_nyckel(n)
        if nyckel not in primara and nyckel not in sedda:
            sedda.add(nyckel)
            extra.append(n)
    return ", ".join(([primart] if primart else []) + extra)


def komplettera_oe_fran_katalog(conn, warehouse: str, item_id: int = None) -> int:
    """Kompletterar OEM-fältet på lagrets Maurelli-artiklar med de OE-nummer
    som står i Maurelli-katalogen men saknas på artikeln. Artikeln hittas i
    katalogen på Org.Artikelnummer (skiljetecken räknas inte). Inget tas
    någonsin bort ur fältet. Med item_id görs det bara för den artikeln.
    Returnerar antalet artiklar som fick fler OE-nummer."""
    cfg = WAREHOUSES[warehouse]
    kod, katalog_leverantor = OE_KATALOG_LEVERANTOR
    villkor = "AND l.id = %(item_id)s" if item_id is not None else ""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"""
            SELECT l.id, l.oem, k.oe_nummer
            FROM {_check_table(cfg["items"])} l
            JOIN lev_katalog k
              ON k.leverantor = %(katalog)s
             AND UPPER(REGEXP_REPLACE(k.artikelnr, '[^A-Za-z0-9]', '', 'g'))
               = UPPER(REGEXP_REPLACE(l.org_article_no, '[^A-Za-z0-9]', '', 'g'))
            WHERE NOT l.archived
              AND BTRIM(COALESCE(l.org_article_no, '')) <> ''
              AND BTRIM(COALESCE(k.oe_nummer, '')) <> ''
              AND (UPPER(COALESCE(l.supplier_code, '')) = %(kod)s
                   OR UPPER(SPLIT_PART(COALESCE(l.article_number, ''), '-', 3)) = %(kod)s)
              {villkor}
            ORDER BY l.id
            """,
            {"katalog": katalog_leverantor, "kod": kod, "item_id": item_id},
        )
        traffar = cur.fetchall()

    antal = 0
    for rad in traffar:
        gammalt = rad["oem"] or ""
        nytt = komplettera_oe_nummer(gammalt, rad["oe_nummer"])
        if nytt == gammalt:
            continue
        with conn.transaction():
            with conn.cursor() as cur:
                # Villkoret på oem: har någon hunnit ändra fältet under tiden
                # skrivs det inte över - då tas det vid nästa tillfälle.
                cur.execute(
                    f"""
                    UPDATE {_check_table(cfg["items"])}
                    SET oem = %s,
                        -- Har artikeln inga "kan även passa"-nummer räknas
                        -- även de nya som primära; annars hamnar de bland
                        -- "kan även passa".
                        oem_primary = CASE
                            WHEN oem_primary IS NOT NULL AND oem_primary = COALESCE(oem, '')
                            THEN %s ELSE oem_primary END,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s AND COALESCE(oem, '') = %s
                    """,
                    (nytt, nytt, rad["id"], gammalt),
                )
                andrad = cur.rowcount == 1
            if andrad:
                log_item_changes(conn, rad["id"], [("OEM", gammalt, nytt)], table=cfg["history"])
                antal += 1
    return antal


def log_item_changes(conn, item_id: int, changes: list, table: str = "item_history"):
    """changes: lista av (field_name, old_value, new_value)-tupler.
    Loggar bara faktiska ändringar - anropas med redan filtrerad lista.

    Committar inte själv: anropas antingen under autocommit (en sats = en
    transaktion) eller inuti ett "with conn.transaction()"-block som hör
    ihop med skrivningen av själva artikeln."""
    if not changes:
        return

    with conn.cursor(row_factory=tuple_row) as cur:
        cur.executemany(
            f"""
            INSERT INTO {_check_table(table)} (item_id, field_name, old_value, new_value)
            VALUES (%s, %s, %s, %s)
            """,
            [(item_id, field, old, new) for field, old, new in changes]
        )


def get_item_history(conn, item_id: int, table: str = "item_history"):
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            f"""
            SELECT
                id,
                field_name,
                old_value,
                new_value,
                -- Kolumnen är TIMESTAMP utan tidszon och fylls av servern med
                -- CURRENT_TIMESTAMP i serverns tidszon. Här tolkas värdet tillbaka
                -- till en tidszonsmedveten tid så att klienten kan visa lokal tid.
                -- Inget i tabellen ändras.
                created_at AT TIME ZONE current_setting('TimeZone') AS created_at
            FROM {_check_table(table)}
            WHERE item_id = %s
            ORDER BY created_at DESC, id DESC
            """,
            (item_id,)
        )
        return cur.fetchall()


def delete_history_entry(conn, history_id: int, table: str = "item_history"):
    with conn.cursor() as cur:
        cur.execute(f"DELETE FROM {_check_table(table)} WHERE id = %s", (history_id,))


# =============================================================================
# Beställning - leverantörskatalog, offerter och varukorg/beställningar
#
# Används av ui_bestallning.py. Tanken är samma som på SAMPA:s webbplats:
# sök upp artiklar i leverantörens sortiment, lägg dem i en varukorg och
# skicka iväg - här som en Excel-fil till leverantören.
#
#   lev_katalog     = leverantörens sortiment (en rad per artikel). Fylls på
#                     från leverantörens kataloger (PDF -> CSV) och från
#                     leverantörens svar på prisförfrågningar/beställningar.
#                     pris/pris_datum/lagerstatus är det SENASTE kända.
#   lev_offert      = historik över alla priser leverantören svarat med.
#   bestallning     = en varukorg ("Utkast") eller en skickad beställning /
#                     prisförfrågan. Varukorgen ligger i databasen så den
#                     finns kvar om fönstret stängs och delas av alla användare.
#   bestallning_rad = raderna i en beställning.
# =============================================================================

# Leverantörer som har en katalog i programmet: (kod, visningsnamn).
# Ny leverantör = lägg till en rad här.
KATALOG_LEVERANTORER = [
    ("MAURELLI", "Maurelli"),
    ("POLIPLAST", "Poliplast"),
    ("FIXPARTS", "Fixparts"),
    ("TNTP", "TNTP"),
]

# Leverantörskoder som bytt namn: gammal kod -> ny kod. Körs vid programstart
# (_ensure_bestallning_tables) så att katalog, prishistorik och beställningar
# följer med. GAM är märket; leverantören heter Maurelli.
KATALOG_LEVERANTORER_BYTT_NAMN = {
    "GAM": "MAURELLI",
}

BESTALLNING_STATUS_UTKAST = "Utkast"
BESTALLNING_STATUS_SKICKAD = "Skickad"
BESTALLNING_STATUS_MOTTAGEN = "Mottagen"

BESTALLNING_TYP_BESTALLNING = "Beställning"
BESTALLNING_TYP_PRISFORFRAGAN = "Prisförfrågan"

# Kolumnerna i lev_katalog som kan uppdateras vid import (utöver nyckeln
# leverantor + artikelnr). Ordningen används av katalog_upsert_many.
KATALOG_FALT = [
    "marke", "kategori", "beskrivning", "beskrivning_it", "oe_nummer", "wva",
    "applikation", "fordonsmarken", "egen_ref", "katalog", "sida",
    "pris", "valuta", "forpackning", "pris_datum", "lagerstatus", "anm",
    "kalla", "soktext",
]


def _ensure_bestallning_tables(conn):
    with conn.cursor() as cur:
        cur.execute("""
        CREATE TABLE IF NOT EXISTS lev_katalog (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            leverantor TEXT NOT NULL,
            artikelnr TEXT NOT NULL,
            marke TEXT,
            kategori TEXT,
            beskrivning TEXT,
            beskrivning_it TEXT,
            oe_nummer TEXT,
            wva TEXT,
            applikation TEXT,
            fordonsmarken TEXT,
            egen_ref TEXT,
            katalog TEXT,
            sida INTEGER,
            pris DOUBLE PRECISION,
            valuta TEXT,
            forpackning INTEGER,
            pris_datum DATE,
            lagerstatus TEXT,
            anm TEXT,
            kalla TEXT,
            soktext TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP,
            UNIQUE (leverantor, artikelnr)
        )
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_lev_katalog_leverantor
        ON lev_katalog(leverantor)
        """)

    # Första versionen hette kolumnen beskrivning_en (engelska som andraspråk).
    # Nu är engelskan huvudbeskrivning (beskrivning) och italienskan ligger i
    # beskrivning_it. Finns det gamla namnet kvar byts det - annars händer inget.
    _try_execute(conn, "ALTER TABLE lev_katalog RENAME COLUMN beskrivning_en TO beskrivning_it")

    with conn.cursor() as cur:

        cur.execute("""
        CREATE TABLE IF NOT EXISTS lev_offert (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            leverantor TEXT NOT NULL,
            artikelnr TEXT NOT NULL,
            pris DOUBLE PRECISION,
            valuta TEXT,
            pris_datum DATE,
            lagerstatus TEXT,
            anm TEXT,
            kalla_fil TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_lev_offert_artikel
        ON lev_offert(leverantor, artikelnr)
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS bestallning (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            leverantor TEXT NOT NULL,
            typ TEXT,
            status TEXT NOT NULL DEFAULT 'Utkast',
            fil TEXT,
            anm TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            skickad_at TIMESTAMP,
            mottagen_at TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_bestallning_leverantor_status
        ON bestallning(leverantor, status)
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS bestallning_rad (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            bestallning_id BIGINT NOT NULL REFERENCES bestallning(id) ON DELETE CASCADE,
            artikelnr TEXT NOT NULL,
            egen_ref TEXT,
            oe_nummer TEXT,
            fordonsmarke TEXT,
            beskrivning TEXT,
            antal INTEGER NOT NULL DEFAULT 1,
            pris DOUBLE PRECISION,
            valuta TEXT,
            anm TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """)

        cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_bestallning_rad_bestallning
        ON bestallning_rad(bestallning_id)
        """)

        # Leverantörer som bytt kod (t.ex. GAM -> MAURELLI): flytta raderna.
        # Ofarligt att köra varje gång - finns inga rader med den gamla koden
        # händer inget.
        for gammal, ny in KATALOG_LEVERANTORER_BYTT_NAMN.items():
            for tabell in ("lev_katalog", "lev_offert", "bestallning"):
                cur.execute(
                    f"UPDATE {tabell} SET leverantor = %s WHERE leverantor = %s",
                    (ny, gammal),
                )

        # Artikelnummer som Excel lagrat som tal får ett ".0" på slutet vid
        # import (t.ex. WABCO 9325108000.0). Rätta dem. Ofarligt att köra om.
        for tabell in ("lev_katalog", "lev_offert"):
            cur.execute(
                f"UPDATE {tabell} SET artikelnr = left(artikelnr, length(artikelnr) - 2) "
                f"WHERE artikelnr ~ '^[0-9]+\\.0$'"
            )


# ---------------------------------------------------------------- katalog

def katalog_load_all(conn, leverantor: str):
    """Hela sortimentet för en leverantör som en lista av dicts.
    Sökningen görs i minnet i fönstret (några tusen rader är inget problem),
    så detta anropas en gång när fönstret öppnas och efter varje import."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT id, leverantor, artikelnr, marke, kategori, beskrivning, beskrivning_it,
                   oe_nummer, wva, applikation, fordonsmarken, egen_ref, katalog, sida,
                   pris, valuta, forpackning, pris_datum, lagerstatus, anm, kalla, soktext,
                   created_at, updated_at
            FROM lev_katalog
            WHERE leverantor = %s
            ORDER BY artikelnr
            """,
            (leverantor,)
        )
        return cur.fetchall()


def katalog_count(conn, leverantor: str) -> int:
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute("SELECT COUNT(*) FROM lev_katalog WHERE leverantor = %s", (leverantor,))
        return int(cur.fetchone()[0])


def katalog_upsert_many(conn, leverantor: str, rows: list) -> dict:
    """Lägger till/uppdaterar artiklar i lev_katalog.

    rows: lista av dicts med nyckeln "artikelnr" plus valfria fält ur
    KATALOG_FALT. Tomma värden (None/"") skriver ALDRIG över ett befintligt
    värde - bara det som faktiskt finns i importen uppdateras. Ett nytt pris
    skriver över det gamla (det gamla finns kvar i lev_offert).

    Görs med en SELECT + executemany (få rundor till databasen), så även en
    hel katalog på några tusen rader går snabbt mot en databas på nätet.

    Returnerar {"nya": n, "uppdaterade": n}."""
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute("SELECT artikelnr, id, kalla, soktext FROM lev_katalog WHERE leverantor = %s", (leverantor,))
        existing = {r[0]: (r[1], r[2], r[3]) for r in cur.fetchall()}

    inserts, updates = [], []
    seen = set()
    for r in rows:
        artikelnr = (r.get("artikelnr") or "").strip()
        if not artikelnr or artikelnr in seen:
            continue
        seen.add(artikelnr)
        values = {f: _clean(r.get(f)) for f in KATALOG_FALT}
        values["sida"] = _to_int(values["sida"])
        values["forpackning"] = _to_int(values["forpackning"])
        values["pris"] = _to_float(values["pris"])
        values["pris_datum"] = _to_date(values["pris_datum"])

        if artikelnr not in existing:
            inserts.append([leverantor, artikelnr] + [values[f] for f in KATALOG_FALT])
            continue

        row_id, old_kalla, old_soktext = existing[artikelnr]
        # soktext: ny text läggs till så att gamla söktermer finns kvar
        if values["soktext"] and old_soktext and values["soktext"] not in old_soktext:
            values["soktext"] = old_soktext + "\n" + values["soktext"]
        elif not values["soktext"]:
            values["soktext"] = None
        # kalla: "katalog", "offert" eller båda ("katalog+offert")
        if values["kalla"]:
            parts = [p for p in (old_kalla or "").split("+") if p]
            for p in values["kalla"].split("+"):
                if p and p not in parts:
                    parts.append(p)
            values["kalla"] = "+".join(parts)
        updates.append([values[f] for f in KATALOG_FALT] + [row_id])

    cols = ["leverantor", "artikelnr"] + KATALOG_FALT
    insert_sql = f"INSERT INTO lev_katalog ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})"
    update_sql = (
        "UPDATE lev_katalog SET "
        + ", ".join(f"{f} = COALESCE(%s, {f})" for f in KATALOG_FALT)
        + ", updated_at = CURRENT_TIMESTAMP WHERE id = %s"
    )
    with conn.transaction():
        with conn.cursor() as cur:
            if inserts:
                cur.executemany(insert_sql, inserts)
            if updates:
                cur.executemany(update_sql, updates)
    return {"nya": len(inserts), "uppdaterade": len(updates)}


def offert_add_many(conn, leverantor: str, rows: list, kalla_fil: str = None):
    """Loggar priser från ett leverantörssvar i lev_offert (historik).
    rows: dicts med artikelnr, pris, valuta, pris_datum, lagerstatus, anm."""
    data = []
    for r in rows:
        artikelnr = (r.get("artikelnr") or "").strip()
        pris = _to_float(r.get("pris"))
        if not artikelnr or pris is None:
            continue
        data.append((leverantor, artikelnr, pris, _clean(r.get("valuta")), _to_date(r.get("pris_datum")),
                     _clean(r.get("lagerstatus")), _clean(r.get("anm")), kalla_fil))
    if not data:
        return 0
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO lev_offert (leverantor, artikelnr, pris, valuta, pris_datum, lagerstatus, anm, kalla_fil)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            data
        )
    return len(data)


def offert_history(conn, leverantor: str, artikelnr: str):
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT pris, valuta, pris_datum, lagerstatus, anm, kalla_fil, created_at
            FROM lev_offert
            WHERE leverantor = %s AND artikelnr = %s
            ORDER BY pris_datum DESC NULLS LAST, id DESC
            """,
            (leverantor, artikelnr)
        )
        return cur.fetchall()


# ---------------------------------------------------------------- varukorg / beställning

def bestallning_get_draft(conn, leverantor: str) -> int:
    """Id för varukorgen (status Utkast) för leverantören. Skapas om den saknas."""
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute(
            "SELECT id FROM bestallning WHERE leverantor = %s AND status = %s ORDER BY id LIMIT 1",
            (leverantor, BESTALLNING_STATUS_UTKAST)
        )
        row = cur.fetchone()
        if row:
            return int(row[0])
        cur.execute(
            "INSERT INTO bestallning (leverantor, status) VALUES (%s, %s) RETURNING id",
            (leverantor, BESTALLNING_STATUS_UTKAST)
        )
        return int(cur.fetchone()[0])


def bestallning_rader(conn, bestallning_id: int):
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT id, bestallning_id, artikelnr, egen_ref, oe_nummer, fordonsmarke, beskrivning,
                   antal, pris, valuta, anm, created_at
            FROM bestallning_rad
            WHERE bestallning_id = %s
            ORDER BY id
            """,
            (bestallning_id,)
        )
        return cur.fetchall()


def bestallning_add_rad(conn, bestallning_id: int, rad: dict, antal: int = 1) -> int:
    """Lägger en artikel i varukorgen. Finns artikelnumret redan på en rad
    ökas antalet istället för att en ny rad skapas. Returnerar rad-id."""
    antal = max(1, int(antal or 1))
    artikelnr = (rad.get("artikelnr") or "").strip()
    with conn.transaction():
        with conn.cursor(row_factory=tuple_row) as cur:
            cur.execute(
                "SELECT id, antal FROM bestallning_rad WHERE bestallning_id = %s AND artikelnr = %s ORDER BY id LIMIT 1",
                (bestallning_id, artikelnr)
            )
            row = cur.fetchone()
            if row:
                cur.execute("UPDATE bestallning_rad SET antal = %s WHERE id = %s", (int(row[1]) + antal, row[0]))
                return int(row[0])
            cur.execute(
                """
                INSERT INTO bestallning_rad
                    (bestallning_id, artikelnr, egen_ref, oe_nummer, fordonsmarke, beskrivning, antal, pris, valuta, anm)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (bestallning_id, artikelnr, _clean(rad.get("egen_ref")), _clean(rad.get("oe_nummer")),
                 _clean(rad.get("fordonsmarke") or rad.get("fordonsmarken")), _clean(rad.get("beskrivning")),
                 antal, _to_float(rad.get("pris")), _clean(rad.get("valuta")), _clean(rad.get("anm")))
            )
            return int(cur.fetchone()[0])


def bestallning_set_antal(conn, rad_id: int, antal: int):
    antal = int(antal)
    with conn.cursor() as cur:
        if antal <= 0:
            cur.execute("DELETE FROM bestallning_rad WHERE id = %s", (rad_id,))
        else:
            cur.execute("UPDATE bestallning_rad SET antal = %s WHERE id = %s", (antal, rad_id))


def bestallning_set_rad_falt(conn, rad_id: int, falt: str, varde):
    if falt not in ("egen_ref", "oe_nummer", "fordonsmarke", "beskrivning", "anm", "pris", "valuta"):
        raise ValueError(f"Okänt fält: {falt}")
    if falt == "pris":
        varde = _to_float(varde)
    else:
        varde = _clean(varde)
    with conn.cursor() as cur:
        cur.execute(f"UPDATE bestallning_rad SET {falt} = %s WHERE id = %s", (varde, rad_id))


def bestallning_delete_rad(conn, rad_id: int):
    with conn.cursor() as cur:
        cur.execute("DELETE FROM bestallning_rad WHERE id = %s", (rad_id,))


def bestallning_clear(conn, bestallning_id: int):
    with conn.cursor() as cur:
        cur.execute("DELETE FROM bestallning_rad WHERE bestallning_id = %s", (bestallning_id,))


def bestallning_mark_sent(conn, bestallning_id: int, typ: str, fil: str = None, anm: str = None):
    """Varukorgen blir en skickad beställning/prisförfrågan. Nästa gång
    något läggs i varukorgen skapas ett nytt utkast (bestallning_get_draft)."""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE bestallning
            SET status = %s, typ = %s, fil = %s, anm = COALESCE(%s, anm), skickad_at = CURRENT_TIMESTAMP
            WHERE id = %s
            """,
            (BESTALLNING_STATUS_SKICKAD, typ, fil, anm, bestallning_id)
        )


def bestallning_mark_received(conn, bestallning_id: int):
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE bestallning SET status = %s, mottagen_at = CURRENT_TIMESTAMP WHERE id = %s",
            (BESTALLNING_STATUS_MOTTAGEN, bestallning_id)
        )


def bestallning_list(conn, leverantor: str):
    """Skickade/mottagna beställningar (inte varukorgen), senaste först."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT b.id, b.leverantor, b.typ, b.status, b.fil, b.anm,
                   b.created_at, b.skickad_at, b.mottagen_at,
                   COUNT(r.id) AS antal_rader,
                   COALESCE(SUM(r.antal), 0) AS antal_st,
                   COALESCE(SUM(r.antal * r.pris), 0) AS summa
            FROM bestallning b
            LEFT JOIN bestallning_rad r ON r.bestallning_id = b.id
            WHERE b.leverantor = %s AND b.status <> %s
            GROUP BY b.id
            ORDER BY b.skickad_at DESC NULLS LAST, b.id DESC
            """,
            (leverantor, BESTALLNING_STATUS_UTKAST)
        )
        return cur.fetchall()


def bestallning_create_sent(conn, leverantor: str, typ: str, rader: list, skickad_at=None,
                            fil: str = None, anm: str = None) -> int:
    """Registrerar en redan skickad beställning i efterhand (t.ex. en som
    gjordes för hand innan modulen fanns). rader: dicts som till bestallning_add_rad."""
    with conn.transaction():
        with conn.cursor(row_factory=tuple_row) as cur:
            cur.execute(
                """
                INSERT INTO bestallning (leverantor, typ, status, fil, anm, skickad_at)
                VALUES (%s, %s, %s, %s, %s, COALESCE(%s, CURRENT_TIMESTAMP))
                RETURNING id
                """,
                (leverantor, typ, BESTALLNING_STATUS_SKICKAD, fil, anm, skickad_at)
            )
            bid = int(cur.fetchone()[0])
            for r in rader:
                cur.execute(
                    """
                    INSERT INTO bestallning_rad
                        (bestallning_id, artikelnr, egen_ref, oe_nummer, fordonsmarke, beskrivning, antal, pris, valuta, anm)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (bid, (r.get("artikelnr") or "").strip(), _clean(r.get("egen_ref")), _clean(r.get("oe_nummer")),
                     _clean(r.get("fordonsmarke") or r.get("fordonsmarken")), _clean(r.get("beskrivning")),
                     max(1, _to_int(r.get("antal")) or 1), _to_float(r.get("pris")), _clean(r.get("valuta")),
                     _clean(r.get("anm")))
                )
    return bid


# ---------------------------------------------------------------- små hjälpare

def _clean(value):
    """None för tomt, annars strippad text (datum/tal lämnas som de är)."""
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        return value if value else None
    return value


def _to_int(value):
    if value is None or value == "":
        return None
    try:
        return int(float(str(value).replace(",", ".")))
    except (TypeError, ValueError):
        return None


def _to_date(value):
    """date-objekt av 'ÅÅÅÅ-MM-DD'-text, datetime eller date. None om det inte går."""
    from datetime import date, datetime
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value).strip()[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _to_float(value):
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", ".").replace(" ", ""))
    except (TypeError, ValueError):
        return None

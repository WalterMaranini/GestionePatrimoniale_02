import streamlit as st
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
import pandas as pd
import altair as alt
import re
import calendar
import html

DB_NAME = "portafoglio.db"

# Le 50 valute principali (ISO 4217): prima le più usate, poi per area
VALUTE = [
    # Principali
    "EUR", "USD", "GBP", "CHF", "JPY",
    # Emergenti più diffuse nelle obbligazioni
    "TRY", "BRL", "ZAR", "MXN",
    # Europa
    "SEK", "NOK", "DKK", "ISK", "PLN", "CZK", "HUF", "RON", "BGN", "RSD",
    "RUB", "UAH",
    # Americhe e Oceania
    "CAD", "AUD", "NZD", "ARS", "CLP", "COP", "PEN", "UYU",
    # Asia
    "CNY", "HKD", "SGD", "INR", "IDR", "MYR", "THB", "PHP", "KRW", "TWD",
    "VND", "PKR",
    # Medio Oriente e Africa
    "ILS", "SAR", "AED", "QAR", "KWD", "EGP", "NGN", "KES", "MAD"
]

OPERAZIONI = ["Acquisto", "Cedola/Dividendo", "Vendita", "Rimborso a scadenza"]

# Rimborso del nominale di un'obbligazione giunta a scadenza: nei
# calcoli è una vendita (di norma al 100% del nominale), ma resta
# distinto nel registro e vale solo per i titoli quotati in %.
RIMBORSO = "Rimborso a scadenza"

# Operazioni che riducono la quantità in portafoglio
OPERAZIONI_USCITA = ("Vendita", RIMBORSO)

# Tipo di quotazione del titolo: le obbligazioni sono quotate in
# percentuale del valore nominale, azioni/ETF/fondi a prezzo unitario.
TIPI_PREZZO = {
    False: "Unitario (azioni, ETF, fondi)",
    True: "Percentuale del nominale (obbligazioni)"
}

# Aliquota sui redditi di capitale e sui capital gain: 26% ordinaria,
# 12,5% per titoli di Stato italiani ed emittenti "white list".
TASSAZIONE_DEFAULT = 26.0

# Frequenza di pagamento delle cedole (numero di cedole all'anno);
# 0 = zero coupon, senza cedole
FREQUENZE_CEDOLA = {
    None: "—",
    0: "Zero coupon",
    1: "Annuale",
    2: "Semestrale",
    4: "Trimestrale",
    12: "Mensile"
}

COLONNE_TX = (
    "isin",
    "data",
    "operazione",
    "quantita",
    "prezzo_valuta",
    "cambio",
    "importo_euro",
    "commissioni_eur",
    "rateo_eur",
    "cedola_eur",
    "ritenuta_eur",
    "totale_valore_eur"
)

FORMATO_TRANSAZIONI = {
    "Quantità": "{:,.2f}",
    "Prezzo Valuta": "{:,.5f}",
    "Cambio": "{:,.4f}",
    "Importo (EUR)": "{:,.2f} €",
    "Commissioni (EUR)": "{:,.2f} €",
    "Rateo (EUR)": "{:,.2f} €",
    "Cedola (EUR)": "{:,.2f} €",
    "Ritenuta (EUR)": "{:,.2f} €",
    "Totale Valore (EUR)": "{:,.2f} €",
}


# ============================================================
# CONFIGURAZIONE
# ============================================================

st.set_page_config(
    page_title="Gestione Portafoglio Titoli",
    page_icon="💼",
    layout="wide"
)

COLONNA_EURO = st.column_config.NumberColumn(format="%.2f €")
COLONNA_EURO_INTERI = st.column_config.NumberColumn(format="%.0f €")
COLONNA_PCT = st.column_config.NumberColumn(format="%.2f %%")

COLONNE_TITOLI = {
    "isin": st.column_config.TextColumn("ISIN"),
    "nome_asset": st.column_config.TextColumn("Strumento"),
    "valuta": st.column_config.TextColumn("Valuta"),
    "prezzo_percentuale": st.column_config.CheckboxColumn("Prezzo in %"),
    "tassazione_pct": st.column_config.NumberColumn(
        "Tassazione %",
        format="%.2f %%"
    ),
    "data_scadenza": st.column_config.DateColumn(
        "Scadenza",
        format="DD/MM/YYYY"
    ),
    "cedola_pct": st.column_config.NumberColumn(
        "Cedola annua %",
        format="%.3f %%"
    ),
    "frequenza_cedola": st.column_config.SelectboxColumn(
        "Frequenza",
        options=[k for k in FREQUENZE_CEDOLA if k is not None]
    ),
    "cedole_step": st.column_config.TextColumn("Cedola variabile"),
    "indicizzato": st.column_config.CheckboxColumn(
        "BTP Italia",
        help="Indicizzato all'inflazione italiana: i flussi previsti "
             "usano l'ipotesi di inflazione della pagina Parametri."
    ),
    "rimborsata": st.column_config.CheckboxColumn(
        "Rimborsata",
        help="Obbligazione rimborsata a scadenza (impostato "
             "automaticamente dal movimento \"Rimborso a scadenza\")."
    )
}


# ============================================================
# DATABASE
# ============================================================

@contextmanager
def get_connection():
    """
    Connessione con commit automatico (rollback in caso di errore)
    e chiusura garantita all'uscita dal blocco with.
    """
    conn = sqlite3.connect(DB_NAME)
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def inizializza_db():
    with get_connection() as conn:
        cursor = conn.cursor()

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS titoli (
                isin TEXT PRIMARY KEY,
                nome_asset TEXT NOT NULL,
                valuta TEXT NOT NULL,
                prezzo_percentuale INTEGER NOT NULL DEFAULT 0,
                tassazione_pct REAL NOT NULL DEFAULT {TASSAZIONE_DEFAULT},
                data_scadenza TEXT,
                cedola_pct REAL,
                frequenza_cedola INTEGER,
                cedole_step TEXT,
                rimborsata INTEGER NOT NULL DEFAULT 0,
                indicizzato INTEGER NOT NULL DEFAULT 0
            )
        """.format(TASSAZIONE_DEFAULT=TASSAZIONE_DEFAULT))

        # Migrazione dei database creati prima dell'introduzione
        # delle colonne aggiunte in seguito.
        colonne_titoli = [
            riga[1]
            for riga in cursor.execute("PRAGMA table_info(titoli)")
        ]

        colonne_aggiunte = {
            "prezzo_percentuale": "INTEGER NOT NULL DEFAULT 0",
            "tassazione_pct": f"REAL NOT NULL DEFAULT {TASSAZIONE_DEFAULT}",
            "data_scadenza": "TEXT",
            "cedola_pct": "REAL",
            "frequenza_cedola": "INTEGER",
            "cedole_step": "TEXT",
            "rimborsata": "INTEGER NOT NULL DEFAULT 0",
            "indicizzato": "INTEGER NOT NULL DEFAULT 0"
        }

        for colonna, definizione in colonne_aggiunte.items():
            if colonna not in colonne_titoli:
                cursor.execute(
                    f"ALTER TABLE titoli ADD COLUMN {colonna} {definizione}"
                )

        # Colonne non più usate: il ticker Yahoo Finance si ricava
        # sempre dall'ISIN
        for colonna in ("ticker",):
            if colonna in colonne_titoli:
                cursor.execute(f"ALTER TABLE titoli DROP COLUMN {colonna}")

        cursor.execute(
            SQL_CREA_TRANSAZIONI.format(nome="IF NOT EXISTS transazioni")
        )

        # Impostazioni generali (es. ipotesi di inflazione)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS impostazioni (
                chiave TEXT PRIMARY KEY,
                valore TEXT NOT NULL
            )
        """)

    migra_fk_transazioni()

    with get_connection() as conn:
        aggiorna_flag_rimborsate(conn)


def aggiorna_flag_rimborsate(conn):
    """
    Flag "rimborsata" in anagrafica: obbligazione con un rimborso a
    scadenza registrato e nessun nominale rimasto in portafoglio.
    Ricalcolato dopo ogni inserimento, modifica o eliminazione di
    un movimento.
    """
    segnaposto = ", ".join("?" * len(OPERAZIONI_USCITA))
    conn.execute(
        f"""
        UPDATE titoli
        SET rimborsata = CASE
            WHEN EXISTS (
                SELECT 1 FROM transazioni x
                WHERE x.isin = titoli.isin AND x.operazione = ?
            )
            AND COALESCE((
                SELECT SUM(CASE
                    WHEN x.operazione = 'Acquisto' THEN x.quantita
                    WHEN x.operazione IN ({segnaposto}) THEN -x.quantita
                    ELSE 0
                END)
                FROM transazioni x
                WHERE x.isin = titoli.isin
            ), 0) < 1e-6
            THEN 1 ELSE 0
        END
        """,
        (RIMBORSO, *OPERAZIONI_USCITA)
    )


# Ipotesi di inflazione annua (%) per i titoli indicizzati
# all'inflazione italiana (BTP Italia), modificabile dalla barra
# Parametri e salvata nella tabella impostazioni
INFLAZIONE_DEFAULT = 2.0


def leggi_impostazione(chiave, default):
    with get_connection() as conn:
        riga = conn.execute(
            "SELECT valore FROM impostazioni WHERE chiave = ?", (chiave,)
        ).fetchone()
    return riga[0] if riga else default


def salva_impostazione(chiave, valore):
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO impostazioni (chiave, valore) VALUES (?, ?)
            ON CONFLICT (chiave) DO UPDATE SET valore = excluded.valore
            """,
            (chiave, str(valore))
        )


def inflazione_attesa_pct():
    return float(leggi_impostazione("inflazione_attesa_pct", INFLAZIONE_DEFAULT))


SQL_CREA_TRANSAZIONI = """
    CREATE TABLE {nome} (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        isin TEXT NOT NULL,
        data TEXT NOT NULL,
        operazione TEXT NOT NULL,
        quantita REAL NOT NULL,
        prezzo_valuta REAL NOT NULL,
        cambio REAL NOT NULL,
        importo_euro REAL NOT NULL,
        commissioni_eur REAL NOT NULL,
        rateo_eur REAL NOT NULL,
        cedola_eur REAL NOT NULL,
        ritenuta_eur REAL NOT NULL,
        totale_valore_eur REAL NOT NULL,
        FOREIGN KEY (isin)
            REFERENCES titoli (isin)
            ON UPDATE CASCADE
            ON DELETE RESTRICT
    )
"""


def migra_fk_transazioni():
    """
    I database creati da versioni precedenti hanno la chiave esterna
    su transazioni senza ON UPDATE CASCADE: in quel caso non si può
    cambiare l'ISIN di un titolo con movimenti. SQLite non permette
    di modificare una chiave esterna, quindi la tabella viene
    ricostruita copiando i dati.
    """
    conn = sqlite3.connect(DB_NAME, isolation_level=None)

    try:
        # colonne di foreign_key_list: id, seq, table, from, to,
        # on_update, on_delete, match
        fk = conn.execute(
            "PRAGMA foreign_key_list(transazioni)"
        ).fetchall()

        if fk and fk[0][5] == "CASCADE":
            return

        # Va disattivato fuori dalla transazione
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("BEGIN")

        try:
            seq = conn.execute(
                "SELECT seq FROM sqlite_sequence WHERE name = 'transazioni'"
            ).fetchone()

            conn.execute(
                SQL_CREA_TRANSAZIONI.format(nome="transazioni_nuova")
            )
            conn.execute(
                f"""
                INSERT INTO transazioni_nuova (id, {", ".join(COLONNE_TX)})
                SELECT id, {", ".join(COLONNE_TX)} FROM transazioni
                """
            )
            conn.execute("DROP TABLE transazioni")
            conn.execute(
                "ALTER TABLE transazioni_nuova RENAME TO transazioni"
            )

            # Mantiene il contatore degli ID, per non riusare
            # gli ID di movimenti già eliminati.
            if seq is not None:
                conn.execute(
                    """
                    UPDATE sqlite_sequence
                    SET seq = MAX(seq, ?)
                    WHERE name = 'transazioni'
                    """,
                    (seq[0],)
                )

            if conn.execute("PRAGMA foreign_key_check").fetchall():
                raise sqlite3.IntegrityError(
                    "Movimenti collegati a titoli inesistenti."
                )

            conn.execute("COMMIT")

        except Exception:
            conn.execute("ROLLBACK")
            raise

    finally:
        conn.close()


inizializza_db()


# ============================================================
# FUNZIONI UTILI
# ============================================================

def valida_isin(isin):
    """
    Controllo base dell'ISIN:
    - 12 caratteri
    - lettere/numeri

    NB: questo NON verifica la cifra di controllo (checksum)
    prevista dallo standard ISO 6166. Controlla solo il formato.
    """
    isin = isin.strip().upper()
    return bool(re.fullmatch(r"[A-Z0-9]{12}", isin))


def valida_data(data_str):
    """
    Converte una data italiana gg/mm/aaaa
    nella rappresentazione SQL yyyy-mm-dd.
    """
    data_str = data_str.strip()

    if not re.fullmatch(r"\d{2}/\d{2}/\d{4}", data_str):
        raise ValueError(
            "La data deve essere nel formato gg/mm/aaaa."
        )

    try:
        data = datetime.strptime(data_str, "%d/%m/%Y")
    except ValueError:
        raise ValueError(
            "La data inserita non è valida."
        )

    return data.strftime("%Y-%m-%d")


def data_sql_to_it(data_sql):
    """
    Converte yyyy-mm-dd -> dd/mm/yyyy
    """
    return datetime.strptime(
        data_sql, "%Y-%m-%d"
    ).strftime("%d/%m/%Y")


def etichetta_titolo(row):
    return f"{row['isin']} - {row['nome_asset']} ({row['valuta']})"


def notifica(messaggio):
    """
    Memorizza un messaggio da mostrare dopo st.rerun():
    un st.success() seguito subito da st.rerun() non
    verrebbe mai visualizzato. Il messaggio è un toast, che non
    sposta la pagina: un riquadro in cima, sparendo al rerun
    successivo, farebbe scorrere i pulsanti sotto il mouse e
    perdere il clic.
    """
    st.session_state["_notifica"] = messaggio


def ottieni_titoli():
    with get_connection() as conn:
        df = pd.read_sql_query(
            """
            SELECT isin, nome_asset, valuta, prezzo_percentuale,
                   tassazione_pct, data_scadenza, cedola_pct,
                   frequenza_cedola, cedole_step, indicizzato, rimborsata
            FROM titoli
            ORDER BY nome_asset ASC
            """,
            conn
        )

    df["prezzo_percentuale"] = df["prezzo_percentuale"].astype(bool)
    df["rimborsata"] = df["rimborsata"].astype(bool)
    df["indicizzato"] = df["indicizzato"].astype(bool)
    df["cedole_step"] = df["cedole_step"].fillna("")

    # Date come datetime.date e valori mancanti come None,
    # così i widget dei form li ricevono direttamente.
    df["data_scadenza"] = [
        datetime.strptime(d, "%Y-%m-%d").date() if pd.notna(d) else None
        for d in df["data_scadenza"]
    ]
    df["cedola_pct"] = df["cedola_pct"].astype(object).where(
        df["cedola_pct"].notna(), None
    )
    # dtype object: con valori mancanti pandas userebbe float/NaN
    df["frequenza_cedola"] = pd.Series(
        [int(f) if pd.notna(f) else None for f in df["frequenza_cedola"]],
        index=df.index,
        dtype=object
    )
    return df


def ottieni_transazioni():
    with get_connection() as conn:
        query = """
            SELECT
                t.id AS ID,
                t.data AS Data,
                t.isin AS ISIN,
                am.nome_asset AS Asset,
                am.valuta AS Valuta,
                t.operazione AS Operazione,
                t.quantita AS Quantità,
                t.prezzo_valuta AS "Prezzo Valuta",
                t.cambio AS Cambio,
                t.importo_euro AS "Importo (EUR)",
                t.commissioni_eur AS "Commissioni (EUR)",
                t.rateo_eur AS "Rateo (EUR)",
                t.cedola_eur AS "Cedola (EUR)",
                t.ritenuta_eur AS "Ritenuta (EUR)",
                t.totale_valore_eur AS "Totale Valore (EUR)"
            FROM transazioni t
            JOIN titoli am
                ON t.isin = am.isin
            ORDER BY t.data DESC, t.id DESC
        """

        return pd.read_sql_query(query, conn)


def calcola_valori_finanziari(
    operazione,
    quantita,
    prezzo,
    cambio,
    commissioni,
    rateo,
    cedola,
    ritenuta,
    prezzo_percentuale=False
):
    """
    Valida i dati e calcola:
    - importo dell'operazione in EUR
    - totale economico della transazione

    Convenzioni adottate:

    ACQUISTO:
        importo + commissioni + rateo + ritenuta

    VENDITA E RIMBORSO A SCADENZA:
        importo - commissioni + rateo + ritenuta

    CEDOLA/DIVIDENDO:
        cedola + ritenuta

    La ritenuta deve essere inserita con segno negativo.

    Con prezzo_percentuale=True (obbligazioni) la quantità è il
    valore nominale e il prezzo è in percentuale del nominale:
    importo = nominale * prezzo / 100 / cambio.
    """

    quantita = float(quantita)
    prezzo = float(prezzo)
    cambio = float(cambio)
    commissioni = float(commissioni)
    rateo = float(rateo)
    cedola = float(cedola)
    ritenuta = float(ritenuta)

    if operazione not in OPERAZIONI:
        raise ValueError(
            "Tipo di operazione non riconosciuto."
        )

    if commissioni < 0:
        raise ValueError(
            "Le commissioni non possono essere negative."
        )

    if cedola < 0:
        raise ValueError(
            "La cedola/dividendo non può essere negativa."
        )

    if ritenuta > 0:
        raise ValueError(
            "La ritenuta va inserita con segno negativo "
            "(es. -26.00)."
        )

    if operazione == "Cedola/Dividendo":

        if cedola <= 0:
            raise ValueError(
                "Per una cedola/dividendo l'importo lordo "
                "deve essere maggiore di zero."
            )

        importo_euro = 0.0
        totale_valore_eur = cedola + ritenuta

    else:

        if quantita <= 0:
            raise ValueError(
                "La quantità deve essere maggiore di zero."
            )

        if prezzo <= 0:
            raise ValueError(
                "Il prezzo deve essere maggiore di zero."
            )

        if cambio <= 0:
            raise ValueError(
                "Il tasso di cambio deve essere maggiore di zero."
            )

        importo_euro = (
            quantita * prezzo
        ) / cambio

        if prezzo_percentuale:
            importo_euro /= 100

        if operazione == "Acquisto":
            totale_valore_eur = (
                importo_euro
                + commissioni
                + rateo
                + ritenuta
            )

        else:
            totale_valore_eur = (
                importo_euro
                - commissioni
                + rateo
                + ritenuta
            )

    return (
        round(importo_euro, 2),
        round(totale_valore_eur, 2)
    )


# ============================================================
# TITOLI
# ============================================================

def tassazione_valida(tassazione_pct):
    return 0 <= float(tassazione_pct) <= 100


def errore_dati_obbligazione(cedola_pct, frequenza_cedola):
    """Messaggio di errore sui dati della cedola, None se validi."""
    if cedola_pct is not None and not 0 <= float(cedola_pct) <= 100:
        return "La cedola annua deve essere compresa tra 0 e 100%."

    if frequenza_cedola not in FREQUENZE_CEDOLA:
        return "Frequenza della cedola non valida."

    if frequenza_cedola == 0 and cedola_pct:
        return "Uno zero coupon non ha cedola: lascia la cedola a 0."

    return None


def leggi_cedole_step(testo):
    """
    Piano di una cedola variabile (step-up/step-down) dal testo
    "1-3: 3,75; 4: 4; 5: 4,75" (anni di vita del titolo: cedola
    annua %). Restituisce la lista di (anno_da, anno_a, cedola_pct),
    vuota se il testo è vuoto. Gli intervalli devono partire
    dall'anno 1 ed essere consecutivi.
    """
    piano = []

    for parte in re.split(r"[;\n]", testo or ""):
        parte = parte.strip()

        if not parte:
            continue

        trovato = re.fullmatch(
            r"(\d+)\s*(?:-\s*(\d+))?\s*[:=]\s*(\d+(?:[.,]\d+)?)\s*%?",
            parte
        )

        if not trovato:
            raise ValueError(
                f"Cedola variabile: \"{parte}\" non è nel formato "
                "anni: cedola (es. 1-3: 3,75; 4: 4; 5: 4,75)."
            )

        anno_da = int(trovato.group(1))
        anno_a = int(trovato.group(2) or anno_da)
        cedola = float(trovato.group(3).replace(",", "."))
        atteso = piano[-1][1] + 1 if piano else 1

        if anno_da != atteso or anno_a < anno_da:
            raise ValueError(
                "Cedola variabile: gli anni devono partire da 1 ed "
                f"essere consecutivi (atteso l'anno {atteso} in \"{parte}\")."
            )

        if not 0 <= cedola <= 100:
            raise ValueError(
                "Cedola variabile: ogni cedola deve essere compresa "
                "tra 0 e 100%."
            )

        piano.append((anno_da, anno_a, cedola))

    return piano


def formatta_cedole_step(piano):
    """Testo normalizzato del piano: "1-3: 3.75; 4: 4; 5: 4.75"."""
    return "; ".join(
        f"{da}-{a}: {cedola:g}" if a > da else f"{da}: {cedola:g}"
        for da, a, cedola in piano
    )


def normalizza_dati_cedola(
    data_scadenza,
    cedola_pct,
    frequenza_cedola,
    cedole_step
):
    """
    Valida i dati della cedola e restituisce (cedola_pct,
    cedole_step) da salvare; solleva ValueError se non validi.
    Con una cedola variabile la cedola annua salvata è quella del
    primo anno.
    """
    errore = errore_dati_obbligazione(cedola_pct, frequenza_cedola)

    if errore:
        raise ValueError(errore)

    piano = leggi_cedole_step(cedole_step)

    if piano:

        if frequenza_cedola == 0:
            raise ValueError("Uno zero coupon non può avere una cedola variabile.")

        if data_scadenza is None:
            raise ValueError(
                "La cedola variabile richiede la data di scadenza: gli "
                "anni si contano a ritroso dalla scadenza."
            )

        return piano[0][2], formatta_cedole_step(piano)

    if frequenza_cedola == 0:
        cedola_pct = 0.0

    return cedola_pct, None


def errore_indicizzazione(indicizzato, prezzo_percentuale, frequenza_cedola):
    """Messaggio d'errore se il flag BTP Italia non è applicabile."""
    if indicizzato and (not prezzo_percentuale or not frequenza_cedola):
        return (
            "L'indicizzazione all'inflazione vale solo per obbligazioni "
            "con cedola periodica (quotate in % e con frequenza della "
            "cedola)."
        )
    return None


def data_iso(data):
    return data.isoformat() if data else None


def inserisci_titolo(
    isin,
    nome_asset,
    valuta,
    prezzo_percentuale,
    tassazione_pct,
    data_scadenza=None,
    cedola_pct=None,
    frequenza_cedola=None,
    cedole_step="",
    indicizzato=False
):

    isin = isin.strip().upper()
    nome_asset = nome_asset.strip()

    if not valida_isin(isin):
        return (
            False,
            "L'ISIN deve contenere esattamente 12 caratteri "
            "alfanumerici."
        )

    if not nome_asset:
        return False, "Il nome dello strumento è obbligatorio."

    if not tassazione_valida(tassazione_pct):
        return False, "La tassazione deve essere compresa tra 0 e 100%."

    try:
        cedola_pct, cedole_step = normalizza_dati_cedola(
            data_scadenza, cedola_pct, frequenza_cedola, cedole_step
        )
    except ValueError as e:
        return False, str(e)

    errore = errore_indicizzazione(
        indicizzato, prezzo_percentuale, frequenza_cedola
    )
    if errore:
        return False, errore

    try:
        with get_connection() as conn:
            conn.execute(
                """
                INSERT INTO titoli (
                    isin,
                    nome_asset,
                    valuta,
                    prezzo_percentuale,
                    tassazione_pct,
                    data_scadenza,
                    cedola_pct,
                    frequenza_cedola,
                    cedole_step,
                    indicizzato
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    isin,
                    nome_asset,
                    valuta,
                    int(prezzo_percentuale),
                    float(tassazione_pct),
                    data_iso(data_scadenza),
                    cedola_pct,
                    frequenza_cedola,
                    cedole_step,
                    int(bool(indicizzato))
                )
            )

        return True, "Titolo registrato con successo!"

    except sqlite3.IntegrityError:
        return (
            False,
            "Errore: questo codice ISIN è già presente."
        )


# ============================================================
# GESTIONE ANAGRAFICA TITOLI
# ============================================================

def ricalcola_transazioni_titolo(conn, isin, prezzo_percentuale):
    """
    Ricalcola importo e totale di tutti i movimenti di un titolo
    (usato quando cambia il tipo di quotazione).
    Restituisce il numero di movimenti ricalcolati.
    """
    righe = conn.execute(
        """
        SELECT
            id,
            operazione,
            quantita,
            prezzo_valuta,
            cambio,
            commissioni_eur,
            rateo_eur,
            cedola_eur,
            ritenuta_eur
        FROM transazioni
        WHERE isin = ?
        """,
        (isin,)
    ).fetchall()

    for id_tx, *valori in righe:

        importo_euro, totale_valore_eur = calcola_valori_finanziari(
            *valori,
            prezzo_percentuale=prezzo_percentuale
        )

        conn.execute(
            """
            UPDATE transazioni
            SET importo_euro = ?, totale_valore_eur = ?
            WHERE id = ?
            """,
            (importo_euro, totale_valore_eur, id_tx)
        )

    return len(righe)


def aggiorna_titolo(
    isin_originale,
    nuovo_isin,
    nome_asset,
    valuta,
    prezzo_percentuale,
    tassazione_pct,
    data_scadenza=None,
    cedola_pct=None,
    frequenza_cedola=None,
    cedole_step="",
    indicizzato=False
):
    """
    Modifica un titolo esistente. Se cambia il tipo di quotazione,
    ricalcola i movimenti già registrati.
    """
    isin_originale = isin_originale.strip().upper()
    nuovo_isin = nuovo_isin.strip().upper()
    nome_asset = nome_asset.strip()

    # L'ISIN si valida solo se viene cambiato: così restano
    # modificabili anche titoli censiti prima della validazione.
    if nuovo_isin != isin_originale and not valida_isin(nuovo_isin):
        return False, "Il nuovo ISIN deve contenere esattamente 12 caratteri alfanumerici."

    if not nome_asset:
        return False, "Il nome dello strumento è obbligatorio."

    if not tassazione_valida(tassazione_pct):
        return False, "La tassazione deve essere compresa tra 0 e 100%."

    try:
        cedola_pct, cedole_step = normalizza_dati_cedola(
            data_scadenza, cedola_pct, frequenza_cedola, cedole_step
        )
    except ValueError as e:
        return False, str(e)

    errore = errore_indicizzazione(
        indicizzato, prezzo_percentuale, frequenza_cedola
    )
    if errore:
        return False, errore

    try:
        with get_connection() as conn:
            attuale = conn.execute(
                "SELECT prezzo_percentuale FROM titoli WHERE isin = ?",
                (isin_originale,)
            ).fetchone()

            if attuale is None:
                return False, "Titolo non trovato."

            if nuovo_isin != isin_originale and conn.execute(
                "SELECT 1 FROM titoli WHERE isin = ?",
                (nuovo_isin,)
            ).fetchone():
                return False, "Errore: il nuovo ISIN è già presente in anagrafica."

            conn.execute(
                """
                UPDATE titoli
                SET isin = ?, nome_asset = ?, valuta = ?,
                    prezzo_percentuale = ?, tassazione_pct = ?,
                    data_scadenza = ?, cedola_pct = ?,
                    frequenza_cedola = ?, cedole_step = ?,
                    indicizzato = ?
                WHERE isin = ?
                """,
                (
                    nuovo_isin,
                    nome_asset,
                    valuta,
                    int(prezzo_percentuale),
                    float(tassazione_pct),
                    data_iso(data_scadenza),
                    cedola_pct,
                    frequenza_cedola,
                    cedole_step,
                    int(bool(indicizzato)),
                    isin_originale
                )
            )

            messaggio = "Titolo modificato con successo."

            if bool(attuale[0]) != bool(prezzo_percentuale):
                ricalcolati = ricalcola_transazioni_titolo(
                    conn, nuovo_isin, prezzo_percentuale
                )

                if ricalcolati:
                    messaggio += f" Ricalcolati {ricalcolati} movimento/i."

        return True, messaggio

    except sqlite3.Error as e:
        return False, f"Errore database: {e}"

    except ValueError as e:
        return False, f"Impossibile ricalcolare i movimenti: {e}"


def elimina_titolo(isin):
    """Elimina un titolo solo se non esistono movimenti collegati."""
    isin = isin.strip().upper()

    try:
        with get_connection() as conn:
            movimenti = conn.execute(
                """
                SELECT COUNT(*)
                FROM transazioni
                WHERE isin = ?
                """,
                (isin,)
            ).fetchone()[0]

            if movimenti > 0:
                return (
                    False,
                    f"Il titolo non può essere eliminato perché ha "
                    f"{movimenti} movimento/i registrato/i. "
                    "Elimina prima i movimenti collegati, se necessario."
                )

            cursor = conn.execute(
                "DELETE FROM titoli WHERE isin = ?",
                (isin,)
            )

            if cursor.rowcount == 0:
                return False, "Titolo non trovato."

        return True, "Titolo eliminato con successo."

    except sqlite3.IntegrityError:
        return False, "Il titolo non può essere eliminato perché è utilizzato da movimenti esistenti."


def ottieni_transazioni_titolo(isin):
    """Restituisce lo storico dei movimenti di un singolo titolo."""
    with get_connection() as conn:
        return pd.read_sql_query(
            """
            SELECT
                id AS ID,
                data AS Data,
                operazione AS Operazione,
                quantita AS Quantità,
                prezzo_valuta AS "Prezzo Valuta",
                cambio AS Cambio,
                importo_euro AS "Importo (EUR)",
                commissioni_eur AS "Commissioni (EUR)",
                rateo_eur AS "Rateo (EUR)",
                cedola_eur AS "Cedola (EUR)",
                ritenuta_eur AS "Ritenuta (EUR)",
                totale_valore_eur AS "Totale Valore (EUR)"
            FROM transazioni
            WHERE isin = ?
            ORDER BY data DESC, id DESC
            """,
            conn,
            params=(isin,)
        )


# ============================================================
# TRANSAZIONI
# ============================================================

def prepara_transazione(
    conn,
    isin,
    data_it,
    operazione,
    quantita,
    prezzo,
    cambio,
    commissioni,
    rateo,
    cedola,
    ritenuta
):
    """
    Valida i dati di un movimento e restituisce i valori
    delle colonne della tabella transazioni (ordine COLONNE_TX).
    """
    data_sql = valida_data(data_it)

    titolo = conn.execute(
        """
        SELECT prezzo_percentuale
        FROM titoli
        WHERE isin = ?
        """,
        (isin,)
    ).fetchone()

    if titolo is None:
        raise ValueError(
            "Il titolo selezionato non esiste nell'anagrafica."
        )

    if operazione == RIMBORSO and not titolo[0]:
        raise ValueError(
            "Il rimborso a scadenza vale solo per le obbligazioni "
            "(titoli quotati in percentuale del nominale)."
        )

    importo_euro, totale_valore_eur = calcola_valori_finanziari(
        operazione,
        quantita,
        prezzo,
        cambio,
        commissioni,
        rateo,
        cedola,
        ritenuta,
        prezzo_percentuale=bool(titolo[0])
    )

    return (
        isin,
        data_sql,
        operazione,
        float(quantita),
        float(prezzo),
        float(cambio),
        importo_euro,
        float(commissioni),
        float(rateo),
        float(cedola),
        float(ritenuta),
        totale_valore_eur
    )


def inserisci_transazione(isin, **dati):

    with get_connection() as conn:

        valori = prepara_transazione(conn, isin, **dati)

        conn.execute(
            f"""
            INSERT INTO transazioni ({", ".join(COLONNE_TX)})
            VALUES ({", ".join("?" * len(COLONNE_TX))})
            """,
            valori
        )

        aggiorna_flag_rimborsate(conn)


def aggiorna_transazione(id_tx, isin, **dati):

    with get_connection() as conn:

        valori = prepara_transazione(conn, isin, **dati)

        cursor = conn.execute(
            f"""
            UPDATE transazioni
            SET {", ".join(f"{c} = ?" for c in COLONNE_TX)}
            WHERE id = ?
            """,
            (*valori, int(id_tx))
        )

        if cursor.rowcount == 0:
            raise ValueError("Transazione non trovata.")

        aggiorna_flag_rimborsate(conn)


def elimina_transazione(id_tx):

    with get_connection() as conn:
        cursor = conn.execute(
            """
            DELETE FROM transazioni
            WHERE id = ?
            """,
            (int(id_tx),)
        )

        if cursor.rowcount == 0:
            raise ValueError("Transazione non trovata.")

        aggiorna_flag_rimborsate(conn)


def quantita_in_portafoglio():
    """Quantità (nominale per le obbligazioni) in portafoglio per ISIN."""
    with get_connection() as conn:
        righe = conn.execute(
            f"""
            SELECT isin, SUM(
                CASE
                    WHEN operazione = 'Acquisto' THEN quantita
                    WHEN operazione IN ({", ".join("?" * len(OPERAZIONI_USCITA))})
                        THEN -quantita
                    ELSE 0
                END
            )
            FROM transazioni
            GROUP BY isin
            """,
            OPERAZIONI_USCITA
        ).fetchall()

    return {isin: max(q or 0.0, 0.0) for isin, q in righe}


# ============================================================
# RENDIMENTI
# ============================================================

def ottieni_movimenti_rendimenti():
    """Tutti i movimenti in ordine cronologico, con i dati del titolo."""
    with get_connection() as conn:
        return pd.read_sql_query(
            """
            SELECT
                t.id, t.isin, t.data, t.operazione, t.quantita,
                t.prezzo_valuta, t.cambio, t.importo_euro,
                t.commissioni_eur, t.rateo_eur, t.cedola_eur,
                t.ritenuta_eur, t.totale_valore_eur
            FROM transazioni t
            ORDER BY t.data ASC, t.id ASC
            """,
            conn
        )


def xirr(flussi):
    """
    Tasso interno di rendimento annuo di una serie di flussi
    [(data, importo)], con giorni/365 (come XIRR di Excel).
    Restituisce None se il tasso non è definito (flussi tutti
    dello stesso segno).
    """
    if not flussi:
        return None

    if not (
        any(v < 0 for _, v in flussi)
        and any(v > 0 for _, v in flussi)
    ):
        return None

    d0 = min(d for d, _ in flussi)

    def van(tasso):
        return sum(
            v / (1 + tasso) ** ((d - d0).days / 365.0)
            for d, v in flussi
        )

    basso, alto = -0.9999, 1.0

    while van(basso) * van(alto) > 0 and alto < 1e6:
        alto *= 2

    if van(basso) * van(alto) > 0:
        return None

    for _ in range(200):
        medio = (basso + alto) / 2

        if van(basso) * van(medio) <= 0:
            alto = medio
        else:
            basso = medio

    return (basso + alto) / 2


def segno_flusso(operazione):
    """Acquisto = uscita di cassa, vendita e cedola = entrata."""
    return -1 if operazione == "Acquisto" else 1


def analizza_titolo(
    movimenti,
    prezzo_percentuale,
    tassazione_pct,
    prezzo_attuale=None,
    cambio_attuale=None,
    oggi=None,
    rateo_attuale=0.0
):
    """
    Calcola risultati e indici di rendimento di un titolo a partire
    dai suoi movimenti (ordine cronologico) e, per la parte ancora
    in portafoglio, dal prezzo e cambio attuali.

    Metodo del costo medio ponderato. Il carico è tenuto in tre
    modi per separare gli effetti:
    - "eur": importo + commissioni in EUR (risultato effettivo)
    - "imp": solo importo in EUR (per l'effetto cambio)
    - "val": importo in valuta del titolo (variazione di prezzo)

    Per le obbligazioni rateo_attuale è il rateo maturato a oggi in
    % del nominale: entra nel valore attuale (come il rateo pagato
    entra negli acquisti) ed è tassato all'aliquota del titolo.

    Le imposte sul capital gain sono una stima: aliquota del titolo
    sulle plusvalenze, senza compensazione con minusvalenze.
    """
    oggi = oggi or datetime.today().date()
    aliquota = float(tassazione_pct) / 100
    moltiplicatore = 0.01 if prezzo_percentuale else 1.0

    quantita = 0.0
    carico = {"eur": 0.0, "imp": 0.0, "val": 0.0}
    investito = {"eur": 0.0, "imp": 0.0, "val": 0.0}
    guadagno = {"eur": 0.0, "imp": 0.0, "val": 0.0}

    redditi_lordi = 0.0      # cedole + ratei incassati - ratei pagati
    ritenute = 0.0           # negative, come registrate
    imposte_cg = 0.0
    flussi_lordi = []        # prima di ritenute e imposte
    flussi_netti = []        # dopo ritenute e imposte stimate
    avvisi = []
    prima_data = None
    ultima_data = None

    for m in movimenti.itertuples():

        data = datetime.strptime(m.data, "%Y-%m-%d").date()
        prima_data = prima_data or data
        ultima_data = data

        # Sugli acquisti la ritenuta sul rateo pagato è un credito
        # d'imposta (riduce l'uscita), altrove un'imposta pagata.
        ritenute += segno_flusso(m.operazione) * m.ritenuta_eur
        valore_valuta = m.quantita * m.prezzo_valuta * moltiplicatore
        imposta = 0.0

        if m.operazione == "Acquisto":

            costi = {
                "eur": m.importo_euro + m.commissioni_eur,
                "imp": m.importo_euro,
                "val": valore_valuta
            }

            for k in carico:
                carico[k] += costi[k]
                investito[k] += costi[k]

            quantita += m.quantita
            redditi_lordi -= m.rateo_eur

        elif m.operazione in OPERAZIONI_USCITA:

            if m.quantita > quantita + 1e-9:
                avvisi.append(
                    f"{'Il rimborso' if m.operazione == RIMBORSO else 'La vendita'}"
                    f" del {data:%d/%m/%Y} supera la "
                    "quantità in portafoglio."
                )

            frazione = min(m.quantita / quantita, 1.0) if quantita > 0 else 0.0

            ricavi = {
                "eur": m.importo_euro - m.commissioni_eur,
                "imp": m.importo_euro,
                "val": valore_valuta
            }

            for k in carico:
                costo_venduto = carico[k] * frazione
                if k == "eur":
                    imposta = max(ricavi[k] - costo_venduto, 0.0) * aliquota
                guadagno[k] += ricavi[k] - costo_venduto
                carico[k] -= costo_venduto

            imposte_cg += imposta
            quantita = max(quantita - m.quantita, 0.0)
            redditi_lordi += m.rateo_eur

        else:
            redditi_lordi += m.cedola_eur

        segno = segno_flusso(m.operazione)

        flussi_lordi.append(
            (data, segno * (m.totale_valore_eur - m.ritenuta_eur))
        )
        flussi_netti.append(
            (data, segno * m.totale_valore_eur - imposta)
        )

    # Flussi effettivi, prima dell'eventuale valutazione a oggi
    flussi_lordi_storici = list(flussi_lordi)
    flussi_netti_storici = list(flussi_netti)

    aperta = quantita > 1e-9
    valutata = True
    valore_attuale = 0.0
    realizzato_eur = guadagno["eur"]
    latente_eur = 0.0

    if aperta:

        if prezzo_attuale and cambio_attuale:

            valore_valuta = quantita * prezzo_attuale * moltiplicatore
            valore = {
                "eur": valore_valuta / cambio_attuale,
                "imp": valore_valuta / cambio_attuale,
                "val": valore_valuta
            }

            for k in guadagno:
                guadagno[k] += valore[k] - carico[k]

            rateo_eur = (
                quantita * rateo_attuale / 100 / cambio_attuale
                if prezzo_percentuale
                else 0.0
            )
            redditi_lordi += rateo_eur

            valore_attuale = valore["eur"] + rateo_eur
            latente_eur = valore["eur"] - carico["eur"]
            imposta_latente = (
                max(latente_eur, 0.0) + rateo_eur
            ) * aliquota
            imposte_cg += imposta_latente

            flussi_lordi.append((oggi, valore_attuale))
            flussi_netti.append((oggi, valore_attuale - imposta_latente))

        else:
            valutata = False

    fine = oggi if aperta else ultima_data
    anni = (fine - prima_data).days / 365.0 if prima_data else 0.0

    def quota(numeratore, denominatore):
        return numeratore / denominatore if denominatore else None

    risultato = {
        "quantita_aperta": quantita,
        "aperta": aperta,
        "valutata": valutata,
        "anni": anni,
        "investito": investito["eur"],
        "carico_residuo": carico["eur"],
        "valore_attuale": valore_attuale if valutata else None,
        "pl_realizzato": realizzato_eur,
        "pl_latente": latente_eur if valutata else None,
        "redditi_lordi": redditi_lordi,
        "ritenute": ritenute,
        "imposte_cg": imposte_cg if valutata else None,
        "flussi_lordi": flussi_lordi,
        "flussi_netti": flussi_netti,
        "flussi_lordi_storici": flussi_lordi_storici,
        "flussi_netti_storici": flussi_netti_storici,
        "avvisi": avvisi
    }

    if valutata:
        lordo = guadagno["eur"] + redditi_lordi
        netto = lordo + ritenute - imposte_cg
        var_eur = quota(guadagno["imp"], investito["imp"])
        var_valuta = quota(guadagno["val"], investito["val"])

        risultato.update({
            "risultato_lordo": lordo,
            "risultato_netto": netto,
            "rend_lordo": quota(lordo, investito["eur"]),
            "rend_netto": quota(netto, investito["eur"]),
            "xirr_lordo": xirr(flussi_lordi),
            "xirr_netto": xirr(flussi_netti),
            "var_prezzo_valuta": var_valuta,
            "effetto_cambio": (
                var_eur - var_valuta
                if var_eur is not None and var_valuta is not None
                else None
            ),
            "proventi_annui": (
                quota(redditi_lordi + ritenute, investito["eur"]) / anni
                if anni > 0 and investito["eur"]
                else None
            )
        })

    return risultato


# ------------------------------------------------------------
# OBBLIGAZIONI: RENDIMENTO A SCADENZA
# ------------------------------------------------------------

def aggiungi_mesi(data, mesi):
    """Sposta una data di n mesi (anche negativi), limitando il giorno."""
    anno, mese = divmod(data.month - 1 + mesi, 12)
    anno += data.year
    mese += 1
    giorno = min(data.day, calendar.monthrange(anno, mese)[1])
    return date(anno, mese, giorno)


def calendario_cedole(scadenza, frequenza, oggi):
    """
    Date delle cedole future (dopo oggi, fino alla scadenza inclusa)
    e data dell'ultima cedola già staccata, ricostruite a ritroso
    dalla scadenza.
    """
    passo = 12 // frequenza
    future = []
    n = 0
    data_cedola = scadenza

    while data_cedola > oggi:
        future.append(data_cedola)
        n += 1
        data_cedola = aggiungi_mesi(scadenza, -passo * n)

    return sorted(future), data_cedola


def zero_coupon(titolo):
    """Zero coupon: frequenza "Zero coupon" oppure cedola fissa a 0."""
    return titolo["frequenza_cedola"] == 0 or (
        titolo["cedola_pct"] == 0 and not titolo["cedole_step"]
    )


def tasso_cedola(titolo, data_cedola):
    """
    Cedola annua % della cedola pagata alla data indicata. Con una
    cedola variabile è quella dell'anno di vita del titolo in cui
    cade il pagamento: gli anni si contano dall'emissione, ricavata
    a ritroso dalla scadenza (l'ultimo anno del piano termina alla
    scadenza). La cedola pagata nell'anniversario chiude l'anno.
    """
    piano = leggi_cedole_step(titolo["cedole_step"])

    if not piano:
        return titolo["cedola_pct"]

    durata = piano[-1][1]

    for _, anno_a, cedola in piano:
        fine_anno = aggiungi_mesi(
            titolo["data_scadenza"], -12 * (durata - anno_a)
        )
        if data_cedola <= fine_anno:
            return cedola

    return piano[-1][2]


def dati_obbligazione_completi(titolo):
    """Obbligazione con scadenza e cedola e frequenza (o zero coupon)."""
    return bool(
        titolo["prezzo_percentuale"]
        and titolo["data_scadenza"] is not None
        and (
            zero_coupon(titolo)
            or (titolo["cedola_pct"] is not None and titolo["frequenza_cedola"])
        )
    )


def piano_cedole(titolo, oggi):
    """
    Date delle cedole future, data dell'ultima cedola staccata e
    importo di ciascuna cedola futura in % del nominale (lista
    parallela alle date: con una cedola variabile gli importi
    cambiano negli anni; zero coupon: nessuna cedola). Richiede
    dati_obbligazione_completi.
    """
    if not zero_coupon(titolo):
        frequenza = titolo["frequenza_cedola"]
        date_cedole, ultima_cedola = calendario_cedole(
            titolo["data_scadenza"], frequenza, oggi
        )
        importi = [tasso_cedola(titolo, d) / frequenza for d in date_cedole]
        return date_cedole, ultima_cedola, importi

    return [], None, []


def flussi_periodici(titolo, oggi, inflazione_pct=None):
    """
    Flussi periodici futuri in % del nominale: lista di (data, tipo,
    importo). Per i titoli ordinari sono le cedole del piano. Per i
    BTP Italia (indicizzati all'inflazione italiana), con l'ipotesi
    di inflazione annua: a ogni cedola il capitale si rivaluta del
    fattore semestrale (1 + inflazione)^(1/frequenza); la cedola si
    calcola sul capitale rivalutato e la rivalutazione è pagata
    insieme alla cedola (il coefficiente riparte da 1, il rimborso
    resta a 100). Con inflazione negativa non c'è svalutazione
    (floor). Richiede dati_obbligazione_completi.
    """
    date_cedole, _, importi = piano_cedole(titolo, oggi)

    if not titolo.get("indicizzato", False) or not date_cedole:
        return [(d, "Cedola", i) for d, i in zip(date_cedole, importi)]

    if inflazione_pct is None:
        inflazione_pct = inflazione_attesa_pct()

    fattore = max(
        (1 + inflazione_pct / 100) ** (1 / titolo["frequenza_cedola"]), 1.0
    )

    flussi = []
    for d, importo in zip(date_cedole, importi):
        flussi.append((d, "Cedola", importo * fattore))
        if fattore > 1:
            flussi.append((d, "Rivalutazione", 100 * (fattore - 1)))

    return flussi


def rateo_maturato(titolo, oggi):
    """
    Rateo maturato a oggi in % del nominale (zero se mancano i dati
    in anagrafica, il titolo è scaduto o è uno zero coupon).
    """
    if (
        not dati_obbligazione_completi(titolo)
        or titolo["data_scadenza"] <= oggi
    ):
        return 0.0

    date_cedole, ultima_cedola, importi = piano_cedole(titolo, oggi)

    if not date_cedole:
        return 0.0

    # Matura la cedola in corso, cioè la prossima da staccare
    return importi[0] * (
        (oggi - ultima_cedola).days
        / (date_cedole[0] - ultima_cedola).days
    )


def flussi_futuri_obbligazione(
    titolo, analisi, cambio, oggi=None, inflazione_pct=None
):
    """
    Cedole future e rimborso a scadenza della quantità in portafoglio,
    in EUR al cambio indicato (ipotesi: cambio invariato fino a
    scadenza). Ogni flusso è un dict con data, tipo, importo lordo e
    netto (cedole tassate all'aliquota del titolo, imposta stimata
    sulla plusvalenza al rimborso, senza compensazioni). Per i BTP
    Italia anche la rivalutazione del capitale (vedi flussi_periodici),
    tassata come le cedole.
    Lista vuota se la posizione è chiusa, il titolo è scaduto, mancano
    i dati in anagrafica o il cambio.
    """
    oggi = oggi or date.today()

    if (
        not analisi["aperta"]
        or not cambio
        or not dati_obbligazione_completi(titolo)
        or titolo["data_scadenza"] <= oggi
    ):
        return []

    aliquota = float(titolo["tassazione_pct"]) / 100
    periodici = flussi_periodici(titolo, oggi, inflazione_pct)

    nominale = analisi["quantita_aperta"]
    rimborso_eur = nominale / cambio
    imposta_rimborso = (
        max(rimborso_eur - analisi["carico_residuo"], 0) * aliquota
    )

    return [
        {
            "data": d,
            "tipo": tipo,
            "lordo": importo * nominale / 100 / cambio,
            "netto": importo * nominale / 100 / cambio * (1 - aliquota)
        }
        for d, tipo, importo in periodici
    ] + [{
        "data": titolo["data_scadenza"],
        "tipo": "Rimborso",
        "lordo": rimborso_eur,
        "netto": rimborso_eur - imposta_rimborso
    }]


def analizza_obbligazione(
    titolo,
    analisi,
    prezzo_attuale=None,
    cambio_attuale=None,
    oggi=None
):
    """
    Rendimento a scadenza di un'obbligazione. Restituisce None se in
    anagrafica mancano scadenza o cedola.

    - YTM di mercato (in valuta, per 100 di nominale): tasso che
      eguaglia prezzo attuale + rateo ai flussi futuri (cedole e
      rimborso a 100). Richiede il prezzo attuale.
    - Rendimento a scadenza dell'investimento (in EUR): XIRR dei
      flussi già avvenuti più cedole future e rimborso della
      quantità in portafoglio, convertiti al cambio attuale
      (ipotesi: cambio invariato fino a scadenza).

    Al netto: cedole tassate all'aliquota del titolo e imposta sulla
    plusvalenza al rimborso (stima, senza compensazioni).

    Per i BTP Italia i flussi futuri includono la rivalutazione per
    l'ipotesi di inflazione: i rendimenti sono nominali (inflazione
    compresa).
    """
    oggi = oggi or date.today()
    scadenza = titolo["data_scadenza"]

    if not dati_obbligazione_completi(titolo):
        return None

    aliquota = float(titolo["tassazione_pct"]) / 100

    risultato = {
        "scadenza": scadenza,
        "anni_residui": max((scadenza - oggi).days, 0) / 365.0,
        "scaduta": scadenza <= oggi,
        "cedola_corrente": titolo["cedola_pct"],
        "indicizzato": bool(titolo.get("indicizzato", False))
    }

    if risultato["scaduta"]:
        return risultato

    date_cedole, _, importi = piano_cedole(titolo, oggi)
    rateo = rateo_maturato(titolo, oggi)

    risultato["rateo"] = rateo

    # Cedola annua in corso (con una cedola variabile, quella della
    # prossima cedola da staccare)
    if date_cedole:
        risultato["cedola_corrente"] = tasso_cedola(titolo, date_cedole[0])

    # 1) YTM di mercato, per 100 di nominale
    if prezzo_attuale:

        periodici = flussi_periodici(titolo, oggi)

        def flussi_mercato(imposta):
            # Chi compra paga il rateo al venditore, che ne sostiene
            # le imposte: sulla prima cedola il compratore è tassato
            # solo sulla parte maturata dopo l'acquisto.
            cedole = []
            for d, tipo, importo in periodici:
                esente = rateo if tipo == "Cedola" and not cedole else 0
                cedole.append((d, importo - imposta * (importo - esente)))
            return (
                [(oggi, -(prezzo_attuale + rateo))]
                + cedole
                + [(scadenza, 100 - imposta * max(100 - prezzo_attuale, 0))]
            )

        risultato["ytm_lordo"] = xirr(flussi_mercato(0.0))
        risultato["ytm_netto"] = xirr(flussi_mercato(aliquota))

    # 2) Rendimento a scadenza dell'investimento, in EUR
    futuri = flussi_futuri_obbligazione(titolo, analisi, cambio_attuale, oggi)

    if futuri:

        futuri_lordi = [(f["data"], f["lordo"]) for f in futuri]
        futuri_netti = [(f["data"], f["netto"]) for f in futuri]

        flussi_netti = analisi["flussi_netti_storici"] + futuri_netti

        risultato["rend_scadenza_lordo"] = xirr(
            analisi["flussi_lordi_storici"] + futuri_lordi
        )
        risultato["rend_scadenza_netto"] = xirr(flussi_netti)
        risultato["guadagno_netto_scadenza"] = sum(v for _, v in flussi_netti)

    return risultato


# ------------------------------------------------------------
# PREZZI ONLINE (Yahoo Finance)
# ------------------------------------------------------------

@st.cache_data(ttl=86400, show_spinner=False)
def ticker_da_isin(isin):
    """Cerca su Yahoo Finance il simbolo corrispondente a un ISIN."""
    try:
        import yfinance as yf
        risultati = yf.Search(isin, max_results=1).quotes
        return risultati[0]["symbol"] if risultati else None
    except Exception:
        return None


@st.cache_data(ttl=3600, show_spinner=False)
def quotazione_online(ticker):
    """
    Ultimo prezzo di chiusura disponibile: dict con prezzo, valuta
    e data, oppure None se il simbolo non è disponibile.
    """
    try:
        import yfinance as yf
        titolo = yf.Ticker(ticker)
        storico = titolo.history(period="1mo")

        if storico.empty:
            return None

        prezzo = float(storico["Close"].iloc[-1])
        valuta = getattr(titolo.fast_info, "currency", None)

        # Le azioni di Londra sono quotate in pence
        if valuta in ("GBp", "GBX"):
            prezzo /= 100
            valuta = "GBP"

        return {
            "prezzo": prezzo,
            "valuta": valuta,
            "data": storico.index[-1].date()
        }

    except Exception:
        return None


# ------------------------------------------------------------
# ANAGRAFICA ONLINE (OpenFIGI + Yahoo Finance)
# ------------------------------------------------------------

# Emittenti sovranazionali ("white list"): tassati al 12,5%
# come i titoli di Stato
SOVRANAZIONALI = (
    "EUROPEAN BK RECON", "EUROPEAN INVESTMENT BANK", "EUROPEAN UNION",
    "EUROPEAN STABILITY MECH", "EUROPEAN FINL STABILITY", "INTL BK RECON",
    "INTL FINANCE CORP", "ASIAN DEVELOPMENT BANK", "INTER-AMERICAN DEVEL",
    "AFRICAN DEVELOPMENT BANK", "COUNCIL OF EUROPE", "NORDIC INVESTMENT BANK"
)

# Ticker Bloomberg delle obbligazioni: "BTPS 5 09/01/40 ..."
# (emittente, cedola annua %, scadenza MM/GG/AA)
RE_TICKER_OBBLIGAZIONE = re.compile(
    r"^\S+\s+(\d+(?:\.\d+)?)\s+(\d{2})/(\d{2})/(\d{2})\b"
)


@st.cache_data(ttl=86400, show_spinner=False)
def figi_da_isin(isin):
    """
    Dati OpenFIGI di un ISIN: il primo risultato e le valute di
    quotazione, tra quelle gestite (cercate a gruppi, fino al primo
    gruppo che ne contiene almeno una).
    """
    import requests

    def interroga(valute, generale=False):
        richieste = [{"idType": "ID_ISIN", "idValue": isin}] * generale + [
            {"idType": "ID_ISIN", "idValue": isin, "currency": v}
            for v in valute
        ]
        risposta = requests.post(
            "https://api.openfigi.com/v3/mapping", json=richieste, timeout=15
        )
        risposta.raise_for_status()
        return risposta.json()

    # Senza chiave API OpenFIGI accetta 10 richieste per chiamata:
    # la prima chiamata comprende la ricerca senza valuta e le
    # valute più comuni; le successive proseguono finché la valuta
    # non viene trovata.
    risultati = interroga(VALUTE[:9], generale=True)
    dati = risultati[0].get("data")

    if not dati:
        return None

    valute = [v for v, r in zip(VALUTE[:9], risultati[1:]) if r.get("data")]

    for inizio in range(9, len(VALUTE), 10):

        if valute:
            break

        gruppo = VALUTE[inizio:inizio + 10]
        valute = [
            v for v, r in zip(gruppo, interroga(gruppo)) if r.get("data")
        ]

    return {**dati[0], "valute": valute}


@st.cache_data(ttl=86400, show_spinner=False)
def yahoo_da_isin(isin):
    """Simbolo, nome e valuta di un ISIN su Yahoo Finance, o None."""
    import yfinance as yf

    risultati = yf.Search(isin, max_results=1).quotes

    if not risultati:
        return None

    simbolo = risultati[0]["symbol"]
    valuta = yf.Ticker(simbolo).fast_info.currency

    return {
        "ticker": simbolo,
        "nome": risultati[0].get("longname") or risultati[0].get("shortname"),
        "valuta": "GBP" if valuta in ("GBp", "GBX") else valuta
    }


def anagrafica_online(isin):
    """
    Dati di anagrafica di un ISIN ricavati dal web. Restituisce
    (campi, avvisi): campi è un dict con le sole informazioni
    trovate (nome, valuta, prezzo_percentuale, tassazione_pct,
    data_scadenza, cedola_pct, frequenza_cedola).
    """
    campi = {}
    avvisi = []

    try:
        figi = figi_da_isin(isin)
    except Exception:
        figi = None
        avvisi.append("OpenFIGI non raggiungibile.")

    try:
        yahoo = yahoo_da_isin(isin)
    except Exception:
        yahoo = None

    if figi is None and yahoo is None:
        return campi, avvisi + ["Nessun dato trovato per questo ISIN."]

    obbligazione = (
        figi is not None and figi.get("marketSector") in ("Govt", "Corp")
    )

    if obbligazione:

        emittente = figi["name"]
        nome = emittente.title()
        campi["prezzo_percentuale"] = True

        sovranazionale = any(s in emittente for s in SOVRANAZIONALI)
        campi["tassazione_pct"] = (
            12.5 if figi["marketSector"] == "Govt" or sovranazionale
            else TASSAZIONE_DEFAULT
        )

        dati_ticker = RE_TICKER_OBBLIGAZIONE.match(figi.get("ticker") or "")

        if dati_ticker:
            cedola, mese, giorno, anno = dati_ticker.groups()
            campi["cedola_pct"] = float(cedola)

            if float(cedola) == 0:
                campi["frequenza_cedola"] = 0
            campi["data_scadenza"] = date(2000 + int(anno), int(mese), int(giorno))
            nome += f" {float(cedola):g}% {campi['data_scadenza']:%d/%m/%Y}"
        else:
            avvisi.append("Cedola e scadenza non ricavabili: inseriscile a mano.")

        # Zero coupon già riconosciuti dalla cedola a 0; i BTP pagano
        # la cedola semestralmente; per gli altri emittenti la
        # frequenza non è disponibile
        if "frequenza_cedola" not in campi:
            if figi["ticker"].startswith("BTPS"):
                campi["frequenza_cedola"] = 2
            else:
                avvisi.append("Frequenza della cedola non disponibile: verificala.")

        # Titoli legati all'inflazione italiana (FOI): ticker con
        # suffisso "ICPI", es. "BTPS 1.6 06/28/30 ICPI"
        campi["indicizzato"] = (figi.get("ticker") or "").endswith("ICPI")

        if campi["indicizzato"]:
            if figi["ticker"].startswith("BTPS"):
                nome = nome.replace("Buoni Poliennali Del Tes", "BTP Italia")
            avvisi.append(
                "Titolo indicizzato all'inflazione italiana (BTP "
                "Italia): i flussi previsti usano l'ipotesi di "
                "inflazione della pagina Parametri."
            )

        campi["nome"] = nome

    else:

        campi["prezzo_percentuale"] = False
        campi["tassazione_pct"] = TASSAZIONE_DEFAULT

        if yahoo is not None:
            campi["nome"] = yahoo["nome"]
        else:
            campi["nome"] = figi["name"].title()

    # Valuta: quella di quotazione su Yahoo per azioni ed ETF,
    # altrimenti quella di OpenFIGI se è una sola
    valute_figi = figi["valute"] if figi is not None else []

    if not obbligazione and yahoo is not None and yahoo["valuta"]:
        valuta = yahoo["valuta"]
    elif len(valute_figi) == 1:
        valuta = valute_figi[0]
    else:
        valuta = None

    if valuta in VALUTE:
        campi["valuta"] = valuta

        # Titoli non in euro: valuta in fondo al nome, così si
        # riconoscono in grafici ed elenchi (se non c'è già)
        if (
            valuta != "EUR"
            and campi.get("nome")
            and not re.search(rf"{valuta}", campi["nome"])
        ):
            campi["nome"] += f" {valuta}"

    elif valuta:
        avvisi.append(f"Valuta {valuta} non gestita.")
    else:
        avvisi.append("Valuta non determinabile: verificala.")

    return campi, avvisi


# Campi del modulo Nuovo Titolo: chiave di session_state
# (dopo "nuovo_titolo_") -> dato di anagrafica_online
CAMPI_NUOVO_TITOLO = {
    "isin": None,
    "nome": "nome",
    "valuta": "valuta",
    "percentuale": "prezzo_percentuale",
    "tassazione": "tassazione_pct",
    "scadenza": "data_scadenza",
    "cedola_pct": "cedola_pct",
    "frequenza": "frequenza_cedola",
    "cedole_step": "cedole_step",
    "indicizzato": "indicizzato"
}


def compila_anagrafica_da_isin():
    """
    Callback del campo ISIN del modulo Nuovo Titolo: cerca i dati
    sul web e li scrive nei campi del modulo.
    """
    isin = st.session_state.get("nuovo_titolo_isin", "").strip().upper()

    if not valida_isin(isin):
        return

    with st.spinner("Ricerca dei dati del titolo sul web..."):
        campi, avvisi = anagrafica_online(isin)

    # I campi non trovati tornano vuoti, per non lasciare i dati
    # di un ISIN cercato in precedenza
    for chiave, campo in CAMPI_NUOVO_TITOLO.items():
        if campo in campi:
            st.session_state[f"nuovo_titolo_{chiave}"] = campi[campo]
        elif campo is not None:
            st.session_state.pop(f"nuovo_titolo_{chiave}", None)

    st.session_state["_esito_anagrafica"] = (bool(campi), avvisi)


def numero_italiano(testo):
    """Numero in formato italiano ("1.234,56") come float."""
    return float(testo.replace(".", "").replace(",", "."))


@st.cache_data(ttl=3600, show_spinner=False)
def quotazione_borsa_italiana(isin):
    """
    Prezzo di un'obbligazione quotata sul MOT di Borsa Italiana, letto
    dalla scheda pubblica del titolo: dict con prezzo (in % del
    nominale), valuta di negoziazione e data, oppure None se il titolo
    non è quotato o la pagina non è leggibile. Usa il prezzo di
    riferimento (di chiusura); in mancanza, il prezzo ufficiale.
    NB: la pagina non è un'API: se Borsa Italiana ne cambia il
    formato la lettura smette di funzionare e si ripiega su Yahoo.
    """
    import requests

    try:
        risposta = requests.get(
            "https://www.borsaitaliana.it/borsa/obbligazioni/mot/btp/"
            f"scheda/{isin}.html?lang=it",
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                "Accept-Language": "it-IT,it;q=0.9"
            },
            timeout=15
        )
        risposta.raise_for_status()
    except Exception:
        return None

    # Testo della pagina senza tag e spazi multipli
    testo = html.unescape(
        re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", risposta.text))
    )

    numero = r"(\d{1,3}(?:\.\d{3})*,\d+|\d+,\d+|\d+)"
    trovato = re.search(
        rf"Prezzo di riferimento {numero} Data di riferimento (\d{{2}}/\d{{2}}/\d{{4}})",
        testo
    )
    formato_data = "%d/%m/%Y"

    if not trovato:
        trovato = re.search(
            rf"Prezzo ufficiale {numero} Data Pr Ufficiale (\d{{2}}/\d{{2}}/\d{{2}})",
            testo
        )
        formato_data = "%d/%m/%y"

    if not trovato:
        return None

    valuta = re.search(r"Valuta di Negoziazione/ ?Liquidazione ([A-Z]{3})", testo)

    try:
        prezzo = numero_italiano(trovato.group(1))
        data_prezzo = datetime.strptime(trovato.group(2), formato_data).date()
    except ValueError:
        return None

    if prezzo <= 0:
        return None

    return {
        "prezzo": prezzo,
        "valuta": valuta.group(1) if valuta else None,
        "data": data_prezzo
    }


def cambio_online(valuta):
    """
    Cambio attuale in unità di valuta per 1 EUR (la stessa
    convenzione dei movimenti) e data della rilevazione.
    """
    if valuta == "EUR":
        return 1.0, None

    quotazione = quotazione_online(f"EUR{valuta}=X")

    if quotazione is None:
        return None, None

    return quotazione["prezzo"], quotazione["data"]


def valutazione_online(titolo):
    """
    Prezzo e cambio attuali di un titolo, con le date di rilevazione
    e l'indicazione della fonte del prezzo. Obbligazioni: prima Borsa
    Italiana (MOT), poi Yahoo Finance; azioni ed ETF: Yahoo Finance.
    Il cambio viene sempre da Yahoo Finance.
    """
    ticker = ticker_da_isin(titolo["isin"])
    cambio, data_cambio = cambio_online(titolo["valuta"])

    risultato = {
        "ticker": ticker or "",
        "prezzo": None,
        "data_prezzo": None,
        "cambio": cambio,
        "data_cambio": data_cambio
    }

    if titolo["prezzo_percentuale"]:
        borsa = quotazione_borsa_italiana(titolo["isin"])

        if borsa is not None and borsa["valuta"] in (None, titolo["valuta"]):
            return {
                **risultato,
                "prezzo": borsa["prezzo"],
                "data_prezzo": borsa["data"],
                "fonte": "Borsa Italiana (MOT)"
            }

    if not ticker:
        return {**risultato, "fonte": "Non trovato online"}

    quotazione = quotazione_online(ticker)

    if quotazione is None:
        return {**risultato, "fonte": "Prezzo non disponibile"}

    if quotazione["valuta"] and quotazione["valuta"] != titolo["valuta"]:
        return {
            **risultato,
            "fonte": f"Quotato in {quotazione['valuta']}, non {titolo['valuta']}"
        }

    return {
        **risultato,
        "prezzo": quotazione["prezzo"],
        "data_prezzo": quotazione["data"],
        "fonte": "Online"
    }


# ============================================================
# FLUSSI DI CASSA
# ============================================================

# Colori delle barre e dello sfondo per il tema chiaro e scuro
COLORI_FLUSSI = {
    "light": {"Entrata": "#2a78d6", "Uscita": "#e34948", "sfondo": "#ffffff"},
    "dark": {"Entrata": "#3987e5", "Uscita": "#e66767", "sfondo": "#0e1117"}
}


def flussi_cassa_titolo(titolo, movimenti, analisi, cambio, oggi):
    """
    Flussi di cassa in EUR di un titolo: quelli avvenuti (dai
    movimenti registrati) e, per le obbligazioni in portafoglio,
    cedole e rimborso previsti fino a scadenza. Importi con segno:
    positivi le entrate, negativi le uscite.
    """
    righe = []

    for m in movimenti.itertuples():
        segno = segno_flusso(m.operazione)
        righe.append({
            "Data": datetime.strptime(m.data, "%Y-%m-%d").date(),
            "Tipo": m.operazione,
            "Stato": "Avvenuto",
            "Lordo": segno * (m.totale_valore_eur - m.ritenuta_eur),
            "Netto": segno * m.totale_valore_eur
        })

    for f in flussi_futuri_obbligazione(titolo, analisi, cambio, oggi):
        righe.append({
            "Data": f["data"],
            "Tipo": f["tipo"],
            "Stato": "Previsto",
            "Lordo": f["lordo"],
            "Netto": f["netto"]
        })

    return pd.DataFrame(
        righe, columns=["Data", "Tipo", "Stato", "Lordo", "Netto"]
    )


def cambio_flussi_previsti(titolo, movimenti):
    """
    Cambio (valuta per 1 EUR) con cui convertire i flussi previsti di
    un'obbligazione, e la nota che ne spiega l'origine: cambio online,
    altrimenti l'ultimo registrato nei movimenti.
    """
    if titolo["valuta"] == "EUR":
        return 1.0, None

    cambio, data_cambio = cambio_online(titolo["valuta"])

    if cambio:
        return cambio, (
            "Flussi previsti convertiti al cambio "
            f"{cambio:,.4f} {titolo['valuta']}/EUR"
            + (f" del {data_cambio:%d/%m/%Y}" if data_cambio else "")
            + ", ipotizzato invariato fino a scadenza."
        )

    cambio = float(movimenti["cambio"].iloc[-1])
    return cambio, (
        "Cambio online non disponibile: flussi previsti convertiti "
        f"all'ultimo cambio registrato ({cambio:,.4f} "
        f"{titolo['valuta']}/EUR)."
    )


# Categorie delle entrate nel grafico aggregato, in ordine fisso
# (colori: slot 1-4 della palette categoriale di riferimento)
CATEGORIE_ENTRATE = {
    "Cedola/Dividendo": "Cedole e dividendi",
    "Cedola": "Cedole e dividendi",
    "Vendita": "Vendite",
    RIMBORSO: "Rimborsi",
    "Rimborso": "Rimborsi",
    "Rivalutazione": "Rivalutazione inflazione"
}
COLORI_CATEGORIE = {
    "light": ["#2a78d6", "#eb6834", "#1baf7a", "#eda100"],
    "dark": ["#3987e5", "#d95926", "#199e70", "#c98500"]
}


def grafico_flussi_aggregati(df, oggi, per_anno, tema="light", formato_importi=",.2f"):
    """
    Barre impilate delle entrate per periodo (anno o mese), colorate
    per categoria; la parte prevista è più chiara. df ha le colonne
    Periodo (Timestamp a metà periodo), Categoria, Stato, Importo.
    """
    categorie = list(dict.fromkeys(CATEGORIE_ENTRATE.values()))
    colori = COLORI_CATEGORIE.get(tema, COLORI_CATEGORIE["light"])
    sfondo = COLORI_FLUSSI.get(tema, COLORI_FLUSSI["light"])["sfondo"]

    df = df.assign(
        Ordine=[
            categorie.index(c) * 2 + (s == "Previsto")
            for c, s in zip(df["Categoria"], df["Stato"])
        ],
        Etichetta=[
            f"{p:%Y}" if per_anno else f"{p:%m/%Y}" for p in df["Periodo"]
        ]
    )

    # Mezzo periodo di margine ai lati; il periodo include sempre oggi
    passo = 12 if per_anno else 1
    inizio = aggiungi_mesi(min(df["Periodo"].min().date(), oggi), -passo)
    fine = aggiungi_mesi(max(df["Periodo"].max().date(), oggi), passo)
    asse_x = alt.Scale(domain=[inizio.isoformat(), fine.isoformat()])

    periodi = ((fine.year - inizio.year) * 12 + fine.month - inizio.month) / passo
    larghezza = min(max(700 / periodi * 0.7, 4), 40)

    barre = alt.Chart(df).mark_bar(
        size=larghezza,
        stroke=sfondo,
        strokeWidth=1.5 if larghezza >= 8 else 0
    ).encode(
        x=alt.X(
            "Periodo:T",
            title=None,
            scale=asse_x,
            axis=alt.Axis(
                format="%Y" if per_anno else "%m/%Y",
                labelAngle=0,
                grid=False
            )
        ),
        y=alt.Y(
            "sum(Importo):Q",
            title="EUR",
            stack="zero",
            axis=alt.Axis(format=",.0f")
        ),
        # In legenda solo le categorie presenti, ognuna sempre con
        # il suo colore
        color=alt.Color(
            "Categoria:N",
            scale=alt.Scale(
                domain=[c for c in categorie if c in set(df["Categoria"])],
                range=[
                    colore for c, colore in zip(categorie, colori)
                    if c in set(df["Categoria"])
                ]
            ),
            legend=alt.Legend(title=None, orient="top")
        ),
        opacity=alt.Opacity(
            "Stato:N",
            scale=alt.Scale(
                domain=["Avvenuto", "Previsto"],
                range=[1.0, 0.65 if tema == "dark" else 0.5]
            ),
            legend=alt.Legend(
                title=None, orient="top", symbolFillColor="#8a8983"
            )
        ),
        order=alt.Order("Ordine:Q"),
        tooltip=[
            alt.Tooltip("Etichetta:N", title="Anno" if per_anno else "Mese"),
            alt.Tooltip("Categoria:N"),
            alt.Tooltip("Stato:N"),
            alt.Tooltip("sum(Importo):Q", title="Importo (EUR)", format=formato_importi)
        ]
    )

    df_oggi = pd.DataFrame({"Data": [pd.Timestamp(oggi)], "Testo": ["oggi"]})

    linea_oggi = alt.Chart(df_oggi).mark_rule(
        color="#8a8983", strokeDash=[4, 4]
    ).encode(x=alt.X("Data:T", scale=asse_x))

    testo_oggi = alt.Chart(df_oggi).mark_text(
        align="left", baseline="top", dx=4, dy=4, color="#8a8983"
    ).encode(
        x=alt.X("Data:T", scale=asse_x),
        y=alt.value(0),
        text="Testo:N"
    )

    return (barre + linea_oggi + testo_oggi).properties(height=360)


def entrate_aggregate(df_mov, oggi, al_netto=True):
    """
    Entrate in EUR di tutti i titoli, avvenute e previste (vedi
    flussi_cassa_titolo), con le colonne Data (datetime), Strumento,
    ISIN, Tipo, Stato, Categoria e Importo (netto o lordo).
    Restituisce (df, note sui cambi usati, titoli in portafoglio
    senza flussi previsti).
    """
    df_titoli = ottieni_titoli()
    df_titoli = df_titoli[df_titoli["isin"].isin(df_mov["isin"])]

    movimenti_per_titolo = {
        isin: gruppo for isin, gruppo in df_mov.groupby("isin", sort=False)
    }

    flussi = []
    note = []
    senza_previsioni = []

    for _, titolo in df_titoli.iterrows():

        movimenti = movimenti_per_titolo[titolo["isin"]]
        analisi = analizza_titolo(
            movimenti,
            titolo["prezzo_percentuale"],
            titolo["tassazione_pct"],
            oggi=oggi
        )

        cambio = None

        if analisi["aperta"] and titolo["prezzo_percentuale"]:

            if (
                dati_obbligazione_completi(titolo)
                and titolo["data_scadenza"] > oggi
            ):
                cambio, nota_cambio = cambio_flussi_previsti(titolo, movimenti)
                if nota_cambio:
                    note.append(f"{titolo['nome_asset']}: {nota_cambio}")
            else:
                senza_previsioni.append(titolo["nome_asset"])

        df_titolo = flussi_cassa_titolo(titolo, movimenti, analisi, cambio, oggi)
        df_titolo["Strumento"] = titolo["nome_asset"]
        df_titolo["ISIN"] = titolo["isin"]
        flussi.append(df_titolo)

    colonne = ["Data", "Strumento", "ISIN", "Tipo", "Stato", "Categoria", "Importo"]

    if not flussi:
        return pd.DataFrame(columns=colonne), note, senza_previsioni

    df = pd.concat(flussi, ignore_index=True)
    df["Importo"] = df["Netto" if al_netto else "Lordo"]

    # Solo entrate (le ritenute sono già nel netto)
    df = df[(df["Importo"] > 0) & df["Tipo"].isin(list(CATEGORIE_ENTRATE))].copy()
    df["Categoria"] = df["Tipo"].map(CATEGORIE_ENTRATE)
    df["Data"] = pd.to_datetime(df["Data"])

    return df[colonne], note, senza_previsioni


def dati_grafico_entrate(df, per_anno):
    """
    Entrate sommate per periodo, categoria e stato, per
    grafico_flussi_aggregati. Ogni flusso va a metà del suo periodo,
    così quelli dello stesso anno (o mese) finiscono sulla stessa barra.
    """
    if per_anno:
        periodo = pd.to_datetime(df["Data"].dt.year.astype(str) + "-07-01")
    else:
        periodo = (
            df["Data"].dt.to_period("M").dt.to_timestamp()
            + pd.Timedelta(days=14)
        )

    return (
        df.assign(Periodo=periodo)
        .groupby(["Periodo", "Categoria", "Stato"], as_index=False)["Importo"]
        .sum()
    )


# Descrizione delle entrate aggregate (pagina Flussi aggregati e Home)
NOTA_ENTRATE_AGGREGATE = (
    "Tutte le entrate in EUR di tutti i titoli: avvenute (cedole, "
    "dividendi, vendite e rimborsi registrati) e previste (cedole "
    "future e rimborso a 100 delle obbligazioni in portafoglio con "
    "scadenza e cedola in anagrafica; per i BTP Italia cedole e "
    "rivalutazione del capitale all'inflazione ipotizzata nella "
    "pagina Parametri). I dividendi futuri di azioni ed ETF non sono "
    "stimati. Al netto: ritenute registrate e, per i flussi previsti, "
    "imposte stimate all'aliquota del titolo."
)

NOTA_SENZA_PREVISIONI = (
    "Flussi previsti non calcolati (obbligazione scaduta e non ancora "
    "rimborsata, oppure scadenza e cedola mancanti in anagrafica): "
)


def grafico_composizione(df, tema="light"):
    """
    Per ciascuno strumento due barre orizzontali affiancate: totale
    investito (con la quota % sul totale) e valore all'ultimo prezzo
    di mercato (con la variazione % sull'investito), dalla posizione
    più grande. df ha le colonne Strumento, Investito, Quota, Valore
    (None se il prezzo non è disponibile), Prezzo, DataPrezzo, Fonte.
    """
    misure = ["Investito", "Valore di mercato"]
    palette = COLORI_CATEGORIE.get(tema, COLORI_CATEGORIE["light"])
    colori = [palette[0], palette[2]]
    testo = "#c3c2b7" if tema == "dark" else "#52514e"
    ordine = df.sort_values("Investito", ascending=False)["Strumento"].tolist()

    righe = []

    for r in df.itertuples():

        righe.append({
            "Strumento": r.Strumento,
            "Misura": "Investito",
            "Importo": r.Investito,
            "Etichetta": f"{r.Quota:.1%}  ·  {r.Investito:,.0f} €",
            "Dettaglio": f"Quota sul totale investito: {r.Quota:.2%}"
        })

        if pd.notna(r.Valore):
            variazione = r.Valore / r.Investito - 1
            righe.append({
                "Strumento": r.Strumento,
                "Misura": "Valore di mercato",
                "Importo": r.Valore,
                "Etichetta": f"{r.Valore:,.0f} €  ({variazione:+.1%})",
                "Dettaglio": (
                    f"Prezzo {r.Prezzo:,.3f} del {r.DataPrezzo:%d/%m/%Y} "
                    f"({r.Fonte})"
                )
            })
        else:
            righe.append({
                "Strumento": r.Strumento,
                "Misura": "Valore di mercato",
                "Importo": 0.0,
                "Etichetta": "prezzo non disponibile",
                "Dettaglio": r.Fonte
            })

    dati = pd.DataFrame(righe)

    base = alt.Chart(dati).encode(
        y=alt.Y(
            "Strumento:N",
            sort=ordine,
            title=None,
            axis=alt.Axis(labelLimit=320, ticks=False, domain=False)
        ),
        yOffset=alt.YOffset("Misura:N", sort=misure),
        x=alt.X(
            "Importo:Q",
            title=None,
            # Spazio a destra per le etichette
            scale=alt.Scale(domain=[0, max(dati["Importo"].max() * 1.45, 1)]),
            axis=None
        )
    )

    barre = base.mark_bar(cornerRadiusEnd=4, height={"band": 0.85}).encode(
        color=alt.Color(
            "Misura:N",
            scale=alt.Scale(domain=misure, range=colori),
            legend=alt.Legend(title=None, orient="top")
        ),
        tooltip=[
            alt.Tooltip("Strumento:N"),
            alt.Tooltip("Misura:N"),
            alt.Tooltip("Importo:Q", title="Importo (EUR)", format=",.0f"),
            alt.Tooltip("Dettaglio:N", title="Dettaglio")
        ]
    )

    etichette = base.mark_text(
        align="left", dx=6, color=testo, fontSize=11
    ).encode(text="Etichetta:N")

    return (barre + etichette).properties(height=max(64 * len(df), 140))


def grafico_investimenti_annui(df, tema="light"):
    """
    Istogramma dell'investimento netto per anno (acquisti meno
    rimborsi e vendite): sopra lo zero gli anni di investimento
    netto, sotto quelli di disinvestimento netto, con il valore su
    ogni barra. df ha le colonne Anno, Acquisti, Disinvestimenti,
    Netto.
    """
    colori = COLORI_FLUSSI.get(tema, COLORI_FLUSSI["light"])
    testo = "#c3c2b7" if tema == "dark" else "#52514e"
    direzioni = {
        "Investimento netto": colori["Entrata"],
        "Disinvestimento netto": colori["Uscita"]
    }

    df = df.assign(
        Anno=df["Anno"].astype(str),
        Direzione=[
            "Investimento netto" if v >= 0 else "Disinvestimento netto"
            for v in df["Netto"]
        ],
        Etichetta=[f"{v:,.0f} €" for v in df["Netto"]],
        # Etichetta sopra le barre positive, sotto le negative
        Allineamento=["bottom" if v >= 0 else "top" for v in df["Netto"]]
    )

    # In legenda solo le direzioni presenti, ognuna col suo colore
    presenti = [d for d in direzioni if d in set(df["Direzione"])]

    # Barre al massimo di 56 px, anche con pochi anni
    larghezza = min(56, max(10, 420 / len(df)))

    asse_x = alt.X("Anno:O", title=None, axis=alt.Axis(labelAngle=0))

    barre = alt.Chart(df).mark_bar(
        cornerRadiusEnd=4, size=larghezza
    ).encode(
        x=asse_x,
        y=alt.Y(
            "Netto:Q",
            title="EUR",
            axis=alt.Axis(format=",.0f"),
            # Margine per le etichette; sotto lo zero solo se ci
            # sono anni di disinvestimento
            scale=alt.Scale(domain=[
                min(df["Netto"].min() * 1.15, 0),
                max(df["Netto"].max() * 1.1, 0)
            ])
        ),
        color=alt.Color(
            "Direzione:N",
            scale=alt.Scale(
                domain=presenti,
                range=[direzioni[d] for d in presenti]
            ),
            legend=alt.Legend(title=None, orient="top")
        ),
        tooltip=[
            alt.Tooltip("Anno:O"),
            alt.Tooltip("Acquisti:Q", title="Acquisti (EUR)", format=",.0f"),
            alt.Tooltip(
                "Disinvestimenti:Q",
                title="Rimborsi e vendite (EUR)",
                format=",.0f"
            ),
            alt.Tooltip("Netto:Q", title="Investimento netto (EUR)", format=",.0f")
        ]
    )

    livelli = []

    # Valori sulle barre solo finché restano leggibili
    if len(df) <= 12:
        for allineamento, dy in (("bottom", -4), ("top", 4)):
            parte = df[df["Allineamento"] == allineamento]
            if not parte.empty:
                livelli.append(
                    alt.Chart(parte).mark_text(
                        baseline=allineamento, dy=dy, color=testo
                    ).encode(x=asse_x, y="Netto:Q", text="Etichetta:N")
                )

    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(
        color="#8a8983"
    ).encode(y="y:Q")

    return alt.layer(barre, *livelli, zero).properties(height=320)


def grafico_flussi(df, oggi, tema="light"):
    """
    Barre mensili dei flussi (entrate sopra lo zero, uscite sotto),
    con i flussi previsti più chiari e una linea sulla data di oggi.
    Più flussi nello stesso mese sono impilati, separati da un bordo
    del colore dello sfondo.
    """
    colori = COLORI_FLUSSI.get(tema, COLORI_FLUSSI["light"])
    direzioni = ["Entrata", "Uscita"]

    df = df.assign(
        Data=pd.to_datetime(df["Data"]),
        # Metà del mese: i flussi dello stesso mese finiscono
        # sulla stessa barra
        Mese=pd.to_datetime(df["Data"]).dt.to_period("M").dt.to_timestamp()
        + pd.Timedelta(days=14),
        Direzione=["Entrata" if v >= 0 else "Uscita" for v in df["Importo"]]
    )

    # Un mese di margine ai lati; il periodo include sempre oggi
    inizio = aggiungi_mesi(min(df["Data"].min().date(), oggi), -1)
    fine = aggiungi_mesi(max(df["Data"].max().date(), oggi), 1)
    asse_x = alt.Scale(domain=[inizio.isoformat(), fine.isoformat()])

    # Larghezza delle barre in pixel in base ai mesi rappresentati
    # (grafico largo circa 700 px), così restano visibili anche su
    # periodi lunghi. Il bordo che separa i flussi impilati si
    # toglie quando le barre sono troppo sottili.
    mesi = (fine.year - inizio.year) * 12 + fine.month - inizio.month
    larghezza = min(max(700 / mesi * 0.7, 4), 40)

    barre = alt.Chart(df).mark_bar(
        size=larghezza,
        cornerRadiusEnd=3 if larghezza >= 8 else 0,
        stroke=colori["sfondo"],
        strokeWidth=1.5 if larghezza >= 8 else 0
    ).encode(
        x=alt.X(
            "Mese:T",
            title=None,
            scale=asse_x,
            axis=alt.Axis(format="%m/%Y", labelAngle=0, grid=False)
        ),
        y=alt.Y("Importo:Q", title="EUR", axis=alt.Axis(format=",.0f")),
        color=alt.Color(
            "Direzione:N",
            scale=alt.Scale(
                domain=direzioni,
                range=[colori[d] for d in direzioni]
            ),
            legend=alt.Legend(title=None, orient="top")
        ),
        opacity=alt.Opacity(
            "Stato:N",
            scale=alt.Scale(domain=["Avvenuto", "Previsto"], range=[1.0, 0.5]),
            legend=alt.Legend(
                title=None, orient="top", symbolFillColor="#8a8983"
            )
        ),
        tooltip=[
            alt.Tooltip("Data:T", format="%d/%m/%Y"),
            alt.Tooltip("Tipo:N"),
            alt.Tooltip("Stato:N"),
            alt.Tooltip("Importo:Q", title="Importo (EUR)", format=",.2f")
        ]
    )

    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(
        color="#8a8983"
    ).encode(y="y:Q")

    df_oggi = pd.DataFrame({"Data": [pd.Timestamp(oggi)], "Testo": ["oggi"]})

    linea_oggi = alt.Chart(df_oggi).mark_rule(
        color="#8a8983", strokeDash=[4, 4]
    ).encode(x=alt.X("Data:T", scale=asse_x))

    testo_oggi = alt.Chart(df_oggi).mark_text(
        align="left", baseline="top", dx=4, dy=4, color="#8a8983"
    ).encode(
        x=alt.X("Data:T", scale=asse_x),
        y=alt.value(0),
        text="Testo:N"
    )

    return (barre + zero + linea_oggi + testo_oggi).properties(height=280)


# ============================================================
# CAMPI OBBLIGAZIONE (anagrafica)
# ============================================================

def campi_obbligazione(prefisso_key, titolo=None):
    """
    Campi facoltativi per le obbligazioni (scadenza, cedola annua,
    frequenza, cedola variabile), usati per il rendimento a scadenza.
    Restituisce (data_scadenza, cedola_pct, frequenza_cedola,
    cedole_step, indicizzato).
    """
    st.caption("Solo obbligazioni (per il rendimento a scadenza):")

    data_scadenza = st.date_input(
        "Data scadenza",
        value=titolo["data_scadenza"] if titolo is not None else None,
        min_value=date(1990, 1, 1),
        max_value=date(2100, 12, 31),
        format="DD/MM/YYYY",
        key=f"{prefisso_key}_scadenza"
    )

    cedola_pct = st.number_input(
        "Cedola annua %",
        min_value=0.0,
        max_value=100.0,
        step=0.125,
        format="%.3f",
        value=titolo["cedola_pct"] if titolo is not None else None,
        key=f"{prefisso_key}_cedola_pct",
        help="Tasso cedolare annuo lordo sul nominale (0 per gli zero "
             "coupon, con frequenza \"Zero coupon\")."
    )

    frequenze = list(FREQUENZE_CEDOLA)
    frequenza_cedola = st.selectbox(
        "Frequenza cedola",
        frequenze,
        index=frequenze.index(
            titolo["frequenza_cedola"] if titolo is not None else None
        ),
        format_func=FREQUENZE_CEDOLA.get,
        key=f"{prefisso_key}_frequenza"
    )

    cedole_step = st.text_input(
        "Cedola variabile (facoltativa)",
        value=titolo["cedole_step"] if titolo is not None else "",
        placeholder="Es. 1-3: 3,75; 4: 4; 5: 4,75",
        key=f"{prefisso_key}_cedole_step",
        help="Per titoli step-up/step-down: anni di vita del titolo e "
             "cedola annua % di quegli anni, separati da \";\". Gli "
             "anni si contano dall'emissione e l'ultimo termina alla "
             "scadenza. Se compilata, la cedola annua viene presa dal "
             "primo anno."
    )

    indicizzato = st.checkbox(
        "Indicizzato all'inflazione italiana (BTP Italia)",
        value=bool(titolo["indicizzato"]) if titolo is not None else False,
        key=f"{prefisso_key}_indicizzato",
        help="Cedole e rivalutazione del capitale previste con "
             "l'ipotesi di inflazione della pagina Parametri; la cedola "
             "annua è quella reale."
    )

    return data_scadenza, cedola_pct, frequenza_cedola, cedole_step, indicizzato


# ============================================================
# MODULO MOVIMENTO (condiviso da inserimento e modifica)
# ============================================================

# Campi azzerati dopo un inserimento riuscito: data, tipo
# operazione e cambio restano, per velocizzare inserimenti
# in serie. Azzerare quantità/cedola evita anche il doppio
# inserimento con un secondo clic.
CAMPI_DA_AZZERARE = ("qta", "prezzo", "comm", "rateo", "cedola", "ritenuta")


def azzera_campi_movimento(prefisso):
    for nome in CAMPI_DA_AZZERARE:
        st.session_state.pop(f"{prefisso}_{nome}", None)

    # Campi del rimborso a scadenza (key con l'ISIN, vedi campi_movimento)
    for key in [k for k in st.session_state if str(k).startswith(f"{prefisso}_rimb_")]:
        st.session_state.pop(key, None)


def campi_movimento(prefisso, titolo, default=None, n_colonne=3):
    """
    Disegna i campi di un movimento sul titolo indicato, con
    l'anteprima del calcolo, e restituisce i valori inseriti
    (con i nomi dei parametri di inserisci_transazione).
    Il prefisso rende univoche le key dei widget.

    Per un nuovo rimborso a scadenza (default None) data, nominale e
    prezzo partono da scadenza in anagrafica, nominale in portafoglio
    e 100%: questi campi hanno key proprie (con l'ISIN), così i valori
    proposti compaiono quando si sceglie il rimborso.
    """
    nuovo = default is None

    d = {
        "data_it": datetime.today().strftime("%d/%m/%Y"),
        "operazione": "Acquisto",
        "quantita": 0.0,
        "prezzo": 0.0,
        "cambio": 1.0,
        "commissioni": 0.0,
        "rateo": 0.0,
        "cedola": 0.0,
        "ritenuta": 0.0
    }

    if default:
        d.update(default)

    valuta = titolo["valuta"]
    percentuale = bool(titolo["prezzo_percentuale"])

    # Il tipo operazione si legge dallo stato prima di disegnare i
    # campi, perché da esso dipende quali campi mostrare.
    # Il rimborso a scadenza è proposto solo per le obbligazioni
    opzioni = [
        op for op in OPERAZIONI if percentuale or op != RIMBORSO
    ]
    if d["operazione"] not in opzioni:
        opzioni.append(d["operazione"])
    if st.session_state.get(f"{prefisso}_op") not in (None, *opzioni):
        del st.session_state[f"{prefisso}_op"]

    operazione_scelta = st.session_state.get(f"{prefisso}_op", d["operazione"])
    solo_cedola = operazione_scelta == "Cedola/Dividendo"
    rimborso = operazione_scelta == RIMBORSO

    # Key e valori proposti dei campi che cambiano con il rimborso
    key_rimb = f"{prefisso}_rimb_{titolo['isin']}_"

    if rimborso and nuovo:
        if titolo["data_scadenza"] is not None:
            d["data_it"] = titolo["data_scadenza"].strftime("%d/%m/%Y")
        d["quantita"] = quantita_in_portafoglio().get(titolo["isin"], 0.0)
        d["prezzo"] = 100.0

    def key(nome):
        return f"{key_rimb}{nome}" if rimborso else f"{prefisso}_{nome}"

    # Per cedole/dividendi quantità, prezzo, cambio, commissioni e
    # rateo non sono pertinenti: non vengono mostrati e si salvano
    # a zero (cambio 1). Per il rimborso a scadenza non c'è rateo
    # (l'ultima cedola si registra a parte, come Cedola/Dividendo).
    campi = (
        ["data", "op"]
        + (
            [] if solo_cedola
            else ["qta", "prezzo", "cambio", "comm"] + ([] if rimborso else ["rateo"])
        )
        + ["cedola", "ritenuta"]
    )

    # Campi distribuiti in ordine sulle colonne disponibili
    colonne = st.columns(n_colonne)
    posto = {
        campo: colonne[i * n_colonne // len(campi)]
        for i, campo in enumerate(campi)
    }

    v = {
        "quantita": 0.0,
        "prezzo": 0.0,
        "cambio": 1.0,
        "commissioni": 0.0,
        "rateo": 0.0
    }

    with posto["data"]:
        v["data_it"] = st.text_input(
            "Data Operazione (gg/mm/aaaa)",
            value=d["data_it"],
            key=key("data")
        )

    with posto["op"]:
        v["operazione"] = st.selectbox(
            "Tipo Operazione",
            opzioni,
            index=opzioni.index(d["operazione"]),
            key=f"{prefisso}_op"
        )

    if not solo_cedola:

        with posto["qta"]:
            v["quantita"] = st.number_input(
                "Valore nominale" if percentuale else "Quantità",
                min_value=0.0,
                step=100.0,
                value=float(d["quantita"]),
                key=key("qta")
            )

        with posto["prezzo"]:
            v["prezzo"] = st.number_input(
                f"Prezzo (% del nominale, {valuta})"
                if percentuale
                else f"Prezzo in valuta ({valuta})",
                min_value=0.0,
                format="%.5f",
                value=float(d["prezzo"]),
                key=key("prezzo")
            )

        with posto["cambio"]:
            if valuta == "EUR":
                v["cambio"] = st.number_input(
                    "Tasso di Cambio",
                    value=1.0,
                    disabled=True,
                    key=f"{prefisso}_cambio_eur"
                )
            else:
                v["cambio"] = st.number_input(
                    f"Tasso di Cambio ({valuta} per 1 EUR)",
                    min_value=0.0001,
                    format="%.4f",
                    value=max(float(d["cambio"]), 0.0001),
                    key=f"{prefisso}_cambio"
                )

        with posto["comm"]:
            v["commissioni"] = st.number_input(
                "Commissioni operative (EUR)",
                min_value=0.0,
                step=1.0,
                value=float(d["commissioni"]),
                key=f"{prefisso}_comm"
            )

    if not solo_cedola and not rimborso:

        with posto["rateo"]:
            v["rateo"] = st.number_input(
                "Rateo (EUR)",
                step=1.0,
                value=float(d["rateo"]),
                key=f"{prefisso}_rateo"
            )

    with posto["cedola"]:
        v["cedola"] = st.number_input(
            "Cedola / Dividendo lordo (EUR)",
            min_value=0.0,
            step=1.0,
            value=float(d["cedola"]),
            key=f"{prefisso}_cedola"
        )

    with posto["ritenuta"]:
        v["ritenuta"] = st.number_input(
            "Ritenuta / Tasse (EUR)",
            max_value=0.0,
            step=1.0,
            value=min(float(d["ritenuta"]), 0.0),
            key=f"{prefisso}_ritenuta",
            help="Inserisci la ritenuta con segno negativo. "
                 "Esempio: -26.00"
        )

    # ----------------------------------------------------
    # ANTEPRIMA CALCOLO
    # ----------------------------------------------------

    # Le metriche ci sono sempre (con "—" se l'anteprima non è
    # calcolabile): se cambiassero altezza, il pulsante di
    # salvataggio si sposterebbe mentre lo si clicca.
    try:

        importo_preview, totale_preview = calcola_valori_finanziari(
            v["operazione"],
            v["quantita"],
            v["prezzo"],
            v["cambio"],
            v["commissioni"],
            v["rateo"],
            v["cedola"],
            v["ritenuta"],
            prezzo_percentuale=percentuale
        )
        importo_preview = f"{importo_preview:,.2f} €"
        totale_preview = f"{totale_preview:,.2f} €"
        motivo = None

    except ValueError as e:

        importo_preview = totale_preview = "—"
        motivo = f"Anteprima non disponibile: {e}"

    c1, c2 = st.columns(2)

    if solo_cedola:
        c1.metric("Importo netto incassato", totale_preview, help=motivo)

    else:
        c1.metric("Importo operazione", importo_preview, help=motivo)
        c2.metric("Totale valore", totale_preview, help=motivo)

    return v


# ============================================================
# HEADER
# ============================================================

st.title("💼 Gestione Portafoglio Titoli")

st.caption(
    "Anagrafica strumenti, transazioni, cedole/dividendi "
    "e storico delle operazioni."
)

if "_notifica" in st.session_state:
    st.toast(st.session_state.pop("_notifica"), icon="✅")


def salva_inflazione_attesa():
    salva_impostazione(
        "inflazione_attesa_pct", st.session_state["inflazione_attesa_pct"]
    )


tab_home, tab1, tab_rend, tab_flussi, tab_aggr, tab2, tab3, tab4, tab_parametri = st.tabs([
    "🏠 Home",
    "📊 Registro Transazioni",
    "📈 Rendimenti",
    "💶 Flussi di cassa",
    "📥 Flussi aggregati",
    "➕ Registra Movimento",
    "🎫 Anagrafica Titoli",
    "🆕 Nuovo Titolo",
    "⚙️ Parametri"
])


# ============================================================
# TAB HOME
# SINTESI GRAFICA DEL PORTAFOGLIO
# ============================================================

with tab_home:

    st.subheader("🏠 Sintesi del portafoglio")

    df_mov_home = ottieni_movimenti_rendimenti()

    if df_mov_home.empty:

        st.info(
            "Nessun movimento presente nel database: censisci un "
            "titolo e registra i movimenti per vedere la sintesi."
        )

    else:

        tema_home = getattr(st.context.theme, "type", None) or "light"
        df_titoli_home = ottieni_titoli().set_index("isin", drop=False)

        # ----------------------------------------------------
        # COMPOSIZIONE: costo di carico delle posizioni aperte
        # ----------------------------------------------------

        righe_composizione = []

        with st.spinner("Recupero prezzi di mercato..."):
            for isin, movimenti in df_mov_home.groupby("isin", sort=False):

                if isin not in df_titoli_home.index:
                    continue

                titolo = df_titoli_home.loc[isin]
                analisi = analizza_titolo(
                    movimenti,
                    titolo["prezzo_percentuale"],
                    titolo["tassazione_pct"]
                )

                if analisi["aperta"] and analisi["carico_residuo"] > 0:

                    # Valore all'ultimo prezzo di mercato (corso secco,
                    # rateo escluso), in EUR al cambio attuale
                    online = valutazione_online(titolo)
                    valore = None

                    if online["prezzo"] and online["cambio"]:
                        valore = (
                            analisi["quantita_aperta"] * online["prezzo"]
                            * (0.01 if titolo["prezzo_percentuale"] else 1.0)
                            / online["cambio"]
                        )

                    righe_composizione.append({
                        # Valuta accanto al nome per i titoli non in euro
                        "Strumento": titolo["nome_asset"] + (
                            f" ({titolo['valuta']})"
                            if titolo["valuta"] != "EUR" else ""
                        ),
                        "ISIN": isin,
                        "Investito": analisi["carico_residuo"],
                        "Valore": valore,
                        "Prezzo": online["prezzo"],
                        "DataPrezzo": online["data_prezzo"],
                        "Fonte": online["fonte"]
                    })

        col_comp, col_anni = st.columns(2, gap="large")

        with col_comp:

            st.markdown("#### Composizione del portafoglio")

            if righe_composizione:

                df_comp = pd.DataFrame(righe_composizione)
                totale_investito = df_comp["Investito"].sum()
                df_comp["Quota"] = df_comp["Investito"] / totale_investito

                prezzati = df_comp["Valore"].notna()
                valore_mercato = df_comp.loc[prezzati, "Valore"].sum()
                latente = valore_mercato - df_comp.loc[prezzati, "Investito"].sum()

                m1, m2, m3 = st.columns(3)
                m1.metric(
                    "Totale investito",
                    f"{totale_investito:,.0f} €",
                    help="Costo di carico delle posizioni aperte "
                         "(importo + commissioni, al costo medio "
                         "ponderato), in EUR ai cambi di acquisto."
                )
                m2.metric(
                    "Valore di mercato",
                    f"{valore_mercato:,.0f} €" + ("" if prezzati.all() else " *"),
                    help="Quantità × ultimo prezzo (corso secco, rateo "
                         "escluso), in EUR al cambio attuale."
                         + ("" if prezzati.all() else
                            " * Solo i titoli con prezzo disponibile.")
                )
                m3.metric(
                    "Plus/minus latente",
                    f"{latente:+,.0f} €",
                    f"{latente / (valore_mercato - latente):+.1%}"
                    if valore_mercato - latente else None,
                    help="Valore di mercato meno investito, sui titoli "
                         "con prezzo disponibile (prima delle imposte)."
                )

                st.altair_chart(
                    grafico_composizione(df_comp, tema_home),
                    width="stretch"
                )

                st.caption(
                    "Per ogni strumento: investito al costo di carico, con "
                    "la quota % sul totale, e valore all'ultimo prezzo di "
                    "mercato, con la variazione sull'investito. Prezzi "
                    "delle obbligazioni dal MOT di Borsa Italiana (prezzo "
                    "di riferimento), altrimenti da Yahoo Finance; il "
                    "tooltip indica prezzo, data e fonte."
                )

                if not prezzati.all():
                    st.caption(
                        "Prezzo non disponibile: "
                        + ", ".join(df_comp.loc[~prezzati, "Strumento"])
                        + ". Il valore di mercato totale li esclude."
                    )

            else:
                st.info("Nessuna posizione aperta.")

        # ----------------------------------------------------
        # INVESTIMENTI PER ANNO, AL NETTO DEI RIMBORSI
        # ----------------------------------------------------

        with col_anni:

            st.markdown("#### Investimenti netti per anno")

            # Solo capitale: acquisti a importo + commissioni,
            # rimborsi e vendite a importo - commissioni (ratei,
            # cedole e ritenute esclusi)
            df_capitale = df_mov_home[
                df_mov_home["operazione"].isin(["Acquisto", *OPERAZIONI_USCITA])
            ].assign(
                Anno=lambda d: pd.to_datetime(d["data"]).dt.year,
                Acquisti=lambda d: (
                    (d["importo_euro"] + d["commissioni_eur"])
                    .where(d["operazione"] == "Acquisto", 0.0)
                ),
                Disinvestimenti=lambda d: (
                    (d["importo_euro"] - d["commissioni_eur"])
                    .where(d["operazione"] != "Acquisto", 0.0)
                )
            )

            if df_capitale.empty:
                st.info("Nessun acquisto, rimborso o vendita registrato.")

            else:

                df_anni = (
                    df_capitale.groupby("Anno", as_index=False)
                    [["Acquisti", "Disinvestimenti"]].sum()
                )

                # Anni senza movimenti a zero, per non comprimere l'asse
                df_anni = (
                    df_anni.set_index("Anno")
                    .reindex(
                        range(df_anni["Anno"].min(), df_anni["Anno"].max() + 1),
                        fill_value=0.0
                    )
                    .rename_axis("Anno")
                    .reset_index()
                )
                df_anni["Netto"] = df_anni["Acquisti"] - df_anni["Disinvestimenti"]

                st.metric(
                    "Investimento netto complessivo",
                    f"{df_anni['Netto'].sum():,.0f} €",
                    help="Acquisti meno rimborsi e vendite, su tutti "
                         "gli anni."
                )

                st.altair_chart(
                    grafico_investimenti_annui(df_anni, tema_home),
                    width="stretch"
                )

                st.caption(
                    "Investimento netto = acquisti (importo + "
                    "commissioni) − rimborsi e vendite (importo − "
                    "commissioni), in EUR ai cambi delle operazioni. "
                    "Ratei, cedole e ritenute esclusi."
                )

                with st.expander("Dettaglio per anno", expanded=False):
                    st.dataframe(
                        df_anni.rename(columns={
                            "Acquisti": "Acquisti (EUR)",
                            "Disinvestimenti": "Rimborsi e vendite (EUR)",
                            "Netto": "Investimento netto (EUR)"
                        }),
                        hide_index=True,
                        width="stretch",
                        column_config={
                            "Anno": st.column_config.NumberColumn(format="%d"),
                            "Acquisti (EUR)": COLONNA_EURO_INTERI,
                            "Rimborsi e vendite (EUR)": COLONNA_EURO_INTERI,
                            "Investimento netto (EUR)": COLONNA_EURO_INTERI
                        }
                    )

        # ----------------------------------------------------
        # FLUSSI AGGREGATI IN ENTRATA (netti, per anno)
        # ----------------------------------------------------

        st.divider()
        st.markdown("#### Flussi aggregati in entrata")

        oggi_home = date.today()
        df_entrate_home, note_home, senza_previsioni_home = entrate_aggregate(
            df_mov_home, oggi_home
        )

        if df_entrate_home.empty:
            st.info("Nessuna entrata, avvenuta o prevista.")

        else:
            avvenute_home = df_entrate_home["Stato"] == "Avvenuto"
            entro_12_mesi_home = (~avvenute_home) & (
                df_entrate_home["Data"]
                <= pd.Timestamp(aggiungi_mesi(oggi_home, 12))
            )

            c = st.columns(4)
            c[0].metric(
                "Entrate avvenute",
                f"{df_entrate_home.loc[avvenute_home, 'Importo'].sum():,.0f} €"
            )
            c[1].metric(
                "Entrate previste",
                f"{df_entrate_home.loc[~avvenute_home, 'Importo'].sum():,.0f} €"
            )
            c[2].metric(
                "Previste nei prossimi 12 mesi",
                f"{df_entrate_home.loc[entro_12_mesi_home, 'Importo'].sum():,.0f} €"
            )
            c[3].metric(
                "Totale",
                f"{df_entrate_home['Importo'].sum():,.0f} €"
            )

            st.altair_chart(
                grafico_flussi_aggregati(
                    dati_grafico_entrate(df_entrate_home, per_anno=True),
                    oggi_home,
                    per_anno=True,
                    tema=tema_home,
                    formato_importi=",.0f"
                ),
                width="stretch"
            )

            st.caption(
                "Importi netti, per anno. " + NOTA_ENTRATE_AGGREGATE
                + " Per importi lordi, dettaglio mensile o filtro per "
                "tipo di entrata vedi la pagina 📥 Flussi aggregati."
            )

            if senza_previsioni_home:
                st.caption(
                    NOTA_SENZA_PREVISIONI
                    + ", ".join(senza_previsioni_home) + "."
                )


# ============================================================
# TAB 1
# REGISTRO TRANSAZIONI
# ============================================================

with tab1:

    st.subheader("Storico dei Movimenti")

    df_report = ottieni_transazioni()

    if not df_report.empty:

        df_visualizzazione = df_report.copy()

        df_visualizzazione["Data"] = (
            pd.to_datetime(
                df_visualizzazione["Data"]
            ).dt.strftime("%d/%m/%Y")
        )

        st.dataframe(
            df_visualizzazione.style.format(FORMATO_TRANSAZIONI),
            width="stretch",
            height=400,
            hide_index=True
        )

        st.divider()

        # ====================================================
        # MODIFICA
        # ====================================================

        col_mod, col_del = st.columns(2)

        with col_mod:

            with st.expander(
                "✏️ Modifica una transazione"
            ):

                lista_id = df_report["ID"].tolist()

                id_selezionato = st.selectbox(
                    "Seleziona ID",
                    lista_id,
                    key="sel_mod"
                )

                riga = df_report[
                    df_report["ID"] == id_selezionato
                ].iloc[0]

                df_titoli_all = ottieni_titoli()

                mappa_titoli = {
                    etichetta_titolo(row): row
                    for _, row
                    in df_titoli_all.iterrows()
                }

                lista_opzioni = list(
                    mappa_titoli.keys()
                )

                opzione_default = etichetta_titolo({
                    "isin": riga["ISIN"],
                    "nome_asset": riga["Asset"],
                    "valuta": riga["Valuta"]
                })

                index_default = (
                    lista_opzioni.index(
                        opzione_default
                    )
                    if opzione_default in lista_opzioni
                    else 0
                )

                # Le key includono l'ID della transazione
                # selezionata: senza, Streamlit manterrebbe i
                # valori digitati per la transazione precedente.
                prefisso_mod = f"mod_{id_selezionato}"

                titolo_mod = st.selectbox(
                    "Strumento finanziario",
                    lista_opzioni,
                    index=index_default,
                    key=f"{prefisso_mod}_titolo"
                )

                titolo_info = mappa_titoli[titolo_mod]

                valori_mod = campi_movimento(
                    prefisso_mod,
                    titolo_info,
                    default={
                        "data_it": data_sql_to_it(riga["Data"]),
                        "operazione": riga["Operazione"],
                        "quantita": riga["Quantità"],
                        "prezzo": riga["Prezzo Valuta"],
                        "cambio": riga["Cambio"],
                        "commissioni": riga["Commissioni (EUR)"],
                        "rateo": riga["Rateo (EUR)"],
                        "cedola": riga["Cedola (EUR)"],
                        "ritenuta": riga["Ritenuta (EUR)"]
                    },
                    n_colonne=2
                )

                if st.button(
                    "💾 Salva Modifiche",
                    type="primary",
                    key=f"{prefisso_mod}_btn_aggiorna"
                ):

                    try:

                        aggiorna_transazione(
                            id_selezionato,
                            titolo_info["isin"],
                            **valori_mod
                        )

                        notifica(
                            "Transazione modificata correttamente."
                        )

                        st.rerun()

                    except ValueError as e:

                        st.error(str(e))

                    except sqlite3.Error as e:

                        st.error(f"Errore database: {e}")

        # ====================================================
        # ELIMINAZIONE
        # ====================================================

        with col_del:

            with st.expander(
                "🗑️ Elimina una transazione"
            ):

                id_da_eliminare = st.selectbox(
                    "Seleziona ID da eliminare",
                    df_report["ID"].tolist(),
                    key="sel_del"
                )

                riga_del = df_report[
                    df_report["ID"] == id_da_eliminare
                ].iloc[0]

                st.warning(
                    f"Transazione ID {id_da_eliminare}: "
                    f"{riga_del['Operazione']} - "
                    f"{riga_del['Asset']}"
                )

                # Key con suffisso per non ereditare la spunta
                # di conferma da un ID selezionato in precedenza.
                conferma = st.checkbox(
                    "Confermo di voler eliminare definitivamente "
                    "questa transazione.",
                    key=f"conferma_delete_{id_da_eliminare}"
                )

                if st.button(
                    "🗑️ Elimina definitivamente",
                    type="primary",
                    disabled=not conferma,
                    key=f"btn_elimina_tx_{id_da_eliminare}"
                ):

                    try:

                        elimina_transazione(
                            id_da_eliminare
                        )

                        notifica(
                            "Transazione eliminata."
                        )

                        st.rerun()

                    except (ValueError, sqlite3.Error) as e:

                        st.error(str(e))

    else:

        st.info(
            "Nessun movimento presente nel database."
        )


# ============================================================
# TAB RENDIMENTI
# ============================================================

def percentuale(valore):
    return None if valore is None else valore * 100


with tab_rend:

    st.subheader("📈 Rendimento degli investimenti")

    df_mov_rend = ottieni_movimenti_rendimenti()

    if df_mov_rend.empty:

        st.info("Nessun movimento presente nel database.")

    else:

        df_titoli_rend = ottieni_titoli()
        df_titoli_rend = df_titoli_rend[
            df_titoli_rend["isin"].isin(df_mov_rend["isin"])
        ]

        movimenti_per_titolo = {
            isin: gruppo
            for isin, gruppo in df_mov_rend.groupby("isin", sort=False)
        }

        def analizza(titolo, prezzo=None, cambio=None):
            return analizza_titolo(
                movimenti_per_titolo[titolo["isin"]],
                titolo["prezzo_percentuale"],
                titolo["tassazione_pct"],
                prezzo,
                cambio,
                rateo_attuale=rateo_maturato(titolo, date.today())
            )

        # Prima passata senza prezzi: serve a sapere quali
        # posizioni sono ancora aperte e per quale quantità.
        analisi_base = {
            titolo["isin"]: analizza(titolo)
            for _, titolo in df_titoli_rend.iterrows()
        }

        # ----------------------------------------------------
        # VALUTAZIONE POSIZIONI APERTE
        # ----------------------------------------------------

        titoli_aperti = df_titoli_rend[
            [analisi_base[i]["aperta"] for i in df_titoli_rend["isin"]]
        ]

        valutazioni = {}

        if not titoli_aperti.empty:

            col_titolo, col_bottone = st.columns([4, 1])

            with col_titolo:
                st.markdown("#### Valutazione delle posizioni aperte")

            with col_bottone:
                if st.button("🔄 Aggiorna prezzi", key="rend_aggiorna"):
                    ticker_da_isin.clear()
                    quotazione_online.clear()
                    quotazione_borsa_italiana.clear()
                    st.session_state.pop("rend_editor", None)

            righe_valutazione = []

            with st.spinner("Recupero prezzi da Yahoo Finance..."):
                for _, titolo in titoli_aperti.iterrows():
                    online = valutazione_online(titolo)
                    righe_valutazione.append({
                        "ISIN": titolo["isin"],
                        "Strumento": titolo["nome_asset"],
                        "Ticker": online["ticker"],
                        "Quantità": analisi_base[titolo["isin"]]["quantita_aperta"],
                        "Valuta": titolo["valuta"],
                        "Prezzo attuale": online["prezzo"],
                        "Data prezzo": online["data_prezzo"],
                        "Cambio": online["cambio"],
                        "Data cambio": online["data_cambio"],
                        "Fonte prezzo": online["fonte"]
                    })

            st.caption(
                "Prezzo e cambio si possono correggere o inserire "
                "direttamente in tabella (restano validi fino alla "
                "chiusura della pagina). Per le obbligazioni il prezzo "
                "è in % del nominale; il cambio è in unità di valuta "
                "per 1 EUR. Le date indicano l'ultima rilevazione "
                "disponibile: per le obbligazioni quotate sul MOT il "
                "prezzo di riferimento di Borsa Italiana, altrimenti "
                "Yahoo Finance (anche per i cambi)."
            )

            df_valutazione = st.data_editor(
                pd.DataFrame(righe_valutazione),
                key="rend_editor",
                hide_index=True,
                width="stretch",
                disabled=[
                    "ISIN", "Strumento", "Ticker", "Quantità",
                    "Valuta", "Data prezzo", "Data cambio", "Fonte prezzo"
                ],
                column_config={
                    "Quantità": st.column_config.NumberColumn(format="%.2f"),
                    "Prezzo attuale": st.column_config.NumberColumn(
                        min_value=0.0, format="%.4f"
                    ),
                    "Cambio": st.column_config.NumberColumn(
                        min_value=0.0001, format="%.4f"
                    ),
                    "Data prezzo": st.column_config.DateColumn(
                        format="DD/MM/YYYY"
                    ),
                    "Data cambio": st.column_config.DateColumn(
                        format="DD/MM/YYYY"
                    )
                }
            )

            for _, riga in df_valutazione.iterrows():
                prezzo = riga["Prezzo attuale"]
                cambio = 1.0 if riga["Valuta"] == "EUR" else riga["Cambio"]
                valutazioni[riga["ISIN"]] = (
                    None if pd.isna(prezzo) else float(prezzo),
                    None if pd.isna(cambio) else float(cambio)
                )

        # ----------------------------------------------------
        # CALCOLO
        # ----------------------------------------------------

        analisi = {}

        for _, titolo in df_titoli_rend.iterrows():
            prezzo, cambio = valutazioni.get(titolo["isin"], (None, None))
            analisi[titolo["isin"]] = analizza(titolo, prezzo, cambio)

        for _, titolo in df_titoli_rend.iterrows():
            for avviso in analisi[titolo["isin"]]["avvisi"]:
                st.warning(f"{titolo['nome_asset']}: {avviso}")

        non_valutati = [
            titolo["nome_asset"]
            for _, titolo in df_titoli_rend.iterrows()
            if not analisi[titolo["isin"]]["valutata"]
        ]

        # ----------------------------------------------------
        # RIEPILOGO PORTAFOGLIO
        # ----------------------------------------------------

        st.markdown("#### Portafoglio")

        if non_valutati:

            st.warning(
                "Manca il prezzo attuale di: "
                + ", ".join(non_valutati)
                + ". Inseriscilo nella tabella sopra per calcolare "
                "i rendimenti di questi titoli e del portafoglio."
            )

        else:

            investito_tot = sum(a["investito"] for a in analisi.values())
            valore_tot = sum(a["valore_attuale"] for a in analisi.values())
            netto_tot = sum(a["risultato_netto"] for a in analisi.values())
            xirr_tot = xirr([
                flusso
                for a in analisi.values()
                for flusso in a["flussi_netti"]
            ])

            k1, k2, k3, k4 = st.columns(4)

            k1.metric("Capitale investito", f"{investito_tot:,.2f} €")
            k2.metric("Valore attuale", f"{valore_tot:,.2f} €")
            k3.metric(
                "Risultato netto",
                f"{netto_tot:,.2f} €",
                f"{netto_tot / investito_tot:.2%}" if investito_tot else None
            )
            k4.metric(
                "Rendimento annuo netto (XIRR)",
                f"{xirr_tot:.2%}" if xirr_tot is not None else "—"
            )

        # ----------------------------------------------------
        # DETTAGLIO PER TITOLO
        # ----------------------------------------------------

        righe_risultati = []
        righe_indici = []

        for _, titolo in df_titoli_rend.iterrows():

            a = analisi[titolo["isin"]]

            righe_risultati.append({
                "Strumento": titolo["nome_asset"],
                "Stato": "Aperta" if a["aperta"] else "Chiusa",
                "Investito": a["investito"],
                "Valore attuale": a["valore_attuale"],
                "P/L realizzato": a["pl_realizzato"],
                "P/L latente": a["pl_latente"],
                "Cedole e ratei lordi": a["redditi_lordi"],
                "Ritenute": a["ritenute"],
                "Imposte stimate": (
                    None if a["imposte_cg"] is None else -a["imposte_cg"]
                ),
                "Risultato netto": a.get("risultato_netto")
            })

            righe_indici.append({
                "Strumento": titolo["nome_asset"],
                "Durata (anni)": a["anni"],
                "Rend. lordo %": percentuale(a.get("rend_lordo")),
                "Rend. netto %": percentuale(a.get("rend_netto")),
                "XIRR lordo %": percentuale(a.get("xirr_lordo")),
                "XIRR netto %": percentuale(a.get("xirr_netto")),
                "Proventi netti % annuo": percentuale(a.get("proventi_annui")),
                "Var. prezzo in valuta %": percentuale(a.get("var_prezzo_valuta")),
                "Effetto cambio (punti %)": percentuale(a.get("effetto_cambio"))
            })

        st.markdown("#### Risultati in euro")

        st.dataframe(
            pd.DataFrame(righe_risultati),
            hide_index=True,
            width="stretch",
            column_config={
                colonna: COLONNA_EURO
                for colonna in righe_risultati[0]
                if colonna not in ("Strumento", "Stato")
            }
        )

        st.markdown("#### Indici di rendimento")

        st.dataframe(
            pd.DataFrame(righe_indici),
            hide_index=True,
            width="stretch",
            column_config={
                "Durata (anni)": st.column_config.NumberColumn(format="%.2f"),
                **{
                    colonna: COLONNA_PCT
                    for colonna in righe_indici[0]
                    if colonna not in ("Strumento", "Durata (anni)")
                }
            }
        )

        # ----------------------------------------------------
        # OBBLIGAZIONI: RENDIMENTO A SCADENZA
        # ----------------------------------------------------

        righe_obbligazioni = []
        dati_mancanti = []

        for _, titolo in df_titoli_rend.iterrows():

            if not titolo["prezzo_percentuale"]:
                continue

            prezzo, cambio = valutazioni.get(titolo["isin"], (None, None))
            o = analizza_obbligazione(
                titolo, analisi[titolo["isin"]], prezzo, cambio
            )

            if o is None:
                dati_mancanti.append(titolo["nome_asset"])
                continue

            righe_obbligazioni.append({
                "Strumento": titolo["nome_asset"] + (" ⓘ" if o["indicizzato"] else ""),
                "Scadenza": o["scadenza"],
                "Vita residua (anni)": o["anni_residui"],
                "Cedola annua %": o["cedola_corrente"],
                "Prezzo attuale": prezzo,
                "Rateo maturato": o.get("rateo"),
                "YTM lordo %": percentuale(o.get("ytm_lordo")),
                "YTM netto %": percentuale(o.get("ytm_netto")),
                "Rend. a scadenza lordo %": percentuale(o.get("rend_scadenza_lordo")),
                "Rend. a scadenza netto %": percentuale(o.get("rend_scadenza_netto")),
                "Guadagno netto a scadenza": o.get("guadagno_netto_scadenza")
            })

        if righe_obbligazioni or dati_mancanti:

            st.markdown("#### Obbligazioni: rendimento a scadenza")

        if righe_obbligazioni:

            st.dataframe(
                pd.DataFrame(righe_obbligazioni),
                hide_index=True,
                width="stretch",
                column_config={
                    "Scadenza": st.column_config.DateColumn(format="DD/MM/YYYY"),
                    "Vita residua (anni)": st.column_config.NumberColumn(format="%.2f"),
                    "Cedola annua %": st.column_config.NumberColumn(
                        format="%.3f %%",
                        help="Per le cedole variabili, quella in corso."
                    ),
                    "Prezzo attuale": st.column_config.NumberColumn(format="%.4f"),
                    "Rateo maturato": st.column_config.NumberColumn(format="%.4f"),
                    "YTM lordo %": COLONNA_PCT,
                    "YTM netto %": COLONNA_PCT,
                    "Rend. a scadenza lordo %": COLONNA_PCT,
                    "Rend. a scadenza netto %": COLONNA_PCT,
                    "Guadagno netto a scadenza": COLONNA_EURO
                }
            )

            st.caption(
                "**YTM**: rendimento annuo nella valuta del titolo per chi "
                "compra oggi al prezzo attuale (+ rateo, per 100 di "
                "nominale) e tiene fino a scadenza. **Rend. a scadenza**: "
                "rendimento annuo in EUR del tuo investimento, con i "
                "flussi già avvenuti più cedole future e rimborso a 100, "
                "convertiti al cambio attuale (ipotesi: cambio invariato "
                "fino a scadenza). Netto: cedole all'aliquota del titolo "
                "e imposta stimata sulla plusvalenza al rimborso."
            )

            if any(r["Strumento"].endswith(" ⓘ") for r in righe_obbligazioni):
                st.caption(
                    "ⓘ BTP Italia: YTM e rendimento a scadenza sono "
                    "nominali, con cedole e rivalutazione del capitale "
                    "stimate all'inflazione annua del "
                    f"{inflazione_attesa_pct():.2f}% (pagina Parametri)."
                )

        if dati_mancanti:

            st.info(
                "Per il rendimento a scadenza completa data di "
                "scadenza, cedola annua e frequenza in anagrafica: "
                + ", ".join(dati_mancanti)
            )

        with st.expander("ℹ️ Come leggere gli indici"):
            st.markdown(
                """
- **Investito**: somma degli acquisti (controvalore + commissioni).
- **P/L realizzato / latente**: plusvalenza (o minusvalenza) sulla
  parte venduta / ancora in portafoglio, con il metodo del
  **costo medio ponderato**, commissioni incluse.
- **Valore attuale**: per le obbligazioni comprende il rateo
  maturato a oggi.
- **Cedole e ratei lordi**: cedole/dividendi incassati + ratei
  incassati alla vendita − ratei pagati all'acquisto + rateo
  maturato sulle obbligazioni in portafoglio.
- **Ritenute**: ritenute subite, al netto dei crediti d'imposta
  sui ratei pagati all'acquisto.
- **Imposte stimate**: aliquota del titolo ("Tassazione %")
  applicata alle plusvalenze realizzate e latenti e al rateo
  maturato. È una stima: non considera la compensazione con
  minusvalenze.
- **Risultato netto**: P/L + cedole e ratei − ritenute − imposte.
- **Rend. lordo / netto %**: risultato / capitale investito, non
  annualizzato.
- **XIRR**: rendimento annuo composto che tiene conto di **quando**
  sono avvenuti i flussi (money-weighted). È l'indice più adatto a
  confrontare investimenti con durate diverse; su periodi brevi
  (pochi mesi) può risultare molto amplificato.
- **Proventi netti % annuo**: cedole e ratei netti in rapporto al
  capitale investito, per anno di detenzione.
- **Var. prezzo in valuta %**: variazione del capitale misurata
  nella valuta del titolo, senza commissioni.
- **Effetto cambio**: differenza (in punti percentuali) tra la
  variazione del capitale in EUR e quella in valuta: indica quanto
  il cambio ha aggiunto o tolto al rendimento.
- Le posizioni aperte sono valutate a oggi con il prezzo della
  tabella; le chiuse fino alla data dell'ultimo movimento.
                """
            )


# ============================================================
# FLUSSI DI CASSA
# ============================================================

with tab_flussi:

    st.subheader("💶 Flussi di cassa delle obbligazioni")

    df_mov_flussi = ottieni_movimenti_rendimenti()

    if df_mov_flussi.empty:

        st.info("Nessun movimento presente nel database.")

    else:

        oggi_flussi = date.today()

        df_titoli_flussi = ottieni_titoli()
        # Solo obbligazioni con movimenti, dalla scadenza più vicina
        # (senza scadenza in anagrafica in fondo)
        df_titoli_flussi = df_titoli_flussi[
            df_titoli_flussi["isin"].isin(df_mov_flussi["isin"])
            & df_titoli_flussi["prezzo_percentuale"]
        ]
        df_titoli_flussi = df_titoli_flussi.sort_values(
            "data_scadenza",
            key=lambda s: s.map(lambda d: d or date.max),
            kind="stable"
        )

        col_netto, col_aperti, col_rimborsate = st.columns(3)

        with col_netto:
            al_netto = st.toggle(
                "Importi al netto delle imposte",
                value=True,
                key="flussi_netto"
            )

        with col_aperti:
            solo_aperti = st.toggle(
                "Solo posizioni aperte",
                value=False,
                key="flussi_aperti"
            )

        with col_rimborsate:
            n_rimborsate = int(df_titoli_flussi["rimborsata"].sum())
            mostra_rimborsate = st.toggle(
                f"Mostra obbligazioni rimborsate ({n_rimborsate})",
                value=False,
                key="flussi_rimborsate",
                disabled=n_rimborsate == 0
            )

        if not mostra_rimborsate:
            df_titoli_flussi = df_titoli_flussi[~df_titoli_flussi["rimborsata"]]

        colonna_importo = "Netto" if al_netto else "Lordo"

        # Dati di sintesi dei titoli più piccoli delle metriche
        # standard, per stare su una sola riga
        st.html(
            """
            <style>
            [class*="st-key-sintesi_flussi_"] [data-testid="stMetricValue"] {
                font-size: 1.15rem;
            }
            [class*="st-key-sintesi_flussi_"] [data-testid="stMetricLabel"] p {
                font-size: 0.8rem;
            }
            </style>
            """
        )

        st.caption(
            "Entrate sopra lo zero, uscite sotto, raggruppate per mese. "
            "I flussi avvenuti sono quelli registrati; i flussi previsti "
            "(più chiari) sono le cedole future e il rimborso a 100 "
            "della quantità in portafoglio, calcolati per le "
            "obbligazioni con scadenza e cedola in anagrafica. Al netto: "
            "ritenute registrate e, per i flussi previsti, imposte "
            "stimate all'aliquota del titolo. Rendimento totale = saldo "
            "/ uscite; rendimento annuo = XIRR dei flussi (a scadenza "
            "per le obbligazioni in portafoglio)."
        )

        if df_titoli_flussi.empty:
            st.info("Nessuna obbligazione con movimenti registrati.")

        movimenti_per_titolo_flussi = {
            isin: gruppo
            for isin, gruppo in df_mov_flussi.groupby("isin", sort=False)
        }

        for _, titolo in df_titoli_flussi.iterrows():

            movimenti = movimenti_per_titolo_flussi[titolo["isin"]]
            analisi = analizza_titolo(
                movimenti,
                titolo["prezzo_percentuale"],
                titolo["tassazione_pct"],
                oggi=oggi_flussi
            )

            if solo_aperti and not analisi["aperta"]:
                continue

            obbligazione_in_corso = (
                dati_obbligazione_completi(titolo)
                and titolo["data_scadenza"] > oggi_flussi
            )

            # Il cambio serve solo per convertire i flussi previsti
            cambio = None
            note = []

            if analisi["aperta"] and obbligazione_in_corso:

                cambio, nota_cambio = cambio_flussi_previsti(titolo, movimenti)
                if nota_cambio:
                    note.append(nota_cambio)

            elif analisi["aperta"]:
                note.append(
                    "Flussi previsti non calcolati: titolo scaduto "
                    "oppure scadenza e cedola mancanti in anagrafica."
                )

            df_flussi = flussi_cassa_titolo(
                titolo, movimenti, analisi, cambio, oggi_flussi
            )
            df_flussi["Importo"] = df_flussi[colonna_importo]

            importi = df_flussi["Importo"]
            avvenuti = df_flussi["Stato"] == "Avvenuto"

            # I rendimenti hanno senso solo se i flussi sono completi:
            # posizione chiusa, oppure obbligazione con i flussi
            # previsti fino al rimborso
            flussi_completi = not analisi["aperta"] or (~avvenuti).any()
            uscite = -importi[importi < 0].sum()

            rend_totale = (
                importi.sum() / uscite
                if flussi_completi and uscite else None
            )
            rend_annuo = (
                xirr(list(zip(df_flussi["Data"], importi)))
                if flussi_completi else None
            )

            tipo_rend = colonna_importo.lower()

            st.divider()
            st.markdown(
                f"### {titolo['nome_asset']}\n"
                f":blue-badge[{titolo['isin']}] "
                f":gray-badge[{titolo['valuta']}]"
            )

            # Dati di sintesi su una riga, in formato ridotto (CSS
            # in testa al tab)
            with st.container(key=f"sintesi_flussi_{titolo['isin']}"):

                c = st.columns(7)
                c[0].metric("Uscite", f"{uscite:,.2f} €")
                c[1].metric(
                    "Entrate avvenute",
                    f"{importi[avvenuti & (importi > 0)].sum():,.2f} €"
                )
                c[2].metric(
                    "Entrate previste",
                    f"{importi[~avvenuti & (importi > 0)].sum():,.2f} €"
                )
                c[3].metric(
                    "Saldo a scadenza" if (~avvenuti).any() else "Saldo",
                    f"{importi.sum():,.2f} €"
                )
                c[4].metric(
                    f"Rend. totale {tipo_rend}",
                    f"{rend_totale:.2%}" if rend_totale is not None else "—"
                )
                c[5].metric(
                    f"Rend. annuo {tipo_rend} (XIRR)",
                    f"{rend_annuo:.2%}" if rend_annuo is not None else "—"
                )

                if analisi["aperta"] and obbligazione_in_corso:
                    scadenza = titolo["data_scadenza"]
                    mesi_residui = (
                        (scadenza.year - oggi_flussi.year) * 12
                        + scadenza.month - oggi_flussi.month
                        - (scadenza.day < oggi_flussi.day)
                    )
                    anni_res, mesi_res = divmod(mesi_residui, 12)
                    c[6].metric(
                        "Durata residua",
                        f"{anni_res} a {mesi_res} m",
                        help=(
                            f"Scadenza il {scadenza:%d/%m/%Y} "
                            f"({(scadenza - oggi_flussi).days / 365:.2f} anni)"
                        )
                    )

            if not flussi_completi:
                note.append(
                    "Rendimenti non calcolati: mancano i flussi futuri "
                    "della posizione aperta. Vedi il tab Rendimenti, "
                    "che la valuta al prezzo attuale."
                )

            st.altair_chart(
                grafico_flussi(
                    df_flussi,
                    oggi_flussi,
                    getattr(st.context.theme, "type", None) or "light"
                ),
                width="stretch"
            )

            for nota in note:
                st.caption(nota)

            with st.expander("Dettaglio flussi"):
                st.dataframe(
                    df_flussi[["Data", "Tipo", "Stato", "Importo"]]
                    .sort_values("Data")
                    .rename(columns={"Importo": "Importo (EUR)"}),
                    hide_index=True,
                    width="stretch",
                    column_config={
                        "Data": st.column_config.DateColumn(
                            format="DD/MM/YYYY"
                        ),
                        "Importo (EUR)": COLONNA_EURO
                    }
                )


# ============================================================
# TAB FLUSSI AGGREGATI
# ============================================================

with tab_aggr:

    st.subheader("📥 Flussi aggregati in entrata")

    df_mov_aggr = ottieni_movimenti_rendimenti()

    if df_mov_aggr.empty:

        st.info("Nessun movimento presente nel database.")

    else:

        oggi_aggr = date.today()
        categorie_entrate = list(dict.fromkeys(CATEGORIE_ENTRATE.values()))

        col_netto, col_periodo, col_categorie = st.columns([1, 1, 2])

        with col_netto:
            al_netto_aggr = st.toggle(
                "Importi al netto delle imposte",
                value=True,
                key="aggr_netto"
            )

        with col_periodo:
            per_anno = st.radio(
                "Raggruppa per",
                ["Anno", "Mese"],
                horizontal=True,
                key="aggr_periodo"
            ) == "Anno"

        with col_categorie:
            categorie_scelte = st.multiselect(
                "Tipi di entrata",
                categorie_entrate,
                default=categorie_entrate,
                key="aggr_categorie"
            )

        df_aggr, note_aggr, senza_previsioni = entrate_aggregate(
            df_mov_aggr, oggi_aggr, al_netto_aggr
        )
        df_aggr = df_aggr[df_aggr["Categoria"].isin(categorie_scelte)]

        st.caption(NOTA_ENTRATE_AGGREGATE)

        if df_aggr.empty:

            st.info("Nessuna entrata per i tipi selezionati.")

        else:

            avvenuti = df_aggr["Stato"] == "Avvenuto"
            entro_12_mesi = (~avvenuti) & (
                df_aggr["Data"] <= pd.Timestamp(aggiungi_mesi(oggi_aggr, 12))
            )

            c = st.columns(4)
            c[0].metric(
                "Entrate avvenute",
                f"{df_aggr.loc[avvenuti, 'Importo'].sum():,.2f} €"
            )
            c[1].metric(
                "Entrate previste",
                f"{df_aggr.loc[~avvenuti, 'Importo'].sum():,.2f} €"
            )
            c[2].metric(
                "Previste nei prossimi 12 mesi",
                f"{df_aggr.loc[entro_12_mesi, 'Importo'].sum():,.2f} €"
            )
            c[3].metric(
                "Totale",
                f"{df_aggr['Importo'].sum():,.2f} €"
            )

            df_grafico = dati_grafico_entrate(df_aggr, per_anno)

            st.altair_chart(
                grafico_flussi_aggregati(
                    df_grafico,
                    oggi_aggr,
                    per_anno,
                    getattr(st.context.theme, "type", None) or "light"
                ),
                width="stretch"
            )

            if senza_previsioni:
                st.caption(
                    NOTA_SENZA_PREVISIONI + ", ".join(senza_previsioni) + "."
                )

            for nota in note_aggr:
                st.caption(nota)

            with st.expander("Riepilogo per periodo"):
                df_aggr["Periodo "] = (
                    df_aggr["Data"].dt.strftime("%Y")
                    if per_anno
                    else df_aggr["Data"].dt.strftime("%Y-%m")
                )
                riepilogo = df_aggr.pivot_table(
                    index="Periodo ",
                    columns="Categoria",
                    values="Importo",
                    aggfunc="sum",
                    fill_value=0.0
                )
                riepilogo = riepilogo[
                    [k for k in categorie_entrate if k in riepilogo.columns]
                ]
                riepilogo["Totale"] = riepilogo.sum(axis=1)
                riepilogo["di cui previsto"] = (
                    df_aggr[~avvenuti].groupby("Periodo ")["Importo"].sum()
                    .reindex(riepilogo.index, fill_value=0.0)
                )
                st.dataframe(
                    riepilogo.reset_index().rename(
                        columns={"Periodo ": "Anno" if per_anno else "Mese"}
                    ),
                    hide_index=True,
                    width="stretch",
                    column_config={
                        col: COLONNA_EURO
                        for col in [*categorie_entrate, "Totale", "di cui previsto"]
                    }
                )

            with st.expander("Dettaglio flussi"):
                st.dataframe(
                    df_aggr[["Data", "Strumento", "ISIN", "Tipo", "Stato", "Importo"]]
                    .sort_values("Data")
                    .rename(columns={"Importo": "Importo (EUR)"}),
                    hide_index=True,
                    width="stretch",
                    column_config={
                        "Data": st.column_config.DateColumn(format="DD/MM/YYYY"),
                        "Importo (EUR)": COLONNA_EURO
                    }
                )


# ============================================================
# TAB 2
# REGISTRA MOVIMENTO
# ============================================================

with tab2:

    st.subheader(
        "Inserisci una nuova operazione finanziaria"
    )

    df_titoli = ottieni_titoli()

    if df_titoli.empty:

        st.warning(
            "Per registrare un movimento devi prima "
            "censire almeno un titolo nel tab "
            "'Nuovo Titolo'."
        )

    else:

        # Obbligazioni scadute con nominale ancora in portafoglio:
        # manca la registrazione del rimborso.
        in_portafoglio = quantita_in_portafoglio()
        oggi_tx = date.today()
        scadute = [
            titolo
            for _, titolo in df_titoli.iterrows()
            if titolo["prezzo_percentuale"]
            and titolo["data_scadenza"] is not None
            and titolo["data_scadenza"] <= oggi_tx
            and in_portafoglio.get(titolo["isin"], 0.0) > 1e-9
        ]

        if scadute:
            st.warning(
                "Obbligazioni scadute ancora in portafoglio: registra "
                f"il movimento \"{RIMBORSO}\" (e l'ultima cedola come "
                "Cedola/Dividendo).\n\n"
                + "\n".join(
                    f"- {etichetta_titolo(t)}: scaduta il "
                    f"{t['data_scadenza']:%d/%m/%Y}, nominale "
                    f"{in_portafoglio[t['isin']]:,.2f}"
                    for t in scadute
                )
            )

        mappa_titoli = {
            etichetta_titolo(row): row
            for _, row in df_titoli.iterrows()
        }

        opzione_scelta = st.selectbox(
            "Strumento finanziario",
            list(mappa_titoli.keys()),
            key="tx_titolo"
        )

        titolo_info = mappa_titoli[
            opzione_scelta
        ]

        valori_tx = campi_movimento("tx", titolo_info)

        # ----------------------------------------------------
        # SALVATAGGIO
        # ----------------------------------------------------

        if st.button(
            "💾 Salva Movimento nel Database",
            type="primary",
            key="btn_salva_tx"
        ):

            try:

                inserisci_transazione(
                    titolo_info["isin"],
                    **valori_tx
                )

                notifica(
                    "Operazione registrata nel database!"
                )

                azzera_campi_movimento("tx")

                st.rerun()

            except ValueError as e:

                st.error(str(e))

            except sqlite3.Error as e:

                st.error(
                    f"Errore database: {e}"
                )


# ============================================================
# TAB 3
# ANAGRAFICA TITOLI
# ============================================================

with tab3:

    st.subheader("📚 Gestione Anagrafica Titoli")
    st.caption(
        "Da questa sezione puoi modificare ed eliminare gli "
        "strumenti già censiti e registrare i movimenti "
        "direttamente sul titolo selezionato. Per censire un "
        "titolo nuovo usa il tab 'Nuovo Titolo'."
    )

    # --------------------------------------------------------
    # ELENCO TITOLI
    # --------------------------------------------------------

    df_anagrafica = ottieni_titoli()

    if df_anagrafica.empty:

        st.info(
            "Nessun titolo censito. Vai al tab '🆕 Nuovo Titolo' "
            "per aggiungerne uno."
        )

    else:

        col_search, col_count = st.columns([4, 1])

        with col_search:
            ricerca = st.text_input(
                "🔎 Cerca per ISIN o descrizione",
                placeholder="Es. XS2408944242 oppure EBRD",
                key="ricerca_anagrafica"
            ).strip().lower()

        df_elenco = df_anagrafica.copy()

        if ricerca:
            df_elenco = df_elenco[
                df_elenco["isin"].str.lower().str.contains(ricerca, na=False, regex=False)
                | df_elenco["nome_asset"].str.lower().str.contains(ricerca, na=False, regex=False)
            ]

        with col_count:
            st.metric("Titoli", len(df_elenco))

        # Cliccando una cella (o il selettore di riga) il titolo di
        # quella riga diventa il titolo da gestire. La key dipende
        # dalla ricerca e da un contatore incrementato dopo ogni
        # modifica del titolo: in entrambi i casi la selezione riparte
        # vuota, perché le posizioni delle righe possono cambiare.
        versione_griglia = st.session_state.get("_anagrafica_versione_griglia", 0)
        evento_griglia = st.dataframe(
            df_elenco,
            width="stretch",
            hide_index=True,
            column_config=COLONNE_TITOLI,
            on_select="rerun",
            selection_mode=["single-cell", "single-row"],
            key=f"anagrafica_griglia_{ricerca}_{versione_griglia}"
        )

        selezione = evento_griglia.selection
        righe_selezionate = list(selezione.rows) or [
            riga for riga, _ in selezione.cells
        ]

        # Titolo attivo: quello della riga selezionata; senza
        # selezione l'ultimo scelto (se ancora nell'elenco), altrimenti
        # il primo della griglia.
        if righe_selezionate and righe_selezionate[0] < len(df_elenco):
            st.session_state["_anagrafica_isin_attivo"] = (
                df_elenco.iloc[righe_selezionate[0]]["isin"]
            )

        if df_elenco.empty:
            st.warning("Nessun titolo corrisponde alla ricerca.")
        else:

            st.divider()

            # ------------------------------------------------
            # TITOLO ATTIVO (dalla griglia)
            # ------------------------------------------------

            isin_attivo = st.session_state.get("_anagrafica_isin_attivo")
            righe_attive = df_elenco[df_elenco["isin"] == isin_attivo]

            if righe_attive.empty:
                st.caption(
                    "Clicca un titolo nella griglia per vederne il dettaglio."
                )
                righe_attive = df_elenco.iloc[:1]

            titolo = righe_attive.iloc[0]
            isin_selezionato = titolo["isin"]

            # Suffisso comune per tutte le key, così i campi si
            # aggiornano correttamente quando si cambia titolo.
            suf_titolo = f"_{isin_selezionato}"

            # ------------------------------------------------
            # DATI E OPERAZIONI SUL TITOLO
            # ------------------------------------------------

            col_info, col_edit, col_delete = st.columns([2, 2, 2])

            with col_info:
                st.markdown("### ℹ️ Dati titolo")
                st.write(f"**ISIN:** {titolo['isin']}")
                st.write(f"**Descrizione:** {titolo['nome_asset']}")
                st.write(f"**Valuta:** {titolo['valuta']}")
                st.write(f"**Prezzo:** {TIPI_PREZZO[bool(titolo['prezzo_percentuale'])]}")
                st.write(f"**Tassazione:** {titolo['tassazione_pct']:.2f} %")

                if titolo["data_scadenza"]:
                    st.write(f"**Scadenza:** {titolo['data_scadenza']:%d/%m/%Y}")

                if titolo["indicizzato"]:
                    st.write("**Indicizzazione:** inflazione italiana (BTP Italia)")

                if titolo["rimborsata"]:
                    st.write("**Stato:** :green-badge[Rimborsata]")

                if titolo["frequenza_cedola"] == 0:
                    st.write("**Cedola:** zero coupon")

                elif titolo["cedole_step"]:
                    st.write(
                        "**Cedola variabile** "
                        f"{FREQUENZE_CEDOLA[titolo['frequenza_cedola']].lower()}:"
                    )
                    st.markdown("\n".join(
                        f"- anno {da}: {cedola:.3f} %" if da == a
                        else f"- anni {da}-{a}: {cedola:.3f} %"
                        for da, a, cedola in leggi_cedole_step(titolo["cedole_step"])
                    ))

                elif titolo["cedola_pct"] is not None:
                    st.write(
                        f"**Cedola:** {titolo['cedola_pct']:.3f} % "
                        f"{FREQUENZE_CEDOLA[titolo['frequenza_cedola']].lower()}"
                    )

                if not valida_isin(titolo["isin"]):
                    st.warning(
                        "L'ISIN di questo titolo non è nel formato "
                        "standard (12 caratteri alfanumerici)."
                    )

                df_movimenti_titolo = ottieni_transazioni_titolo(isin_selezionato)

                st.metric(
                    "Movimenti registrati",
                    len(df_movimenti_titolo)
                )

            with col_edit:
                st.markdown("### ✏️ Modifica titolo")

                with st.form(f"form_modifica_titolo{suf_titolo}"):

                    modifica_isin = st.text_input(
                        "Codice ISIN",
                        value=titolo["isin"],
                        key=f"modifica_isin{suf_titolo}"
                    ).strip().upper()

                    modifica_nome = st.text_input(
                        "Nome Strumento / Descrizione",
                        value=titolo["nome_asset"],
                        key=f"modifica_nome{suf_titolo}"
                    ).strip()

                    indice_valuta = (
                        VALUTE.index(titolo["valuta"])
                        if titolo["valuta"] in VALUTE
                        else 0
                    )

                    modifica_valuta = st.selectbox(
                        "Valuta",
                        VALUTE,
                        index=indice_valuta,
                        key=f"modifica_valuta{suf_titolo}"
                    )

                    modifica_percentuale = st.selectbox(
                        "Tipo di prezzo",
                        list(TIPI_PREZZO),
                        index=int(bool(titolo["prezzo_percentuale"])),
                        format_func=TIPI_PREZZO.get,
                        key=f"modifica_percentuale{suf_titolo}"
                    )

                    modifica_tassazione = st.number_input(
                        "Tassazione %",
                        min_value=0.0,
                        max_value=100.0,
                        step=0.5,
                        format="%.2f",
                        value=float(titolo["tassazione_pct"]),
                        key=f"modifica_tassazione{suf_titolo}",
                        help="Aliquota su capital gain e cedole/dividendi "
                             "(es. 26 ordinaria, 12,5 titoli di Stato)."
                    )

                    (
                        modifica_scadenza,
                        modifica_cedola_pct,
                        modifica_frequenza,
                        modifica_cedole_step,
                        modifica_indicizzato
                    ) = campi_obbligazione(f"modifica{suf_titolo}", titolo)

                    if len(df_movimenti_titolo) > 0:
                        st.caption(
                            "Il titolo ha movimenti registrati: "
                            "cambiando il tipo di prezzo vengono "
                            "ricalcolati automaticamente, cambiando "
                            "la valuta no."
                        )

                    salva_titolo = st.form_submit_button(
                        "💾 Salva modifiche",
                        type="primary"
                    )

                if salva_titolo:

                    successo, messaggio = aggiorna_titolo(
                        isin_selezionato,
                        modifica_isin,
                        modifica_nome,
                        modifica_valuta,
                        modifica_percentuale,
                        modifica_tassazione,
                        modifica_scadenza,
                        modifica_cedola_pct,
                        modifica_frequenza,
                        modifica_cedole_step,
                        modifica_indicizzato
                    )

                    if successo:
                        notifica(messaggio)
                        # Resta sul titolo modificato (anche con ISIN
                        # o nome cambiati, che spostano le righe)
                        st.session_state["_anagrafica_isin_attivo"] = (
                            modifica_isin.strip().upper()
                        )
                        st.session_state["_anagrafica_versione_griglia"] = (
                            versione_griglia + 1
                        )
                        st.rerun()
                    else:
                        st.error(messaggio)

            with col_delete:
                st.markdown("### 🗑️ Elimina titolo")

                st.warning(
                    "L'eliminazione è consentita solo se il titolo "
                    "non ha movimenti collegati."
                )

                # Key con suffisso per non ereditare la spunta di
                # conferma da un titolo selezionato in precedenza.
                conferma_eliminazione = st.checkbox(
                    "Confermo l'eliminazione definitiva",
                    key=f"conferma_elimina_titolo{suf_titolo}"
                )

                if st.button(
                    "🗑️ Elimina titolo",
                    type="primary",
                    disabled=not conferma_eliminazione,
                    key=f"btn_elimina_titolo{suf_titolo}"
                ):

                    successo, messaggio = elimina_titolo(
                        isin_selezionato
                    )

                    if successo:
                        notifica(messaggio)
                        st.rerun()
                    else:
                        st.error(messaggio)

            st.divider()

            # ------------------------------------------------
            # REGISTRA MOVIMENTO SUL TITOLO SELEZIONATO
            # ------------------------------------------------

            st.subheader(
                f"➕ Registra movimento — {titolo['nome_asset']}"
            )

            with st.expander(
                "Apri il modulo per registrare un movimento",
                expanded=True
            ):

                prefisso_anag = f"anag{suf_titolo}"

                valori_anag = campi_movimento(prefisso_anag, titolo)

                if st.button(
                    "💾 Registra movimento",
                    type="primary",
                    key=f"btn_anag_salva_movimento{suf_titolo}"
                ):

                    try:

                        inserisci_transazione(
                            isin_selezionato,
                            **valori_anag
                        )

                        notifica(
                            "Movimento registrato correttamente."
                        )

                        azzera_campi_movimento(prefisso_anag)

                        st.rerun()

                    except ValueError as e:
                        st.error(str(e))

                    except sqlite3.Error as e:
                        st.error(f"Errore database: {e}")

            # ------------------------------------------------
            # STORICO DEL TITOLO
            # ------------------------------------------------

            st.divider()
            st.subheader("📜 Storico movimenti del titolo")

            if df_movimenti_titolo.empty:

                st.info(
                    "Nessun movimento registrato per questo titolo."
                )

            else:

                df_storico = df_movimenti_titolo.copy()

                df_storico["Data"] = (
                    pd.to_datetime(
                        df_storico["Data"]
                    ).dt.strftime("%d/%m/%Y")
                )

                st.dataframe(
                    df_storico.style.format(FORMATO_TRANSAZIONI),
                    width="stretch",
                    height=300,
                    hide_index=True
                )


# ============================================================
# TAB 4
# NUOVO TITOLO
# ============================================================

with tab4:

    st.subheader("🆕 Censisci un nuovo titolo")
    st.caption(
        "Aggiungi un nuovo strumento finanziario all'anagrafica "
        "prima di poter registrare movimenti su di esso."
    )

    # L'ISIN sta fuori dal form: alla sua modifica i dati
    # dell'anagrafica vengono cercati sul web e precompilati
    nuovo_isin_input = st.text_input(
        "Codice ISIN",
        placeholder="Es. XS2408944242",
        max_chars=12,
        key="nuovo_titolo_isin",
        on_change=compila_anagrafica_da_isin,
        help="Premi Invio: nome, valuta, tipo di prezzo, tassazione "
             "e dati della cedola vengono cercati sul web "
             "(OpenFIGI, Yahoo Finance) e restano modificabili."
    )

    esito_ricerca = st.session_state.pop("_esito_anagrafica", None)

    if esito_ricerca:
        trovati, avvisi = esito_ricerca

        if trovati:
            st.success(
                "Dati trovati sul web e precompilati: verificali "
                "prima di registrare il titolo."
            )

        for avviso in avvisi:
            st.warning(avviso)

    if "nuovo_titolo_tassazione" not in st.session_state:
        st.session_state["nuovo_titolo_tassazione"] = TASSAZIONE_DEFAULT

    with st.form("form_nuovo_titolo"):

        col1, col2 = st.columns(2)

        with col1:
            nuovo_nome_input = st.text_input(
                "Nome Strumento / Descrizione",
                placeholder="Es. EBRD 2028",
                key="nuovo_titolo_nome"
            )

        with col2:
            nuova_valuta_input = st.selectbox(
                "Valuta",
                VALUTE,
                key="nuovo_titolo_valuta"
            )

            nuovo_percentuale_input = st.selectbox(
                "Tipo di prezzo",
                list(TIPI_PREZZO),
                format_func=TIPI_PREZZO.get,
                key="nuovo_titolo_percentuale",
                help="Le obbligazioni sono quotate in percentuale "
                     "del valore nominale (es. 98,50)."
            )

            nuova_tassazione_input = st.number_input(
                "Tassazione %",
                min_value=0.0,
                max_value=100.0,
                step=0.5,
                format="%.2f",
                key="nuovo_titolo_tassazione",
                help="Aliquota su capital gain e cedole/dividendi "
                     "(es. 26 ordinaria, 12,5 titoli di Stato)."
            )

        with col1:
            (
                nuova_scadenza_input,
                nuova_cedola_pct_input,
                nuova_frequenza_input,
                nuove_cedole_step_input,
                nuovo_indicizzato_input
            ) = campi_obbligazione("nuovo_titolo")

        submit_nuovo_titolo = st.form_submit_button(
            "💾 Registra Titolo",
            type="primary"
        )

    if submit_nuovo_titolo:

        successo, messaggio = inserisci_titolo(
            nuovo_isin_input,
            nuovo_nome_input,
            nuova_valuta_input,
            nuovo_percentuale_input,
            nuova_tassazione_input,
            nuova_scadenza_input,
            nuova_cedola_pct_input,
            nuova_frequenza_input,
            nuove_cedole_step_input,
            nuovo_indicizzato_input
        )

        if successo:
            notifica(messaggio)

            for chiave in CAMPI_NUOVO_TITOLO:
                st.session_state.pop(f"nuovo_titolo_{chiave}", None)

            st.rerun()
        else:
            st.error(messaggio)

    st.divider()

    df_titoli_esistenti = ottieni_titoli()

    if not df_titoli_esistenti.empty:
        st.caption(f"Titoli già censiti: {len(df_titoli_esistenti)}")
        st.dataframe(
            df_titoli_esistenti,
            width="stretch",
            hide_index=True,
            column_config=COLONNE_TITOLI
        )


# ============================================================
# TAB PARAMETRI
# ============================================================

with tab_parametri:

    st.subheader("⚙️ Parametri")
    st.caption(
        "Ipotesi usate nei calcoli dell'applicazione. I valori sono "
        "salvati nel database e valgono per tutte le pagine."
    )

    col_parametro, _ = st.columns([1, 2])

    with col_parametro:
        st.number_input(
            "Inflazione annua attesa % (BTP Italia)",
            min_value=-5.0,
            max_value=20.0,
            step=0.1,
            format="%.2f",
            value=inflazione_attesa_pct(),
            key="inflazione_attesa_pct",
            on_change=salva_inflazione_attesa,
            help="Usata per stimare cedole e rivalutazione del capitale "
                 "future dei titoli indicizzati all'inflazione italiana, "
                 "nei flussi previsti e nel rendimento a scadenza."
        )

"""
Backend Flask dell'anagrafica pazienti.

Tutto gira in locale: il database SQLite (anagrafica.db) vive accanto a
questo file e i dati identificativi non lasciano mai il PC. L'unico dato
pensato per essere condiviso con un futuro backend cloud e' l'ID paziente
(un UUID4, che da solo non rivela nulla sull'identita' della persona).
"""

import logging
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Flask, g, jsonify, render_template, request, send_from_directory
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

import config

log = logging.getLogger(__name__)

# Percorso del DB anagrafico (in locale = cartella progetto; su Server EU = AMBU_DATA_DIR).
DB_PATH = config.ANAGRAFICA_DB

app = Flask(__name__)
app.secret_key = config.SECRET_KEY
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=config.COOKIE_SECURE,
    PERMANENT_SESSION_LIFETIME=timedelta(minutes=config.SESSION_TIMEOUT_MINUTES),
    MAX_CONTENT_LENGTH=25 * 1024 * 1024,  # max 25 MB per allegati PDF / template Word
)

if config.TRUST_PROXY:
    # Dietro reverse proxy HTTPS (Caddy / Nginx): legge schema HTTPS e IP client reale
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)


# ---------------------------------------------------------------------------
# Gestione del database
# ---------------------------------------------------------------------------

def get_db():
    """Restituisce la connessione SQLite (WAL) della richiesta corrente."""
    if "db" not in g:
        g.db = config.connetti_sqlite(DB_PATH)
    return g.db


@app.teardown_appcontext
def close_db(exception):
    """Chiude la connessione al termine di ogni richiesta."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.after_request
def imposta_headers_sicurezza(risposta):
    """Disabilita la cache per le API e aggiunge gli header di sicurezza HTTP."""
    if request.path.startswith("/api/"):
        risposta.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        risposta.headers["Pragma"] = "no-cache"
        risposta.headers["Expires"] = "0"
    risposta.headers.setdefault("X-Content-Type-Options", "nosniff")
    risposta.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    risposta.headers.setdefault("Referrer-Policy", "same-origin")
    if config.COOKIE_SECURE:
        risposta.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return risposta


def init_db():
    """Crea la tabella pazienti se non esiste e aggiorna lo schema."""
    conn = config.connetti_sqlite(DB_PATH)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pazienti (
                id             TEXT PRIMARY KEY,
                nome           TEXT NOT NULL,
                cognome        TEXT NOT NULL,
                data_nascita   TEXT NOT NULL,
                sesso          TEXT,
                codice_fiscale TEXT,
                luogo_nascita  TEXT,
                indirizzo      TEXT,
                telefono       TEXT,
                email          TEXT,
                consenso       TEXT,
                data_consenso  TEXT,
                creato_il      TEXT NOT NULL,
                eliminato_il   TEXT
            )
            """
        )

        # Mini-migrazione: se il DB e' stato creato da una versione
        # precedente dell'app, alcune colonne non esistono ancora e vanno
        # aggiunte senza toccare i dati.
        colonne = {riga[1] for riga in conn.execute("PRAGMA table_info(pazienti)")}
        da_aggiungere = [
            "eliminato_il", "luogo_nascita", "indirizzo", "telefono", "email",
            "sesso", "consenso", "data_consenso",
        ]
        for colonna in da_aggiungere:
            if colonna not in colonne:
                conn.execute(f"ALTER TABLE pazienti ADD COLUMN {colonna} TEXT")
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Gestione degli errori imprevisti
# ---------------------------------------------------------------------------

@app.errorhandler(Exception)
def errore_non_gestito(errore):
    """Paracadute per qualunque errore non previsto.

    Senza questo handler Flask risponderebbe con una pagina HTML di
    errore che il nostro JavaScript non sa interpretare. Qui invece:
    1. scriviamo l'errore completo (con traceback) in app.log
    2. rispondiamo con lo stesso formato JSON degli altri errori
    """
    # Le HTTPException (404, 405...) sono risposte normali gia' gestite:
    # lasciamole passare cosi' come sono.
    if isinstance(errore, HTTPException):
        return errore

    log.exception("errore non gestito durante la richiesta %s", request.path)
    return jsonify(
        {"errore": "errore interno dell'applicazione (dettagli in app.log)"}
    ), 500


# ---------------------------------------------------------------------------
# Pagina principale
# ---------------------------------------------------------------------------

@app.get("/")
def index():
    """Serve la pagina HTML dell'interfaccia."""
    return render_template("index.html")


@app.get("/health")
def healthcheck():
    """Endpoint di controllo stato per Docker / Reverse Proxy (senza dati sensibili)."""
    return jsonify({"status": "ok"})


@app.get("/manifest.json")
def pwa_manifest():
    """Serve il manifest PWA per consentire l'installazione da browser PC (Edge/Chrome)."""
    return send_from_directory(Path(__file__).parent / "static", "manifest.json", mimetype="application/manifest+json")


# ---------------------------------------------------------------------------
# API pazienti
# ---------------------------------------------------------------------------

@app.get("/api/pazienti")
def cerca_pazienti():
    """Cerca pazienti per nome o cognome.

    Esempio: GET /api/pazienti?q=ros
    Senza parametro q restituisce gli ultimi pazienti inseriti.
    """
    q = request.args.get("q", "").strip()
    db = get_db()
    if q:
        # LIKE con % prima e dopo = "contiene". Il ? e' un segnaposto:
        # il valore viene passato a parte, mai concatenato nella query,
        # per evitare SQL injection.
        pattern = f"%{q}%"
        righe = db.execute(
            """
            SELECT * FROM pazienti
            WHERE (nome LIKE ? OR cognome LIKE ?) AND eliminato_il IS NULL
            ORDER BY cognome, nome
            LIMIT 50
            """,
            (pattern, pattern),
        ).fetchall()
    else:
        righe = db.execute(
            """
            SELECT * FROM pazienti
            WHERE eliminato_il IS NULL
            ORDER BY creato_il DESC LIMIT 50
            """
        ).fetchall()

    # sqlite3.Row -> dict, cosi' jsonify puo' convertirlo in JSON.
    return jsonify([dict(r) for r in righe])


@app.get("/api/pazienti/<id_paziente>")
def dettaglio_paziente(id_paziente):
    """Restituisce un singolo paziente dato il suo ID.

    Esempio: GET /api/pazienti/6af83d7f-1b1d-44f0-828a-85161ed3cd2a
    Se l'ID non esiste risponde 404 (Not Found), lo standard HTTP.
    """
    riga = get_db().execute(
        "SELECT * FROM pazienti WHERE id = ?", (id_paziente,)
    ).fetchone()
    if riga is None:
        return jsonify({"errore": "paziente non trovato"}), 404
    return jsonify(dict(riga))


# Struttura del CF: 6 lettere (cognome+nome), 2 cifre (anno), 1 lettera
# (mese), 2 cifre (giorno), 4 caratteri (codice comune), 1 lettera di
# controllo. Le classi [0-9LMNPQRSTUV] ammettono anche l'"omocodia":
# quando due persone avrebbero lo stesso CF, l'Agenzia delle Entrate
# sostituisce alcune cifre con lettere.
_STRUTTURA_CF = re.compile(
    r"^[A-Z]{6}[0-9LMNPQRSTUV]{2}[ABCDEHLMPRST][0-9LMNPQRSTUV]{2}"
    r"[A-Z][0-9LMNPQRSTUV]{3}[A-Z]$"
)

# Tabelle ufficiali per il carattere di controllo: a ogni carattere
# corrisponde un valore, diverso a seconda che occupi una posizione
# dispari o pari (contando da 1).
_CF_DISPARI = {
    "0": 1, "1": 0, "2": 5, "3": 7, "4": 9, "5": 13, "6": 15, "7": 17,
    "8": 19, "9": 21, "A": 1, "B": 0, "C": 5, "D": 7, "E": 9, "F": 13,
    "G": 15, "H": 17, "I": 19, "J": 21, "K": 2, "L": 4, "M": 18, "N": 20,
    "O": 11, "P": 3, "Q": 6, "R": 8, "S": 12, "T": 14, "U": 16, "V": 10,
    "W": 22, "X": 25, "Y": 24, "Z": 23,
}
_CF_PARI = {c: i for i, c in enumerate("0123456789")}
_CF_PARI.update({c: i for i, c in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ")})


def _codice_fiscale_valido(cf):
    """True se il CF ha struttura e carattere di controllo corretti.

    Non garantisce che il CF "esista" davvero, ma smaschera quasi tutti
    gli errori di battitura: l'ultima lettera e' calcolata dalle prime 15,
    quindi cambiarne una a caso rompe il conto.
    """
    if not _STRUTTURA_CF.match(cf):
        return False
    somma = sum(
        (_CF_DISPARI if posizione % 2 == 1 else _CF_PARI)[carattere]
        # enumerate parte da 1: le posizioni del CF si contano da 1.
        for posizione, carattere in enumerate(cf[:15], start=1)
    )
    controllo_atteso = chr(ord("A") + somma % 26)
    return cf[15] == controllo_atteso


def _valida_dati_paziente(dati):
    """Estrae e valida i campi del paziente da un corpo JSON.

    Usata sia dalla creazione che dalla modifica, cosi' le regole di
    validazione stanno in un posto solo. Restituisce (campi, errore):
    se errore non e' None, i campi non sono validi.
    """
    nome = (dati.get("nome") or "").strip()
    cognome = (dati.get("cognome") or "").strip()
    data_nascita = (dati.get("data_nascita") or "").strip()
    codice_fiscale = (dati.get("codice_fiscale") or "").strip().upper() or None

    if not nome or not cognome or not data_nascita:
        return None, "nome, cognome e data_nascita sono obbligatori"

    if codice_fiscale and not _codice_fiscale_valido(codice_fiscale):
        return None, "codice fiscale non valido (controlla di averlo copiato bene)"

    # Campi anagrafici facoltativi (restano SOLO in locale, mai nel cloud).
    sesso = (dati.get("sesso") or "").strip().upper() or None
    if sesso and sesso not in ("M", "F"):
        return None, "sesso non valido (usa M o F)"

    luogo_nascita = (dati.get("luogo_nascita") or "").strip() or None
    indirizzo = (dati.get("indirizzo") or "").strip() or None
    telefono = (dati.get("telefono") or "").strip() or None
    email = (dati.get("email") or "").strip() or None
    consenso = (dati.get("consenso") or "").strip().lower() or None
    if consenso and consenso not in ("si", "no"):
        return None, "valore consenso non valido"
    data_consenso = (dati.get("data_consenso") or "").strip() or None
    if consenso != "si":
        data_consenso = None

    # Controllo leggero: un'email senza @ e' sicuramente un refuso.
    if email and "@" not in email:
        return None, "email non valida"

    campi = {
        "nome": nome,
        "cognome": cognome,
        "data_nascita": data_nascita,
        "sesso": sesso,
        "codice_fiscale": codice_fiscale,
        "luogo_nascita": luogo_nascita,
        "indirizzo": indirizzo,
        "telefono": telefono,
        "email": email,
        "consenso": consenso,
        "data_consenso": data_consenso,
    }
    return campi, None


@app.put("/api/pazienti/<id_paziente>")
def modifica_paziente(id_paziente):
    """Aggiorna i dati di un paziente esistente.

    PUT e' il verbo HTTP per "sostituisci i dati di questa risorsa".
    L'ID e la data di creazione non si toccano mai: l'ID e' il legame
    con l'eventuale backend cloud e deve restare stabile per sempre.
    """
    dati = request.get_json(silent=True) or {}
    campi, errore = _valida_dati_paziente(dati)
    if errore:
        return jsonify({"errore": errore}), 400

    db = get_db()

    # Anche in modifica il CF deve restare unico, ma escludendo il
    # paziente stesso (altrimenti salvare senza cambiare CF fallirebbe).
    if campi["codice_fiscale"]:
        altro = db.execute(
            """
            SELECT 1 FROM pazienti
            WHERE codice_fiscale = ? AND id != ? AND eliminato_il IS NULL
            """,
            (campi["codice_fiscale"], id_paziente),
        ).fetchone()
        if altro:
            return jsonify(
                {"errore": "esiste gia' un altro paziente con questo codice fiscale"}
            ), 409

    cursore = db.execute(
        """
        UPDATE pazienti
        SET nome = :nome, cognome = :cognome,
            data_nascita = :data_nascita, sesso = :sesso,
            codice_fiscale = :codice_fiscale,
            luogo_nascita = :luogo_nascita, indirizzo = :indirizzo,
            telefono = :telefono, email = :email,
            consenso = :consenso, data_consenso = :data_consenso
        WHERE id = :id AND eliminato_il IS NULL
        """,
        {**campi, "id": id_paziente},
    )
    db.commit()

    # rowcount = quante righe ha toccato l'UPDATE: 0 = ID inesistente
    # (o paziente eliminato, che non e' piu' modificabile).
    if cursore.rowcount == 0:
        return jsonify({"errore": "paziente non trovato"}), 404

    riga = db.execute(
        "SELECT * FROM pazienti WHERE id = ?", (id_paziente,)
    ).fetchone()
    return jsonify(dict(riga))


@app.delete("/api/pazienti/<id_paziente>")
def elimina_paziente(id_paziente):
    """Elimina un paziente — ma con la "soft delete".

    La riga NON viene cancellata: si compila la colonna eliminato_il.
    Il paziente sparisce da ricerche e liste, pero' i suoi dati restano
    recuperabili (basta azzerare la colonna). Con dati sanitari e' la
    scelta prudente: da un'eliminazione sbagliata si torna indietro.
    """
    db = get_db()
    cursore = db.execute(
        "UPDATE pazienti SET eliminato_il = ? WHERE id = ? AND eliminato_il IS NULL",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"), id_paziente),
    )
    db.commit()

    if cursore.rowcount == 0:
        return jsonify({"errore": "paziente non trovato"}), 404
    try:
        import auth
        auth.registra_audit("elimina_paziente", f"paziente_id={id_paziente}")
    except Exception:
        pass
    return jsonify({"eliminato": True})


@app.post("/api/pazienti")
def crea_paziente():
    """Crea un nuovo paziente. L'ID (UUID4) viene generato qui, sul server.

    Corpo della richiesta (JSON):
    { "nome": "...", "cognome": "...", "data_nascita": "AAAA-MM-GG",
      "codice_fiscale": "..." (opzionale) }
    """
    dati = request.get_json(silent=True) or {}
    campi, errore = _valida_dati_paziente(dati)
    if errore:
        return jsonify({"errore": errore}), 400

    db = get_db()

    # Duplicato certo: due persone non possono avere lo stesso CF.
    # 409 = "Conflict", il codice HTTP per "contrasta con dati esistenti".
    if campi["codice_fiscale"]:
        esistente = db.execute(
            # I pazienti eliminati non contano: il loro CF puo' essere
            # riusato (es. paziente eliminato per errore e reinserito).
            "SELECT 1 FROM pazienti WHERE codice_fiscale = ? AND eliminato_il IS NULL",
            (campi["codice_fiscale"],),
        ).fetchone()
        if esistente:
            return jsonify(
                {"errore": "esiste gia' un paziente con questo codice fiscale"}
            ), 409

    # Duplicato probabile: stesso nome, cognome e data di nascita.
    # Gli omonimi nati lo stesso giorno esistono, quindi non blocchiamo:
    # segnaliamo, e il client puo' insistere rimandando "forza": true.
    if not dati.get("forza"):
        omonimo = db.execute(
            """
            SELECT 1 FROM pazienti
            WHERE lower(nome) = lower(?) AND lower(cognome) = lower(?)
              AND data_nascita = ? AND eliminato_il IS NULL
            """,
            (campi["nome"], campi["cognome"], campi["data_nascita"]),
        ).fetchone()
        if omonimo:
            return jsonify({
                "errore": "esiste gia' un paziente con stesso nome, cognome e data di nascita",
                "possibile_duplicato": True,
            }), 409

    paziente = {
        **campi,
        "id": str(uuid.uuid4()),
        # Timestamp in UTC in formato ISO 8601, non ambiguo.
        "creato_il": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }

    db.execute(
        """
        INSERT INTO pazienti (id, nome, cognome, data_nascita, sesso, codice_fiscale,
                              luogo_nascita, indirizzo, telefono, email,
                              consenso, data_consenso, creato_il)
        VALUES (:id, :nome, :cognome, :data_nascita, :sesso, :codice_fiscale,
                :luogo_nascita, :indirizzo, :telefono, :email,
                :consenso, :data_consenso, :creato_il)
        """,
        paziente,
    )
    db.commit()

    # 201 = "Created", lo standard HTTP per una creazione riuscita.
    return jsonify(paziente), 201

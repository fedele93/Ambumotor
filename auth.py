"""
Modulo autenticazione, autorizzazione (Admin / Medico), 2FA TOTP opzionale,
protezione CSRF, timeout di inattivita', anti brute-force e audit log.

I dati degli utenti vivono in utenti.db (separato da anagrafica.db e clinica.db).
Hashing password: scrypt (integrato in Werkzeug, memory-hard e sicuro).
Sessioni: cookie HTTP-only firmati crittograficamente lato server.
"""

import base64
import hashlib
import hmac
import logging
import re
import secrets
import struct
import time
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

from flask import g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

import config
from app import app

log = logging.getLogger(__name__)

UTENTI_PATH = config.UTENTI_DB

# Parametri sicurezza login
MIN_PASSWORD_LEN = 10
MAX_TENTATIVI_ACCOUNT = 5
LOCKOUT_MINUTI = 10
MAX_TENTATIVI_IP = 15
FINESTRA_IP_SECONDI = 600

# Tracciamento leggero in memoria dei tentativi falliti per IP
_tentativi_ip: dict[str, list[float]] = {}

_USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,32}$")


# ---------------------------------------------------------------------------
# Connessione e inizializzazione utenti.db
# ---------------------------------------------------------------------------

def get_utenti_db():
    if "utenti_db" not in g:
        g.utenti_db = config.connetti_sqlite(UTENTI_PATH)
    return g.utenti_db


@app.teardown_appcontext
def close_utenti_db(exception):
    db = g.pop("utenti_db", None)
    if db is not None:
        db.close()


def init_auth():
    """Crea le tabelle utenti e audit_log in utenti.db."""
    conn = config.connetti_sqlite(UTENTI_PATH)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS utenti (
                id                     TEXT PRIMARY KEY,
                username               TEXT NOT NULL UNIQUE,
                nome_completo          TEXT NOT NULL,
                password_hash          TEXT NOT NULL,
                ruolo                  TEXT NOT NULL CHECK (ruolo IN ('admin', 'medico')),
                attivo                 INTEGER NOT NULL DEFAULT 1,
                deve_cambiare_password INTEGER NOT NULL DEFAULT 0,
                totp_secret            TEXT,
                totp_attivo            INTEGER NOT NULL DEFAULT 0,
                tentativi_falliti      INTEGER NOT NULL DEFAULT 0,
                bloccato_fino          TEXT,
                creato_il              TEXT NOT NULL,
                ultimo_accesso         TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_log (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp  TEXT NOT NULL,
                utente_id  TEXT,
                username   TEXT,
                azione     TEXT NOT NULL,
                ip         TEXT,
                dettaglio  TEXT
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def _adesso_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ip_client() -> str:
    return request.remote_addr or "unknown"


def registra_audit(azione: str, dettaglio: str = "", utente_id: str | None = None, username: str | None = None):
    """Scrive un evento di audit in utenti.db e nel log applicativo."""
    try:
        uid = utente_id if utente_id is not None else session.get("utente_id")
        uname = username if username is not None else session.get("username")
        ip = _ip_client()
        ts = _adesso_iso()
        db = get_utenti_db()
        db.execute(
            """
            INSERT INTO audit_log (timestamp, utente_id, username, azione, ip, dettaglio)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (ts, uid, uname, azione, ip, dettaglio[:500] if dettaglio else ""),
        )
        db.commit()
        log.info("AUDIT azione=%s utente=%s ip=%s dettaglio=%s", azione, uname or "-", ip, dettaglio)
    except Exception:
        log.exception("Impossibile registrare audit log per azione %s", azione)


def _conta_utenti(db=None) -> int:
    conn = db or get_utenti_db()
    return conn.execute("SELECT COUNT(*) FROM utenti").fetchone()[0]


def _valida_password(pw: str) -> str | None:
    if not pw or len(pw) < MIN_PASSWORD_LEN:
        return f"La password deve avere almeno {MIN_PASSWORD_LEN} caratteri"
    return None


def _hash_password(pw: str) -> str:
    return generate_password_hash(pw, method="scrypt")


# ---------------------------------------------------------------------------
# TOTP RFC 6238 (compatibile Google / Microsoft Authenticator, zero dipendenze)
# ---------------------------------------------------------------------------

def genera_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def calcola_totp(secret_b32: str, for_time: float | None = None, step: int = 30, digits: int = 6) -> str:
    padded = secret_b32.strip().upper().replace(" ", "")
    padding = (-len(padded)) % 8
    key = base64.b32decode(padded + ("=" * padding))
    t = int((for_time if for_time is not None else time.time()) // step)
    msg = struct.pack(">Q", t)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10 ** digits)).zfill(digits)


def verifica_totp(secret_b32: str, codice: str, finestra: int = 1) -> bool:
    codice_pulito = re.sub(r"\s+", "", codice or "")
    if not re.fullmatch(r"\d{6}", codice_pulito):
        return False
    now = time.time()
    for delta in range(-finestra, finestra + 1):
        atteso = calcola_totp(secret_b32, for_time=now + delta * 30)
        if hmac.compare_digest(atteso, codice_pulito):
            return True
    return False


def genera_qr_totp_uri(username: str, secret_b32: str) -> tuple[str, str]:
    """Restituisce (otpauth_uri, svg_data_uri)."""
    issuer = config.APP_ISSUER_2FA
    label = urllib.parse.quote(f"{issuer}:{username}")
    issuer_q = urllib.parse.quote(issuer)
    otpauth = f"otpauth://totp/{label}?secret={secret_b32}&issuer={issuer_q}&algorithm=SHA1&digits=6&period=30"
    svg_uri = ""
    try:
        import segno
        qr = segno.make(otpauth, error="m")
        svg_uri = qr.svg_data_uri(scale=5, border=2)
    except Exception:
        log.exception("Impossibile generare QR SVG per TOTP")
    return otpauth, svg_uri


# ---------------------------------------------------------------------------
# Rate limiting IP
# ---------------------------------------------------------------------------

def _ip_bloccato(ip: str) -> bool:
    ora = time.time()
    storico = [t for t in _tentativi_ip.get(ip, []) if ora - t < FINESTRA_IP_SECONDI]
    _tentativi_ip[ip] = storico
    return len(storico) >= MAX_TENTATIVI_IP


def _registra_fallimento_ip(ip: str):
    ora = time.time()
    storico = [t for t in _tentativi_ip.get(ip, []) if ora - t < FINESTRA_IP_SECONDI]
    storico.append(ora)
    _tentativi_ip[ip] = storico


def _reset_ip(ip: str):
    _tentativi_ip.pop(ip, None)


# ---------------------------------------------------------------------------
# Gestione sessione, CSRF e protezione globale (default-deny)
# ---------------------------------------------------------------------------

def _avvia_sessione(riga_utente):
    session.clear()
    session.permanent = True
    session["utente_id"] = riga_utente["id"]
    session["username"] = riga_utente["username"]
    session["nome_completo"] = riga_utente["nome_completo"]
    session["ruolo"] = riga_utente["ruolo"]
    session["csrf_token"] = secrets.token_hex(32)
    session["ultima_attivita"] = time.time()


def ottieni_csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["csrf_token"] = token
    return token


def _is_richiesta_api() -> bool:
    return request.path.startswith("/api/")


def richiedi_admin(fn):
    """Decoratore per endpoint riservati al solo ruolo admin."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        utente = getattr(g, "utente", None)
        if not utente or utente["ruolo"] != "admin":
            return jsonify({"errore": "operazione riservata agli amministratori"}), 403
        return fn(*args, **kwargs)
    return wrapper


_PERCORSI_PUBBLICI = {
    "/login",
    "/logout",
    "/setup",
    "/health",
    "/manifest.json",
    "/api/auth/login",
    "/api/auth/setup",
}


@app.before_request
def proteggi_richieste():
    """Protezione globale default-deny: verifica autenticazione, timeout e CSRF."""
    path = request.path

    # Risorse statiche e healthcheck sono accessibili senza login
    if path.startswith("/static/") or path in ("/health", "/manifest.json"):
        return None

    # Se non esiste ancora alcun utente, forza il wizard iniziale /setup
    if _conta_utenti() == 0:
        if path in ("/setup", "/api/auth/setup"):
            return None
        if _is_richiesta_api():
            return jsonify({"errore": "configurazione iniziale richiesta", "richiede_setup": True}), 401
        return redirect(url_for("pagina_setup"))

    # Percorsi di autenticazione pubblici
    if path in _PERCORSI_PUBBLICI:
        if path == "/setup":
            return redirect(url_for("pagina_login"))
        return None

    # Verifica presenza sessione
    utente_id = session.get("utente_id")
    if not utente_id:
        if _is_richiesta_api():
            return jsonify({"errore": "autenticazione richiesta", "non_autenticato": True}), 401
        return redirect(url_for("pagina_login"))

    # Verifica timeout inattivita'
    timeout_sec = config.SESSION_TIMEOUT_MINUTES * 60
    ultima = session.get("ultima_attivita", 0)
    ora = time.time()
    if timeout_sec > 0 and (ora - ultima) > timeout_sec:
        uname = session.get("username")
        session.clear()
        registra_audit("sessione_scaduta", "timeout inattivita", utente_id=utente_id, username=uname)
        if _is_richiesta_api():
            return jsonify({"errore": "sessione scaduta per inattivita'", "sessione_scaduta": True}), 401
        return redirect(url_for("pagina_login", scaduta="1"))

    # Verifica che l'utente esista ancora e sia attivo (revoca immediata)
    riga = get_utenti_db().execute(
        "SELECT id, username, nome_completo, ruolo, attivo, deve_cambiare_password, totp_attivo "
        "FROM utenti WHERE id = ?",
        (utente_id,),
    ).fetchone()
    if riga is None or not riga["attivo"]:
        session.clear()
        if _is_richiesta_api():
            return jsonify({"errore": "account non attivo o non trovato", "non_autenticato": True}), 401
        return redirect(url_for("pagina_login"))

    # Aggiorna contesto e timestamp attivita'
    g.utente = dict(riga)
    session["ruolo"] = riga["ruolo"]
    session["nome_completo"] = riga["nome_completo"]
    session["ultima_attivita"] = ora

    # Se deve cambiare la password temporanea, blocca le API cliniche finche' non la cambia
    if riga["deve_cambiare_password"] and _is_richiesta_api():
        consentite = {"/api/auth/me", "/api/auth/cambia-password", "/api/auth/logout"}
        if path not in consentite:
            return jsonify({
                "errore": "e' necessario cambiare la password temporanea prima di procedere",
                "deve_cambiare_password": True,
            }), 403

    # Verifica CSRF su tutte le richieste mutanti autenticate
    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        token_atteso = session.get("csrf_token") or ""
        token_ricevuto = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token") or ""
        if not token_atteso or not token_ricevuto or not hmac.compare_digest(token_atteso, token_ricevuto):
            return jsonify({"errore": "token CSRF mancante o non valido — ricarica la pagina"}), 403

    return None


@app.context_processor
def inietta_contesto_auth():
    return {
        "utente_corrente": getattr(g, "utente", None),
        "csrf_token": ottieni_csrf_token() if session.get("utente_id") else "",
    }


# ---------------------------------------------------------------------------
# Pagine HTML: Setup iniziale & Login
# ---------------------------------------------------------------------------

@app.get("/setup")
def pagina_setup():
    if _conta_utenti() > 0:
        return redirect(url_for("pagina_login"))
    return render_template("setup.html")


@app.get("/login")
def pagina_login():
    if _conta_utenti() == 0:
        return redirect(url_for("pagina_setup"))
    if session.get("utente_id"):
        return redirect(url_for("index"))
    scaduta = request.args.get("scaduta") == "1"
    return render_template("login.html", sessione_scaduta=scaduta)


@app.get("/logout")
def logout_get():
    if session.get("utente_id"):
        registra_audit("logout")
    session.clear()
    return redirect(url_for("pagina_login"))


# ---------------------------------------------------------------------------
# API Autenticazione
# ---------------------------------------------------------------------------

@app.post("/api/auth/setup")
def api_setup_admin():
    """Crea il primo account Admin quando il database utenti e' ancora vuoto."""
    db = get_utenti_db()
    if _conta_utenti(db) > 0:
        return jsonify({"errore": "configurazione iniziale gia' completata"}), 409

    corpo = request.get_json(silent=True) or {}
    username = (corpo.get("username") or "").strip().lower()
    nome_completo = (corpo.get("nome_completo") or "").strip()
    password = corpo.get("password") or ""

    if not _USERNAME_RE.match(username):
        return jsonify({"errore": "username non valido (3-32 caratteri: lettere minuscole, numeri, . _ -)"}), 400
    if not nome_completo:
        return jsonify({"errore": "inserisci nome e cognome"}), 400
    err_pw = _valida_password(password)
    if err_pw:
        return jsonify({"errore": err_pw}), 400

    adesso = _adesso_iso()
    uid = str(uuid.uuid4())
    db.execute(
        """
        INSERT INTO utenti (id, username, nome_completo, password_hash, ruolo, attivo,
                            deve_cambiare_password, creato_il, ultimo_accesso)
        VALUES (?, ?, ?, ?, 'admin', 1, 0, ?, ?)
        """,
        (uid, username, nome_completo, _hash_password(password), adesso, adesso),
    )
    db.commit()

    riga = db.execute("SELECT * FROM utenti WHERE id = ?", (uid,)).fetchone()
    _avvia_sessione(riga)
    registra_audit("setup_admin", f"creato primo admin {username}", utente_id=uid, username=username)
    return jsonify({"successo": True, "username": username, "ruolo": "admin"}), 201


@app.post("/api/auth/login")
def api_login():
    ip = _ip_client()
    if _ip_bloccato(ip):
        registra_audit("login_bloccato_ip", "troppi tentativi da IP", utente_id=None, username=None)
        return jsonify({"errore": "troppi tentativi falliti da questo indirizzo: riprova tra qualche minuto"}), 429

    corpo = request.get_json(silent=True) or {}
    username = (corpo.get("username") or "").strip().lower()
    password = corpo.get("password") or ""
    totp_code = (corpo.get("totp_code") or "").strip()

    if not username or not password:
        return jsonify({"errore": "inserisci nome utente e password"}), 400

    db = get_utenti_db()
    riga = db.execute("SELECT * FROM utenti WHERE username = ?", (username,)).fetchone()

    # Controllo account esistente e attivo
    if riga is None or not riga["attivo"]:
        _registra_fallimento_ip(ip)
        registra_audit("login_fail", "utente inesistente o disattivato", utente_id=None, username=username)
        return jsonify({"errore": "credenziali non valide"}), 401

    # Controllo lockout temporaneo sull'account
    if riga["bloccato_fino"]:
        try:
            fino = datetime.fromisoformat(riga["bloccato_fino"])
            if datetime.now(timezone.utc) < fino:
                minuti = max(1, int((fino - datetime.now(timezone.utc)).total_seconds() // 60) + 1)
                return jsonify({
                    "errore": f"account temporaneamente bloccato per troppi tentativi errati (riprova tra ~{minuti} min)"
                }), 429
        except ValueError:
            pass

    # Verifica password con scrypt
    if not check_password_hash(riga["password_hash"], password):
        _registra_fallimento_ip(ip)
        tentativi = (riga["tentativi_falliti"] or 0) + 1
        bloccato_fino = None
        if tentativi >= MAX_TENTATIVI_ACCOUNT:
            bloccato_fino = (datetime.now(timezone.utc) + timedelta(minutes=LOCKOUT_MINUTI)).isoformat(timespec="seconds")
        db.execute(
            "UPDATE utenti SET tentativi_falliti = ?, bloccato_fino = ? WHERE id = ?",
            (tentativi, bloccato_fino, riga["id"]),
        )
        db.commit()
        registra_audit("login_fail", f"password errata (tentativo {tentativi})", utente_id=riga["id"], username=username)
        return jsonify({"errore": "credenziali non valide"}), 401

    # Verifica 2FA TOTP se attiva
    if riga["totp_attivo"] and riga["totp_secret"]:
        if not totp_code:
            return jsonify({"richiede_totp": True, "messaggio": "Inserisci il codice a 6 cifre dell'app Authenticator"}), 200
        if not verifica_totp(riga["totp_secret"], totp_code):
            _registra_fallimento_ip(ip)
            registra_audit("login_fail_2fa", "codice 2FA non valido", utente_id=riga["id"], username=username)
            return jsonify({"errore": "codice di verifica a 6 cifre non valido", "richiede_totp": True}), 401

    # Accesso riuscito: reset contatori e avvio sessione
    _reset_ip(ip)
    adesso = _adesso_iso()
    db.execute(
        "UPDATE utenti SET tentativi_falliti = 0, bloccato_fino = NULL, ultimo_accesso = ? WHERE id = ?",
        (adesso, riga["id"]),
    )
    db.commit()

    _avvia_sessione(riga)
    registra_audit("login_ok", f"ruolo={riga['ruolo']}", utente_id=riga["id"], username=username)
    return jsonify({
        "successo": True,
        "utente": {
            "id": riga["id"],
            "username": riga["username"],
            "nome_completo": riga["nome_completo"],
            "ruolo": riga["ruolo"],
            "deve_cambiare_password": bool(riga["deve_cambiare_password"]),
        },
    })


@app.post("/api/auth/logout")
def api_logout():
    registra_audit("logout")
    session.clear()
    return jsonify({"successo": True})


@app.get("/api/auth/me")
def api_me():
    u = dict(g.utente)
    u["deve_cambiare_password"] = bool(u["deve_cambiare_password"])
    u["totp_attivo"] = bool(u["totp_attivo"])
    u["csrf_token"] = ottieni_csrf_token()
    return jsonify(u)


@app.post("/api/auth/cambia-password")
def api_cambia_password():
    corpo = request.get_json(silent=True) or {}
    attuale = corpo.get("password_attuale") or ""
    nuova = corpo.get("nuova_password") or ""

    err = _valida_password(nuova)
    if err:
        return jsonify({"errore": err}), 400

    db = get_utenti_db()
    riga = db.execute("SELECT * FROM utenti WHERE id = ?", (g.utente["id"],)).fetchone()
    if not riga or not check_password_hash(riga["password_hash"], attuale):
        return jsonify({"errore": "password attuale non corretta"}), 400
    if check_password_hash(riga["password_hash"], nuova):
        return jsonify({"errore": "la nuova password deve essere diversa da quella attuale"}), 400

    db.execute(
        "UPDATE utenti SET password_hash = ?, deve_cambiare_password = 0 WHERE id = ?",
        (_hash_password(nuova), g.utente["id"]),
    )
    db.commit()
    registra_audit("cambio_password", "password aggiornata dall'utente")
    return jsonify({"successo": True})


# ---------------------------------------------------------------------------
# API 2FA TOTP personale (opzionale)
# ---------------------------------------------------------------------------

@app.post("/api/auth/2fa/prepara")
def api_2fa_prepara():
    segreto = genera_totp_secret()
    session["pending_totp_secret"] = segreto
    otpauth, qr_svg = genera_qr_totp_uri(g.utente["username"], segreto)
    return jsonify({
        "secret": segreto,
        "otpauth_uri": otpauth,
        "qr_svg_data_uri": qr_svg,
    })


@app.post("/api/auth/2fa/attiva")
def api_2fa_attiva():
    corpo = request.get_json(silent=True) or {}
    codice = (corpo.get("codice") or "").strip()
    segreto = session.get("pending_totp_secret")
    if not segreto:
        return jsonify({"errore": "avvia prima la preparazione del QR code 2FA"}), 400
    if not verifica_totp(segreto, codice):
        return jsonify({"errore": "codice a 6 cifre non valido, riprova"}), 400

    db = get_utenti_db()
    db.execute(
        "UPDATE utenti SET totp_secret = ?, totp_attivo = 1 WHERE id = ?",
        (segreto, g.utente["id"]),
    )
    db.commit()
    session.pop("pending_totp_secret", None)
    registra_audit("2fa_attivata")
    return jsonify({"successo": True})


@app.post("/api/auth/2fa/disattiva")
def api_2fa_disattiva():
    corpo = request.get_json(silent=True) or {}
    password = corpo.get("password") or ""
    db = get_utenti_db()
    riga = db.execute("SELECT password_hash FROM utenti WHERE id = ?", (g.utente["id"],)).fetchone()
    if not riga or not check_password_hash(riga["password_hash"], password):
        return jsonify({"errore": "password non corretta"}), 400

    db.execute(
        "UPDATE utenti SET totp_secret = NULL, totp_attivo = 0 WHERE id = ?",
        (g.utente["id"],),
    )
    db.commit()
    registra_audit("2fa_disattivata")
    return jsonify({"successo": True})


# ---------------------------------------------------------------------------
# API Gestione Utenti e Audit Log (solo Admin)
# ---------------------------------------------------------------------------

@app.get("/api/utenti")
@richiedi_admin
def api_elenca_utenti():
    righe = get_utenti_db().execute(
        """
        SELECT id, username, nome_completo, ruolo, attivo,
               deve_cambiare_password, totp_attivo, creato_il, ultimo_accesso
        FROM utenti
        ORDER BY ruolo ASC, username ASC
        """
    ).fetchall()
    elenco = []
    for r in righe:
        d = dict(r)
        d["attivo"] = bool(d["attivo"])
        d["deve_cambiare_password"] = bool(d["deve_cambiare_password"])
        d["totp_attivo"] = bool(d["totp_attivo"])
        elenco.append(d)
    return jsonify(elenco)


@app.post("/api/utenti")
@richiedi_admin
def api_crea_utente():
    corpo = request.get_json(silent=True) or {}
    username = (corpo.get("username") or "").strip().lower()
    nome_completo = (corpo.get("nome_completo") or "").strip()
    ruolo = (corpo.get("ruolo") or "medico").strip().lower()
    password = corpo.get("password") or ""

    if not _USERNAME_RE.match(username):
        return jsonify({"errore": "username non valido (3-32 caratteri: lettere minuscole, numeri, . _ -)"}), 400
    if not nome_completo:
        return jsonify({"errore": "inserisci nome e cognome"}), 400
    if ruolo not in ("admin", "medico"):
        return jsonify({"errore": "ruolo deve essere 'admin' o 'medico'"}), 400
    err = _valida_password(password)
    if err:
        return jsonify({"errore": err}), 400

    db = get_utenti_db()
    esiste = db.execute("SELECT 1 FROM utenti WHERE username = ?", (username,)).fetchone()
    if esiste:
        return jsonify({"errore": f"esiste gia' un utente '{username}'"}), 409

    uid = str(uuid.uuid4())
    adesso = _adesso_iso()
    db.execute(
        """
        INSERT INTO utenti (id, username, nome_completo, password_hash, ruolo, attivo,
                            deve_cambiare_password, creato_il)
        VALUES (?, ?, ?, ?, ?, 1, 1, ?)
        """,
        (uid, username, nome_completo, _hash_password(password), ruolo, adesso),
    )
    db.commit()
    registra_audit("crea_utente", f"creato {username} ({ruolo})")
    return jsonify({
        "id": uid,
        "username": username,
        "nome_completo": nome_completo,
        "ruolo": ruolo,
        "attivo": True,
        "deve_cambiare_password": True,
    }), 201


@app.put("/api/utenti/<id_utente>")
@richiedi_admin
def api_aggiorna_utente(id_utente):
    corpo = request.get_json(silent=True) or {}
    db = get_utenti_db()
    riga = db.execute("SELECT * FROM utenti WHERE id = ?", (id_utente,)).fetchone()
    if not riga:
        return jsonify({"errore": "utente non trovato"}), 404

    nome_completo = (corpo.get("nome_completo") or riga["nome_completo"]).strip()
    ruolo = (corpo.get("ruolo") or riga["ruolo"]).strip().lower()
    attivo = int(bool(corpo["attivo"])) if "attivo" in corpo else riga["attivo"]

    if ruolo not in ("admin", "medico"):
        return jsonify({"errore": "ruolo non valido"}), 400

    # Protezioni anti auto-lockout amministrativo
    if id_utente == g.utente["id"] and not attivo:
        return jsonify({"errore": "non puoi disattivare il tuo stesso account"}), 400
    if riga["ruolo"] == "admin" and (ruolo != "admin" or not attivo):
        altri_admin = db.execute(
            "SELECT COUNT(*) FROM utenti WHERE ruolo = 'admin' AND attivo = 1 AND id != ?",
            (id_utente,),
        ).fetchone()[0]
        if altri_admin == 0:
            return jsonify({"errore": "deve restare almeno un amministratore attivo"}), 400

    db.execute(
        "UPDATE utenti SET nome_completo = ?, ruolo = ?, attivo = ? WHERE id = ?",
        (nome_completo, ruolo, attivo, id_utente),
    )
    db.commit()
    registra_audit("aggiorna_utente", f"{riga['username']} ruolo={ruolo} attivo={attivo}")
    return jsonify({"successo": True})


@app.post("/api/utenti/<id_utente>/reset-password")
@richiedi_admin
def api_reset_password_utente(id_utente):
    corpo = request.get_json(silent=True) or {}
    nuova_pw = corpo.get("password") or ""
    err = _valida_password(nuova_pw)
    if err:
        return jsonify({"errore": err}), 400

    db = get_utenti_db()
    riga = db.execute("SELECT username FROM utenti WHERE id = ?", (id_utente,)).fetchone()
    if not riga:
        return jsonify({"errore": "utente non trovato"}), 404

    db.execute(
        """
        UPDATE utenti
        SET password_hash = ?, deve_cambiare_password = 1,
            tentativi_falliti = 0, bloccato_fino = NULL
        WHERE id = ?
        """,
        (_hash_password(nuova_pw), id_utente),
    )
    db.commit()
    registra_audit("reset_password", f"reset password per {riga['username']}")
    return jsonify({"successo": True})


@app.get("/api/audit")
@richiedi_admin
def api_audit_log():
    righe = get_utenti_db().execute(
        """
        SELECT id, timestamp, username, azione, ip, dettaglio
        FROM audit_log
        ORDER BY id DESC
        LIMIT 100
        """
    ).fetchall()
    return jsonify([dict(r) for r in righe])

"""
Configurazione centralizzata di Ambumotoneurone (Web App + dev locale).

Legge le impostazioni dalle variabili d'ambiente (e opzionalmente da un file
`.env` nella cartella del progetto), cosi' la stessa codebase gira sia in
sviluppo locale sia in produzione su Server EU (Docker / Linux).
"""

import logging
import os
import secrets
import sqlite3
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).parent.resolve()


def _carica_dotenv(percorso: Path):
    """Parser leggero per file .env (non sovrascrive variabili gia' impostate)."""
    if not percorso.exists():
        return
    try:
        for riga in percorso.read_text(encoding="utf-8").splitlines():
            riga = riga.strip()
            if not riga or riga.startswith("#") or "=" not in riga:
                continue
            chiave, valore = riga.split("=", 1)
            chiave = chiave.strip()
            valore = valore.strip().strip('"').strip("'")
            if chiave and chiave not in os.environ:
                os.environ[chiave] = valore
    except OSError:
        log.warning("Impossibile leggere il file .env in %s", percorso)


_carica_dotenv(BASE_DIR / ".env")


def _env_bool(nome: str, default: bool = False) -> bool:
    val = os.environ.get(nome)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "si", "on")


# Cartella dati: in locale e' la cartella del progetto (compatibile con i DB
# gia' esistenti); in Docker/Server EU si imposta AMBU_DATA_DIR=/data.
DATA_DIR = Path(os.environ.get("AMBU_DATA_DIR", str(BASE_DIR))).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)

ANAGRAFICA_DB = DATA_DIR / "anagrafica.db"
CLINICA_DB = DATA_DIR / "clinica.db"
UTENTI_DB = DATA_DIR / "utenti.db"
ALLEGATI_DIR = DATA_DIR / "allegati_pdf"
TEMPLATES_WORD_DIR = DATA_DIR / "template_lettere"
BACKUP_DIR = DATA_DIR / "backup"
LOG_PATH = DATA_DIR / "app.log"

# Parametri server & sicurezza
HOST = os.environ.get("AMBU_HOST", "127.0.0.1")
PORT = int(os.environ.get("AMBU_PORT", "5000"))
COOKIE_SECURE = _env_bool("AMBU_COOKIE_SECURE", False)
TRUST_PROXY = _env_bool("AMBU_TRUST_PROXY", False)
SESSION_TIMEOUT_MINUTES = int(os.environ.get("AMBU_SESSION_TIMEOUT_MINUTES", "30"))
BACKUP_INTERVAL_HOURS = int(os.environ.get("AMBU_BACKUP_INTERVAL_HOURS", "24"))
BACKUP_KEEP = int(os.environ.get("AMBU_BACKUP_KEEP", "14"))
APP_ISSUER_2FA = os.environ.get("AMBU_2FA_ISSUER", "Ambumotoneurone")


def ottieni_secret_key() -> str:
    """Restituisce la SECRET_KEY di Flask da env o da file persistente locale."""
    da_env = (os.environ.get("AMBU_SECRET_KEY") or "").strip()
    if da_env:
        return da_env

    file_chiave = DATA_DIR / ".secret_key"
    if file_chiave.exists():
        chiave = file_chiave.read_text(encoding="utf-8").strip()
        if len(chiave) >= 32:
            return chiave

    chiave = secrets.token_hex(32)
    try:
        file_chiave.write_text(chiave, encoding="utf-8")
        try:
            os.chmod(file_chiave, 0o600)
        except OSError:
            pass
    except OSError:
        log.warning("Impossibile salvare .secret_key su disco; uso chiave effimera")
    return chiave


SECRET_KEY = ottieni_secret_key()


def connetti_sqlite(percorso: Path) -> sqlite3.Connection:
    """Apre una connessione SQLite ottimizzata per accesso concorrente web (WAL)."""
    percorso = Path(percorso)
    percorso.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(percorso), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def prepara_cartella_template():
    """Se DATA_DIR e' separata da BASE_DIR e template_lettere e' vuota, copia i template iniziali."""
    TEMPLATES_WORD_DIR.mkdir(parents=True, exist_ok=True)
    sorgente = BASE_DIR / "template_lettere"
    if sorgente.resolve() != TEMPLATES_WORD_DIR.resolve() and sorgente.exists():
        esistenti = list(TEMPLATES_WORD_DIR.glob("*.docx"))
        if not esistenti:
            import shutil
            for f in sorgente.glob("*.docx"):
                shutil.copy2(f, TEMPLATES_WORD_DIR / f.name)


def esegui_backup_a_caldo(percorsi=None, backup_dir=None, keep=None):
    """Backup consistente a caldo tramite sqlite3.Connection.backup() (sicuro con WAL)."""
    percorsi = percorsi or (ANAGRAFICA_DB, CLINICA_DB, UTENTI_DB)
    cartella = Path(backup_dir or BACKUP_DIR)
    da_tenere = keep if keep is not None else BACKUP_KEEP
    marca = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    creati = []

    for db_file in percorsi:
        db_path = Path(db_file)
        if not db_path.exists():
            continue
        cartella.mkdir(parents=True, exist_ok=True)
        destinazione = cartella / f"{db_path.stem}-{marca}.db"
        src = sqlite3.connect(str(db_path), timeout=10.0)
        dst = sqlite3.connect(str(destinazione))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        creati.append(destinazione)

        # Rotazione: elimina i backup piu' vecchi oltre il limite
        backups = sorted(cartella.glob(f"{db_path.stem}-*.db"))
        for vecchio in backups[:-da_tenere] if da_tenere > 0 else []:
            try:
                vecchio.unlink()
            except OSError:
                pass
    return creati

"""
Punto di ingresso Web App (produzione Server EU con Gunicorn + sviluppo locale con Waitress).

In produzione su Linux (Docker / Server EU):
    gunicorn -c gunicorn.conf.py server:application

In locale su Windows (test / sviluppo):
    python server.py
"""

import logging
import threading
import time
from logging.handlers import RotatingFileHandler

import config
from app import app, init_db
import auth  # noqa: F401 - registra protezioni e rotte autenticazione
import clinica  # noqa: F401 - registra rotte cliniche e neurofisiologia

log = logging.getLogger(__name__)


def configura_log():
    handler = RotatingFileHandler(
        config.LOG_PATH, maxBytes=1_000_000, backupCount=5, encoding="utf-8"
    )
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    handler.setFormatter(formatter)

    stream = logging.StreamHandler()
    stream.setFormatter(formatter)

    logging.basicConfig(level=logging.INFO, handlers=[handler, stream])
    logging.getLogger("werkzeug").setLevel(logging.WARNING)


def _loop_backup_periodico():
    """Esegue un backup a caldo periodico (di default ogni 24 ore)."""
    intervallo = max(1, config.BACKUP_INTERVAL_HOURS) * 3600
    while True:
        time.sleep(intervallo)
        try:
            creati = config.esegui_backup_a_caldo()
            log.info("Backup periodico completato (%d database)", len(creati))
        except Exception:
            log.exception("Errore durante il backup periodico")


def bootstrap_applicazione(avvia_thread_backup: bool = True):
    """Inizializza log, cartelle, database, backup iniziale e restituisce l'app WSGI."""
    configura_log()
    log.info("=== Avvio Ambumotoneurone Web App (DATA_DIR=%s) ===", config.DATA_DIR)
    config.prepara_cartella_template()

    try:
        config.esegui_backup_a_caldo()
        log.info("Backup iniziale a caldo completato")
    except Exception:
        log.exception("Backup iniziale fallito (l'avvio prosegue)")

    init_db()
    clinica.init_clinica()
    auth.init_auth()

    if avvia_thread_backup:
        t = threading.Thread(target=_loop_backup_periodico, daemon=True, name="backup-scheduler")
        t.start()

    return app


# Oggetto WSGI esposto a Gunicorn (`gunicorn server:application`)
application = bootstrap_applicazione(avvia_thread_backup=True)


if __name__ == "__main__":
    import socket
    import sys
    import webbrowser

    apri_browser = "--apri-browser" in sys.argv
    porta = config.PORT

    # In modalita' locale desktop, se la porta richiesta e' gia' occupata ne trova una libera
    if apri_browser:
        for tentativo in range(porta, porta + 50):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.bind((config.HOST, tentativo))
                s.close()
                porta = tentativo
                break
            except OSError:
                continue

        url_locale = f"http://{config.HOST}:{porta}/"
        def _apri():
            time.sleep(1.2)
            webbrowser.open(url_locale)
        threading.Thread(target=_apri, daemon=True).start()
        print(f"\n============================================================")
        print(f"  Ambumotoneurone Web App avviata su: {url_locale}")
        print(f"  Lascia aperta questa finestra finche' usi il programma.")
        print(f"  Chiudi questa finestra (o premi CTRL+C) per spegnere.")
        print(f"============================================================\n")

    try:
        from waitress import serve
        log.info("Avvio server Waitress su http://%s:%d", config.HOST, porta)
        serve(application, host=config.HOST, port=porta, threads=8)
    except ImportError:
        log.warning("Waitress non installato: fallback su server Flask integrato")
        application.run(host=config.HOST, port=porta, debug=False)

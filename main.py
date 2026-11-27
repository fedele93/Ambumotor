"""
Punto di ingresso dell'applicazione desktop.

Avvia il server Flask in un thread in background e apre una finestra
nativa Windows (pywebview) che punta all'app locale. Chiudendo la
finestra, il programma termina: il thread Flask e' un "daemon thread",
quindi muore insieme al processo principale.
"""

import logging
import shutil
import socket
import threading
from datetime import datetime
from logging.handlers import RotatingFileHandler

import webview

from app import DB_PATH, app, init_db
from clinica import CLINICA_PATH, init_clinica

# Quante copie di backup tenere: le piu' vecchie vengono eliminate.
BACKUP_DA_TENERE = 10

LOG_PATH = DB_PATH.parent / "app.log"

log = logging.getLogger(__name__)


def configura_log():
    """Manda tutti i log dell'applicazione su file (app.log).

    L'app parte con pythonw.exe, cioe' senza console: senza un file di
    log gli errori sparirebbero nel nulla. RotatingFileHandler ruota il
    file quando supera i 500 KB (ne tiene 3 di archivio), cosi' il log
    non cresce all'infinito.
    """
    handler = RotatingFileHandler(
        LOG_PATH, maxBytes=500_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    # Configura il logger "radice": tutti i logger (nostri e di Flask)
    # riversano qui i loro messaggi.
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    # werkzeug (il server di Flask) logga OGNI richiesta HTTP: troppo
    # rumore, teniamo solo i suoi avvisi ed errori.
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

# 127.0.0.1 = solo questo PC: il server non e' raggiungibile dalla rete.
HOST = "127.0.0.1"
PORT = 5000


def backup_database():
    """Copia datata dei database nella cartella backup/.

    Viene eseguita all'avvio, PRIMA che l'app apra i database: se un
    aggiornamento futuro dovesse rovinare i dati, ci sara' sempre una
    copia dello stato precedente. Per ripristinare un backup basta
    chiudere l'app e sostituire il .db con la copia scelta.
    """
    cartella = DB_PATH.parent / "backup"
    # Nome tipo: anagrafica-2026-07-11_09-30-00.db (ordinabile per data).
    marca = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")

    for percorso in (DB_PATH, CLINICA_PATH):
        if not percorso.exists():
            continue  # primo avvio: non c'e' ancora nulla da salvare

        cartella.mkdir(exist_ok=True)
        nome = percorso.stem  # "anagrafica" o "clinica"
        # copy2 conserva anche le date del file originale.
        shutil.copy2(percorso, cartella / f"{nome}-{marca}.db")

        # Pulizia: ordina i backup per nome (= per data, grazie al
        # formato) e cancella i piu' vecchi oltre il limite.
        backups = sorted(cartella.glob(f"{nome}-*.db"))
        for vecchio in backups[:-BACKUP_DA_TENERE]:
            vecchio.unlink()


def avvia_flask():
    """Fa partire Flask. Gira nel thread secondario.

    use_reloader=False e' importante: il reloader di Flask riavvia il
    processo per ricaricare il codice modificato, ma dentro un thread
    secondario non funziona e manderebbe tutto in errore.
    """
    app.run(host=HOST, port=PORT, debug=False, use_reloader=False)


def trova_porta_libera(host, porta_partenza=5000, max_tentativi=100):
    """Cerca una porta TCP libera a partire da porta_partenza e la restituisce."""
    for porta in range(porta_partenza, porta_partenza + max_tentativi):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.bind((host, porta))
            s.close()
            return porta
        except OSError:
            continue
    raise OSError("Nessuna porta libera trovata nel range specificato.")


class WebviewAPI:
    def esporta_csv(self, tipo, anonimizza):
        """Salva il file CSV chiedendo il percorso all'utente con un file dialog nativo di Windows."""
        try:
            # Importiamo la funzione di generazione CSV da clinica
            from clinica import genera_dati_csv
            
            # Recuperiamo la finestra attiva di pywebview
            window = webview.active_window()
            if not window:
                return False
                
            # Mostra la finestra di dialogo nativa di salvataggio
            file_path = window.create_file_dialog(
                webview.SAVE_DIALOG,
                file_types=('File CSV (*.csv)',),
                save_filename=f"esportazione_{tipo}_{'anonima' if anonimizza else 'completa'}.csv"
            )
            
            if not file_path:
                return False  # Utente ha annullato
                
            # create_file_dialog restituisce una stringa (percorso del file) o None, 
            # ma a volte una tupla/lista a seconda della piattaforma.
            if isinstance(file_path, (list, tuple)):
                if not file_path:
                    return False
                file_path = file_path[0]
                
            # Genera il contenuto testuale del CSV
            csv_text = genera_dati_csv(tipo, anonimizza)
            
            # Scrivi il file su disco con codifica UTF-8-sig (con BOM) per Excel
            with open(file_path, "w", encoding="utf-8-sig") as f:
                f.write(csv_text)
                
            return True
        except Exception:
            log.exception("Errore durante il salvataggio del file CSV via pywebview")
            return False


if __name__ == "__main__":
    configura_log()
    log.info("=== avvio applicazione ===")

    # Trova una porta libera all'avvio (Fase 5)
    try:
        PORT = trova_porta_libera(HOST, 5000)
        log.info(f"Porta libera trovata: {PORT}")
    except OSError as e:
        log.exception("Impossibile trovare una porta libera, fallback su 5000")
        PORT = 5000

    # Copia di sicurezza del database, poi preparazione dello schema.
    try:
        backup_database()
        log.info("backup del database eseguito")
    except OSError:
        # Un backup fallito (es. disco pieno) non deve impedire l'avvio,
        # ma deve lasciare traccia nel log.
        log.exception("backup del database fallito")
    init_db()
    init_clinica()

    # daemon=True: il thread non tiene in vita il processo da solo.
    t = threading.Thread(target=avvia_flask, daemon=True)
    t.start()

    # Istanziamo l'API bridge per il Javascript del frontend
    api = WebviewAPI()

    # Abre la finestra nativa. webview.start() blocca finche' la
    # finestra non viene chiusa dall'utente.
    webview.create_window(
        "Ambumotoneurone - Anagrafica pazienti",
        f"http://{HOST}:{PORT}/",
        width=900,
        height=650,
        js_api=api
    )
    webview.start()
    log.info("finestra chiusa, applicazione terminata")

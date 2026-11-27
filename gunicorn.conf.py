# Configurazione Gunicorn per Ambumotoneurone su Server EU (Linux / Docker).
# Con SQLite in modalita' WAL usiamo 1 processo con piu' thread (gthread)
# cosi' lo scheduler di backup e il rate-limiter IP restano coerenti in memoria
# e gli accessi concorrenti SQLite sono velocissimi senza contesa tra processi.

import os

bind = f"{os.environ.get('AMBU_HOST', '0.0.0.0')}:{os.environ.get('AMBU_PORT', '8000')}"
workers = 1
worker_class = "gthread"
threads = 8
timeout = 60
graceful_timeout = 30
accesslog = "-"
errorlog = "-"
loglevel = "info"

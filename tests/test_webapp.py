"""Suite di test end-to-end per Ambumotoneurone Web App (Auth, CSRF, 2FA, Ruoli, Download Web-Native, WAL)."""

import io
import re
import sys
import time
from pathlib import Path

import pytest
from docx import Document

WORKSPACE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(WORKSPACE))

import app as app_mod
import auth as auth_mod
import clinica as clinica_mod
import config as config_mod


@pytest.fixture()
def client_env(tmp_path, monkeypatch):
    """Configura un ambiente completamente isolato in tmp_path (zero impatto sui DB reali)."""
    anag_db = tmp_path / "anagrafica.db"
    clin_db = tmp_path / "clinica.db"
    utenti_db = tmp_path / "utenti.db"
    tpl_dir = tmp_path / "template_lettere"
    all_dir = tmp_path / "allegati_pdf"
    bkp_dir = tmp_path / "backup"
    tpl_dir.mkdir()
    all_dir.mkdir()

    # Crea un template Word minimo per testare export docxtpl
    doc = Document()
    doc.add_paragraph("Paziente: {{ paziente.cognome }} {{ paziente.nome }} ({{ paziente.sesso }})")
    doc.add_paragraph("Diagnosi: {{ scheda.diagnosi }} - BMI: {{ visita.dati.parametri_clinici.bmi }}")
    doc.save(str(tpl_dir / "test_template.docx"))

    monkeypatch.setattr(app_mod, "DB_PATH", anag_db)
    monkeypatch.setattr(clinica_mod, "CLINICA_PATH", clin_db)
    monkeypatch.setattr(clinica_mod, "TEMPLATE_PATH", tpl_dir)
    monkeypatch.setattr(clinica_mod, "ALLEGATI_PATH", all_dir)
    monkeypatch.setattr(auth_mod, "UTENTI_PATH", utenti_db)
    monkeypatch.setattr(config_mod, "ANAGRAFICA_DB", anag_db)
    monkeypatch.setattr(config_mod, "CLINICA_DB", clin_db)
    monkeypatch.setattr(config_mod, "UTENTI_DB", utenti_db)
    monkeypatch.setattr(config_mod, "BACKUP_DIR", bkp_dir)
    auth_mod._tentativi_ip.clear()

    app_mod.app.config["TESTING"] = True
    app_mod.app.config["SESSION_COOKIE_SECURE"] = False
    app_mod.init_db()
    clinica_mod.init_clinica()
    auth_mod.init_auth()

    client = app_mod.app.test_client()
    return client, tmp_path


def _crea_admin_e_ottieni_csrf(client, username="admin", password="PasswordSicura123!"):
    r = client.post("/api/auth/setup", json={
        "nome_completo": "Dr. Admin Test",
        "username": username,
        "password": password,
    })
    assert r.status_code == 201, r.get_json()
    r_me = client.get("/api/auth/me")
    assert r_me.status_code == 200
    return r_me.get_json()["csrf_token"]


def test_setup_default_deny_e_csrf(client_env):
    client, _ = client_env

    # Endpoint pubblici ok
    assert client.get("/health").status_code == 200
    assert client.get("/manifest.json").status_code == 200

    # Senza utenti: / -> redirect /setup, /api/* -> 401
    r_root = client.get("/")
    assert r_root.status_code == 302 and "/setup" in r_root.headers["Location"]
    assert client.get("/api/pazienti").status_code == 401

    # Setup primo admin
    csrf = _crea_admin_e_ottieni_csrf(client)

    # Secondo setup bloccato (409)
    r_dup = client.post("/api/auth/setup", json={
        "nome_completo": "Altro", "username": "altro", "password": "PasswordSicura123!"
    })
    assert r_dup.status_code == 409

    # Mutazione SENZA CSRF -> 403
    r_nocsrf = client.post("/api/pazienti", json={
        "nome": "Mario", "cognome": "Rossi", "data_nascita": "1965-05-12"
    })
    assert r_nocsrf.status_code == 403

    # Mutazione CON CSRF -> 201
    r_ok = client.post(
        "/api/pazienti",
        json={"nome": "Mario", "cognome": "Rossi", "data_nascita": "1965-05-12", "sesso": "M"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_ok.status_code == 201


def test_lockout_timeout_e_2fa_totp(client_env):
    client, _ = client_env
    csrf = _crea_admin_e_ottieni_csrf(client)

    # Prepara e attiva 2FA
    r_prep = client.post("/api/auth/2fa/prepara", headers={"X-CSRF-Token": csrf})
    assert r_prep.status_code == 200
    d_prep = r_prep.get_json()
    assert d_prep["qr_svg_data_uri"].startswith("data:image/svg+xml")
    secret = d_prep["secret"]

    codice = auth_mod.calcola_totp(secret)
    r_att = client.post("/api/auth/2fa/attiva", json={"codice": codice}, headers={"X-CSRF-Token": csrf})
    assert r_att.status_code == 200

    # Logout
    assert client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
    assert client.get("/api/pazienti").status_code == 401

    # Login con password corretta ma senza codice 2FA -> chiede TOTP (non autentica ancora)
    r_step1 = client.post("/api/auth/login", json={"username": "admin", "password": "PasswordSicura123!"})
    assert r_step1.status_code == 200
    assert r_step1.get_json().get("richiede_totp") is True
    assert client.get("/api/pazienti").status_code == 401

    # Login con TOTP valido -> ok
    r_step2 = client.post("/api/auth/login", json={
        "username": "admin", "password": "PasswordSicura123!", "totp_code": auth_mod.calcola_totp(secret)
    })
    assert r_step2.status_code == 200 and r_step2.get_json()["successo"] is True
    csrf2 = client.get("/api/auth/me").get_json()["csrf_token"]

    # Disattiva 2FA
    r_dis = client.post("/api/auth/2fa/disattiva", json={"password": "PasswordSicura123!"}, headers={"X-CSRF-Token": csrf2})
    assert r_dis.status_code == 200

    # Simulazione timeout di inattivita'
    with client.session_transaction() as sess:
        sess["ultima_attivita"] = time.time() - (config_mod.SESSION_TIMEOUT_MINUTES * 60 + 120)
    r_scad = client.get("/api/pazienti")
    assert r_scad.status_code == 401
    assert r_scad.get_json().get("sessione_scaduta") is True

    # Lockout brute-force dopo 5 errori
    for _ in range(5):
        r_fail = client.post("/api/auth/login", json={"username": "admin", "password": "Sbagliata123!"})
        assert r_fail.status_code == 401
    r_locked = client.post("/api/auth/login", json={"username": "admin", "password": "PasswordSicura123!"})
    assert r_locked.status_code == 429


def test_ruoli_admin_medico_e_cambio_pw_obbligatorio(client_env):
    client, _ = client_env
    csrf_admin = _crea_admin_e_ottieni_csrf(client)

    # Admin crea medico
    r_u = client.post(
        "/api/utenti",
        json={
            "nome_completo": "Dr.ssa Bianchi",
            "username": "g.bianchi",
            "ruolo": "medico",
            "password": "TempPassword123!",
        },
        headers={"X-CSRF-Token": csrf_admin},
    )
    assert r_u.status_code == 201

    # Logout admin e login medico
    client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf_admin})
    r_log = client.post("/api/auth/login", json={"username": "g.bianchi", "password": "TempPassword123!"})
    assert r_log.status_code == 200
    assert r_log.get_json()["utente"]["deve_cambiare_password"] is True
    csrf_med = client.get("/api/auth/me").get_json()["csrf_token"]

    # Finche' non cambia password, API cliniche -> 403
    r_blk = client.get("/api/pazienti")
    assert r_blk.status_code == 403
    assert r_blk.get_json().get("deve_cambiare_password") is True

    # Cambio password medico
    r_cpw = client.post(
        "/api/auth/cambia-password",
        json={"password_attuale": "TempPassword123!", "nuova_password": "NuovaPassword456!"},
        headers={"X-CSRF-Token": csrf_med},
    )
    assert r_cpw.status_code == 200

    # Ora puo' usare API cliniche, ma NON quelle admin
    assert client.get("/api/pazienti").status_code == 200
    assert client.get("/api/utenti").status_code == 403
    assert client.get("/api/audit").status_code == 403


def test_web_native_downloads_e_backup_a_caldo(client_env):
    client, tmp_path = client_env
    csrf = _crea_admin_e_ottieni_csrf(client)
    hdr = {"X-CSRF-Token": csrf}

    # Crea paziente, scheda e visita
    pid = client.post(
        "/api/pazienti",
        json={"nome": "Anna", "cognome": "Verdi", "data_nascita": "1972-03-10", "sesso": "F"},
        headers=hdr,
    ).get_json()["id"]

    client.put(
        f"/api/clinica/{pid}/scheda",
        json={"diagnosi": "SLA bulbare", "altezza_cm": 165, "peso_buona_salute": 62},
        headers=hdr,
    )
    vid = client.post(
        "/api/visite",
        json={"paziente_id": pid, "tipo": "prima_visita", "setting": "ambulatorio", "data_visita": "2026-11-27"},
        headers=hdr,
    ).get_json()["id"]
    client.put(
        f"/api/visite/{vid}",
        json={
            "setting": "ambulatorio",
            "data_visita": "2026-11-27",
            "stato": "completata",
            "dati": {"parametri_clinici": {"peso": "60"}},
        },
        headers=hdr,
    )

    # 1. Export Word -> download HTTP .docx diretto (niente os.startfile)
    r_word = client.post(f"/api/visite/{vid}/esporta", json={"template": "test_template.docx"}, headers=hdr)
    assert r_word.status_code == 200
    assert r_word.data[:2] == b"PK"  # file zip/docx valido
    assert r_word.headers.get("X-Filename", "").endswith(".docx")

    # 2. Modello riferimento -> download HTTP .docx
    r_mod = client.post("/api/templates/genera-modello", headers=hdr)
    assert r_mod.status_code == 200 and r_mod.data[:2] == b"PK"

    # 3. Scarica template e verifica lista
    assert "test_template.docx" in client.get("/api/templates").get_json()
    r_tpl = client.get("/api/templates/test_template.docx")
    assert r_tpl.status_code == 200 and r_tpl.data[:2] == b"PK"

    # 4. Upload, visualizzazione inline e cancellazione PDF allegato
    fake_pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
    r_up = client.post(
        f"/api/visite/{vid}/allegati",
        data={"file": (io.BytesIO(fake_pdf), "referto_emg.pdf")},
        content_type="multipart/form-data",
        headers=hdr,
    )
    assert r_up.status_code == 200
    r_pdf = client.get(f"/api/visite/{vid}/allegati/referto_emg.pdf")
    assert r_pdf.status_code == 200 and r_pdf.mimetype == "application/pdf"
    r_pdf_del = client.delete(f"/api/visite/{vid}/allegati/referto_emg.pdf", headers=hdr)
    assert r_pdf_del.status_code == 200
    assert client.get(f"/api/visite/{vid}/allegati/referto_emg.pdf").status_code == 404

    # 5. Export CSV completo e anonimo
    r_csv = client.get("/api/esporta/csv?tipo=pazienti&anonimizza=true")
    assert r_csv.status_code == 200
    txt = r_csv.data.decode("utf-8-sig")
    assert "Verdi" not in txt and pid in txt

    # 6. Audit log popolato (admin)
    audit = client.get("/api/audit").get_json()
    azioni = {e["azione"] for e in audit}
    assert "export_word" in azioni and "export_csv" in azioni

    # 7. Backup a caldo WAL
    creati = config_mod.esegui_backup_a_caldo()
    assert len(creati) == 3


def test_coerenza_html_js_e_pagine_auth(client_env):
    client, _ = client_env
    # Verifica rendering /setup e /login
    assert client.get("/setup").status_code == 200
    _crea_admin_e_ottieni_csrf(client)

    r_home = client.get("/")
    assert r_home.status_code == 200
    html = r_home.get_data(as_text=True)

    # Nessun fetch() diretto rimasto fuori da chiamaApi
    js = re.findall(r"<script>([\s\S]*?)</script>", html)[-1]
    fetch_diretti = re.findall(r"\bfetch\(", js)
    assert len(fetch_diretti) == 1, f"Atteso solo 1 fetch() dentro chiamaApi, trovati {len(fetch_diretti)}"

    # Tutti gli ID getElementById esistono nell'HTML
    ids_def = set(re.findall(r'\bid="([^"]+)"', html))
    ids_usati = set(re.findall(r'getElementById\("([^"]+)"\)', html))
    assert not (ids_usati - ids_def), f"ID mancanti: {ids_usati - ids_def}"

    # Tutti gli handler onclick/onchange esistono nel JS
    handlers = set(re.findall(r'on(?:click|change)="([a-zA-Z_][a-zA-Z0-9_]*)\(', html))
    defs = set(re.findall(r"(?:async\s+)?function\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\(", js))
    assert not (handlers - defs), f"Handler mancanti: {handlers - defs}"

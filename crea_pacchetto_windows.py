"""
Genera il pacchetto portabile `Ambumotoneurone_Windows_Installer.zip` pronto per
essere copiato e installato su qualsiasi altro PC Windows (anche offline e senza
privilegi di amministratore).

Uso:
    python crea_pacchetto_windows.py                 # pacchetto pulito (senza dati pazienti)
    python crea_pacchetto_windows.py --includi-dati  # include anche anagrafica.db, clinica.db, allegati_pdf
"""

import argparse
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()
OUTPUT_ZIP = BASE_DIR / "Ambumotoneurone_Windows_Installer.zip"

FILE_PROGETTO = [
    "app.py",
    "auth.py",
    "clinica.py",
    "config.py",
    "server.py",
    "gunicorn.conf.py",
    "requirements.txt",
    ".env.example",
    "installa_windows.bat",
    "avvia_webapp.bat",
    "LEGGIMI_INSTALLAZIONE.txt",
]

CARTELLE_PROGETTO = [
    "maschere",
    "static",
    "templates",
    "template_lettere",
    "python313",
]

ESCLUDI_NOMI = {"__pycache__", ".pytest_cache"}


def aggiungi_cartella_a_zip(zf: zipfile.ZipFile, cartella: Path, prefisso_zip: str):
    for percorso in sorted(cartella.rglob("*")):
        if any(parte in ESCLUDI_NOMI for parte in percorso.parts):
            continue
        if percorso.is_file():
            rel = percorso.relative_to(cartella).as_posix()
            zf.write(percorso, f"{prefisso_zip}/{rel}")


def main():
    parser = argparse.ArgumentParser(description="Crea ZIP installer portabile per Windows.")
    parser.add_argument(
        "--includi-dati",
        action="store_true",
        help="Include anche anagrafica.db, clinica.db e allegati_pdf nel pacchetto.",
    )
    args = parser.parse_args()

    # Usa il Python dell'ambiente corrente per scaricare le wheel offline
    with tempfile.TemporaryDirectory() as tmpdir:
        wheels_dir = Path(tmpdir) / "wheels"
        wheels_dir.mkdir()

        print("[1/3] Download pacchetti offline (wheels) per Windows...")
        cmd = [
            sys.executable,
            "-m",
            "pip",
            "download",
            "-r",
            str(BASE_DIR / "requirements.txt"),
            "-d",
            str(wheels_dir),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            print("Errore pip download:", res.stderr)
            sys.exit(1)

        wheels_trovate = list(wheels_dir.glob("*"))
        print(f"      Scaricate {len(wheels_trovate)} wheel offline.")

        print(f"[2/3] Creazione archivio {OUTPUT_ZIP.name}...")
        radice = "Ambumotoneurone"
        with zipfile.ZipFile(OUTPUT_ZIP, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for nome_file in FILE_PROGETTO:
                p = BASE_DIR / nome_file
                if p.exists():
                    zf.write(p, f"{radice}/{nome_file}")

            for nome_dir in CARTELLE_PROGETTO:
                d = BASE_DIR / nome_dir
                if d.exists():
                    print(f"      + aggiungo cartella {nome_dir}/ ...")
                    aggiungi_cartella_a_zip(zf, d, f"{radice}/{nome_dir}")

            print("      + aggiungo cartella wheels/ ...")
            aggiungi_cartella_a_zip(zf, wheels_dir, f"{radice}/wheels")

            if args.includi_dati:
                print("      + includo database e allegati locali (--includi-dati)...")
                for db_nome in ("anagrafica.db", "clinica.db"):
                    db_p = BASE_DIR / db_nome
                    if db_p.exists():
                        zf.write(db_p, f"{radice}/{db_nome}")
                all_dir = BASE_DIR / "allegati_pdf"
                if all_dir.exists():
                    aggiungi_cartella_a_zip(zf, all_dir, f"{radice}/allegati_pdf")

    mb = OUTPUT_ZIP.stat().st_size / (1024 * 1024)
    print(f"[3/3] Completato! Creato: {OUTPUT_ZIP} ({mb:.1f} MB)")


if __name__ == "__main__":
    main()

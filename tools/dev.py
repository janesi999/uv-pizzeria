"""Lokálny test celej Etapy 7 na jednom počítači: pizzeria + cloud + web naraz.

    source .venv/bin/activate
    python tools/dev.py

Spustí:
  - LOKÁLNY server (pult, kuchyňa, admin)  http://localhost:8000   – tvoja databáza z .env
  - CLOUD (API pre web)                    http://localhost:9000   – vlastná databáza data/cloud.db
  - WEB (verejná stránka)                  http://localhost:8080   – v ostrom režime proti cloudu

Spoločný tajný token (SYNC_TOKEN) si vygeneruje sám, ak nie je nastavený.
Ctrl+C zastaví všetko. Nasadenie na VPS a doménu rieši Etapa 9.
"""
import argparse
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
COLORS = {"lokal": "\033[36m", "cloud": "\033[35m", "web  ": "\033[33m"}
RESET = "\033[0m"
# web smie volať cloud z localhost aj z IP v domácej sieti (mobil cez Wi-Fi)
LAN_ORIGINS = r"^https?://(localhost|127\.0\.0\.1|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)(:\d+)?$"


def lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))  # nič sa neposiela, len zistí vlastnú adresu v sieti
            return s.getsockname()[0]
    except OSError:
        return None


def port_free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def migrate(env: dict, label: str) -> None:
    r = subprocess.run([PY, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        print(f"Migrácia databázy ({label}) zlyhala:\n{r.stderr}")
        sys.exit(1)


def pipe(name: str, proc: subprocess.Popen) -> None:
    color = COLORS.get(name, "")
    for line in proc.stdout:
        sys.stdout.write(f"{color}[{name}]{RESET} {line}")
        sys.stdout.flush()


def main() -> None:
    ap = argparse.ArgumentParser(description="Pizzeria + cloud + web naraz (lokálny test Etapy 7)")
    ap.add_argument("--local-port", type=int, default=8000)
    ap.add_argument("--cloud-port", type=int, default=9000)
    ap.add_argument("--web-port", type=int, default=8080)
    ap.add_argument("--cloud-db", default="sqlite:///./data/cloud.db")
    args = ap.parse_args()

    for p in (args.local_port, args.cloud_port, args.web_port):
        if not port_free(p):
            sys.exit(f"Port {p} je obsadený – nebeží už server? Zastav ho (Ctrl+C) alebo zvoľ iný port.")

    token = os.environ.get("SYNC_TOKEN") or secrets.token_urlsafe(32)
    base = {**os.environ, "PYTHONUNBUFFERED": "1", "SYNC_TOKEN": token}
    local_env = {**base, "APP_MODE": "local", "CLOUD_URL": f"http://127.0.0.1:{args.cloud_port}"}
    cloud_env = {**base, "APP_MODE": "cloud", "DATABASE_URL": args.cloud_db, "CLOUD_URL": "",
                 "CORS_ORIGIN_REGEX": LAN_ORIGINS}

    print("Aktualizujem databázy…")
    migrate(local_env, "pizzeria")
    migrate(cloud_env, "cloud")

    uvicorn = [PY, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0"]
    procs = {
        "cloud": subprocess.Popen(uvicorn + ["--port", str(args.cloud_port)], cwd=ROOT, env=cloud_env,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True),
        "lokal": subprocess.Popen(uvicorn + ["--port", str(args.local_port)], cwd=ROOT, env=local_env,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True),
        "web  ": subprocess.Popen([PY, "-m", "http.server", str(args.web_port), "--bind", "0.0.0.0",
                                   "--directory", str(ROOT / "web")], cwd=ROOT, env=base,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True),
    }
    for name, proc in procs.items():
        threading.Thread(target=pipe, args=(name, proc), daemon=True).start()

    ip = lan_ip()
    time.sleep(1.5)
    print(f"""
──────────────────────────────────────────────────────────────
  Pult / kuchyňa / admin   http://localhost:{args.local_port}
  Web (zákazník)           http://localhost:{args.web_port}
  Cloud API                http://localhost:{args.cloud_port}/api/stav""" + (f"""

  Z mobilu / iPadu v tej istej Wi-Fi:
  Pult                     http://{ip}:{args.local_port}
  Web                      http://{ip}:{args.web_port}""" if ip else "") + """

  Ctrl+C zastaví všetko.
──────────────────────────────────────────────────────────────
""")

    def stop(*_):
        for proc in procs.values():
            if proc.poll() is None:
                proc.terminate()  # SIGTERM – uvicorn aj http.server sa ukončia čisto
        for proc in procs.values():
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
        sys.exit(0)

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    while True:
        for name, proc in procs.items():
            if proc.poll() is not None:
                print(f"\n[{name.strip()}] skončil (kód {proc.returncode}) – zastavujem ostatné.")
                stop()
        time.sleep(0.5)


if __name__ == "__main__":
    main()

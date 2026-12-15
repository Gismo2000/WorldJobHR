"""Local installation and operator commands. Run from the checkout root."""

import argparse
import os
import secrets
import socket
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

ROOT = Path(__file__).resolve().parent
STATE = ROOT / ".runtime"
DB = STATE / "postgres"
BIN = Path(sys.prefix) / "Lib/site-packages/pgserver/pginstall/bin"
ENV = ROOT / ".env"
PORT = 55432


def pg(name, *args, **kwargs):
    exe = BIN / (name + ".exe")
    if not exe.exists():
        raise SystemExit(
            "Embedded PostgreSQL requires Windows x64 and Python 3.12. See README for external PostgreSQL."
        )
    return subprocess.run([exe, *args], **kwargs)


def initialize():
    if ENV.exists() or DB.exists():
        raise SystemExit("Existing state detected. No changes made. Use db-start or check README.")
    with socket.socket() as test:
        try:
            test.bind(("127.0.0.1", PORT))
        except OSError:
            raise SystemExit(
                f"Port {PORT} is in use. Set up an external database as described in README."
            ) from None
    # initdb on Windows runs under a restricted token. An elevated account
    # can otherwise have access only through the disabled Administrators group.
    if os.name == "nt":
        import win32api
        import win32con
        import win32security

        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        try:
            user = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        finally:
            token.Close()
        sid = win32security.ConvertSidToStringSid(user)
        subprocess.run(
            ["icacls.exe", STATE, "/grant", f"*{sid}:(OI)(CI)F"],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    password = secrets.token_urlsafe(36)
    with tempfile.NamedTemporaryFile(mode="w", dir=STATE, delete=False) as handle:
        handle.write(password + "\n")
    try:
        pg(
            "initdb",
            "-D",
            DB,
            "-U",
            "postgres",
            "-E",
            "UTF8",
            "--locale=C",
            "--auth=scram-sha-256",
            "--pwfile=" + handle.name,
            check=True,
        )
    finally:
        Path(handle.name).unlink(missing_ok=True)
    with (DB / "postgresql.conf").open("a", encoding="utf-8") as file:
        file.write(f"\nlisten_addresses = '127.0.0.1'\nport = {PORT}\n")
    # Keep the generated credential out of command-line arguments and logs.
    url = f"postgresql://postgres:{password}@127.0.0.1:{PORT}/postgres"
    with ENV.open("x", encoding="utf-8") as file:
        file.write(
            (ROOT / ".env.example")
            .read_text(encoding="utf-8")
            .replace("\nDATABASE_URL=\n", f"\nDATABASE_URL={url}\n")
        )
    print("Initialized local PostgreSQL. Edit MODEL in .env if needed.")


def database(start):
    if not (DB / "PG_VERSION").exists():
        raise SystemExit("No managed cluster. Run init or use an external DATABASE_URL.")
    cmd = ["-D", DB]
    status = pg("pg_ctl", *cmd, "status", stdout=subprocess.DEVNULL).returncode
    if status not in (0, 3):
        raise SystemExit("Cannot determine cluster status.")
    if start and status == 3:
        pg("pg_ctl", *cmd, "-w", "-l", STATE / "postgres.log", "start", check=True)
    elif not start and status == 0:
        pg("pg_ctl", *cmd, "-w", "-m", "fast", "stop", check=True)


def backup():
    if not (DB / "PG_VERSION").exists() or not ENV.exists():
        raise SystemExit("For external databases use pg_dump. See README.")
    import shutil

    from psycopg.conninfo import conninfo_to_dict

    url = dotenv_values(ENV)["DATABASE_URL"]
    if os.getenv("DATABASE_URL") != url:
        raise SystemExit("DATABASE_URL differs from .env. Refusing ambiguous backup.")
    cfg = conninfo_to_dict(url)
    if (
        cfg.get("host") != "127.0.0.1"
        or cfg.get("port") != str(PORT)
        or cfg.get("dbname") != "postgres"
    ):
        raise SystemExit("Use pg_dump to back up an external database.")
    folder = STATE / "backups" / datetime.now().strftime("%Y%m%d-%H%M%S")
    folder.mkdir(parents=True)
    target = folder / "database.dump"
    pg(
        "pg_dump",
        "-Fc",
        "-h",
        "127.0.0.1",
        "-p",
        str(PORT),
        "-U",
        "postgres",
        "-d",
        "postgres",
        "-f",
        target,
        env={**os.environ, "PGPASSWORD": cfg["password"]},
        check=True,
    )
    pg("pg_restore", "-l", target, stdout=subprocess.DEVNULL, check=True)
    if Path("data").is_dir():
        shutil.copytree("data", folder / "data")
    print("Private backup:", folder)


def doctor():
    import httpx
    import psycopg

    url = os.getenv("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL missing. Run init or configure PostgreSQL.")
    with psycopg.connect(url, connect_timeout=5) as conn:
        if not conn.execute("select 1 from pg_available_extensions where name='vector'").fetchone():
            raise SystemExit("PostgreSQL requires pgvector.")
    print("PostgreSQL / pgvector OK")
    host = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    try:
        result = httpx.get(host + "/api/tags", timeout=8, trust_env=False).raise_for_status().json()
    except httpx.HTTPError:
        raise SystemExit("Cannot reach Ollama. Start Ollama and check OLLAMA_URL.") from None
    available = {m["name"].removesuffix(":latest") for m in result["models"]}
    required = {
        os.environ.get("MODEL", "qwen3.5:9b-q4_K_M"),
        "bge-m3",
        os.getenv("FAST_MODEL") or "bge-m3",
    }
    missing = [name for name in sorted(required) if name.removesuffix(":latest") not in available]
    if missing:
        raise SystemExit("Missing Ollama models: " + ", ".join(missing))
    print("Ollama models OK")


def main():
    os.chdir(ROOT)
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=(
            "init",
            "db-start",
            "db-stop",
            "doctor",
            "serve",
            "worker",
            "backup",
            "index-notes",
        ),
    )
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    STATE.mkdir(mode=0o700, exist_ok=True)
    load_dotenv(ENV)
    match args.action:
        case "init":
            initialize()
        case "db-start" | "db-stop":
            database(args.action == "db-start")
        case "doctor":
            doctor()
        case "backup":
            backup()
        case "serve":
            import uvicorn

            uvicorn.run(
                "app.main:app",
                host="127.0.0.1",
                port=args.port,
                proxy_headers=False,
                access_log=False,
            )
        case "worker":
            from app.background import main as worker

            worker()
        case "index-notes":
            from app.rag import index_notes

            print("Indexed passages:", index_notes())


if __name__ == "__main__":
    main()

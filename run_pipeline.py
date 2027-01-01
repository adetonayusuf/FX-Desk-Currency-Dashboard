#!/usr/bin/env python3
"""
Runs the NGN FX pipeline from start to finish. The scheduled tasks call this.

    python run_pipeline.py daily      CBN, cross rate, street rates, inputs
    python run_pipeline.py street     street rates and inputs only
    python run_pipeline.py report     no downloads: inputs, alerts, dashboard

Every profile ends with alerts, a CSV backup and a rebuilt dashboard
(reports/NGN FX Dashboard.html), even when a download failed.

What it takes care of
    - only one run at a time (both tasks fire together when the PC wakes up)
    - waits up to 5 minutes for the internet to come back after sleep
    - retries a failed step once after a pause
    - installs new packages and re-applies sql/schema.sql after an update
    - reloads the full CBN history if more than 20 days were missed
    - audits the whole database against the CBN once a week (report in audit/)
    - one log file per day in logs/, kept for 90 days

Exit code: 0 if the main step (CBN for daily, street rates for street) loaded.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "ingest"))

LOGS = ROOT / "logs"
LOCK = LOGS / "run.lock"
LOCK_STALE = 45 * 60          # seconds: a lock this old belongs to a run that died
STEP_TIMEOUT = 15 * 60
RETRY_PAUSE = 60
log = logging.getLogger("run")

STEPS = {
    # name: (script and arguments, needs internet, label)
    "cbn": (["ingest/cbn_ingest.py", "--mode", "daily"], True, "CBN rates"),
    "cross": (["ingest/global_rates_ingest.py"], True, "ECB reference rates"),
    "street": (["ingest/parallel_rates_ingest.py"], True, "Street rates"),
    "inputs": (["ingest/load_inputs.py"], False, "Inputs workbook"),
    "quotes_csv": (["ingest/load_manual_quotes.py"], False, "Old quotes sheet (CSV)"),
    "audit": (["quality/audit_report.py"], True, "Weekly audit"),
    "alerts": (["pipeline/alerts.py"], False, "Alerts"),
    "backup": (["pipeline/backup.py"], False, "Backup"),
    "dashboard": (["pipeline/build_dashboard.py"], False, "Dashboard"),
}
PROFILES = {
    "daily": ["cbn", "cross", "street", "inputs", "quotes_csv", "alerts", "backup", "dashboard"],
    "street": ["street", "inputs", "alerts", "backup", "dashboard"],
    "report": ["inputs", "quotes_csv", "alerts", "backup", "dashboard"],
}
MAIN_STEP = {"daily": "cbn", "street": "street", "report": "dashboard"}


def start_logging() -> Path:
    LOGS.mkdir(exist_ok=True)
    path = LOGS / f"run_{datetime.now():%Y-%m-%d}.log"
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s",
                        handlers=[logging.FileHandler(path, encoding="utf-8"), logging.StreamHandler(sys.stdout)])
    cutoff = time.time() - 90 * 86400
    for old in LOGS.glob("*.log"):
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            pass
    return path


def acquire_lock(wait_seconds: int = 20 * 60) -> bool:
    deadline = time.time() + wait_seconds
    told = False
    while True:
        try:
            fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {datetime.now():%Y-%m-%d %H:%M:%S}".encode())
            os.close(fd)
            return True
        except FileExistsError:
            try:
                if time.time() - LOCK.stat().st_mtime > LOCK_STALE:
                    log.warning("Removing a lock left by a run that did not finish")
                    LOCK.unlink(missing_ok=True)
                    continue
            except OSError:
                continue
        if time.time() > deadline:
            return False
        if not told:
            log.info("Another run is in progress - waiting for it to finish")
            told = True
        time.sleep(5)


def child(args: list[str], timeout: int = STEP_TIMEOUT) -> int:
    """Run a script with this Python and copy its output into the log."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    try:
        r = subprocess.run([sys.executable, *args], cwd=ROOT, env=env, timeout=timeout,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                           text=True, encoding="utf-8", errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out, code = r.stdout or "", r.returncode
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        out += f"\nStopped after {timeout // 60} minutes"
        code = 1
    for line in out.rstrip().splitlines():
        log.info("    %s", line[24:] if line[:2] == "20" and line[10:11] == " " else line)
    return code


def ensure_packages() -> None:
    req = ROOT / "requirements.txt"
    digest = hashlib.sha256(req.read_bytes()).hexdigest()
    marker = Path(sys.prefix) / ".ngnfx-requirements"
    if marker.exists() and marker.read_text().strip() == digest:
        return
    log.info("Installing packages after an update")
    if child(["-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", str(req)]) == 0:
        try:
            marker.write_text(digest)
        except OSError:
            pass
    else:
        log.warning("Package installation failed - trying again on the next run")


def ensure_schema(wait_seconds: int = 180) -> bool:
    """Wait for PostgreSQL, then apply sql/schema.sql if it changed."""
    from common import connect
    import psycopg

    deadline = time.time() + wait_seconds
    while True:
        try:
            conn = connect()
            break
        except psycopg.OperationalError as exc:
            if "password authentication failed" in str(exc) or time.time() > deadline:
                log.error("Cannot connect to PostgreSQL: %s", str(exc).strip().splitlines()[0])
                return False
            log.info("PostgreSQL is not ready yet - waiting")
            time.sleep(10)
    sql = (ROOT / "sql" / "schema.sql").read_bytes().replace(b"\r\n", b"\n")
    digest = hashlib.sha256(sql).hexdigest()
    with conn, conn.cursor() as cur:
        cur.execute("select to_regclass('ops.schema_state') is not null")
        current = None
        if cur.fetchone()[0]:
            cur.execute("select sha256 from ops.schema_state")
            row = cur.fetchone()
            current = row[0] if row else None
        if current != digest:
            log.info("Updating the database structure")
            cur.execute(sql.decode("utf-8"))
            cur.execute("""insert into ops.schema_state (id, sha256) values (1, %s)
                           on conflict (id) do update set sha256 = excluded.sha256, applied_at = now()""", (digest,))
    return True


def wait_for_internet(seconds: int | None = None) -> bool:
    from common import online

    seconds = int(os.getenv("NGNFX_NET_WAIT", "300")) if seconds is None else seconds
    deadline = time.time() + seconds
    first = True
    while not online():
        if time.time() > deadline:
            return False
        if first:
            log.info("No internet yet - waiting up to %d minutes", seconds // 60)
            first = False
        time.sleep(15)
    return True


def adjust_for_gaps(steps: list[str]) -> dict[str, list[str]]:
    """Return argument overrides; may drop 'street' if it was collected minutes ago."""
    from common import connect

    override: dict[str, list[str]] = {}
    with connect() as conn, conn.cursor() as cur:
        cur.execute("select max(rate_date), current_date from silver.cbn_nfem_daily")
        latest, today = cur.fetchone()
        if "cbn" in steps and (latest is None or today - latest > timedelta(days=20)):
            log.info("Latest CBN rate is %s - loading the full history to fill the gap", latest)
            override["cbn"] = ["ingest/cbn_ingest.py", "--mode", "backfill"]
        if "cbn" in steps:
            newest = max((f.stat().st_mtime for f in (ROOT / "audit").glob("audit_*.md")), default=0)
            if time.time() - newest > 7 * 86400:
                steps.insert(steps.index("alerts"), "audit")
        if "street" in steps:
            cur.execute("""select 1 from ops.pipeline_run where pipeline = 'parallel_rates'
                              and status in ('success', 'warning') and finished_at > now() - interval '20 minutes'""")
            if cur.fetchone():
                log.info("Street rates were collected less than 20 minutes ago - not collecting again")
                steps.remove("street")
    return override


def main() -> int:
    ap = argparse.ArgumentParser(description="Run the NGN FX pipeline")
    ap.add_argument("profile", nargs="?", choices=sorted(PROFILES), default="daily")
    ap.add_argument("--open", action="store_true", help="open the dashboard when finished")
    args = ap.parse_args()
    start_logging()
    log.info("===== %s run =====", args.profile)

    if not acquire_lock():
        log.warning("Another run is still going after 20 minutes - stopping this one")
        return 0
    results: dict[str, int] = {}
    try:
        ensure_packages()
        if not ensure_schema():
            return 1
        steps = list(PROFILES[args.profile])
        override = adjust_for_gaps(steps)
        main_skipped = MAIN_STEP[args.profile] not in steps
        needs_net = any(STEPS[s][1] for s in steps)
        have_net = wait_for_internet() if needs_net else True
        if not have_net:
            log.error("Still no internet - skipping downloads, rebuilding the dashboard from saved data")
        for name in steps:
            script, net, label = STEPS[name]
            if net and not have_net:
                results[name] = 1
                continue
            log.info("--- %s", label)
            cmd = override.get(name, script)
            code = child(cmd)
            if code == 1 and net and name != "audit":
                log.warning("%s failed - trying once more in %d seconds", label, RETRY_PAUSE)
                time.sleep(RETRY_PAUSE)
                code = child(cmd)
            results[name] = code
            if code:
                log.error("%s: failed (code %d)", label, code)
        failed = [STEPS[n][2] for n, c in results.items() if c]
        log.info("===== finished: %s =====", "all steps OK" if not failed else "failed: " + ", ".join(failed))
        if args.open and sys.platform == "win32" and (ROOT / "reports" / "NGN FX Dashboard.html").exists():
            app = ROOT / "open_app.ps1"
            try:
                subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(app)], timeout=60, check=True)
            except (OSError, subprocess.SubprocessError):
                os.startfile(ROOT / "reports" / "NGN FX Dashboard.html")    # noqa: S606
        return 0 if main_skipped else results.get(MAIN_STEP[args.profile], 1)
    except Exception:
        log.exception("Run stopped by an unexpected error")
        return 1
    finally:
        LOCK.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())

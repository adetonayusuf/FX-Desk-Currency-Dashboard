#!/usr/bin/env python3
"""
Save the data that cannot be downloaded again to CSV files in backups/.

CBN history can always be reloaded from the CBN. Street quotes, your own quotes,
bids, payables and settings cannot, so every run writes them to
backups/YYYY-MM/<table>.csv (overwritten through the month, kept afterwards).
The inputs workbook itself is copied once a day when it has changed; the last 60
copies are kept in backups/inputs. A table that has become empty never replaces a
backup that has rows: that one is kept with the date added to its name.

    python pipeline/backup.py
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ingest"))
from common import ROOT, WAT, connect, setup_logging  # noqa: E402

TABLES = {
    "street_and_manual_quotes": "select * from silver.fx_rate_observation order by obs_id",
    "bids": "select * from ops.fx_bid order by bid_id",
    "payables": "select * from ops.fx_payable order by row_key",
    "holidays": "select * from ref.ng_public_holiday order by holiday_date",
    "settings": "select * from ref.app_setting order by setting_key",
    "alerts": "select * from ops.alert order by alert_id",
}
log = logging.getLogger("backup")


def lines(path: Path) -> int:
    with path.open("rb") as f:
        return sum(1 for _, _ in zip(f, range(2)))


def keep_workbook() -> None:
    src, folder = ROOT / "data" / "manual" / "NGN FX Inputs.xlsx", ROOT / "backups" / "inputs"
    if not src.exists():
        return
    folder.mkdir(parents=True, exist_ok=True)
    old = sorted(folder.glob("NGN FX Inputs 2*.xlsx"))
    try:
        digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()      # noqa: E731
        if not old or digest(old[-1]) != digest(src):
            shutil.copy2(src, folder / f"NGN FX Inputs {datetime.now(WAT):%Y-%m-%d}.xlsx")
        for extra in sorted(folder.glob("NGN FX Inputs 2*.xlsx"))[:-60]:
            extra.unlink()
    except OSError as exc:
        log.warning("The inputs workbook was not backed up: %s", exc)


def main() -> int:
    folder = ROOT / "backups" / datetime.now(WAT).strftime("%Y-%m")
    folder.mkdir(parents=True, exist_ok=True)
    with connect() as conn, conn.cursor() as cur:
        for name, sql in TABLES.items():
            tmp = folder / f"{name}.csv.tmp"
            with tmp.open("wb") as f, cur.copy(f"copy ({sql}) to stdout with (format csv, header)") as copy:
                for block in copy:
                    f.write(block)
            target = folder / f"{name}.csv"
            if target.exists() and lines(tmp) <= 1 < lines(target):
                target.replace(folder / f"{name} until {datetime.now(WAT):%Y-%m-%d %H%M}.csv")
            tmp.replace(target)                      # never leaves a half-written file
    keep_workbook()
    log.info("Backed up %d tables to %s", len(TABLES), folder.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())

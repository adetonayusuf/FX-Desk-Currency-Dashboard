#!/usr/bin/env python3
"""
Small model settings the report relies on (safe to run again):
short dates instead of "Thursday, December 31, 2026", and currency codes in
CCY Weekly sorted USD, GBP, EUR ... instead of alphabetically, and rates shown to
2 decimals for every currency except the CFA franc, which needs 4.

    python powerbi/fix_model_formats.py "powerbi/NGN FX Dashboard.SemanticModel"
"""

import sys
from pathlib import Path


def main() -> int:
    tables = Path(sys.argv[1]) / "definition" / "tables"
    changed = []
    for name in ("NFEM", "DQ Issues", "Bids"):
        p = tables / f"{name}.tmdl"
        s = p.open(encoding="utf-8", newline="").read()
        n = s.replace("formatString: Long Date", "formatString: ddd d mmm yyyy")
        if n != s:
            p.open("w", encoding="utf-8", newline="").write(n)
            changed.append(name)
    p = tables / "CCY Weekly.tmdl"
    s = p.open(encoding="utf-8", newline="").read()
    old = "\t\tsourceColumn: iso_code\r\n\r\n"
    if old in s:
        p.open("w", encoding="utf-8", newline="").write(
            s.replace(old, "\t\tsourceColumn: iso_code\r\n\t\tsortByColumn: sort_order\r\n\r\n", 1))
        changed.append("CCY Weekly")
    p = tables / "_Measures.tmdl"
    s = p.open(encoding="utf-8", newline="").read()
    fmt = "\t\tformatString: #,##0.00##\r\n"
    if fmt in s:
        out = []
        for block in s.split("\r\n\r\n"):
            if fmt in block + "\r\n" and "\tmeasure " in block:
                block = (block + "\r\n").replace(fmt, "", 1).rstrip("\r\n")
                block += ("\r\n\r\n\t\tformatStringDefinition = IF ( SELECTEDVALUE ( 'CCY Daily'[iso_code] ) = \"XOF\", "
                          "\"#,##0.0000\", \"#,##0.00\" )")
            out.append(block)
        p.open("w", encoding="utf-8", newline="").write("\r\n\r\n".join(out))
        changed.append("_Measures")
    # dollar-only tables: always 2 decimals
    for name in ("NFEM Weekly", "NFEM Monthly", "FX Range", "FX Payables", "Outlook"):
        p = tables / f"{name}.tmdl"
        s = p.open(encoding="utf-8", newline="").read()
        if "#,##0.00##" in s:
            p.open("w", encoding="utf-8", newline="").write(s.replace("#,##0.00##", "#,##0.00"))
            changed.append(name)
    print("Updated: " + (", ".join(changed) or "nothing (already up to date)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())

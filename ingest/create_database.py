#!/usr/bin/env python3
"""
Create the PostgreSQL database named in DATABASE_URL if it does not exist yet.

Connects to the server's default 'postgres' database with the same user and
password, checks pg_database, and runs CREATE DATABASE only when needed.

    python ingest/create_database.py
"""

from __future__ import annotations

import os
import sys

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


def main() -> int:
    url = os.getenv("DATABASE_URL")
    if not url:
        print("DATABASE_URL is not set. Copy .env.example to .env and fill it in.")
        return 2

    params = conninfo_to_dict(url)
    target_db = params.get("dbname")
    if not target_db:
        print("DATABASE_URL has no database name (expected .../ngn_fx at the end).")
        return 2

    admin_params = dict(params)
    admin_params["dbname"] = "postgres"

    try:
        with psycopg.connect(make_conninfo(**admin_params), autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute("select 1 from pg_database where datname = %s", (target_db,))
                if cur.fetchone():
                    print(f"Database '{target_db}' already exists.")
                    return 0
                cur.execute(sql.SQL("create database {}").format(sql.Identifier(target_db)))
                print(f"Database '{target_db}' created.")
                return 0
    except psycopg.OperationalError as exc:
        print("Could not connect to PostgreSQL. Check that the PostgreSQL service is running")
        print("and that the user/password in DATABASE_URL (.env) are correct.")
        print(f"Details: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())

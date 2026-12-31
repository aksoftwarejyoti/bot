"""Create the MySQL database and apply pending migrations.

Usage: python migrate.py
Settings (env vars): DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME
"""
import os
import re

import pymysql

DB_NAME = os.getenv("DB_NAME", "webcrawler")

# Append new migrations to the end. Never edit one that has already been applied.
MIGRATIONS = [
    ("001_create_jobs", """
        CREATE TABLE IF NOT EXISTS jobs (
            id          BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
            start_url   VARCHAR(2048) NOT NULL,
            max_depth   TINYINT UNSIGNED NOT NULL DEFAULT 1,
            max_pages   INT UNSIGNED NOT NULL DEFAULT 100,
            same_domain BOOLEAN NOT NULL DEFAULT FALSE,
            status      ENUM('queued','running','done','failed') NOT NULL DEFAULT 'queued',
            error       TEXT,
            created_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            finished_at TIMESTAMP NULL,
            INDEX idx_jobs_status (status, id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """),
    ("002_create_pages", """
        CREATE TABLE IF NOT EXISTS pages (
            id           BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
            job_id       BIGINT UNSIGNED NOT NULL,
            url          VARCHAR(2048) NOT NULL,
            url_hash     CHAR(64) NOT NULL,
            depth        TINYINT UNSIGNED NOT NULL,
            status_code  SMALLINT UNSIGNED,
            content_type VARCHAR(255),
            title        TEXT,
            description  TEXT,
            text_content MEDIUMTEXT,
            html         MEDIUMTEXT,
            links        MEDIUMTEXT,
            error        TEXT,
            scraped_at   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE KEY uq_job_url (job_id, url_hash),
            FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """),
]


def connect(database=DB_NAME):
    return pymysql.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER", "root"),
        password=os.getenv("DB_PASSWORD", ""),
        database=database,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
    )


def migrate():
    if not re.fullmatch(r"\w+", DB_NAME):
        raise SystemExit("DB_NAME may only contain letters, digits and underscores")

    server = connect(database=None)
    with server, server.cursor() as cur:
        cur.execute(f"CREATE DATABASE IF NOT EXISTS `{DB_NAME}` CHARACTER SET utf8mb4")

    db = connect()
    with db, db.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version    VARCHAR(100) PRIMARY KEY,
                applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("SELECT version FROM schema_migrations")
        applied = {row["version"] for row in cur.fetchall()}

        for version, sql in MIGRATIONS:
            if version in applied:
                print(f"skip    {version}")
                continue
            cur.execute(sql)
            cur.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
            print(f"applied {version}")


if __name__ == "__main__":
    migrate()

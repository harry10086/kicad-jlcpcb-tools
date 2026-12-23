"""Manage plugin corrections, mappings, and online SZLCSC search."""

import contextlib
import logging
import os
from pathlib import Path
import sqlite3

from .helpers import PLUGIN_PATH
from .lcsc_api import LCSC_API


class Library:
    """Manage local corrections/mappings SQLite stores and SZLCSC online search."""

    def __init__(self, parent):
        self.logger = logging.getLogger(__name__)
        self.parent = parent
        self.datadir = os.path.join(PLUGIN_PATH, "jlcpcb")
        self.rotationsdb_file = os.path.join(self.datadir, "rotations.db")
        self.localcorrectionsdb_file = os.path.join(
            self.parent.project_path, "jlcpcb", "project.db"
        )
        self.globalcorrectionsdb_file = os.path.join(self.datadir, "corrections.db")
        self.correctionsdb_file = (
            self.globalcorrectionsdb_file
            if self.uses_global_correction_database()
            else self.localcorrectionsdb_file
        )
        self.mappingsdb_file = os.path.join(self.datadir, "mappings.db")

        self.logger.debug("sqlite.sqlite_version %s", sqlite3.sqlite_version)

        self.setup()
        self.check_library()

    def setup(self):
        """Check if data directory exists, create it if not."""
        if not os.path.isdir(self.datadir):
            self.logger.info(
                "Data directory '%s' does not exist and will be created.", self.datadir
            )
            Path(self.datadir).mkdir(parents=True, exist_ok=True)
        else:
            self.logger.info("Data directory '%s' exists, not creating", self.datadir)

    def check_library(self):
        """Ensure corrections and mappings tables exist."""
        if (
            not os.path.isfile(self.correctionsdb_file)
            or os.path.getsize(self.correctionsdb_file) == 0
        ):
            self.create_correction_table()
            self.migrate_corrections()
        if (
            not os.path.isfile(self.mappingsdb_file)
            or os.path.getsize(self.mappingsdb_file) == 0
        ):
            self.create_mapping_table()

    def uses_global_correction_database(self):
        """Check if there is a board specific corrections database or not.

        Returns True if the global database is used.
        """
        try:
            with (
                contextlib.closing(
                    sqlite3.connect(self.localcorrectionsdb_file)
                ) as ldb,
                ldb as lcur,
            ):
                result = lcur.execute(
                    "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='correction')"
                ).fetchone()
                if not result:
                    return True

                return result[0] != 1
        except sqlite3.OperationalError:
            return True

    def switch_to_global_correction_database(self, use_global):
        """Switch between global and board local corrections database."""
        currently_using_global = (
            self.correctionsdb_file == self.globalcorrectionsdb_file
        )
        if currently_using_global == use_global:
            return

        if use_global:
            try:
                with (
                    contextlib.closing(
                        sqlite3.connect(self.localcorrectionsdb_file)
                    ) as con,
                    con as cur,
                ):
                    cur.execute("DROP TABLE IF EXISTS correction")
                    cur.commit()
                self.correctionsdb_file = self.globalcorrectionsdb_file
            except OSError:
                self.logger.warning("Failed to remove board local corrections file.")
        else:
            global_corrections = self.get_all_correction_data()
            self.correctionsdb_file = self.localcorrectionsdb_file
            self.create_correction_table()
            for regex, rotation, offset in global_corrections:
                self.insert_correction_data(regex, rotation, offset)

    def search(self, parameters, page=1):
        """Search parts using the SZLCSC online API."""
        return self.online_search(parameters, page)

    def online_search(self, parameters, page=1):
        """Search using the SZLCSC online API."""
        api = LCSC_API()

        keyword_parts = []
        if parameters.get("keyword"):
            keyword_parts.append(parameters["keyword"])
        if parameters.get("part_no"):
            keyword_parts.append(parameters["part_no"])

        search_kw = " ".join(keyword_parts).strip()
        if not search_kw:
            return []

        res = api.search_szlcsc(keyword=search_kw, page=page, page_size=30)
        if not res.get("success"):
            self.logger.error("SZLCSC API Error: %s", res.get("msg"))
            return []

        results = []
        for item in res.get("results", []):
            row = [
                item.get("lcsc", ""),
                item.get("mfr_no", ""),
                item.get("package", ""),
                str(item.get("joints", "")),
                item.get("type", ""),
                str(item.get("stock", "")),
                item.get("mfr", ""),
                item.get("description", ""),
                str(item.get("price", "") or ""),
                item.get("category", ""),
                item.get("url", ""),
                item.get("datasheet", ""),
            ]
            results.append(row)

        return results

    def create_correction_table(self):
        """Create the correction table."""
        self.logger.debug("Create SQLite table for corrections")
        with (
            contextlib.closing(sqlite3.connect(self.correctionsdb_file)) as con,
            con as cur,
        ):
            cur.execute(
                "CREATE TABLE IF NOT EXISTS correction ('regex', 'rotation', 'offset_x', 'offset_y')"
            )
            cur.commit()

    def get_correction_data(self, regex):
        """Get the correction data by its regex."""
        with (
            contextlib.closing(sqlite3.connect(self.correctionsdb_file)) as con,
            con as cur,
        ):
            return cur.execute(
                f"SELECT * FROM correction WHERE regex = '{regex}'"
            ).fetchone()

    def delete_correction_data(self, regex):
        """Delete a correction from the database."""
        with (
            contextlib.closing(sqlite3.connect(self.correctionsdb_file)) as con,
            con as cur,
        ):
            cur.execute(f"DELETE FROM correction WHERE regex = '{regex}'")
            cur.commit()

    def update_correction_data(self, regex, rotation, offset):
        """Update a correction in the database."""
        with (
            contextlib.closing(sqlite3.connect(self.correctionsdb_file)) as con,
            con as cur,
        ):
            cur.execute(
                f"UPDATE correction SET rotation = '{rotation}', offset_x = '{offset[0]}', offset_y = '{offset[1]}' WHERE regex = '{regex}'"
            )
            cur.commit()

    def insert_correction_data(self, regex, rotation, offset):
        """Insert a correction into the database."""
        with (
            contextlib.closing(sqlite3.connect(self.correctionsdb_file)) as con,
            con as cur,
        ):
            cur.execute(
                "INSERT INTO correction VALUES (?, ?, ?, ?)",
                (regex, rotation, offset[0], offset[1]),
            )
            cur.commit()

    def get_all_correction_data(self):
        """Get all corrections from the database."""
        with (
            contextlib.closing(sqlite3.connect(self.correctionsdb_file)) as con,
            con as cur,
        ):
            try:
                result = cur.execute(
                    "SELECT * FROM correction ORDER BY regex ASC"
                ).fetchall()
                return [(c[0], int(c[1]), (float(c[2]), float(c[3]))) for c in result]
            except sqlite3.OperationalError:
                return []

    def create_mapping_table(self):
        """Create the mapping table."""
        with (
            contextlib.closing(sqlite3.connect(self.mappingsdb_file)) as con,
            con as cur,
        ):
            cur.execute(
                "CREATE TABLE IF NOT EXISTS mapping ('footprint', 'value', 'LCSC')"
            )
            cur.commit()

    def get_mapping_data(self, footprint, value):
        """Get the mapping data by footprint and value."""
        with (
            contextlib.closing(sqlite3.connect(self.mappingsdb_file)) as con,
            con as cur,
        ):
            return cur.execute(
                f"SELECT * FROM mapping WHERE footprint = '{footprint}' AND value = '{value}'"
            ).fetchone()

    def delete_mapping_data(self, footprint, value):
        """Delete a mapping from the database."""
        with (
            contextlib.closing(sqlite3.connect(self.mappingsdb_file)) as con,
            con as cur,
        ):
            cur.execute(
                f"DELETE FROM mapping WHERE footprint = '{footprint}' AND value = '{value}'"
            )
            cur.commit()

    def update_mapping_data(self, footprint, value, LCSC):
        """Update a mapping in the database."""
        with (
            contextlib.closing(sqlite3.connect(self.mappingsdb_file)) as con,
            con as cur,
        ):
            cur.execute(
                f"UPDATE mapping SET LCSC = '{LCSC}' WHERE footprint = '{footprint}' AND value = '{value}'"
            )
            cur.commit()

    def insert_mapping_data(self, footprint, value, LCSC):
        """Insert a mapping into the database."""
        with (
            contextlib.closing(sqlite3.connect(self.mappingsdb_file)) as con,
            con as cur,
        ):
            cur.execute(
                "INSERT INTO mapping VALUES (?, ?, ?)",
                (footprint, value, LCSC),
            )
            cur.commit()

    def get_all_mapping_data(self):
        """Get all mappings from the database."""
        with (
            contextlib.closing(sqlite3.connect(self.mappingsdb_file)) as con,
            con as cur,
        ):
            return [
                list(c)
                for c in cur.execute(
                    "SELECT * FROM mapping ORDER BY footprint ASC"
                ).fetchall()
            ]

    def get_part_details(self, number: str) -> dict:
        """Get cached part details for an LCSC number from the project store."""
        store = getattr(self.parent, "store", None)
        if store:
            cached = store.get_part_details_cache(number)
            if cached:
                return {
                    "lcsc": number,
                    "stock": cached["stock"],
                    "type": cached["type"],
                    "part_no": "",
                    "description": cached["description"],
                    "package": "",
                    "category": "",
                }
        return {
            "lcsc": number,
            "stock": "",
            "type": "",
            "part_no": "",
            "description": "",
            "package": "",
            "category": "",
        }

    def migrate_corrections_from_rotation(self):
        """Migrate existing rotations from legacy rotation db to correction db."""
        if not os.path.exists(self.rotationsdb_file):
            return
        with (
            contextlib.closing(sqlite3.connect(self.rotationsdb_file)) as rdb,
            contextlib.closing(sqlite3.connect(self.correctionsdb_file)) as cdb,
            rdb as rcur,
            cdb as ccur,
        ):
            try:
                result = rcur.execute(
                    "SELECT * FROM rotation ORDER BY regex ASC"
                ).fetchall()
                if not result:
                    return
                for r in result:
                    ccur.execute(
                        "INSERT INTO correction VALUES (?, ?, 0, 0)",
                        (r[0], r[1]),
                    )
                    ccur.commit()
                self.logger.debug(
                    "Migrated %d rotations to corrections database.", len(result)
                )
                os.remove(self.rotationsdb_file)
                self.logger.debug("Deleted rotations database.")
            except (sqlite3.OperationalError, OSError):
                return

    def migrate_corrections(self):
        """Migrate existing rotations from legacy rotation db to correction db."""
        self.migrate_corrections_from_rotation()

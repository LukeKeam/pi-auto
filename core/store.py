"""SQLite storage. Standard library only.

One table for fixes, one for key/value metadata (the upload marker lives here
rather than in a file, so a backup of data.db carries the queue position too).
"""

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS gps (
    id                 INTEGER PRIMARY KEY,
    datetime           TEXT    NOT NULL,
    latitude           REAL    NOT NULL,
    longitude          REAL    NOT NULL,
    speed              REAL    DEFAULT 0,
    vehicle_move_stop  INTEGER DEFAULT 0,
    vehicle_move_start INTEGER DEFAULT 0,
    alert              INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_gps_datetime ON gps(datetime);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


class Store(object):
    def __init__(self, path='data.db'):
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # --- writes ------------------------------------------------------
    def write_fix(self, fix):
        """Persist one fix. Returns the rowid, or None when rejected."""
        if not fix.is_valid():
            return None
        cur = self.conn.execute(
            "INSERT INTO gps (datetime, latitude, longitude, speed,"
            " vehicle_move_stop, vehicle_move_start, alert)"
            " VALUES (?,?,?,?,?,?,?)",
            (fix.utc, float(fix.latitude), float(fix.longitude),
             float(fix.speed), fix.move_stop, fix.move_start, fix.alert))
        self.conn.commit()
        return cur.lastrowid

    # --- reads -------------------------------------------------------
    def rows_after(self, dt, limit=500):
        """Rows strictly newer than `dt`, oldest first."""
        return self.conn.execute(
            "SELECT * FROM gps WHERE datetime > ? ORDER BY datetime ASC"
            " LIMIT ?", (dt, limit)).fetchall()

    def count(self):
        return self.conn.execute("SELECT COUNT(*) FROM gps").fetchone()[0]

    def newest_datetime(self):
        row = self.conn.execute("SELECT MAX(datetime) FROM gps").fetchone()
        return (row[0] if row else None) or ''

    # --- marker ------------------------------------------------------
    def get_marker(self):
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key='last_upload_utc'").fetchone()
        return row[0] if row else None

    def set_marker(self, value):
        self.conn.execute(
            "INSERT INTO meta(key,value) VALUES('last_upload_utc',?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (value,))
        self.conn.commit()

    def close(self):
        self.conn.close()

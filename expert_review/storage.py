import json
import sqlite3
from contextlib import closing, contextmanager

import psycopg

from expert_review.review import IDENTITY_FIELDS, dataset_fingerprint, initial_progress, sequence

# The original shipped demo is the only known dataset previously used without a fingerprint.
LEGACY_DEMO_FINGERPRINT = "a2a83c5bf96f36564ae28bcf2b875e3c02020a696b76d2237748c101259b0d24"


class WriteConflict(Exception):
    pass


class DatasetMismatch(Exception):
    pass


class StorageError(Exception):
    pass


class ProgressStore:
    def __init__(self, dataset, placeholder):
        self.key = json.dumps([dataset[field] for field in IDENTITY_FIELDS], ensure_ascii=False)
        self.fingerprint = dataset_fingerprint(dataset)
        self.steps = [(step.card["id"], step.level) for step in sequence(dataset)]
        self.placeholder = placeholder
        with self.connect() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS progress (
                    assignment TEXT PRIMARY KEY,
                    revision INTEGER NOT NULL,
                    state TEXT NOT NULL
                )
            """)

    def load(self):
        with self.connect() as connection:
            row = connection.execute(
                f"SELECT revision, state FROM progress WHERE assignment = {self.placeholder}",
                (self.key,),
            ).fetchone()
        if row is None:
            return 0, initial_progress()
        progress = json.loads(row[1])
        fingerprint = progress.pop("dataset_fingerprint", None)
        if fingerprint is None:
            fingerprint = LEGACY_DEMO_FINGERPRINT
        submitted = [(record["card_id"], record["level"]) for record in progress["submitted"]]
        if self.fingerprint != fingerprint or submitted != self.steps[:len(submitted)]:
            raise DatasetMismatch
        return row[0], progress

    def save(self, revision, progress):
        state = json.dumps({**progress, "dataset_fingerprint": self.fingerprint}, ensure_ascii=False)
        parameter = self.placeholder
        with self.connect() as connection:
            if revision == 0:
                cursor = connection.execute(
                    f"INSERT INTO progress VALUES ({parameter}, 1, {parameter}) "
                    "ON CONFLICT(assignment) DO NOTHING",
                    (self.key, state),
                )
            else:
                cursor = connection.execute(
                    f"UPDATE progress SET revision = revision + 1, state = {parameter} "
                    f"WHERE assignment = {parameter} AND revision = {parameter}",
                    (state, self.key, revision),
                )
            if cursor.rowcount != 1:
                raise WriteConflict
        return revision + 1


class SQLiteStore(ProgressStore):
    def __init__(self, path, dataset):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        super().__init__(dataset, "?")

    @contextmanager
    def connect(self):
        try:
            with closing(sqlite3.connect(self.path)) as connection, connection:
                yield connection
        except sqlite3.Error as error:
            raise StorageError from error


class PostgreSQLStore(ProgressStore):
    def __init__(self, dsn, dataset):
        self.dsn = dsn
        super().__init__(dataset, "%s")

    @contextmanager
    def connect(self):
        try:
            with psycopg.connect(self.dsn, connect_timeout=5) as connection:
                yield connection
        except psycopg.Error as error:
            raise StorageError from error

import json
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

if __package__:
    from . import mblock, mbot_upload
else:
    import mblock, mbot_upload


class Conflict(ValueError):
    pass


def unique_name(name, others):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64 or not name.isprintable():
        raise ValueError("Choose a name between 1 and 64 printable characters.")
    name = name.strip()
    if name.casefold() in (other.casefold() for other in others):
        raise Conflict("That name already exists in the library or archive.")
    return name


class Library:
    def __init__(self, path=None, *, data_dir=None):
        self.data_dir = Path(data_dir) if data_dir is not None else (
            Path(path).parent if path is not None else mblock.user_data_dir()
        )
        self.path = Path(path) if path is not None else self.data_dir / "library.sqlite3"
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS programs (
                    id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, source TEXT NOT NULL,
                    version INTEGER NOT NULL, modified INTEGER NOT NULL, archived INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS plan (
                    slot INTEGER PRIMARY KEY CHECK(slot BETWEEN 1 AND 8), program TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS snapshot (id INTEGER PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS models (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, archived INTEGER NOT NULL, version INTEGER NOT NULL
                );
            """)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def remember(self, snapshot):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO snapshot VALUES (1, ?)", (json.dumps(snapshot),))

    def discovered_apps(self):
        return mblock.discover_apps(data_dir=self.data_dir)

    def bundled_programs(self):
        return {
            path.parent.name: mblock.bundle_source(path, data_dir=self.data_dir)
            for path in self.discovered_apps()
        }

    def models(self, db):
        slugs = [path.parent.name for path in self.discovered_apps()]
        models = {
            "app:" + slug: dict(
                id="app:" + slug,
                name=mblock.app_display_name(slug),
                archived=0,
                version=0,
            )
            for slug in slugs
        }
        models.update((row["id"], dict(row)) for row in db.execute("SELECT * FROM models") if row["id"] in models)
        return models

    def read(self):
        with self.connect() as db:
            db.execute("BEGIN")
            programs = [dict(row) for row in db.execute("SELECT * FROM programs ORDER BY modified DESC")]
            plan = [None] * 8
            for slot, program in db.execute("SELECT slot, program FROM plan"):
                plan[slot - 1] = program
            row = db.execute("SELECT data FROM snapshot")
            saved = row.fetchone()
            models = list(self.models(db).values())
        return dict(programs=programs, models=models, plan=plan, snapshot=json.loads(saved[0]) if saved else None)

    def require_plan(self, slot, program):
        if type(slot) is not int or not 1 <= slot <= 8 or not isinstance(program, str):
            raise ValueError("Missing slot or program.")
        with self.connect() as db:
            row = db.execute("SELECT program FROM plan WHERE slot=?", (slot,)).fetchone()
        if not row or row["program"] != program:
            raise Conflict("The slot plan changed. Reopen this slot from the library.")

    def update(self, body):
        action = body.get("action")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if action == "assign":
                return self.assign(db, body)
            key = body.get("id")
            if isinstance(key, str) and key.startswith("app:"):
                return self.update_model(db, body)
            if action not in ("save", "archive", "restore"):
                raise ValueError("Unknown action.")
            now = round(time.time() * 1000)
            if key is not None or action != "save":
                if not isinstance(key, str) or type(body.get("version")) is not int:
                    raise ValueError("Missing program ID or version.")
                current = db.execute("SELECT * FROM programs WHERE id = ?", (key,)).fetchone()
                if not current or current["version"] != body["version"] or current["archived"] != (action == "restore"):
                    raise Conflict("Program modified elsewhere. Save a copy or reopen the library.")
            if action in ("archive", "restore"):
                db.execute("UPDATE programs SET archived=?, version=version+1, modified=? WHERE id=?",
                           (action == "archive", now, key))
                if action == "archive":
                    db.execute("DELETE FROM plan WHERE program=?", (key,))
            else:
                source = body.get("source")
                if not isinstance(source, str) or len(source.encode()) > mbot_upload.MAX_PROGRAM:
                    raise ValueError("Program must fit within 64 KiB.")
                others = db.execute("SELECT name FROM programs WHERE id IS NOT ?", (key,))
                name = unique_name(body.get("name"), [other["name"] for other in others])
                if key is None:
                    key = secrets.token_hex(12)
                    db.execute("INSERT INTO programs VALUES (?, ?, ?, 1, ?, 0)", (key, name, source, now))
                else:
                    db.execute("UPDATE programs SET name=?, source=?, version=version+1, modified=? WHERE id=?",
                               (name, source, now, key))
            return dict(db.execute("SELECT * FROM programs WHERE id=?", (key,)).fetchone())

    def update_model(self, db, body):
        action, key, version = body.get("action"), body.get("id"), body.get("version")
        models = self.models(db)
        model = models.pop(key, None)
        if action not in ("rename", "archive", "restore") or not model or type(version) is not int:
            raise ValueError("Invalid template, action, or version.")
        if model["version"] != version or model["archived"] != (action == "restore"):
            raise Conflict("Template modified elsewhere. Check the library before trying again.")
        if action == "rename":
            model["name"] = unique_name(body.get("name"), [other["name"] for other in models.values()])
        else:
            model["archived"] = int(action == "archive")
        if action == "archive":
            db.execute("DELETE FROM plan WHERE program=?", (key,))
        model["version"] += 1
        db.execute("INSERT OR REPLACE INTO models VALUES (:id, :name, :archived, :version)", model)
        return model

    def assign(self, db, body):
        slot = body.get("slot")
        if type(slot) is not int or not 1 <= slot <= 8 or "id" not in body or "previous" not in body:
            raise ValueError("Missing slot or program.")
        key = body["id"]
        current = db.execute("SELECT program FROM plan WHERE slot=?", (slot,)).fetchone()
        if (current[0] if current else None) != body["previous"]:
            raise Conflict("The slot plan changed in another tab. Check this slot.")
        if key is None:
            db.execute("DELETE FROM plan WHERE slot=?", (slot,))
        else:
            if not isinstance(key, str):
                raise ValueError("Invalid program ID.")
            if key.startswith("app:"):
                model = self.models(db).get(key)
                available = model and not model["archived"]
            else:
                available = db.execute("SELECT 1 FROM programs WHERE id=? AND NOT archived", (key,)).fetchone()
            if not available:
                raise ValueError("This program is no longer available.")
            db.execute("INSERT OR REPLACE INTO plan VALUES (?, ?)", (slot, key))
        return {"slot": slot, "id": key}

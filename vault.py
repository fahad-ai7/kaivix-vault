"""Local catalogue and recoverable copies. All mutations run in one worker."""
import hashlib
import os
import re
import sqlite3
import stat
import tempfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)
    )


class Vault:
    def __init__(self, home):
        self.home = Path(home).resolve()
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.objects = self.home / "copies"
        self.objects.mkdir(mode=0o700, exist_ok=True)
        self.check_store()
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS roots(id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, paused INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS exclusions(
                    root INTEGER NOT NULL, path TEXT NOT NULL, PRIMARY KEY(root,path));
                CREATE TABLE IF NOT EXISTS items(
                    id INTEGER PRIMARY KEY, root INTEGER NOT NULL, path TEXT NOT NULL,
                    folder INTEGER NOT NULL, identity TEXT, size INTEGER, mtime INTEGER,
                    present INTEGER NOT NULL, keep INTEGER NOT NULL DEFAULT 1, blob TEXT);
                CREATE INDEX IF NOT EXISTS item_root ON items(root, present);
                CREATE INDEX IF NOT EXISTS item_blob ON items(blob);
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, item INTEGER NOT NULL,
                    moment TEXT NOT NULL, action TEXT NOT NULL, path TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS event_item ON events(item,id);
            """)

            if "is_file" not in {r["name"] for r in db.execute("PRAGMA table_info(roots)")}:
                db.execute("ALTER TABLE roots ADD COLUMN is_file INTEGER")
                db.execute("""UPDATE roots SET is_file=(SELECT 1-folder FROM items
                    WHERE items.root=roots.id AND items.path=roots.path ORDER BY items.id DESC LIMIT 1)""")

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.home / "catalogue.sqlite3", timeout=20)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def add(self, path):
        path = Path(path).resolve(strict=True)
        if not (path.is_dir() or path.is_file()) or path.is_relative_to(self.home):
            raise ValueError("Choose a file or folder outside Vault storage.")
        with self.db() as db:
            for r in db.execute("SELECT id,path FROM roots"):
                other = Path(r["path"])
                if path.is_relative_to(other):
                    exclusions = {Path(e["path"]): e["path"] for e in db.execute(
                        "SELECT path FROM exclusions WHERE root=?", (r["id"],))}
                    if path in exclusions:
                        db.execute("DELETE FROM exclusions WHERE root=? AND path=?", (r["id"],exclusions[path]))
                    elif any(parent in exclusions for parent in path.parents):
                        raise ValueError("Add the excluded parent folder first.")
                    elif path.is_dir():
                        raise ValueError("This folder is already tracked.")
                    return r["id"]
                if other.is_relative_to(path):
                    raise ValueError("This folder overlaps a folder already being tracked.")
            return db.execute("INSERT INTO roots(path,is_file) VALUES (?,?)", (str(path),int(path.is_file()))).lastrowid

    def check_store(self):
        info = self.objects.lstat()
        if linked(info) or not stat.S_ISDIR(info.st_mode):
            raise OSError("The saved-copy folder must be a local directory without a link.")

    def blob_path(self, key):
        self.check_store()
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
            raise ValueError("The catalogue contains an invalid saved-copy identifier.")
        path = self.objects / key
        try:
            info = path.lstat()
        except FileNotFoundError:
            return path
        if linked(info) or not stat.S_ISREG(info.st_mode):
            raise OSError("The saved copy is not a regular local file.")
        return path

    def save_bytes(self, path, expected):
        self.check_store()
        digest = hashlib.sha256()
        temp = None
        try:
            with path.open("rb") as source, tempfile.NamedTemporaryFile(
                dir=self.objects, prefix=".writing-", delete=False
            ) as dest:
                temp = Path(dest.name)
                def signature(s):
                    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
                if signature(os.fstat(source.fileno())) != signature(expected):
                    raise OSError(f"File changed during scan: {path.name}")
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    dest.write(chunk)
                dest.flush()
                os.fsync(dest.fileno())
                if signature(os.fstat(source.fileno())) != signature(expected):
                    raise OSError(f"File changed during copy: {path.name}")
            key = digest.hexdigest()
            stored = self.blob_path(key)
            if not stored.exists():
                temp.replace(stored)
            return key
        finally:
            if temp:
                temp.unlink(missing_ok=True)

    def scan(self, root_id, stop=lambda: False):
        from collections import defaultdict
        with self.db() as db:
            source = db.execute("SELECT path,is_file FROM roots WHERE id=?", (root_id,)).fetchone()
            root = Path(source["path"])
            old = {r["path"]: r for r in db.execute("SELECT * FROM items WHERE root=? AND present=1", (root_id,))}
            try:
                root_stat = root.lstat()
            except FileNotFoundError:
                if source["is_file"] == 1:
                    for r in old.values():
                        if r["folder"]:
                            raise
                        db.execute("UPDATE items SET present=0 WHERE id=?", (r["id"],))
                        db.execute("INSERT INTO events(item,moment,action,path) VALUES(?,?,?,?)", (r["id"],now(),"Original missing",r["path"]))
                    return []
                raise
            if linked(root_stat) or not (stat.S_ISDIR(root_stat.st_mode) or stat.S_ISREG(root_stat.st_mode)):
                raise OSError(f"Folder unavailable: {root}")
            is_folder = int(stat.S_ISDIR(root_stat.st_mode))
            if source["is_file"] is None:
                db.execute("UPDATE roots SET is_file=? WHERE id=?", (1-is_folder,root_id))
            elif source["is_file"] != 1-is_folder:
                raise OSError(f"The tracked path changed type: {root}")
            rows = {str(root): (is_folder, f"{root_stat.st_dev}:{root_stat.st_ino}", root_stat)}
            stack = [root] if is_folder else []
            excluded = {Path(r["path"]) for r in db.execute("SELECT path FROM exclusions WHERE root=?", (root_id,))}
            unreadable, errors = set(), []
            while stack:
                if stop():
                    raise InterruptedError("Scan stopped.")
                directory = stack.pop()
                try:
                    with os.scandir(directory) as entries:
                        for entry in entries:
                            path = Path(entry.path)
                            if path == self.home or path in excluded:
                                continue
                            try:
                                info = entry.stat(follow_symlinks=False)
                            except FileNotFoundError:
                                continue
                            except OSError as error:
                                unreadable.add(path)
                                errors.append(str(error))
                                continue
                            if linked(info):
                                continue
                            folder = stat.S_ISDIR(info.st_mode)
                            if folder:
                                stack.append(path)
                            elif not stat.S_ISREG(info.st_mode):
                                continue
                            identity = f"{info.st_dev}:{info.st_ino}" if info.st_ino else ""
                            if identity and hasattr(info, "st_birthtime_ns"):
                                identity += f":{info.st_birthtime_ns}"
                            rows[entry.path] = (int(folder), identity, info)
                except OSError as error:
                    unreadable.add(directory)
                    errors.append(str(error))
            # Match unique identities across a move. Preserve history for same-path atomic saves.
            origins, destinations = defaultdict(list), defaultdict(list)
            for path, r in old.items():
                origins[(r["folder"], r["identity"])].append(path)
            for path, (folder, identity, _) in rows.items():
                destinations[(folder, identity)].append(path)
            matches = {}
            for path, (folder, identity, _) in rows.items():
                key = (folder, identity)
                if identity and len(origins[key]) == len(destinations[key]) == 1:
                    matches[path] = origins[key][0]
            used = set(matches.values())
            for path, (folder, _, _) in rows.items():
                if path not in matches and path in old and path not in used and old[path]["folder"] == folder:
                    matches[path] = path
                    used.add(path)
            stamp = now()
            def event(item, action, path):
                db.execute("INSERT INTO events(item,moment,action,path) VALUES(?,?,?,?)", (item, stamp, action, path))
            for path, (folder, identity, info) in rows.items():
                if stop():
                    raise InterruptedError("Scan stopped.")
                src = matches.get(path)
                r = old.get(src)
                keep = r["keep"] if r else 1
                blob = r["blob"] if r else None
                changed = not r or (not folder and (info.st_size, info.st_mtime_ns, identity) !=
                                    (r["size"], r["mtime"], r["identity"]))
                if not folder and keep and (changed or not blob or not self.blob_path(blob).is_file()):
                    try:
                        blob = self.save_bytes(Path(path), info)
                    except OSError as error:
                        errors.append(str(error))
                        # Keep the previously committed bytes and retry this path on the next pass.
                        if r:
                            used.add(src)
                        continue
                if not r:
                    item = db.execute("""INSERT INTO items(root,path,folder,identity,size,mtime,present,blob)
                        VALUES(?,?,?,?,?,?,1,?)""", (root_id,path,folder,identity,info.st_size,info.st_mtime_ns,blob)).lastrowid
                    event(item,"First seen",path)
                elif changed or src != path or blob != r["blob"]:
                    db.execute("UPDATE items SET path=?,identity=?,size=?,mtime=?,blob=? WHERE id=?",
                               (path,identity,info.st_size,info.st_mtime_ns,blob,r["id"]))
                    if src != path:
                        event(r["id"], "Renamed" if Path(src).parent == Path(path).parent else "Moved", path)
                    if changed and not folder:
                        event(r["id"], "Updated", path)
            for path in old.keys() - used:
                if unreadable and any(Path(path).is_relative_to(p) for p in unreadable):
                    continue
                r = old[path]
                db.execute("UPDATE items SET present=0 WHERE id=?", (r["id"],))
                event(r["id"], "Original missing", path)
        return errors

    def collect_unused(self):
        self.check_store()
        with self.db() as db:
            live = {r[0] for r in db.execute("SELECT DISTINCT blob FROM items WHERE blob IS NOT NULL")}
        for obj in self.objects.iterdir():
            if obj.name not in live and (obj.name.startswith(".writing-") or (len(obj.name) == 64 and all(c in "0123456789abcdef" for c in obj.name))):
                obj.unlink(missing_ok=True)

    def contents(self, db, item):
        row = db.execute("SELECT * FROM items WHERE id=?", (item,)).fetchone()
        if not row:
            raise ValueError("Item no longer available.")
        if not row["folder"]:
            return row, [row]
        base = Path(row["path"])
        children = [r for r in db.execute("SELECT * FROM items WHERE root=? ORDER BY present DESC,id DESC", (row["root"],))
                    if base in Path(r["path"]).parents]
        return row, [row, *children]

    def delete_from_vault(self, root_id, path, folder):
        """Forget the catalogue entries for this path. Originals are never opened for writing."""
        path = Path(path)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            source = db.execute("SELECT path FROM roots WHERE id=?", (root_id,)).fetchone()
            if not source or not path.is_relative_to(Path(source["path"])):
                raise ValueError("This tracked location is no longer available.")
            whole_root = path == Path(source["path"])
            rows = db.execute("SELECT id,path FROM items WHERE root=?", (root_id,))
            ids = [(r["id"],) for r in rows if whole_root or Path(r["path"]) == path
                   or (folder and path in Path(r["path"]).parents)]
            db.executemany("DELETE FROM events WHERE item=?", ids)
            db.executemany("DELETE FROM items WHERE id=?", ids)
            if whole_root:
                db.execute("DELETE FROM exclusions WHERE root=?", (root_id,))
                db.execute("DELETE FROM roots WHERE id=?", (root_id,))
            else:
                db.execute("INSERT OR IGNORE INTO exclusions(root,path) VALUES (?,?)", (root_id,str(path)))
        self.collect_unused()
        return f"Deleted {path.name or path} from Vault."

    def resume_copy(self, item):
        with self.db() as db:
            _, rows = self.contents(db, item)
            db.executemany("UPDATE items SET keep=1 WHERE id=?", [(r["id"],) for r in rows])
        return "Saving enabled. The next sync will copy available originals."

    def restore(self, item, destination):
        destination = Path(destination).resolve(strict=True)
        if destination.is_relative_to(self.home):
            raise ValueError("Choose a destination outside vault storage.")
        with self.db() as db:
            top, rows = self.contents(db, item)
        base = Path(top["path"])
        if not top["keep"]:
            raise ValueError("The saved copy has been removed.")
        if not base.is_absolute() or ".." in base.parts or not base.name:
            raise ValueError("The catalogue contains an invalid restore path.")
        target = destination / base.name
        if target.exists() or target.is_symlink():
            raise FileExistsError(f"{target.name} already exists. Choose a different destination.")
        # Restore under a fresh name so existing user files are never overwritten.
        if top["folder"] and destination.is_relative_to(base):
            raise ValueError("Choose a destination outside the original folder.")
        if not top["folder"]:
            self.restore_file(top, target)
            return target
        # A newly created directory is ours alone. Remove partial output after failure.
        target.mkdir()
        try:
            for r in rows[1:]:
                if not r["keep"]:
                    continue
                relative = Path(r["path"]).relative_to(base)
                path = target / relative
                if ".." in relative.parts or path.resolve() != path:
                    raise ValueError("A restore path leads outside its expected directory.")
                if r["folder"]:
                    path.mkdir(parents=True, exist_ok=True)
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if path.exists():
                        path = path.with_name(f"{path.stem} (saved {r['id']}){path.suffix}")
                    self.restore_file(r, path)
        except Exception:
            # Retain any partial tree for inspection; never delete a user's concurrent additions.
            raise RuntimeError(f"Restore incomplete. Files already restored are in {target}.")
        return target

    def restore_file(self, row, path):
        if not row["blob"]:
            raise ValueError("No saved file is available.")
        with self.blob_path(row["blob"]).open("rb") as src, path.open("xb") as out:
            try:
                digest = hashlib.sha256()
                while chunk := src.read(1024 * 1024):
                    digest.update(chunk)
                    out.write(chunk)
                if digest.hexdigest() != row["blob"]:
                    raise OSError("The saved copy failed its integrity check.")
                out.flush()
            except OSError:
                out.close()
                path.unlink(missing_ok=True)
                raise

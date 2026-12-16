"""C8: backup and restore of the SQLite database together with its authentication key.

Everything here uses temporary databases, dummy keys and dummy PINs. No real database or key is ever touched.

Platform note: tests that simulate Windows lock behaviour (PermissionError from a rename) run on every platform and prove the
rollback LOGIC only. The tests that need real Windows file locking are marked WINDOWS_ONLY and are skipped elsewhere; a skipped
test is not evidence that Windows behaves correctly.
"""
import hashlib
import http.server
import json
import os
import secrets
import sqlite3
import sys
import threading
import zipfile
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(ROOT / "tools"))

import c8_backup_admin as cli  # noqa: E402
from app.services import auth  # noqa: E402
from app.services import backup_restore as br  # noqa: E402

SCHEMA = ROOT / "schema.sql"
WINDOWS_ONLY = pytest.mark.skipif(sys.platform != "win32", reason="needs real Windows file locking; NOT verified on other platforms")
POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX-only scenario")
OWNER_PIN, CASHIER_PIN = "593801", "593802"


@pytest.fixture(autouse=True)
def cheap_hashing(monkeypatch):
    monkeypatch.setattr(auth, "_test_iterations", 1000)         # in-process, test runs only


# ---------- builders ----------
def new_key_hex() -> str:
    return secrets.token_hex(32)


def make_db(path: Path, key_hex: str | None = None, *, pins: bool = True, customers: int = 3, wal: bool = False, revision="auto") -> Path:
    """A frozen-schema database with an Alembic version row, a few customers, two users and auth settings rows."""
    path = Path(path)
    for leftover in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        leftover.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    con.executescript(SCHEMA.read_text(encoding="utf-8"))          # NB: schema.sql itself switches the file to WAL
    if revision == "auto":
        revision = br.EXPECTED_ALEMBIC_REVISION
    if revision is not None:
        con.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))")
        con.execute("INSERT INTO alembic_version VALUES (?)", (revision,))
    for i in range(customers):
        con.execute("INSERT INTO customers(code, name) VALUES (?, ?)", (f"C{i + 1:03d}", f"Dummy customer {i + 1}"))
    if pins:
        pepper = bytes.fromhex(key_hex)
        con.execute("INSERT INTO users(id, name, role, pin_hash) VALUES (1, 'Owner', 'owner', ?)", (auth.hash_pin(OWNER_PIN, pepper),))
        con.execute("INSERT INTO users(id, name, role, pin_hash) VALUES (2, 'Cashier', 'cashier', ?)", (auth.hash_pin(CASHIER_PIN, pepper),))
        con.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('auth:key_check', ?)", (auth.key_check_value(pepper),))
    else:
        con.execute("INSERT INTO users(id, name, role) VALUES (1, 'Owner', 'owner')")
    con.execute("INSERT INTO settings(key, value) VALUES ('auth:session:' || ?, '{\"user_id\": 1}')", ("0" * 64,))
    con.execute("INSERT INTO settings(key, value) VALUES ('auth:lock:2', '{\"fails\": 3}')")
    con.commit()
    con.execute("PRAGMA journal_mode=" + ("WAL" if wal else "DELETE"))      # explicit: the header byte decides how SQLite treats sidecars
    con.close()
    return path


class Live:
    def __init__(self, db: Path, key: Path, key_hex: str | None):
        self.db, self.key, self.key_hex = Path(db), Path(key), key_hex


def make_live(base: Path, state: str = "ready", *, key_dir: Path | None = None, wal: bool = True, customers: int = 3) -> Live:
    """state: ready | not_configured | key_missing | key_mismatch | database_missing | nothing | not_configured_with_key | key_malformed."""
    base = Path(base)
    base.mkdir(parents=True, exist_ok=True)
    key_dir = Path(key_dir) if key_dir else base
    key_dir.mkdir(parents=True, exist_ok=True)
    db, key = base / "axomkart.db", key_dir / "auth.key"
    key_hex = new_key_hex()
    if state in ("ready", "key_mismatch", "key_missing"):
        make_db(db, key_hex, wal=wal, customers=customers)
    elif state in ("not_configured", "not_configured_with_key", "key_malformed"):
        make_db(db, pins=state == "key_malformed", key_hex=key_hex if state == "key_malformed" else None, wal=wal, customers=customers)
    if state in ("ready", "not_configured_with_key"):
        key.write_text(key_hex + "\n", encoding="ascii")
    elif state in ("key_mismatch", "database_missing"):
        key.write_text(new_key_hex() + "\n", encoding="ascii")
    elif state == "key_malformed":
        key.write_text("this is not a key\n", encoding="ascii")
    return Live(db, key, key_hex)


def sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def snapshot_dir(*dirs) -> dict:
    """name -> sha256 for every file directly in the given directories (live-folder byte comparison)."""
    out = {}
    for d in dirs:
        for p in sorted(Path(d).iterdir()):
            out[str(p)] = sha(p) if p.is_file() else "<dir>"
    return out


def rows(db_path, sql, params=()):
    con = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def archive_members(path) -> list:
    with zipfile.ZipFile(path) as zf:
        return sorted(zf.namelist())


def read_manifest(path) -> dict:
    with zipfile.ZipFile(path) as zf:
        return json.loads(zf.read("manifest.json"))


def backup_of(live: Live, dest: Path) -> Path:
    return br.create_backup(live.db, live.key, dest).path


def member_entry(data: bytes) -> dict:
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def good_manifest(kind: str, state: str, members: dict, **over) -> dict:
    manifest = {"format": "axomkart-backup", "format_version": 1, "kind": kind, "created_utc": "2026-11-15T10:00:00Z",
                "schema_sha256": br.schema_sha256(), "alembic_revision": br.EXPECTED_ALEMBIC_REVISION, "auth_state": state,
                "members": {name: member_entry(data) for name, data in members.items()}}
    manifest.update(over)
    return manifest


def craft(path: Path, members: dict, manifest="auto", *, kind="backup", state="ready", extra=()) -> Path:
    """Build an archive by hand. members: name -> bytes (listed in the manifest). extra: (name_or_ZipInfo, bytes) not in the manifest."""
    path = Path(path)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
        for name, data in extra:
            zf.writestr(name, data)
        if manifest == "auto":
            manifest = good_manifest(kind, state, members)
        if manifest is not None:
            zf.writestr("manifest.json", manifest if isinstance(manifest, bytes) else json.dumps(manifest))
    return path


def db_bytes(tmp_path, key_hex=None, *, pins=True, wal_header=False, name="member.db", **kw) -> bytes:
    path = make_db(tmp_path / name, key_hex or new_key_hex(), pins=pins, wal=wal_header, **kw)
    return path.read_bytes()


def crafted_pair(tmp_path, *, state="ready", kind="backup", name="crafted.zip") -> Path:
    key_hex = new_key_hex()
    members = {"axomkart.db": db_bytes(tmp_path, key_hex, pins=state != "not_configured", name=f"{name}.db")}
    if state != "not_configured":
        members["auth.key"] = (key_hex + "\n").encode("ascii")
    return craft(tmp_path / name, members, kind=kind, state=state)


def no_stray(*dirs):
    """No staging, quarantine, probe or sidecar leftovers beside live files."""
    for d in dirs:
        for p in Path(d).iterdir():
            assert not p.name.startswith(".axomkart-"), p
            assert ".replaced-" not in p.name and not p.name.endswith(("-wal", "-shm", "-journal")), p


@pytest.fixture()
def dest(tmp_path):
    d = tmp_path / "backups"
    d.mkdir()
    return d


@pytest.fixture()
def live(tmp_path):
    return make_live(tmp_path / "live")


@pytest.fixture()
def spy_connect(monkeypatch):
    calls = []
    real = sqlite3.connect

    def spy(*args, **kwargs):
        calls.append(args[:1])
        return real(*args, **kwargs)
    monkeypatch.setattr(sqlite3, "connect", spy)
    return calls


class Answering(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


@pytest.fixture()
def listening_port():
    server = http.server.HTTPServer(("127.0.0.1", 0), Answering)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def fail_moves(monkeypatch, when, exc=PermissionError):
    """Wrap br._move. when(index, src, dst) -> True to raise. Returns the list of (src, dst) attempted."""
    real, calls = br._move, []

    def wrapper(src, dst):
        calls.append((Path(src), Path(dst)))
        if when(len(calls), Path(src), Path(dst)):
            raise exc("simulated lock")
        return real(src, dst)
    monkeypatch.setattr(br, "_move", wrapper)
    return calls


def extract_member(archive, name, to: Path) -> Path:
    with zipfile.ZipFile(archive) as zf:
        to.write_bytes(zf.read(name))
    return to


# =====================================================================
# A. backup: consistency with committed WAL data, contents, destination rules
# =====================================================================
def test_a_plain_copy_of_the_main_file_misses_committed_wal_data_but_the_backup_has_it(tmp_path, dest, live):
    writer = sqlite3.connect(live.db)
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("INSERT INTO settings(key, value) VALUES ('probe', 'committed')")
    writer.commit()
    writer.execute("BEGIN")
    writer.execute("INSERT INTO settings(key, value) VALUES ('probe-open', 'uncommitted')")      # never committed
    try:
        naive = tmp_path / "naive.db"
        naive.write_bytes(live.db.read_bytes())
        assert rows(naive, "SELECT COUNT(*) FROM settings WHERE key = 'probe'") == [(0,)]        # the premise: WAL data is not in the main file
        archive = backup_of(live, dest)
        copy = extract_member(archive, "axomkart.db", tmp_path / "from_backup.db")
        assert rows(copy, "SELECT value FROM settings WHERE key = 'probe'") == [("committed",)]
        assert rows(copy, "SELECT COUNT(*) FROM settings WHERE key = 'probe-open'") == [(0,)]
    finally:
        writer.rollback()
        writer.close()


def test_the_archived_database_is_self_contained_and_healthy(tmp_path, dest, live):
    archive = backup_of(live, dest)
    copy = extract_member(archive, "axomkart.db", tmp_path / "copy.db")
    assert copy.read_bytes()[18:20] == b"\x01\x01"                         # rollback-journal header, not WAL
    assert rows(copy, "PRAGMA integrity_check") == [("ok",)] and rows(copy, "PRAGMA foreign_key_check") == []
    assert not any(n.endswith(("-wal", "-shm", "-journal")) for n in archive_members(archive))
    assert not any(p.name.endswith(("-wal", "-shm", "-journal")) for p in dest.iterdir())


def test_a_backup_taken_while_another_connection_keeps_committing_is_a_consistent_snapshot(tmp_path, dest, live):
    stop = threading.Event()

    def writer():
        con = sqlite3.connect(live.db, timeout=10)
        i = 0
        while not stop.is_set():
            con.execute("BEGIN IMMEDIATE")
            con.execute("INSERT INTO settings(key, value) VALUES (?, 'x')", (f"pair:{i}:a",))
            con.execute("INSERT INTO settings(key, value) VALUES (?, 'x')", (f"pair:{i}:b",))
            con.commit()
            i += 1
        con.close()

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        archives = [br.create_backup(live.db, live.key, dest).path for _ in range(4)]
    finally:
        stop.set()
        thread.join()
    assert len(set(archives)) == 4                                       # same-second backups never overwrite each other
    for n, archive in enumerate(archives):
        copy = extract_member(archive, "axomkart.db", tmp_path / f"c{n}.db")
        assert rows(copy, "SELECT COUNT(*) FROM settings WHERE key LIKE 'pair:%'")[0][0] % 2 == 0
        assert rows(copy, "PRAGMA integrity_check") == [("ok",)]


def test_a_backup_writes_nothing_to_the_live_database(tmp_path, dest, live):
    before = (sha(live.db), sha(live.key), rows(live.db, "SELECT COUNT(*) FROM audit_log"), rows(live.db, "SELECT COUNT(*) FROM settings"))
    backup_of(live, dest)
    after = (sha(live.db), sha(live.key), rows(live.db, "SELECT COUNT(*) FROM audit_log"), rows(live.db, "SELECT COUNT(*) FROM settings"))
    assert before == after


def test_ready_archive_has_exactly_manifest_database_and_key(tmp_path, dest, live):
    result = br.create_backup(live.db, live.key, dest)
    assert result.auth_state == "ready" and result.path.parent == dest
    assert archive_members(result.path) == ["auth.key", "axomkart.db", "manifest.json"]
    manifest = read_manifest(result.path)
    assert manifest["kind"] == "backup" and manifest["auth_state"] == "ready" and manifest["format_version"] == 1
    assert manifest["schema_sha256"] == br.schema_sha256() and manifest["alembic_revision"] == br.EXPECTED_ALEMBIC_REVISION
    assert set(manifest["members"]) == {"axomkart.db", "auth.key"}
    with zipfile.ZipFile(result.path) as zf:
        for name, entry in manifest["members"].items():
            data = zf.read(name)
            assert entry == {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        assert zf.read("auth.key") == live.key.read_bytes()
    assert result.path.name.startswith("axomkart-backup-") and result.path.suffix == ".zip"


@pytest.mark.parametrize("state", ["not_configured", "not_configured_with_key"])
def test_not_configured_archive_is_database_only_even_if_a_key_file_exists(tmp_path, dest, state):
    live = make_live(tmp_path / "live", state)
    result = br.create_backup(live.db, live.key, dest)
    assert result.auth_state == "not_configured"
    assert archive_members(result.path) == ["axomkart.db", "manifest.json"]
    assert read_manifest(result.path)["auth_state"] == "not_configured" and set(read_manifest(result.path)["members"]) == {"axomkart.db"}


@pytest.mark.parametrize("state,code", [("key_missing", "live_key_missing"), ("key_mismatch", "live_key_mismatch"), ("key_malformed", "live_key_missing")])
def test_backup_is_refused_when_the_live_database_and_key_do_not_match(tmp_path, dest, state, code):
    live = make_live(tmp_path / "live", state)
    with pytest.raises(br.C8Error) as exc:
        br.create_backup(live.db, live.key, dest)
    assert exc.value.code == code
    assert list(dest.iterdir()) == []                                     # no archive, no partial file, no temp folder


def test_backup_is_refused_when_the_database_is_missing(tmp_path, dest):
    live = make_live(tmp_path / "live", "database_missing")
    with pytest.raises(br.C8Error) as exc:
        br.create_backup(live.db, live.key, dest)
    assert exc.value.code == "database_missing" and list(dest.iterdir()) == []
    assert not live.db.exists()                                           # and the missing file was not created by trying to open it


def test_backup_refuses_a_live_database_that_is_not_at_the_expected_schema_revision(tmp_path, dest):
    key_hex = new_key_hex()
    (tmp_path / "live").mkdir()
    db = make_db(tmp_path / "live" / "axomkart.db", key_hex, revision="9999_other")
    key = tmp_path / "live" / "auth.key"
    key.write_text(key_hex + "\n")
    with pytest.raises(br.C8Error) as exc:
        br.create_backup(db, key, dest)
    assert exc.value.code == "alembic_mismatch" and list(dest.iterdir()) == []
    db2 = make_db(tmp_path / "live" / "no_alembic.db", key_hex, revision=None)
    with pytest.raises(br.C8Error) as exc:
        br.create_backup(db2, key, dest)
    assert exc.value.code == "alembic_mismatch"


def test_destination_must_be_absolute(tmp_path, live, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(br.C8Error) as exc:
        br.create_backup(live.db, live.key, Path("relative-backups"))
    assert exc.value.code == "dest_not_absolute" and not (tmp_path / "relative-backups").exists()


def test_destination_inside_the_project_tree_is_refused_and_not_created():
    target = br.PROJECT_ROOT / "c8-test-backups-must-not-exist"
    with pytest.raises(br.C8Error) as exc:
        br.check_dest(target)
    assert exc.value.code == "dest_inside_project" and not target.exists()
    with pytest.raises(br.C8Error):
        br.check_dest(br.PROJECT_ROOT)


def test_destination_inside_the_live_database_or_key_folder_is_refused(tmp_path):
    live = make_live(tmp_path / "dbdir", key_dir=tmp_path / "keydir")
    for bad in (live.db.parent, live.db.parent / "sub", live.key.parent, live.key.parent / "sub"):
        with pytest.raises(br.C8Error) as exc:
            br.check_dest(bad, db_path=live.db, key_path=live.key)
        assert exc.value.code == "dest_inside_live_data", bad
    br.check_dest(tmp_path / "elsewhere", db_path=live.db, key_path=live.key)


@POSIX_ONLY
def test_destination_reached_through_a_symlink_into_the_project_is_refused(tmp_path):
    link = tmp_path / "innocent"
    try:
        link.symlink_to(br.PROJECT_ROOT, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create symlinks here")
    with pytest.raises(br.C8Error) as exc:
        br.check_dest(link / "backups")
    assert exc.value.code == "dest_inside_project"


def test_destination_that_is_a_file_is_refused(tmp_path, live):
    f = tmp_path / "afile"
    f.write_text("x")
    with pytest.raises(br.C8Error):
        br.create_backup(live.db, live.key, f)


def test_a_failure_while_writing_leaves_no_partial_archive_or_temp_files(tmp_path, dest, live, monkeypatch):
    real = zipfile.ZipFile.write

    def broken(self, *a, **k):
        real(self, *a, **k)
        raise OSError("disk full (simulated)")
    monkeypatch.setattr(zipfile.ZipFile, "write", broken)
    with pytest.raises(br.C8Error):
        br.create_backup(live.db, live.key, dest)
    assert list(dest.iterdir()) == []


def test_the_final_archive_name_only_appears_after_the_archive_verified(tmp_path, dest, live, monkeypatch):
    seen = []
    real_verify = br._verify_written

    def spy(partial):
        seen.append(sorted(p.name for p in dest.iterdir() if p.is_file()))
        return real_verify(partial)
    monkeypatch.setattr(br, "_verify_written", spy)
    result = br.create_backup(live.db, live.key, dest)
    assert seen and all(not n.endswith(".zip") for n in seen[0]) and any(n.endswith(".partial") for n in seen[0])
    assert result.path.exists() and not list(dest.glob("*.partial"))


# =====================================================================
# B. the pair check mirrors the authentication module; constants cannot drift silently
# =====================================================================
KEY_TEXTS = {
    "valid": (new_key_hex() + "\n").encode(), "valid_no_newline": new_key_hex().encode(), "upper": new_key_hex().upper().encode(),
    "padded": ("  " + new_key_hex() + "  \r\n").encode(), "short": new_key_hex()[:62].encode(), "long": (new_key_hex() + "ab").encode(),
    "not_hex": b"zz" * 32, "empty": b"", "non_ascii": b"\xff\xfe\xfd", "odd_length": new_key_hex()[:63].encode(),
}


@pytest.mark.parametrize("name", sorted(KEY_TEXTS))
def test_key_parsing_matches_the_authentication_module(tmp_path, monkeypatch, name):
    raw = KEY_TEXTS[name]
    key = tmp_path / "k"
    key.write_bytes(raw)
    monkeypatch.setenv(auth.KEY_ENV, str(key))
    assert br.parse_key(raw) == auth.load_pepper()


@pytest.mark.parametrize("state", ["ready", "not_configured", "not_configured_with_key", "key_missing", "key_mismatch", "key_malformed"])
def test_pair_state_agrees_with_auth_state(tmp_path, monkeypatch, state):
    from app.db.engine import build_engine
    from app.services.db import Db

    live = make_live(tmp_path / "live", state, wal=False)
    monkeypatch.setenv(auth.KEY_ENV, str(live.key))
    engine = build_engine(f"sqlite:///{live.db.as_posix()}")
    with engine.connect() as conn:
        expected = auth.auth_state(Db(conn))
    engine.dispose()
    assert br.pair_state(live.db, live.key.read_bytes() if live.key.exists() else None) == expected


def test_expected_alembic_revision_is_the_alembic_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)                  # Alembic's own config notice, not ours
        cfg = Config(str(BACKEND / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND / "alembic"))
        assert ScriptDirectory.from_config(cfg).get_heads() == [br.EXPECTED_ALEMBIC_REVISION]


def test_schema_hash_used_by_the_tool_is_the_frozen_hash():
    assert br.schema_sha256() == "4bf22a6ec349176c884354617b1125b8a6895d308be1972cf8446ab4b95b7a79"


def test_the_service_module_uses_only_the_standard_library_and_the_auth_helper():
    import ast
    tree = ast.parse((BACKEND / "app" / "services" / "backup_restore.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0] if node.level == 0 else "<relative>")
    third_party = {m for m in imported if m not in sys.stdlib_module_names}
    assert third_party <= {"app"}, third_party
    source = (BACKEND / "app" / "services" / "backup_restore.py").read_text(encoding="utf-8")
    assert "app.db.engine" not in source and "sqlalchemy" not in source.lower()


def test_no_http_route_can_back_up_or_restore():
    from app.main import app
    paths = " ".join(getattr(r, "path", "") for r in app.routes).lower()
    assert "backup" not in paths and "restore" not in paths


# =====================================================================
# C. verification: valid archives, every rejection, and what a checksum does and does not prove
# =====================================================================
def test_verify_accepts_ready_and_not_configured_archives(tmp_path, dest):
    for state in ("ready", "not_configured"):
        live = make_live(tmp_path / state, state)
        result = br.verify_archive(br.create_backup(live.db, live.key, dest).path)
        assert result.restorable and result.kind == "backup" and result.auth_state == state and not result.key_only
        assert result.counts["customers"] == 3 and result.counts["users"] == 2 - (state == "not_configured")
        assert result.members == (["auth.key", "axomkart.db"] if state == "ready" else ["axomkart.db"])


def test_verify_leaves_nothing_behind(tmp_path, dest, live):
    archive = backup_of(live, dest)
    before = snapshot_dir(dest, live.db.parent)
    br.verify_archive(archive)
    assert snapshot_dir(dest, live.db.parent) == before


def _flip(data: bytes, at: int) -> bytes:
    return data[:at] + bytes([data[at] ^ 0xFF]) + data[at + 1:]


def _bad_not_a_zip(t):
    p = t / "x.zip"
    p.write_bytes(b"this is not a zip file" * 50)
    return p


def _bad_empty(t):
    p = t / "x.zip"
    p.write_bytes(b"")
    return p


def _bad_truncated_zip(t):
    good = crafted_pair(t)
    data = good.read_bytes()
    p = t / "x.zip"
    p.write_bytes(data[: len(data) // 2])
    return p


def _members(t, state="ready"):
    key_hex = new_key_hex()
    members = {"axomkart.db": db_bytes(t, key_hex, pins=state != "not_configured", name="m.db")}
    if state != "not_configured":
        members["auth.key"] = (key_hex + "\n").encode()
    return members, key_hex


def _manifest_case(**over):
    def build(t):
        members, _ = _members(t)
        manifest = good_manifest("backup", "ready", members)
        manifest.update(over)
        return craft(t / "x.zip", members, manifest=manifest)
    return build


def _dup(name):
    import warnings

    def build(t):
        members, _ = _members(t)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            p = craft(t / "x.zip", members, extra=[(name, members[name])])
        return p
    return build


def _tampered(member, fn):
    def build(t):
        members, _ = _members(t)
        manifest = good_manifest("backup", "ready", members)           # hashes of the ORIGINAL bytes
        changed = dict(members)
        changed[member] = fn(members[member])
        return craft(t / "x.zip", changed, manifest=manifest)
    return build


def _valid_hashes(fn, state="ready", **mf):
    """Content altered AND the manifest recomputed: only the content checks can catch it."""
    def build(t):
        members, key_hex = _members(t, state)
        members["axomkart.db"] = fn(members["axomkart.db"], t)
        return craft(t / "x.zip", members, manifest=good_manifest("backup", state, members, **mf))
    return build


def _db_edit(sql, *, pins=True):
    def edit(data, t):
        p = t / "edit.db"
        p.write_bytes(data)
        con = sqlite3.connect(p)
        con.executescript(sql)
        con.commit()
        con.close()
        return p.read_bytes()
    return edit


BAD_ARCHIVES = {
    "not_a_zip": (_bad_not_a_zip, "not_a_zip"),
    "empty_file": (_bad_empty, "not_a_zip"),
    "truncated_zip": (_bad_truncated_zip, "not_a_zip"),
    "no_manifest": (lambda t: craft(t / "x.zip", _members(t)[0], manifest=None), "bad_manifest"),
    "manifest_not_json": (lambda t: craft(t / "x.zip", _members(t)[0], manifest=b"{not json"), "bad_manifest"),
    "manifest_is_a_list": (lambda t: craft(t / "x.zip", _members(t)[0], manifest=b"[]"), "bad_manifest"),
    "manifest_unknown_key": (_manifest_case(extra_key=1), "bad_manifest"),
    "manifest_bad_version": (_manifest_case(format_version=2), "bad_manifest"),
    "manifest_bad_format": (_manifest_case(format="other"), "bad_manifest"),
    "manifest_bad_kind": (_manifest_case(kind="other"), "bad_manifest"),
    "manifest_bad_state": (_manifest_case(auth_state="weird"), "bad_manifest"),
    "backup_kind_cannot_be_database_missing": (_manifest_case(auth_state="database_missing"), "bad_manifest"),
    "manifest_bad_hash_text": (lambda t: craft(t / "x.zip", _members(t)[0], manifest={**good_manifest("backup", "ready", _members(t)[0]), "members": {"axomkart.db": {"size": 1, "sha256": "zz"}, "auth.key": {"size": 1, "sha256": "zz"}}}), "bad_manifest"),
    "ready_without_key": (lambda t: craft(t / "x.zip", {"axomkart.db": _members(t)[0]["axomkart.db"]}, kind="backup", state="ready"), "member_set_mismatch"),
    "not_configured_with_a_key_member": (lambda t: craft(t / "x.zip", _members(t)[0], kind="backup", state="not_configured"), "member_set_mismatch"),
    "unlisted_key_member": (lambda t: craft(t / "x.zip", {"axomkart.db": _members(t)[0]["axomkart.db"]}, kind="backup", state="not_configured", extra=[("auth.key", b"x")]), "member_set_mismatch"),
    "manifest_lists_a_member_that_is_absent": (lambda t: craft(t / "x.zip", {"axomkart.db": _members(t)[0]["axomkart.db"]}, manifest=good_manifest("backup", "ready", _members(t)[0])), "member_set_mismatch"),
    "unknown_member": (lambda t: craft(t / "x.zip", _members(t)[0], extra=[("notes.txt", b"x")]), "unexpected_member"),
    "duplicate_database_member": (_dup("axomkart.db"), "duplicate_member"),
    "duplicate_key_member": (_dup("auth.key"), "duplicate_member"),
    "database_hash_differs": (_tampered("axomkart.db", lambda d: _flip(d, 5000)), "checksum_mismatch"),
    "database_truncated": (_tampered("axomkart.db", lambda d: d[: len(d) // 2]), "checksum_mismatch"),
    "key_hash_differs": (_tampered("auth.key", lambda d: _flip(d, 3)), "checksum_mismatch"),
    "database_is_not_sqlite": (_valid_hashes(lambda d, t: b"not a database" * 400), "integrity_failed"),
    "database_pages_corrupt": (_valid_hashes(lambda d, t: d[:4096 * 4] + b"\xff" * 4096 * 4 + d[4096 * 8:]), "integrity_failed"),
    "database_has_a_wal_header": (_valid_hashes(lambda d, t: make_db(t / "w.db", new_key_hex(), wal=True).read_bytes()), "wal_header"),
    "foreign_key_violation": (_valid_hashes(_db_edit("INSERT INTO item_barcodes(barcode, item_id) VALUES ('X', 999);")), "foreign_key_failed"),
    "extra_table": (_valid_hashes(_db_edit("CREATE TABLE extra_table (x);")), "schema_mismatch"),
    "missing_table": (_valid_hashes(_db_edit("DROP TABLE dues_followups;")), "schema_mismatch"),
    "changed_column": (_valid_hashes(_db_edit("ALTER TABLE customers ADD COLUMN surprise TEXT;")), "schema_mismatch"),
    "manifest_schema_hash_differs": (_manifest_case(schema_sha256="0" * 64), "schema_mismatch"),
    "other_alembic_revision": (_valid_hashes(_db_edit("UPDATE alembic_version SET version_num = '9999_other';")), "alembic_mismatch"),
    "no_alembic_table": (_valid_hashes(_db_edit("DROP TABLE alembic_version;")), "alembic_mismatch"),
    "two_alembic_rows": (_valid_hashes(_db_edit("INSERT INTO alembic_version VALUES ('9999_other');")), "alembic_mismatch"),
    "manifest_alembic_differs": (_manifest_case(alembic_revision="9999_other"), "alembic_mismatch"),
    "claims_not_configured_but_has_pins": (lambda t: craft(t / "x.zip", {"axomkart.db": _members(t)[0]["axomkart.db"]}, kind="backup", state="not_configured"), "state_mismatch"),
    "claims_ready_but_key_differs": (lambda t: craft(t / "x.zip", {"axomkart.db": _members(t)[0]["axomkart.db"], "auth.key": (new_key_hex() + "\n").encode()}, kind="backup", state="ready"), "state_mismatch"),
    "claims_ready_but_database_has_no_pins": (lambda t: craft(t / "x.zip", {"axomkart.db": db_bytes(t, pins=False, name="np.db"), "auth.key": (new_key_hex() + "\n").encode()}, kind="backup", state="ready"), "state_mismatch"),
}


@pytest.mark.parametrize("case", sorted(BAD_ARCHIVES))
def test_every_invalid_archive_is_rejected_by_verify_and_by_restore(tmp_path, case):
    build, code = BAD_ARCHIVES[case]
    work = tmp_path / "work"
    work.mkdir()
    archive = build(work)
    with pytest.raises(br.C8Error) as exc:
        br.verify_archive(archive)
    assert exc.value.code == code, (case, exc.value.code, str(exc.value))
    target = tmp_path / "restored"
    with pytest.raises(br.C8Error) as exc2:
        br.restore_to_folder(archive, target)
    assert exc2.value.code == code
    assert not target.exists()


CONTAINER_ONLY = ["not_a_zip", "empty_file", "truncated_zip", "no_manifest", "manifest_not_json", "manifest_unknown_key", "manifest_bad_version",
                  "unknown_member", "duplicate_database_member", "ready_without_key", "database_hash_differs", "database_truncated"]


@pytest.mark.parametrize("case", CONTAINER_ONLY)
def test_container_level_rejections_happen_before_sqlite_opens_anything(tmp_path, case, spy_connect):
    build, code = BAD_ARCHIVES[case]
    work = tmp_path / "work"
    work.mkdir()
    archive = build(work)
    del spy_connect[:]                                                    # the builders themselves use sqlite
    with pytest.raises(br.C8Error):
        br.verify_archive(archive)
    assert spy_connect == []


def test_checksums_detect_corruption_but_not_deliberate_tampering(tmp_path, dest, live):
    """The manifest hashes are a corruption check only: whoever can edit the zip can recompute them."""
    archive = backup_of(live, dest)
    with zipfile.ZipFile(archive) as zf:
        members = {n: zf.read(n) for n in ("axomkart.db", "auth.key")}
    edited = tmp_path / "edited.db"
    edited.write_bytes(members["axomkart.db"])
    con = sqlite3.connect(edited)
    con.execute("UPDATE customers SET name = 'Tampered Name' WHERE code = 'C001'")
    con.commit()
    con.close()
    members["axomkart.db"] = edited.read_bytes()
    forged = craft(tmp_path / "forged.zip", members, kind="backup", state="ready")      # fresh, matching hashes
    result = br.verify_archive(forged)
    assert result.restorable                                              # accepted: hashes cannot tell
    restored = br.restore_to_folder(forged, tmp_path / "restored").folder
    assert rows(restored / "axomkart.db", "SELECT name FROM customers WHERE code = 'C001'") == [("Tampered Name",)]


def test_matching_hashes_do_not_hide_a_swapped_key(tmp_path):
    members, _ = _members(tmp_path)
    members["auth.key"] = (new_key_hex() + "\n").encode()
    forged = craft(tmp_path / "forged.zip", members, kind="backup", state="ready")
    with pytest.raises(br.C8Error) as exc:
        br.verify_archive(forged)
    assert exc.value.code == "state_mismatch"


UNSAFE_NAMES = ["../axomkart.db", "../../evil", "/abs/evil", "C:\\evil\\axomkart.db", "sub\\axomkart.db", "axomkart.db:stream", "AXOMKART.DB",
                "axomkart.db ", "axomkart.db.", "axomkart.db-wal", "axomkart.db-shm", "axomkart.db-journal", "sub/", "./axomkart.db", "con", "evil"]


@pytest.mark.parametrize("name", UNSAFE_NAMES)
def test_unsafe_member_names_are_rejected_and_nothing_is_written_outside_staging(tmp_path, name):
    members, _ = _members(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    listed = craft(work / "listed.zip", {**members, name: b"x"}, kind="backup", state="ready")         # the manifest even lists it
    unlisted = craft(work / "unlisted.zip", members, extra=[(name, b"x")])
    before = sorted(str(p) for p in tmp_path.rglob("*"))
    for archive in (listed, unlisted):
        with pytest.raises(br.C8Error) as exc:
            br.restore_to_folder(archive, tmp_path / "restored")
        assert exc.value.code in ("unexpected_member", "unsafe_member")
    assert sorted(str(p) for p in tmp_path.rglob("*")) == before
    assert not (tmp_path / "restored").exists()


def test_symlink_and_encrypted_entries_are_rejected(tmp_path):
    members, _ = _members(tmp_path)
    link = zipfile.ZipInfo("axomkart.db")
    link.external_attr = (0o120777 << 16)
    p = tmp_path / "link.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr(link, b"target")
        zf.writestr("manifest.json", json.dumps(good_manifest("backup", "not_configured", {"axomkart.db": b"target"})))
    with pytest.raises(br.C8Error) as exc:
        br.verify_archive(p)
    assert exc.value.code == "unsafe_member"
    q = tmp_path / "enc.zip"
    with zipfile.ZipFile(q, "w") as zf:
        zf.writestr("axomkart.db", b"data")
        zf.writestr("manifest.json", json.dumps(good_manifest("backup", "not_configured", {"axomkart.db": b"data"})))
    raw = bytearray(q.read_bytes())                                       # zipfile clears the flag when writing: set the "encrypted" bit by hand
    for marker, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        at = raw.find(marker)
        while at != -1:
            raw[at + offset] |= 0x1
            at = raw.find(marker, at + 4)
    q.write_bytes(bytes(raw))
    with pytest.raises(br.C8Error) as exc:
        br.verify_archive(q)
    assert exc.value.code == "unsafe_member"


def test_oversized_members_are_rejected(tmp_path, monkeypatch):
    members, _ = _members(tmp_path)
    big_key = craft(tmp_path / "bigkey.zip", {**members, "auth.key": b"a" * 10_000}, kind="backup", state="ready")
    with pytest.raises(br.C8Error) as exc:
        br.verify_archive(big_key)
    assert exc.value.code == "member_too_large"
    big_manifest = tmp_path / "bigmanifest.zip"
    with zipfile.ZipFile(big_manifest, "w") as zf:
        zf.writestr("manifest.json", b" " * 200_000)
    with pytest.raises(br.C8Error) as exc:
        br.verify_archive(big_manifest)
    assert exc.value.code == "member_too_large"
    monkeypatch.setattr(br, "MAX_DB_BYTES", 100)
    with pytest.raises(br.C8Error) as exc:
        br.verify_archive(crafted_pair(tmp_path, name="ok.zip"))
    assert exc.value.code == "member_too_large"


# =====================================================================
# D. prerestore archives and key-only archives
# =====================================================================
def key_only_archive(tmp_path, name="keyonly.zip", key=None):
    key = key if key is not None else (new_key_hex() + "\n").encode()
    return craft(tmp_path / name, {"auth.key": key}, kind="prerestore", state="database_missing")


def test_key_only_archive_verifies_without_opening_sqlite_and_is_not_restorable(tmp_path, spy_connect):
    result = br.verify_archive(key_only_archive(tmp_path))
    assert result.key_only and not result.restorable and result.reason == "no_database_in_archive"
    assert result.kind == "prerestore" and result.auth_state == "database_missing" and result.members == ["auth.key"]
    assert result.key_format_valid is True and result.counts == {}
    assert spy_connect == []


def test_key_only_archive_reports_an_invalid_key_format_without_failing(tmp_path):
    result = br.verify_archive(key_only_archive(tmp_path, key=b"garbage\n"))
    assert result.key_only and result.key_format_valid is False and not result.restorable


def test_key_only_archive_still_gets_the_corruption_check(tmp_path):
    key = (new_key_hex() + "\n").encode()
    members = {"auth.key": key}
    bad = craft(tmp_path / "bad.zip", {"auth.key": _flip(key, 4)}, manifest=good_manifest("prerestore", "database_missing", members))
    with pytest.raises(br.C8Error) as exc:
        br.verify_archive(bad)
    assert exc.value.code == "checksum_mismatch"


def test_key_only_archive_is_refused_for_both_restore_modes_and_touches_nothing(tmp_path, dest, spy_connect):
    live = make_live(tmp_path / "live")
    archive = key_only_archive(tmp_path)
    before = snapshot_dir(live.db.parent)
    with pytest.raises(br.C8Error) as exc:
        br.restore_to_folder(archive, tmp_path / "new")
    assert exc.value.code == "no_database_in_archive" and not (tmp_path / "new").exists()
    with pytest.raises(br.C8Error) as exc:
        br.restore_live(archive, db_path=live.db, key_path=live.key, dest=dest, confirmation=br.REQUIRED_CONFIRMATION)
    assert exc.value.code == "no_database_in_archive"
    assert snapshot_dir(live.db.parent) == before and list(dest.iterdir()) == []


KEY_ONLY_BAD = {
    "key_only_but_kind_backup": lambda t: craft(t / "x.zip", {"auth.key": b"k" * 65}, kind="backup", state="ready"),
    "database_missing_with_a_database": lambda t: craft(t / "x.zip", {"axomkart.db": db_bytes(t, name="d.db"), "auth.key": b"k" * 65}, kind="prerestore", state="database_missing"),
    "database_missing_without_a_key": lambda t: craft(t / "x.zip", {}, kind="prerestore", state="database_missing"),
    "key_only_but_state_ready": lambda t: craft(t / "x.zip", {"auth.key": b"k" * 65}, kind="prerestore", state="ready"),
    "key_only_but_state_not_configured": lambda t: craft(t / "x.zip", {"auth.key": b"k" * 65}, kind="prerestore", state="not_configured"),
    "ready_prerestore_without_a_key": lambda t: craft(t / "x.zip", {"axomkart.db": _members(t)[0]["axomkart.db"]}, kind="prerestore", state="ready"),
    "key_mismatch_prerestore_without_a_key": lambda t: craft(t / "x.zip", {"axomkart.db": _members(t)[0]["axomkart.db"]}, kind="prerestore", state="key_mismatch"),
}


@pytest.mark.parametrize("case", sorted(KEY_ONLY_BAD))
def test_member_set_rules_for_prerestore_and_key_only_archives(tmp_path, case):
    with pytest.raises(br.C8Error) as exc:
        br.verify_archive(KEY_ONLY_BAD[case](tmp_path))
    assert exc.value.code == "member_set_mismatch", case


def _prerestore(tmp_path, state, key=True, **kw):
    key_hex = new_key_hex()
    pins = state not in ("not_configured",)
    members = {"axomkart.db": db_bytes(tmp_path, key_hex, pins=pins, name=f"{state}.db")}
    if key:
        other = state == "key_mismatch"
        members["auth.key"] = ((new_key_hex() if other else key_hex) + "\n").encode()
    return craft(tmp_path / f"pre-{state}-{key}.zip", members, kind="prerestore", state=state)


@pytest.mark.parametrize("state,key,restorable,reason", [
    ("ready", True, True, None), ("not_configured", True, True, None), ("not_configured", False, True, None),
    ("key_missing", False, False, "pair_key_missing"), ("key_mismatch", True, False, "pair_key_mismatch"),
])
def test_prerestore_archives_for_each_live_state_verify_and_report_restorability(tmp_path, state, key, restorable, reason):
    result = br.verify_archive(_prerestore(tmp_path, state, key))
    assert result.kind == "prerestore" and result.auth_state == state and result.restorable is restorable and result.reason == reason


def test_a_prerestore_archive_with_a_malformed_key_is_key_missing(tmp_path):
    members = {"axomkart.db": db_bytes(tmp_path, new_key_hex(), name="m.db"), "auth.key": b"garbage\n"}
    result = br.verify_archive(craft(tmp_path / "p.zip", members, kind="prerestore", state="key_missing"))
    assert not result.restorable and result.reason == "pair_key_missing"


def test_a_not_restorable_pair_is_refused_by_restore_and_nothing_is_created(tmp_path):
    archive = _prerestore(tmp_path, "key_mismatch")
    with pytest.raises(br.C8Error) as exc:
        br.restore_to_folder(archive, tmp_path / "new")
    assert exc.value.code == "pair_key_mismatch" and not (tmp_path / "new").exists()


# =====================================================================
# E. -wal / -shm sidecars: a foreign sidecar must never reach SQLite
# =====================================================================
def foreign_wal(tmp_path) -> bytes:
    """A real -wal file taken from a DIFFERENT database that still holds a committed row not yet in its main file."""
    other = make_db(tmp_path / "other.db", new_key_hex(), wal=True)
    con = sqlite3.connect(other)
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("INSERT INTO settings(key, value) VALUES ('foreign-row', 'from another database')")
    con.commit()
    data = Path(str(other) + "-wal").read_bytes()
    con.close()
    return data


def test_control_sqlite_replays_a_foreign_wal_into_a_clean_wal_database(tmp_path):
    """The premise of the sidecar gate, checked on the SQLite that runs the tests: nothing flags a foreign -wal."""
    wal = foreign_wal(tmp_path)
    target = make_db(tmp_path / "target.db", new_key_hex(), wal=True)
    assert not Path(str(target) + "-wal").exists()
    Path(str(target) + "-wal").write_bytes(wal)
    con = sqlite3.connect(target)
    try:
        assert con.execute("SELECT COUNT(*) FROM settings WHERE key = 'foreign-row'").fetchone() == (1,)
    finally:
        con.close()


@pytest.mark.parametrize("suffix", ["-wal", "-shm"])
def test_foreign_sidecar_in_staging_is_rejected_before_sqlite_opens_the_staged_database(tmp_path, dest, live, spy_connect, monkeypatch, suffix):
    archive = backup_of(live, dest)
    foreign = foreign_wal(tmp_path)
    real = br._extract_members

    def inject(*args, **kwargs):
        staged = real(*args, **kwargs)
        Path(str(staged.db) + suffix).write_bytes(foreign)
        return staged
    monkeypatch.setattr(br, "_extract_members", inject)
    del spy_connect[:]
    for call in (lambda: br.restore_to_folder(archive, tmp_path / "new"), lambda: br.verify_archive(archive)):
        with pytest.raises(br.C8Error) as exc:
            call()
        assert exc.value.code == "sidecar_present"
    assert spy_connect == []                                              # SQLite was never asked to open the staged database
    assert not (tmp_path / "new").exists()
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".axomkart-")]


def test_a_sidecar_that_appears_after_the_checks_is_caught_by_the_final_recheck(tmp_path, dest, live, monkeypatch):
    archive = backup_of(live, dest)
    foreign = foreign_wal(tmp_path)
    real = br._open_checks

    def inject(staged, *args, **kwargs):
        out = real(staged, *args, **kwargs)
        Path(str(staged.db) + "-wal").write_bytes(foreign)
        return out
    monkeypatch.setattr(br, "_open_checks", inject)
    with pytest.raises(br.C8Error) as exc:
        br.restore_to_folder(archive, tmp_path / "new")
    assert exc.value.code == "sidecar_present" and not (tmp_path / "new").exists()


def test_validation_itself_creates_no_sidecars_beside_the_staged_files(tmp_path, dest, live, monkeypatch):
    archive = backup_of(live, dest)
    seen = []
    real = br._open_checks

    def watch(staged, *args, **kwargs):
        out = real(staged, *args, **kwargs)
        seen.append(sorted(os.listdir(staged.db.parent)))
        return out
    monkeypatch.setattr(br, "_open_checks", watch)
    br.restore_to_folder(archive, tmp_path / "new")
    assert seen == [["auth.key", "axomkart.db"]]


# =====================================================================
# F. restore into a new folder (the default mode): live files are never involved
# =====================================================================
def test_restore_to_a_new_folder_gives_a_working_database_and_key(tmp_path, dest, live, monkeypatch):
    from app.db.engine import build_engine
    from app.services.db import Db

    archive = backup_of(live, dest)
    before = snapshot_dir(live.db.parent)
    result = br.restore_to_folder(archive, tmp_path / "restored")
    assert result.folder == tmp_path / "restored" and result.auth_state == "ready"
    assert sorted(p.name for p in result.folder.iterdir()) == ["auth.key", "axomkart.db"]
    assert snapshot_dir(live.db.parent) == before
    assert (result.folder / "auth.key").read_bytes() == live.key.read_bytes()
    assert rows(result.folder / "axomkart.db", "SELECT code, name FROM customers ORDER BY id") == rows(live.db, "SELECT code, name FROM customers ORDER BY id")
    monkeypatch.setenv(auth.KEY_ENV, str(result.folder / "auth.key"))
    engine = build_engine(f"sqlite:///{(result.folder / 'axomkart.db').as_posix()}")
    try:
        with engine.connect() as conn:
            assert auth.login(Db(conn), "Owner", OWNER_PIN)["user"]["role"] == "owner"        # the dummy PIN still signs in
    finally:
        engine.dispose()


def test_restore_to_a_new_folder_ends_old_sessions_and_changes_nothing_else(tmp_path, dest, live):
    archive = backup_of(live, dest)
    folder = br.restore_to_folder(archive, tmp_path / "restored").folder
    db = folder / "axomkart.db"
    assert rows(db, "SELECT COUNT(*) FROM settings WHERE key LIKE 'auth:session:%'") == [(0,)]
    assert rows(db, "SELECT value FROM settings WHERE key = 'auth:lock:2'") == [('{"fails": 3}',)]
    live_settings = [r for r in rows(live.db, "SELECT key, value FROM settings ORDER BY key") if not r[0].startswith("auth:session:")]
    assert rows(db, "SELECT key, value FROM settings ORDER BY key") == live_settings
    assert rows(db, "SELECT COUNT(*) FROM audit_log") == rows(live.db, "SELECT COUNT(*) FROM audit_log")
    assert rows(db, "PRAGMA integrity_check") == [("ok",)]


def test_restore_to_a_new_folder_for_a_not_configured_archive_has_no_key(tmp_path, dest):
    live = make_live(tmp_path / "live", "not_configured")
    folder = br.restore_to_folder(br.create_backup(live.db, live.key, dest).path, tmp_path / "restored")
    assert folder.auth_state == "not_configured" and sorted(p.name for p in folder.folder.iterdir()) == ["axomkart.db"]


def test_restore_to_a_new_folder_accepts_a_prerestore_archive(tmp_path):
    result = br.restore_to_folder(_prerestore(tmp_path, "ready"), tmp_path / "restored")
    assert sorted(p.name for p in result.folder.iterdir()) == ["auth.key", "axomkart.db"]


def test_new_folder_must_be_empty_absolute_and_outside_the_project(tmp_path, dest, live):
    archive = backup_of(live, dest)
    full = tmp_path / "full"
    full.mkdir()
    (full / "something.txt").write_text("keep me")
    with pytest.raises(br.C8Error) as exc:
        br.restore_to_folder(archive, full)
    assert exc.value.code == "target_not_empty" and [p.name for p in full.iterdir()] == ["something.txt"]
    empty = tmp_path / "empty"
    empty.mkdir()
    br.restore_to_folder(archive, empty)
    assert sorted(p.name for p in empty.iterdir()) == ["auth.key", "axomkart.db"]
    inside = br.PROJECT_ROOT / "c8-restore-must-not-exist"
    with pytest.raises(br.C8Error) as exc:
        br.restore_to_folder(archive, inside)
    assert exc.value.code == "target_inside_project" and not inside.exists()
    with pytest.raises(br.C8Error) as exc:
        br.restore_to_folder(archive, Path("relative-folder"))
    assert exc.value.code == "target_not_absolute"


def test_default_new_folder_is_beside_the_archive_and_is_never_reused(tmp_path, dest, live):
    archive = backup_of(live, dest)
    result = br.restore_to_folder(archive)
    assert result.folder == dest / (archive.stem + "-restored") and result.folder.is_dir()
    with pytest.raises(br.C8Error) as exc:
        br.restore_to_folder(archive)
    assert exc.value.code == "target_not_empty"


def test_a_failed_restore_leaves_a_preexisting_empty_folder_empty(tmp_path):
    build, code = BAD_ARCHIVES["database_hash_differs"]
    work = tmp_path / "work"
    work.mkdir()
    archive = build(work)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(br.C8Error):
        br.restore_to_folder(archive, empty)
    assert list(empty.iterdir()) == []


# =====================================================================
# G. live replacement
# =====================================================================
def setup_replace(tmp_path, *, split=False, live_state="ready", archive_state="ready"):
    """A 'live' installation (3 customers) and a different source database (5 customers) that is backed up and restored over it."""
    live = make_live(tmp_path / "live", live_state, key_dir=(tmp_path / "keydir") if split else None)
    src = make_live(tmp_path / "source", archive_state, customers=5)
    dest = tmp_path / "backups"
    dest.mkdir()
    return live, src, dest, br.create_backup(src.db, src.key, dest).path


def do_restore(live, dest, archive, **kw):
    kw.setdefault("confirmation", br.REQUIRED_CONFIRMATION)
    return br.restore_live(archive, db_path=live.db, key_path=live.key, dest=dest, **kw)


def live_dirs(live):
    return tuple(dict.fromkeys((live.db.parent, live.key.parent)))


def prerestore_archives(dest):
    return sorted(dest.glob("axomkart-prerestore-*.zip"))


def strays(live):
    return [p for d in live_dirs(live) for p in d.iterdir() if ".stray-" in p.name]


def without_strays(snapshot):
    return {k: v for k, v in snapshot.items() if ".stray-" not in k}


@pytest.mark.parametrize("answer", ["", "yes", "y", None, br.REQUIRED_CONFIRMATION.lower(), br.REQUIRED_CONFIRMATION + " extra"])
def test_live_replacement_needs_the_exact_confirmation_and_otherwise_changes_nothing(tmp_path, answer):
    live, src, dest, archive = setup_replace(tmp_path)
    before = snapshot_dir(*live_dirs(live))
    with pytest.raises(br.C8Error) as exc:
        do_restore(live, dest, archive, confirmation=answer)
    assert exc.value.code == "confirmation_required"
    assert snapshot_dir(*live_dirs(live)) == before and prerestore_archives(dest) == []
    assert [p.name for p in dest.iterdir()] == [archive.name]


@pytest.mark.parametrize("split", [False, True])
def test_live_replacement_succeeds_and_leaves_a_clean_matching_pair(tmp_path, split):
    live, src, dest, archive = setup_replace(tmp_path, split=split)
    old_key, old_db_sha = live.key.read_bytes(), sha(live.db)
    lines = []
    result = do_restore(live, dest, archive, out=lines.append)
    assert result.auth_state == "ready" and result.warnings == [] and result.quarantine == []
    assert rows(live.db, "SELECT COUNT(*) FROM customers") == [(5,)] and live.key.read_bytes() == src.key.read_bytes()
    assert br.pair_state(live.db, live.key.read_bytes()) == "ready"
    assert rows(live.db, "SELECT COUNT(*) FROM settings WHERE key LIKE 'auth:session:%'") == [(0,)]
    assert sorted(p.name for p in live.db.parent.iterdir() if p.is_file()) == (["axomkart.db"] if split else ["auth.key", "axomkart.db"])
    no_stray(*live_dirs(live))
    pre = prerestore_archives(dest)
    assert len(pre) == 1 and result.prerestore_path == pre[0]
    assert any(str(pre[0]) in line and "recoverable" in line.lower() for line in lines)
    verified = br.verify_archive(pre[0])
    assert verified.kind == "prerestore" and verified.auth_state == "ready" and verified.restorable
    with zipfile.ZipFile(pre[0]) as zf:
        assert zf.read("auth.key") == old_key
        old_copy = tmp_path / "old_copy.db"
        old_copy.write_bytes(zf.read("axomkart.db"))
    assert rows(old_copy, "SELECT COUNT(*) FROM customers") == [(3,)] and old_db_sha != sha(live.db)


def test_after_a_live_replacement_the_restored_pair_signs_in(tmp_path, monkeypatch):
    from app.db.engine import build_engine
    from app.services.db import Db

    live, src, dest, archive = setup_replace(tmp_path)
    do_restore(live, dest, archive)
    monkeypatch.setenv(auth.KEY_ENV, str(live.key))
    engine = build_engine(f"sqlite:///{live.db.as_posix()}")
    try:
        with engine.connect() as conn:
            assert auth.login(Db(conn), "Cashier", CASHIER_PIN)["user"]["role"] == "cashier"
    finally:
        engine.dispose()


def test_every_rename_stays_inside_the_folder_of_the_file_it_belongs_to(tmp_path, monkeypatch):
    live, src, dest, archive = setup_replace(tmp_path, split=True)
    calls = fail_moves(monkeypatch, lambda *a: False)
    do_restore(live, dest, archive)
    assert len(calls) == 4
    for source, target in calls:
        folder = live.db.parent if "axomkart.db" in (source.name + target.name) else live.key.parent
        assert folder in source.parents and folder in target.parents, (source, target)
        assert target.parent == folder                                    # the destination, or its quarantine name, is directly in that folder


def test_staging_and_rename_checks_are_made_in_each_destination_folder(tmp_path, monkeypatch):
    live, src, dest, archive = setup_replace(tmp_path, split=True)
    probed = []
    real = br._probe_rename
    monkeypatch.setattr(br, "_probe_rename", lambda folder, *a, **k: (probed.append(Path(folder)), real(folder, *a, **k))[1])
    do_restore(live, dest, archive)
    assert sorted(probed) == sorted([live.db.parent, live.key.parent])


def test_a_failed_rename_probe_refuses_before_anything_is_touched(tmp_path, monkeypatch):
    live, src, dest, archive = setup_replace(tmp_path, split=True)
    before = snapshot_dir(*live_dirs(live))

    def refuse(folder, *a, **k):
        raise br.C8Error("rename_not_possible", f"cannot rename inside {folder}")
    monkeypatch.setattr(br, "_probe_rename", refuse)
    with pytest.raises(br.C8Error) as exc:
        do_restore(live, dest, archive)
    assert exc.value.code == "rename_not_possible"
    assert snapshot_dir(*live_dirs(live)) == before and prerestore_archives(dest) == []


def test_restoring_a_not_configured_archive_moves_the_old_key_out_of_the_active_path(tmp_path):
    live, src, dest, archive = setup_replace(tmp_path, archive_state="not_configured")
    old_key = live.key.read_bytes()
    lines = []
    result = do_restore(live, dest, archive, out=lines.append)
    assert result.auth_state == "not_configured" and result.warnings == []
    assert not live.key.exists() and sorted(p.name for p in live.db.parent.iterdir()) == ["axomkart.db"]
    pre = prerestore_archives(dest)[0]
    with zipfile.ZipFile(pre) as zf:
        assert zf.read("auth.key") == old_key                                 # the verified pre-restore archive is the recovery copy
    assert br.pair_state(live.db, None) == "not_configured"
    assert any(str(pre) in line for line in lines)
    assert not any(old_key.decode().strip() in line for line in lines)


def test_first_owner_setup_works_after_a_not_configured_restore(tmp_path, monkeypatch):
    from app.db.engine import build_engine
    from app.services.db import Db

    live, src, dest, archive = setup_replace(tmp_path, archive_state="not_configured")
    do_restore(live, dest, archive)
    monkeypatch.setenv(auth.KEY_ENV, str(live.key))
    engine = build_engine(f"sqlite:///{live.db.as_posix()}")
    try:
        with engine.connect() as conn:
            db = Db(conn)
            auth.setup_owner(db, "Owner", OWNER_PIN)
            assert live.key.exists() and auth.auth_state(db) == "ready"
    finally:
        engine.dispose()


def test_control_a_leftover_old_key_would_be_silently_reused_or_block_setup(tmp_path, monkeypatch):
    """Why the old key must leave the active path: setup_owner reuses a valid leftover key and fails on an invalid one."""
    from app.db.engine import build_engine
    from app.services.db import Db
    from app.services.errors import ServiceError

    old_hex = new_key_hex()
    for content, expect_reuse in ((old_hex + "\n", True), ("garbage\n", False)):
        folder = tmp_path / f"c{expect_reuse}"
        src = make_live(folder, "not_configured")
        src.key.write_text(content)
        monkeypatch.setenv(auth.KEY_ENV, str(src.key))
        engine = build_engine(f"sqlite:///{src.db.as_posix()}")
        try:
            with engine.connect() as conn:
                db = Db(conn)
                if expect_reuse:
                    auth.setup_owner(db, "Owner", OWNER_PIN)
                    assert db.one("SELECT value FROM settings WHERE key = 'auth:key_check'")["value"] == auth.key_check_value(bytes.fromhex(old_hex))
                else:
                    with pytest.raises(ServiceError):
                        auth.setup_owner(db, "Owner", OWNER_PIN)
        finally:
            engine.dispose()


PRERESTORE_CASES = {
    # live state: (members expected in the pre-restore archive, recorded live state)
    "ready": (["auth.key", "axomkart.db"], "ready"),
    "not_configured": (["axomkart.db"], "not_configured"),
    "not_configured_with_key": (["auth.key", "axomkart.db"], "not_configured"),
    "key_missing": (["axomkart.db"], "key_missing"),
    "key_malformed": (["auth.key", "axomkart.db"], "key_missing"),
    "key_mismatch": (["auth.key", "axomkart.db"], "key_mismatch"),
    "database_missing": (["auth.key"], "database_missing"),
}


@pytest.mark.parametrize("live_state", sorted(PRERESTORE_CASES))
def test_the_pre_restore_archive_records_whatever_the_live_state_was(tmp_path, live_state):
    live, src, dest, archive = setup_replace(tmp_path, live_state=live_state)
    old_key = live.key.read_bytes() if live.key.exists() else None
    old_customers = rows(live.db, "SELECT COUNT(*) FROM customers") if live.db.exists() else None
    result = do_restore(live, dest, archive)
    members, recorded = PRERESTORE_CASES[live_state]
    pre = result.prerestore_path
    assert archive_members(pre) == sorted(members + ["manifest.json"])
    manifest = read_manifest(pre)
    assert manifest["kind"] == "prerestore" and manifest["auth_state"] == recorded
    verified = br.verify_archive(pre)
    assert verified.kind == "prerestore" and verified.key_only == (live_state == "database_missing")
    with zipfile.ZipFile(pre) as zf:
        if old_key is not None:
            assert zf.read("auth.key") == old_key
        if old_customers is not None:
            copy = tmp_path / "pre.db"
            copy.write_bytes(zf.read("axomkart.db"))
            assert rows(copy, "SELECT COUNT(*) FROM customers") == old_customers
    assert br.pair_state(live.db, live.key.read_bytes()) == "ready" and rows(live.db, "SELECT COUNT(*) FROM customers") == [(5,)]
    no_stray(*live_dirs(live))


def test_nothing_to_preserve_on_a_new_computer_means_no_pre_restore_archive(tmp_path):
    live = make_live(tmp_path / "newpc", "nothing")
    src = make_live(tmp_path / "source", customers=5)
    dest = tmp_path / "backups"
    dest.mkdir()
    archive = br.create_backup(src.db, src.key, dest).path
    lines = []
    result = do_restore(live, dest, archive, out=lines.append)
    assert result.prerestore_path is None and prerestore_archives(dest) == []
    assert any("no pre-restore" in line.lower() for line in lines)
    assert rows(live.db, "SELECT COUNT(*) FROM customers") == [(5,)]


def test_a_corrupt_unreadable_live_database_is_refused_and_untouched(tmp_path):
    live, src, dest, archive = setup_replace(tmp_path)
    live.db.write_bytes(b"corrupt" * 1000)
    before = snapshot_dir(*live_dirs(live))
    with pytest.raises(br.C8Error) as exc:
        do_restore(live, dest, archive)
    assert exc.value.code == "live_unreadable" and snapshot_dir(*live_dirs(live)) == before
    assert prerestore_archives(dest) == [] and not list(dest.glob(".axomkart-*")) and not list(dest.glob("*.partial"))


def test_an_unreadable_live_key_is_refused_and_untouched(tmp_path, monkeypatch):
    live, src, dest, archive = setup_replace(tmp_path)
    before = snapshot_dir(*live_dirs(live))

    def broken(path):
        raise OSError("permission denied (simulated)")
    monkeypatch.setattr(br, "_read_key_bytes", broken)
    with pytest.raises(br.C8Error) as exc:
        do_restore(live, dest, archive)
    assert exc.value.code == "live_unreadable" and snapshot_dir(*live_dirs(live)) == before and prerestore_archives(dest) == []


def test_a_directory_in_place_of_the_live_database_is_refused(tmp_path):
    live, src, dest, archive = setup_replace(tmp_path)
    live.db.unlink()
    live.db.mkdir()
    with pytest.raises(br.C8Error) as exc:
        do_restore(live, dest, archive)
    assert exc.value.code == "live_unreadable" and live.db.is_dir()


def test_a_pair_that_does_not_match_is_refused_without_touching_the_live_files(tmp_path):
    live, src, dest, archive = setup_replace(tmp_path)
    work = tmp_path / "w"
    work.mkdir()
    mismatched = _prerestore(work, "key_mismatch")
    before = snapshot_dir(*live_dirs(live))
    with pytest.raises(br.C8Error) as exc:
        do_restore(live, dest, mismatched)
    assert exc.value.code == "pair_key_mismatch" and snapshot_dir(*live_dirs(live)) == before and prerestore_archives(dest) == []


# ---- the application may still be running: what the checks can and cannot see ----
def test_an_api_answering_on_loopback_stops_the_replacement(tmp_path, listening_port):
    live, src, dest, archive = setup_replace(tmp_path)
    before = snapshot_dir(*live_dirs(live))
    with pytest.raises(br.C8Error) as exc:
        do_restore(live, dest, archive, api_port=listening_port)
    assert exc.value.code == "app_may_be_running" and snapshot_dir(*live_dirs(live)) == before and prerestore_archives(dest) == []


def test_no_listener_on_the_port_is_not_proof_that_the_app_is_stopped_but_does_not_block(tmp_path):
    live, src, dest, archive = setup_replace(tmp_path)
    result = do_restore(live, dest, archive, api_port=free_port())
    assert any("no sign" in w.lower() or "not proof" in w.lower() for w in result.notices)      # the wording promises no more than the check can see


def test_a_held_write_lock_stops_the_replacement_before_the_pre_restore_archive(tmp_path):
    live, src, dest, archive = setup_replace(tmp_path)
    holder = sqlite3.connect(live.db, timeout=0)
    holder.execute("BEGIN IMMEDIATE")
    before = sha(live.key)
    try:
        with pytest.raises(br.C8Error) as exc:
            do_restore(live, dest, archive)
        assert exc.value.code == "app_may_be_running" and sha(live.key) == before and prerestore_archives(dest) == []
    finally:
        holder.rollback()
        holder.close()
    assert rows(live.db, "SELECT COUNT(*) FROM customers") == [(3,)]


def test_an_idle_open_connection_keeps_its_sidecars_so_the_replacement_aborts_with_the_live_files_intact(tmp_path):
    live, src, dest, archive = setup_replace(tmp_path)
    holder = sqlite3.connect(live.db)
    holder.execute("SELECT COUNT(*) FROM customers").fetchall()          # idle, no lock held: invisible to a lock probe
    key_before = sha(live.key)
    try:
        with pytest.raises(br.C8Error) as exc:
            do_restore(live, dest, archive)
        assert exc.value.code == "live_sidecars_remain"
        assert sha(live.key) == key_before and rows(live.db, "SELECT COUNT(*) FROM customers") == [(3,)]
        assert len(prerestore_archives(dest)) == 1                       # the recovery copy was made first
    finally:
        holder.close()


def test_stale_live_sidecars_left_by_a_crash_are_recovered_into_the_pre_restore_archive_and_never_applied_to_the_new_database(tmp_path):
    live, src, dest, archive = setup_replace(tmp_path)
    writer = sqlite3.connect(live.db)
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("INSERT INTO settings(key, value) VALUES ('crash-probe', 'committed, still only in the -wal')")
    writer.commit()
    crash = tmp_path / "crash"
    crash.mkdir()
    for suffix in ("", "-wal", "-shm"):
        src_file = Path(str(live.db) + suffix)
        if src_file.exists():
            (crash / ("axomkart.db" + suffix)).write_bytes(src_file.read_bytes())
    (crash / "auth.key").write_bytes(live.key.read_bytes())
    writer.close()                                                         # the "crash" copy has no process attached
    crashed = Live(crash / "axomkart.db", crash / "auth.key", live.key_hex)
    assert (crash / "axomkart.db-wal").stat().st_size > 0
    result = do_restore(crashed, dest, archive)
    assert sorted(p.name for p in crash.iterdir()) == ["auth.key", "axomkart.db"]        # no old sidecar survived
    assert rows(crashed.db, "SELECT COUNT(*) FROM settings WHERE key = 'crash-probe'") == [(0,)]       # never applied to the restored database
    assert rows(crashed.db, "SELECT COUNT(*) FROM customers") == [(5,)]
    with zipfile.ZipFile(result.prerestore_path) as zf:
        old = tmp_path / "old.db"
        old.write_bytes(zf.read("axomkart.db"))
    assert rows(old, "SELECT COUNT(*) FROM settings WHERE key = 'crash-probe'") == [(1,)]              # the committed data is in the recovery copy


# ---- rollback after every replacement step ----
@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize("step", [1, 2, 3, 4])
def test_a_failure_at_each_swap_step_rolls_back_to_the_exact_original_state(tmp_path, monkeypatch, split, step):
    live, src, dest, archive = setup_replace(tmp_path, split=split)
    before = snapshot_dir(*live_dirs(live))
    calls = fail_moves(monkeypatch, lambda i, s, d: i == step)
    with pytest.raises(br.C8Error) as exc:
        do_restore(live, dest, archive)
    assert exc.value.code == "swap_failed" and exc.value.exit_code == 1
    assert len(calls) >= step
    assert snapshot_dir(*live_dirs(live)) == before                      # byte-identical: no staging, quarantine or stray file remains
    assert rows(live.db, "SELECT COUNT(*) FROM customers") == [(3,)] and br.pair_state(live.db, live.key.read_bytes()) == "ready"
    pre = prerestore_archives(dest)
    assert len(pre) == 1 and br.verify_archive(pre[0]).kind == "prerestore"


@pytest.mark.parametrize("step", [1, 2, 3])
def test_a_failure_at_each_swap_step_of_a_not_configured_restore_rolls_back(tmp_path, monkeypatch, step):
    live, src, dest, archive = setup_replace(tmp_path, archive_state="not_configured")
    before = snapshot_dir(*live_dirs(live))
    fail_moves(monkeypatch, lambda i, s, d: i == step)
    with pytest.raises(br.C8Error) as exc:
        do_restore(live, dest, archive)
    assert exc.value.code == "swap_failed" and snapshot_dir(*live_dirs(live)) == before


def _drop_after(monkeypatch, which_call, path: Path, payload: bytes):
    real = br._move
    state = {"n": 0}

    def wrapper(src, dst):
        real(src, dst)
        state["n"] += 1
        if state["n"] == which_call:
            path.write_bytes(payload)
    monkeypatch.setattr(br, "_move", wrapper)


@pytest.mark.parametrize("after_call", [1, 3])
def test_a_sidecar_that_appears_at_the_live_path_during_the_swap_aborts_and_is_never_paired_with_either_database(tmp_path, monkeypatch, after_call):
    live, src, dest, archive = setup_replace(tmp_path)
    before = snapshot_dir(*live_dirs(live))
    foreign = foreign_wal(tmp_path)
    _drop_after(monkeypatch, after_call, Path(str(live.db) + "-wal"), foreign)
    with pytest.raises(br.C8Error) as exc:
        do_restore(live, dest, archive)
    assert exc.value.code == "sidecar_present"
    assert not Path(str(live.db) + "-wal").exists()                      # moved aside, so SQLite can never pair it with the original
    assert without_strays(snapshot_dir(*live_dirs(live))) == before
    assert len(strays(live)) == 1 and strays(live)[0].read_bytes() == foreign
    con = sqlite3.connect(live.db)                                         # a NORMAL open of the restored-back original
    try:
        assert con.execute("SELECT COUNT(*) FROM settings WHERE key = 'foreign-row'").fetchone() == (0,)
        assert con.execute("SELECT COUNT(*) FROM customers").fetchone() == (3,)
    finally:
        con.close()


def test_a_failed_post_swap_check_rolls_back(tmp_path, monkeypatch):
    live, src, dest, archive = setup_replace(tmp_path)
    before = snapshot_dir(*live_dirs(live))

    def fail(*a, **k):
        raise br.C8Error("post_check_failed", "the restored pair did not verify")
    monkeypatch.setattr(br, "_post_check", fail)
    with pytest.raises(br.C8Error) as exc:
        do_restore(live, dest, archive)
    assert exc.value.code == "post_check_failed" and snapshot_dir(*live_dirs(live)) == before


def test_a_key_that_appears_at_the_active_path_after_a_not_configured_swap_rolls_back(tmp_path, monkeypatch):
    live, src, dest, archive = setup_replace(tmp_path, archive_state="not_configured")
    old_key = live.key.read_bytes()
    before = snapshot_dir(*live_dirs(live))
    _drop_after(monkeypatch, 2, live.key, b"an unexpected key file\n")      # right after the old key was moved aside
    with pytest.raises(br.C8Error) as exc:
        do_restore(live, dest, archive)
    assert exc.value.code == "post_check_failed"
    assert live.key.read_bytes() == old_key and without_strays(snapshot_dir(*live_dirs(live))) == before
    assert len(strays(live)) == 1


def test_if_the_rollback_itself_fails_the_exact_recovery_steps_are_reported_and_nothing_is_deleted(tmp_path, monkeypatch):
    live, src, dest, archive = setup_replace(tmp_path, split=True)
    old_key_hex = live.key_hex
    fail_moves(monkeypatch, lambda i, s, d: i >= 3)                       # the forward move 3 fails, and so does every rollback move
    with pytest.raises(br.C8Error) as exc:
        do_restore(live, dest, archive)
    assert exc.value.code == "rollback_failed" and exc.value.exit_code == 4
    message = str(exc.value)
    pre = prerestore_archives(dest)[0]
    assert str(pre) in message
    leftovers = [p for d in live_dirs(live) for p in d.iterdir() if ".replaced-" in p.name]
    assert len(leftovers) == 2 and all(str(p) in message for p in leftovers)         # nothing deleted, every moved file named
    assert old_key_hex not in message
    assert any(".axomkart-restore-" in p.name for d in live_dirs(live) for p in d.iterdir())    # staging kept for inspection


def test_if_the_old_key_is_not_in_the_pre_restore_archive_the_quarantine_is_kept_and_reported(tmp_path, monkeypatch):
    live, src, dest, archive = setup_replace(tmp_path, archive_state="not_configured")
    monkeypatch.setattr(br, "_prerestore_holds_key", lambda *a, **k: False)
    result = do_restore(live, dest, archive)
    kept = list(live.key.parent.glob("auth.key.replaced-*"))
    assert len(kept) == 1 and not live.key.exists()                      # kept in quarantine, NOT at the active path
    assert result.quarantine == kept and result.warnings and str(kept[0]) in " ".join(result.warnings)


def test_if_cleanup_cannot_delete_the_quarantine_it_is_kept_and_its_path_is_printed(tmp_path, monkeypatch):
    live, src, dest, archive = setup_replace(tmp_path)
    real = br._delete

    def locked(path):
        if ".replaced-" in Path(path).name:
            raise PermissionError("file in use (simulated)")
        return real(path)
    monkeypatch.setattr(br, "_delete", locked)
    lines = []
    result = do_restore(live, dest, archive, out=lines.append)
    kept = sorted(p.name for d in live_dirs(live) for p in d.iterdir() if ".replaced-" in p.name)
    assert len(kept) == 2 and len(result.quarantine) == 2 and result.warnings
    assert br.pair_state(live.db, live.key.read_bytes()) == "ready" and rows(live.db, "SELECT COUNT(*) FROM customers") == [(5,)]
    assert all(str(p) in "\n".join(lines) for p in result.quarantine)


# ---- Windows: simulated rename failures prove the rollback LOGIC; these need the real thing ----
@WINDOWS_ONLY
def test_windows_an_open_sqlite_connection_blocks_the_swap_without_losing_data(tmp_path):
    live, src, dest, archive = setup_replace(tmp_path)
    holder = sqlite3.connect(live.db)
    holder.execute("SELECT COUNT(*) FROM customers").fetchall()
    key_before = sha(live.key)
    try:
        with pytest.raises(br.C8Error) as exc:
            do_restore(live, dest, archive)
        assert exc.value.code in ("swap_failed", "live_sidecars_remain", "app_may_be_running")
        assert sha(live.key) == key_before and rows(live.db, "SELECT COUNT(*) FROM customers") == [(3,)]
    finally:
        holder.close()


@WINDOWS_ONLY
def test_windows_an_open_handle_on_the_key_file_blocks_the_swap_and_rolls_back(tmp_path):
    live, src, dest, archive = setup_replace(tmp_path)
    before = snapshot_dir(*live_dirs(live))
    with open(live.key, "rb"):
        with pytest.raises(br.C8Error) as exc:
            do_restore(live, dest, archive)
    assert exc.value.code in ("swap_failed", "rollback_failed")
    if exc.value.code == "swap_failed":
        assert snapshot_dir(*live_dirs(live)) == before


# =====================================================================
# H. the command line (the only interface), exit codes and secrecy
# =====================================================================
def env_for(live):
    return {"DATABASE_URL": f"sqlite:///{live.db.as_posix()}", auth.KEY_ENV: str(live.key)}


def run_cli(*argv, env=None, answers=()):
    lines, queue = [], list(answers)

    def ask(prompt):
        lines.append(prompt)
        if not queue:
            raise EOFError
        return queue.pop(0)
    code = cli.main(list(argv), input_fn=ask, out=lines.append, environ=env if env is not None else {})
    return code, "\n".join(lines)


def test_cli_backup_prints_the_resolved_paths_and_the_protected_destination_reminder(tmp_path, dest, live):
    code, text = run_cli("backup", "--dest", str(dest), env=env_for(live))
    assert code == 0
    archive = next(dest.glob("axomkart-backup-*.zip"))
    assert str(archive) in text and str(live.db) in text and str(live.key) in text and "ready" in text
    assert "protected" in text.lower() and "customer" in text.lower()


def test_cli_usage_errors_exit_2(tmp_path, dest, live):
    for argv in (["backup"], ["verify"], ["restore"], ["restore", "x.zip", "--replace-live"], ["restore", "x.zip", "--replace-live", "--to", str(tmp_path / "t"), "--dest", str(dest)],
                 ["nonsense"], []):
        assert run_cli(*argv, env=env_for(live))[0] == 2, argv


def test_cli_refuses_a_relative_or_project_destination(tmp_path, live):
    code, text = run_cli("backup", "--dest", "relative", env=env_for(live))
    assert code == 1 and "absolute" in text.lower()
    code, text = run_cli("backup", "--dest", str(br.PROJECT_ROOT / "c8-cli-test"), env=env_for(live))
    assert code == 1 and "project" in text.lower() and not (br.PROJECT_ROOT / "c8-cli-test").exists()


def test_cli_verify_exit_codes(tmp_path, dest, live):
    good = backup_of(live, dest)
    assert run_cli("verify", str(good))[0] == 0
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"nope")
    code, text = run_cli("verify", str(bad))
    assert code == 1 and "not_a_zip" in text
    code, text = run_cli("verify", str(key_only_archive(tmp_path)))
    assert code == 3 and "no database" in text.lower() and "cannot be restored" in text.lower()
    assert run_cli("verify", str(_prerestore(tmp_path, "key_mismatch")))[0] == 3
    assert run_cli("verify", str(tmp_path / "missing.zip"))[0] == 1


def test_cli_restore_defaults_to_a_new_folder_and_never_touches_live_files(tmp_path, dest, live):
    archive = backup_of(live, dest)
    before = snapshot_dir(live.db.parent)
    code, text = run_cli("restore", str(archive), env=env_for(live))
    assert code == 0 and (dest / (archive.stem + "-restored")).is_dir() and snapshot_dir(live.db.parent) == before
    assert "AXOMKART_AUTH_KEY_FILE" in text and "DATABASE_URL" in text         # how to inspect the restored copy
    code, text = run_cli("restore", str(archive), "--to", str(tmp_path / "chosen"), env=env_for(live))
    assert code == 0 and (tmp_path / "chosen" / "axomkart.db").exists()
    assert run_cli("restore", str(key_only_archive(tmp_path)), "--to", str(tmp_path / "k"))[0] == 1


def test_cli_replace_live_explains_stopping_the_api_before_it_asks_and_then_replaces(tmp_path):
    live, src, dest, archive = setup_replace(tmp_path)
    code, text = run_cli("restore", str(archive), "--replace-live", "--dest", str(dest), env=env_for(live), answers=[br.REQUIRED_CONFIRMATION])
    assert code == 0 and rows(live.db, "SELECT COUNT(*) FROM customers") == [(5,)]
    lines = text.splitlines()
    prompt = next(i for i, line in enumerate(lines) if br.REQUIRED_CONFIRMATION in line)
    warning = next(i for i, line in enumerate(lines) if "stop the api" in line.lower())
    assert warning < prompt
    assert "reload" in text.lower()                                       # both uvicorn processes must be stopped
    assert str(prerestore_archives(dest)[0]) in text and "no sign" in text.lower() and "not proof" in text.lower()


@pytest.mark.parametrize("answers", [["nope"], []])
def test_cli_replace_live_with_a_wrong_answer_or_no_terminal_changes_nothing(tmp_path, answers):
    live, src, dest, archive = setup_replace(tmp_path)
    before = snapshot_dir(*live_dirs(live))
    code, text = run_cli("restore", str(archive), "--replace-live", "--dest", str(dest), env=env_for(live), answers=answers)
    assert code == 1 and snapshot_dir(*live_dirs(live)) == before and prerestore_archives(dest) == []


def test_cli_passes_the_api_port_and_maps_special_exit_codes(tmp_path, monkeypatch):
    live, src, dest, archive = setup_replace(tmp_path)
    seen = {}

    def fake(archive_path, **kwargs):
        seen.update(kwargs)
        raise br.C8Error("rollback_failed", "recovery steps: ...", exit_code=4)
    monkeypatch.setattr(br, "restore_live", fake)
    code, text = run_cli("restore", str(archive), "--replace-live", "--dest", str(dest), env=env_for(live), answers=[br.REQUIRED_CONFIRMATION])
    assert code == 4 and seen["api_port"] == 8000 and "recovery steps" in text
    run_cli("restore", str(archive), "--replace-live", "--dest", str(dest), "--api-port", "8123", env=env_for(live), answers=[br.REQUIRED_CONFIRMATION])
    assert seen["api_port"] == 8123

    def warn(archive_path, **kwargs):
        return br.LiveRestoreResult(db_path=live.db, key_path=live.key, prerestore_path=None, auth_state="ready",
                                    warnings=["old key kept at /somewhere/auth.key.replaced-x"], quarantine=[], notices=[])
    monkeypatch.setattr(br, "restore_live", warn)
    code, text = run_cli("restore", str(archive), "--replace-live", "--dest", str(dest), env=env_for(live), answers=[br.REQUIRED_CONFIRMATION])
    assert code == 5 and "/somewhere/auth.key.replaced-x" in text


def test_resolving_the_live_paths_the_way_the_application_does(tmp_path):
    db, key = cli.resolve_live_paths({}, cwd=tmp_path)
    assert db == tmp_path / "backend" / "data" / "axomkart.db" and key == auth.DEFAULT_KEY_FILE
    db, key = cli.resolve_live_paths({"DATABASE_URL": "sqlite:///./other/x.db", auth.KEY_ENV: str(tmp_path / "k")}, cwd=tmp_path)
    assert db == tmp_path / "other" / "x.db" and key == tmp_path / "k"
    if sys.platform != "win32":
        assert cli.resolve_live_paths({"DATABASE_URL": "sqlite:////var/axom/x.db"}, cwd=tmp_path)[0] == Path("/var/axom/x.db")
    for bad in ("sqlite://", "sqlite:///:memory:", "postgresql://u@h/db", "mysql:///x", ""):
        with pytest.raises(br.C8Error):
            cli.resolve_live_paths({"DATABASE_URL": bad}, cwd=tmp_path)


@WINDOWS_ONLY
def test_windows_style_database_url_is_understood(tmp_path):
    db, _ = cli.resolve_live_paths({"DATABASE_URL": "sqlite:///C:/axom/data/x.db"}, cwd=tmp_path)
    assert str(db).lower().startswith("c:")


# ---- secrecy ----
def secret_values(*lives):
    values = {"pbkdf2_sha256", OWNER_PIN, CASHIER_PIN, "0" * 64}
    for item in lives:
        values.add(item.key_hex)
        values.add(auth.key_check_value(bytes.fromhex(item.key_hex)))
        values |= {h for (h,) in rows(item.db, "SELECT pin_hash FROM users WHERE pin_hash IS NOT NULL")} if item.db.exists() else set()
    return values


def assert_clean(blob: str, values):
    for value in values:
        assert value not in blob, "a secret value appeared in the output"


def test_no_secret_appears_in_command_output_logs_or_manifests(tmp_path, caplog, capsys):
    import logging

    caplog.set_level(logging.DEBUG)
    live, src, dest, archive = setup_replace(tmp_path)
    values = secret_values(live, src)
    env = env_for(live)
    blob = []
    for argv, answers in ((["backup", "--dest", str(dest)], ()), (["verify", str(archive)], ()), (["restore", str(archive), "--to", str(tmp_path / "r")], ()),
                          (["restore", str(archive), "--replace-live", "--dest", str(dest)], ["wrong"]),
                          (["restore", str(archive), "--replace-live", "--dest", str(dest)], [br.REQUIRED_CONFIRMATION])):
        blob.append(run_cli(*argv, env=env, answers=answers)[1])
    for a in list(dest.glob("*.zip")):
        blob.append(json.dumps(read_manifest(a)))
    out = capsys.readouterr()
    assert_clean("\n".join(blob) + caplog.text + out.out + out.err, values)


def test_no_secret_appears_in_refusal_messages(tmp_path, caplog, capsys):
    live, src, dest, archive = setup_replace(tmp_path)
    values = secret_values(live, src)
    blob = []
    work = tmp_path / "w"
    work.mkdir()
    mismatch = _prerestore(work, "key_mismatch")
    for path in [mismatch, key_only_archive(tmp_path), tmp_path / "missing.zip"] + [BAD_ARCHIVES[c][0](work) for c in ("database_pages_corrupt", "claims_ready_but_key_differs", "key_hash_differs")]:
        blob.append(run_cli("verify", str(path), env=env_for(live))[1])
        blob.append(run_cli("restore", str(path), "--to", str(tmp_path / "never"), env=env_for(live))[1])
    blob.append(run_cli("backup", "--dest", "relative", env=env_for(live))[1])
    out = capsys.readouterr()
    assert_clean("\n".join(blob) + caplog.text + out.out + out.err, values)


def test_no_secret_appears_in_swap_or_rollback_failure_messages(tmp_path, monkeypatch):
    live, src, dest, archive = setup_replace(tmp_path, split=True)
    values = secret_values(live, src)
    fail_moves(monkeypatch, lambda i, s, d: i == 2)
    with pytest.raises(br.C8Error) as swap:
        do_restore(live, dest, archive)
    assert_clean(str(swap.value), values)
    live2, src2, dest2, archive2 = setup_replace(tmp_path / "second", split=True)
    values |= secret_values(live2, src2)
    fail_moves(monkeypatch, lambda i, s, d: i >= 3)
    with pytest.raises(br.C8Error) as rollback:
        do_restore(live2, dest2, archive2)
    assert_clean(str(rollback.value), values)


def test_the_manifest_holds_no_secrets_and_only_the_documented_fields(tmp_path, dest, live):
    manifest = read_manifest(backup_of(live, dest))
    assert set(manifest) == {"format", "format_version", "kind", "created_utc", "schema_sha256", "alembic_revision", "auth_state", "members"}
    assert_clean(json.dumps(manifest), secret_values(live))


# =====================================================================
# I. leftovers of a failed replacement must never be staged by `git add -A`
# =====================================================================
LEFTOVER_PATTERNS = ["*.replaced-*", "*.stray-*", ".axomkart-restore-*", ".axomkart-probe-*", ".axomkart-tmp-*", "*.partial"]


def _leftover_scenario(name, tmp_path, monkeypatch):
    """Run one failure inside a throw-away repo layout (live files in <repo>/backend/data) and return the repo folder."""
    repo = tmp_path / "repo"
    live = make_live(repo / "backend" / "data")
    src = make_live(tmp_path / "source", customers=5)
    dest = tmp_path / "backups"
    dest.mkdir()
    archive = br.create_backup(src.db, src.key, dest).path
    if name == "rollback_failed":
        fail_moves(monkeypatch, lambda i, s, d: i >= 3)
        with pytest.raises(br.C8Error):
            do_restore(live, dest, archive)
    elif name == "stray":
        _drop_after(monkeypatch, 1, Path(str(live.db) + "-wal"), foreign_wal(tmp_path))
        with pytest.raises(br.C8Error):
            do_restore(live, dest, archive)
    else:                                                                  # quarantine kept because cleanup could not delete it
        real = br._delete
        monkeypatch.setattr(br, "_delete", lambda path: (_ for _ in ()).throw(PermissionError("in use")) if ".replaced-" in Path(path).name else real(path))
        do_restore(live, dest, archive)
    return repo


@pytest.mark.parametrize("scenario", ["rollback_failed", "stray", "quarantine_kept"])
def test_the_gitignore_patterns_cover_the_files_a_failed_replacement_really_leaves(tmp_path, monkeypatch, scenario):
    repo = _leftover_scenario(scenario, tmp_path, monkeypatch)
    import fnmatch
    patterns = [line.strip() for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]
    leftovers = [p for p in repo.rglob("*") if any(fnmatch.fnmatch(p.name, pat) for pat in LEFTOVER_PATTERNS)]
    assert leftovers, "the scenario was expected to leave recovery files behind"
    for path in leftovers:                                                 # every real leftover name is covered by a pattern of the real .gitignore
        wanted = path.name + "/" if path.is_dir() else path.name
        assert any(fnmatch.fnmatch(wanted, pat.replace("**/", "")) for pat in patterns), path.name


@pytest.mark.skipif(__import__("shutil").which("git") is None, reason="git is not installed")
@pytest.mark.parametrize("scenario", ["rollback_failed", "stray", "quarantine_kept"])
def test_git_add_all_stages_none_of_the_leftover_files(tmp_path, monkeypatch, scenario):
    import subprocess

    repo = _leftover_scenario(scenario, tmp_path, monkeypatch)
    (repo / ".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
    (repo / "README.txt").write_text("project file")
    def git(*args):
        return subprocess.run(["git", *args], cwd=repo, text=True, capture_output=True, check=True).stdout
    git("init", "-q")
    git("add", "-A")
    staged = git("ls-files").split()
    assert sorted(staged) == [".gitignore", "README.txt"], staged           # no database, key, sidecar, staging or recovery file


def test_the_leftover_patterns_are_written_in_the_gitignore():
    text = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for needle in ("**/*.replaced-*", "**/*.stray-*", "**/.axomkart-restore-*/"):
        assert needle in text


# =====================================================================
# J. option B: the pre-restore archive must pass the tool's own verification BEFORE anything is swapped
# =====================================================================
def _live_sql(live, sql):
    con = sqlite3.connect(live.db)
    con.executescript(sql)
    con.commit()
    con.close()


UNRECOVERABLE_LIVE = {
    "extra_table": ("CREATE TABLE extra_table (x);", "schema_mismatch"),
    "other_alembic_revision": ("UPDATE alembic_version SET version_num = '9999_other';", "alembic_mismatch"),
    "no_alembic_table": ("DROP TABLE alembic_version;", "alembic_mismatch"),
    "foreign_key_violation": ("INSERT INTO item_barcodes(barcode, item_id) VALUES ('X', 999);", "foreign_key_failed"),
}


def _assert_refused_before_the_swap(live, src, dest, archive, monkeypatch, reason, *, expect_archive=True):
    before = snapshot_dir(*live_dirs(live))
    moves = fail_moves(monkeypatch, lambda *a: False)                                          # records every rename attempt
    monkeypatch.setattr(br, "_recover_live_db", lambda *a, **k: pytest.fail("live sidecar recovery must not run"))
    with pytest.raises(br.C8Error) as exc:
        do_restore(live, dest, archive)
    error = exc.value
    assert error.code == "prerestore_not_recoverable" and error.exit_code == 1 and reason in str(error)
    pre = prerestore_archives(dest) or sorted(dest.glob("axomkart-prerestore-*"))
    assert len(pre) == 1 and str(pre[0]) in str(error)                                         # kept, and named in the message
    assert moves == [] and snapshot_dir(*live_dirs(live)) == before                            # no rename happened; live files byte-identical
    no_stray(*live_dirs(live))
    assert_clean(str(error), secret_values(live, src))
    return pre[0]


@pytest.mark.parametrize("case", sorted(UNRECOVERABLE_LIVE))
def test_live_replacement_is_refused_when_the_pre_restore_archive_cannot_pass_verification(tmp_path, monkeypatch, case):
    live, src, dest, archive = setup_replace(tmp_path)
    sql, reason = UNRECOVERABLE_LIVE[case]
    _live_sql(live, sql)
    pre = _assert_refused_before_the_swap(live, src, dest, archive, monkeypatch, reason)
    with pytest.raises(br.C8Error) as verify:                                                  # the reproduction: verify itself rejects it
        br.verify_archive(pre)
    assert verify.value.code == reason


@pytest.mark.parametrize("case,reason", [("database_hash_differs", "checksum_mismatch"), ("ready_without_key", "member_set_mismatch")])
def test_a_pre_restore_archive_with_a_checksum_or_member_set_error_stops_the_replacement(tmp_path, monkeypatch, case, reason):
    live, src, dest, archive = setup_replace(tmp_path)
    work = tmp_path / "w"
    work.mkdir()
    bad = BAD_ARCHIVES[case][0](work).replace(dest / "axomkart-prerestore-bad.zip")
    monkeypatch.setattr(br, "_make_prerestore", lambda *a, **k: (bad, None))
    _assert_refused_before_the_swap(live, src, dest, archive, monkeypatch, reason)


@pytest.mark.parametrize("live_state,reason,key_only", [("key_missing", "pair_key_missing", False), ("key_malformed", "pair_key_missing", False),
                                                        ("key_mismatch", "pair_key_mismatch", False), ("database_missing", "no_database_in_archive", True)])
def test_integrity_verified_broken_pair_pre_restore_archives_do_not_block_the_replacement(tmp_path, live_state, reason, key_only):
    live, src, dest, archive = setup_replace(tmp_path, live_state=live_state)
    result = do_restore(live, dest, archive)
    verified = br.verify_archive(result.prerestore_path)                                       # verifies (no error) but is not restorable by design
    assert (verified.restorable, verified.reason, verified.key_only) == (False, reason, key_only)
    assert br.pair_state(live.db, live.key.read_bytes()) == "ready" and rows(live.db, "SELECT COUNT(*) FROM customers") == [(5,)]


def test_a_healthy_live_pair_still_gets_a_restorable_pre_restore_archive(tmp_path):
    live, src, dest, archive = setup_replace(tmp_path)
    result = do_restore(live, dest, archive)
    assert br.verify_archive(result.prerestore_path).restorable


def test_cli_reports_the_refusal_names_the_archive_and_tells_the_operator_what_to_do(tmp_path):
    live, src, dest, archive = setup_replace(tmp_path)
    _live_sql(live, "CREATE TABLE extra_table (x);")
    before = snapshot_dir(*live_dirs(live))
    code, text = run_cli("restore", str(archive), "--replace-live", "--dest", str(dest), env=env_for(live), answers=[br.REQUIRED_CONFIRMATION])
    assert code == 1 and "prerestore_not_recoverable" in text and "by hand" in text.lower()
    assert str(sorted(dest.glob("axomkart-prerestore-*"))[0]) in text and "schema_mismatch" in text
    assert snapshot_dir(*live_dirs(live)) == before

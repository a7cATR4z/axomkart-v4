"""C8: backup and restore of the SQLite database together with its authentication key (local, offline, standard library only).

Why these two files travel together: M3 stores PIN hashes in the database and the matching pepper in a key file outside it. A restored
database whose key is missing or different cannot sign anybody in. This module therefore only ever produces, and only ever restores,
archives whose database and key match (or whose database has no PIN yet).

Archive (a .zip, built and read only by this module): manifest.json plus axomkart.db, plus auth.key when the database has PINs.
  kind "backup"      ready (database + key) or not_configured (database only)
  kind "prerestore"  whatever existed live just before a live replacement: database and/or key, in any auth state, so that the old state
                     can always be recovered. A key-only archive (auth_state "database_missing") cannot be restored by this tool.
The manifest hashes detect ACCIDENTAL corruption only. Anyone who can edit the zip can recompute them, so they are not protection against
deliberate changes: protect the destination folder instead. Nothing here encrypts anything.

SQLite sidecars (-wal, -shm, -journal): a stale -wal beside a database is silently replayed into it, so
  * an archive never contains one and a staged database with one beside it is rejected BEFORE SQLite opens it,
  * staged and restored databases are opened read-only and immutable for every check (immutable never creates a sidecar),
  * the live replacement moves the old sidecars away with the old database and asserts none is left at the live path.

Nothing in this module prints, logs or returns a key, a PIN or a hash of either. Messages carry file paths and reason codes only.
"""
import contextlib
import dataclasses
import functools
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import tempfile
import time
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCHEMA_FILE = PROJECT_ROOT / "schema.sql"
EXPECTED_ALEMBIC_REVISION = "0007_gst_seller_snapshot_category"      # tests compare this with Alembic's head, so it cannot drift silently
# Every revision this code can read, with the frozen schema file that describes it. An older one is upgraded on the staged copy
# during a restore; an unknown (or newer) one is refused. Restore never downgrades.
REVISION_SCHEMAS = {
    "0001_schema_baseline": PROJECT_ROOT / "schema_0001_frozen.sql",
    "0002_gst_supply": PROJECT_ROOT / "schema_0002_frozen.sql",
    "0003_gst_filing_controls": PROJECT_ROOT / "schema_0003_frozen.sql",
    "0004_gst_draft_corrections": PROJECT_ROOT / "schema_0004_frozen.sql",
    "0005_gst_draft_bill_corrections": PROJECT_ROOT / "schema_0005_frozen.sql",
    "0006_sales_return_credit": PROJECT_ROOT / "schema_0006_frozen.sql",
    EXPECTED_ALEMBIC_REVISION: SCHEMA_FILE,
}

FORMAT, FORMAT_VERSION = "axomkart-backup", 1
MANIFEST, DB_MEMBER, KEY_MEMBER = "manifest.json", "axomkart.db", "auth.key"
ALLOWED_MEMBERS = (MANIFEST, DB_MEMBER, KEY_MEMBER)
KINDS = ("backup", "prerestore")
BACKUP_STATES = ("ready", "not_configured")
PRERESTORE_STATES = ("ready", "not_configured", "key_missing", "key_mismatch", "database_missing")
MANIFEST_KEYS = {"format", "format_version", "kind", "created_utc", "schema_sha256", "alembic_revision", "auth_state", "members"}
MAX_MANIFEST_BYTES = 64 * 1024
MAX_KEY_BYTES = 4096
MAX_DB_BYTES = 4 * 1024 ** 3
CHUNK = 1024 * 1024
SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
REQUIRED_CONFIRMATION = "I HAVE STOPPED THE API AND WANT TO REPLACE THE LIVE DATABASE"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COUNT_TABLES = ("customers", "users", "items", "bills", "journal_entries")


class C8Error(Exception):
    """A refusal or failure. `code` is a stable reason; `exit_code`: 1 = refused/failed with live files intact, 4 = rollback failed."""

    def __init__(self, code: str, message: str, exit_code: int = 1):
        super().__init__(message)
        self.code, self.exit_code = code, exit_code


@dataclasses.dataclass
class BackupResult:
    path: Path
    auth_state: str
    members: list


@dataclasses.dataclass
class VerifyResult:
    kind: str
    auth_state: str
    restorable: bool
    reason: str | None
    members: list
    counts: dict
    key_only: bool
    key_format_valid: bool | None
    created_utc: str
    alembic_revision: str | None = None
    last_invoice_no: str | None = None


@dataclasses.dataclass
class RestoreResult:
    folder: Path
    auth_state: str
    files: list


@dataclasses.dataclass
class LiveRestoreResult:
    db_path: Path
    key_path: Path
    prerestore_path: Path | None
    auth_state: str
    warnings: list
    quarantine: list
    notices: list


@dataclasses.dataclass
class ArchiveInfo:
    manifest: dict
    names: list
    sizes: dict


@dataclasses.dataclass
class Staged:
    db: Path | None
    key: Path | None
    db_dir: Path
    key_dir: Path
    manifest: dict
    state: str | None = None
    counts: dict = dataclasses.field(default_factory=dict)
    key_sha256: str | None = None
    final_sha256: str | None = None
    key_format_valid: bool | None = None
    revision: str | None = None
    last_invoice_no: str | None = None


# =====================================================================
# small helpers
# =====================================================================
def schema_sha256(revision: str = EXPECTED_ALEMBIC_REVISION) -> str:
    return hashlib.sha256(REVISION_SCHEMAS.get(revision, SCHEMA_FILE).read_bytes()).hexdigest()


def _revision_of(con: sqlite3.Connection) -> str | None:
    """The single Alembic revision of a database if it is one this code knows, else None."""
    try:
        rows = con.execute("SELECT version_num FROM alembic_version").fetchall()
    except sqlite3.Error:
        return None
    return rows[0][0] if len(rows) == 1 and rows[0][0] in REVISION_SCHEMAS else None


def _sha256_file(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _norm(path) -> str:
    return os.path.normcase(os.path.realpath(path))


def _is_within(child, parent) -> bool:
    c, p = _norm(child), _norm(parent)
    return c == p or c.startswith(p.rstrip(os.sep) + os.sep)


def _sidecars(db_path) -> list:
    return [Path(str(db_path) + suffix) for suffix in SIDECAR_SUFFIXES]


def _uri(path, query: str) -> str:
    return Path(path).resolve().as_uri() + "?" + query


def _open_immutable(path) -> sqlite3.Connection:
    """Read-only and immutable: SQLite ignores any -wal and creates none. Used for every check of a file that is not live."""
    return sqlite3.connect(_uri(path, "mode=ro&immutable=1"), uri=True)


@contextlib.contextmanager
def _no_litter(db_path):
    """Read-only probes of a WAL database can leave empty -wal/-shm files behind. If none existed before and only empty ones exist
    afterwards, they are ours: remove them so a refused or finished operation leaves the live folder as it was."""
    db_path = Path(db_path)
    existed = any(p.exists() for p in _sidecars(db_path))
    try:
        yield
    finally:
        if not existed:
            wal, shm = Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")
            with contextlib.suppress(OSError):
                if not wal.exists() or wal.stat().st_size == 0:
                    wal.unlink(missing_ok=True)
                    shm.unlink(missing_ok=True)


def _read_key_bytes(path) -> bytes:
    return Path(path).read_bytes()


def _move(src, dst) -> None:
    """The one place files are renamed during a restore (tests inject failures here). Never overwrites."""
    if os.path.lexists(dst):
        raise FileExistsError(f"{dst} already exists")
    os.rename(src, dst)


def _delete(path) -> None:
    os.unlink(path)


def _rmtree(path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def _chmod_private(path) -> None:
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


# =====================================================================
# key and pair state (mirrors app.services.auth without changing it)
# =====================================================================
def parse_key(raw: bytes | None) -> bytes | None:
    """Same rule as auth.load_pepper(): ASCII hex, whitespace around it ignored, exactly 32 bytes. Anything else is no key."""
    if raw is None:
        return None
    try:
        key = bytes.fromhex(raw.decode("ascii").strip())
    except ValueError:                      # includes UnicodeDecodeError
        return None
    return key if len(key) == 32 else None


def _pair_state_con(con: sqlite3.Connection, key_raw: bytes | None) -> str:
    from app.services import auth

    if con.execute("SELECT 1 FROM users WHERE pin_hash IS NOT NULL LIMIT 1").fetchone() is None:
        return "not_configured"
    pepper = parse_key(key_raw)
    if pepper is None:
        return "key_missing"
    row = con.execute("SELECT value FROM settings WHERE key = 'auth:key_check'").fetchone()
    if row is None or not hmac.compare_digest(str(row[0]), auth.key_check_value(pepper)):
        return "key_mismatch"
    return "ready"


def pair_state(db_path, key_raw: bytes | None) -> str:
    """not_configured | ready | key_missing | key_mismatch for a database file with no sidecar beside it (a sidecar is refused)."""
    _assert_no_sidecars(db_path)
    con = _open_immutable(db_path)
    try:
        return _pair_state_con(con, key_raw)
    except sqlite3.Error as exc:
        raise C8Error("integrity_failed", f"{db_path} could not be read as an AxomKart database ({type(exc).__name__}).") from exc
    finally:
        con.close()


def _assert_no_sidecars(db_path) -> None:
    for sidecar in _sidecars(db_path):
        if sidecar.exists():
            raise C8Error("sidecar_present", f"{sidecar} exists beside the database. A leftover sidecar could be applied to the wrong database, so nothing continues.")


# =====================================================================
# schema reference
# =====================================================================
def _schema_objects(con: sqlite3.Connection) -> list:
    return con.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' AND name != 'alembic_version' ORDER BY type, name"
    ).fetchall()


@functools.lru_cache(maxsize=None)
def _reference_objects(revision: str = EXPECTED_ALEMBIC_REVISION) -> list:
    con = sqlite3.connect(":memory:")
    try:
        con.executescript(REVISION_SCHEMAS[revision].read_text(encoding="utf-8"))
        return _schema_objects(con)
    finally:
        con.close()


def _check_database(con: sqlite3.Connection, key_raw: bytes | None) -> tuple[str, dict]:
    """Integrity, foreign keys, frozen schema, Alembic revision, then the pair state. Returns (state, non-secret row counts)."""
    try:
        if con.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise C8Error("integrity_failed", "The database failed SQLite's integrity check.")
        if con.execute("PRAGMA foreign_key_check").fetchall():
            raise C8Error("foreign_key_failed", "The database has rows that break a foreign key.")
        objects = _schema_objects(con)
    except sqlite3.Error as exc:
        raise C8Error("integrity_failed", f"The database could not be read ({type(exc).__name__}).") from exc
    revision = _revision_of(con)
    if objects != _reference_objects(revision or EXPECTED_ALEMBIC_REVISION):
        raise C8Error("schema_mismatch", "The database schema is not the frozen schema this version of AxomKart uses.")
    if revision is None:
        raise C8Error("alembic_mismatch", f"The database is not at schema revision {EXPECTED_ALEMBIC_REVISION}.")
    try:
        counts = {table: con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in COUNT_TABLES}
        state = _pair_state_con(con, key_raw)
    except sqlite3.Error as exc:
        raise C8Error("integrity_failed", f"The database could not be read ({type(exc).__name__}).") from exc
    return state, counts


# =====================================================================
# destination rules
# =====================================================================
def check_dest(dest, *, db_path=None, key_path=None) -> Path:
    """Explicit, absolute, outside the project tree and outside the folders that hold the live database and key. Creates nothing."""
    folder = Path(dest)
    if not folder.is_absolute():
        raise C8Error("dest_not_absolute", "The destination must be a full (absolute) path, for example D:\\AxomKartBackups.")
    if _is_within(folder, PROJECT_ROOT):
        raise C8Error("dest_inside_project", "The destination is inside the project folder. Backups hold customer data and the key: use a folder outside the project.")
    for live in (db_path, key_path):
        if live is not None and _is_within(folder, Path(live).parent):
            raise C8Error("dest_inside_live_data", "The destination is inside the folder that holds the live database or key. Use a different drive or folder.")
    return Path(os.path.realpath(folder))


def _ensure_folder(folder: Path) -> None:
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise C8Error("dest_not_a_folder", f"{folder} is not a usable folder ({type(exc).__name__}).") from exc
    if not folder.is_dir():
        raise C8Error("dest_not_a_folder", f"{folder} is not a folder.")


# =====================================================================
# reading archives
# =====================================================================
def _required_members(kind: str, state: str) -> tuple[set, set]:
    """(required, optional) member names besides manifest.json."""
    if kind == "backup":
        return ({DB_MEMBER, KEY_MEMBER} if state == "ready" else {DB_MEMBER}), set()
    if state in ("ready", "key_mismatch"):
        return {DB_MEMBER, KEY_MEMBER}, set()
    if state in ("not_configured", "key_missing"):
        return {DB_MEMBER}, {KEY_MEMBER}
    return {KEY_MEMBER}, set()                                     # database_missing: a key and nothing else


def _validate_manifest(raw: bytes, *, strict_schema: bool) -> dict:
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise C8Error("bad_manifest", "manifest.json is not valid JSON.") from exc
    if not isinstance(manifest, dict) or set(manifest) != MANIFEST_KEYS:
        raise C8Error("bad_manifest", "manifest.json does not have the expected fields.")
    version = manifest["format_version"]
    if manifest["format"] != FORMAT or isinstance(version, bool) or version != FORMAT_VERSION:
        raise C8Error("bad_manifest", "This is not an AxomKart backup archive of a version this tool understands.")
    kind, state = manifest["kind"], manifest["auth_state"]
    if kind not in KINDS or state not in (BACKUP_STATES if kind == "backup" else PRERESTORE_STATES):
        raise C8Error("bad_manifest", "manifest.json has an unknown kind or authentication state.")
    if not isinstance(manifest["created_utc"], str) or not isinstance(manifest["schema_sha256"], str):
        raise C8Error("bad_manifest", "manifest.json has malformed fields.")
    members = manifest["members"]
    if not isinstance(members, dict) or not set(members) <= {DB_MEMBER, KEY_MEMBER}:
        raise C8Error("bad_manifest", "manifest.json lists members this tool does not use.")
    for entry in members.values():
        if (not isinstance(entry, dict) or set(entry) != {"size", "sha256"} or isinstance(entry["size"], bool) or not isinstance(entry["size"], int)
                or entry["size"] < 0 or not isinstance(entry["sha256"], str) or not SHA256_RE.match(entry["sha256"])):
            raise C8Error("bad_manifest", "manifest.json has a malformed member entry.")
    if strict_schema:
        revision = manifest["alembic_revision"]
        known = isinstance(revision, str) and revision in REVISION_SCHEMAS
        if manifest["schema_sha256"] != schema_sha256(revision if known else EXPECTED_ALEMBIC_REVISION):
            raise C8Error("schema_mismatch", "The archive was made for a different schema than this version of AxomKart uses.")
        if not known:
            raise C8Error("alembic_mismatch", "The archive is at a schema revision this version of AxomKart does not know "
                                             "(it may have been made by a newer version).")
    return manifest


def _read_archive(path, *, strict_schema: bool = True) -> ArchiveInfo:
    """Container and manifest rules only. No SQLite call, and nothing is written."""
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise C8Error("not_a_zip", f"{path} is not a readable archive.") from exc
    except OSError as exc:
        raise C8Error("archive_unreadable", f"{path} could not be opened ({type(exc).__name__}).") from exc
    with zf:
        infos = zf.infolist()
        names = [info.filename for info in infos]
        for info in infos:
            if info.filename not in ALLOWED_MEMBERS:
                raise C8Error("unexpected_member", "The archive contains an entry this tool does not accept.")
        if any(count > 1 for count in Counter(names).values()):
            raise C8Error("duplicate_member", "The archive lists the same member name twice.")
        caps = {MANIFEST: MAX_MANIFEST_BYTES, KEY_MEMBER: MAX_KEY_BYTES, DB_MEMBER: MAX_DB_BYTES}
        for info in infos:
            if info.flag_bits & 0x1 or info.is_dir() or (info.external_attr >> 16) & 0o170000 == 0o120000 \
                    or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise C8Error("unsafe_member", "The archive contains an encrypted, link or unsupported entry.")
            if info.file_size > caps[info.filename]:
                raise C8Error("member_too_large", f"The archive member {info.filename} is larger than this tool accepts.")
        if MANIFEST not in names:
            raise C8Error("bad_manifest", "The archive has no manifest.json.")
        try:
            raw = zf.read(MANIFEST)
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            raise C8Error("checksum_mismatch", "manifest.json is damaged.") from exc
        sizes = {info.filename: info.file_size for info in infos}
    manifest = _validate_manifest(raw, strict_schema=strict_schema)
    zip_members = set(names) - {MANIFEST}
    required, optional = _required_members(manifest["kind"], manifest["auth_state"])
    if zip_members != set(manifest["members"]) or not required <= zip_members <= required | optional:
        raise C8Error("member_set_mismatch", "The archive's members do not match what its manifest and authentication state require.")
    return ArchiveInfo(manifest=manifest, names=names, sizes=sizes)


def _extract_members(archive, info: ArchiveInfo, db_dir: Path, key_dir: Path) -> Staged:
    """Write each member's bytes to a fixed name in the staging folder (never extractall), checking size and SHA-256 as they stream."""
    staged = Staged(db=None, key=None, db_dir=Path(db_dir), key_dir=Path(key_dir), manifest=info.manifest)
    try:
        with zipfile.ZipFile(archive) as zf:
            for name, entry in info.manifest["members"].items():
                target = (staged.db_dir if name == DB_MEMBER else staged.key_dir) / name
                digest, total = hashlib.sha256(), 0
                try:
                    with zf.open(name) as source, open(target, "xb") as sink:
                        for chunk in iter(lambda: source.read(CHUNK), b""):
                            total += len(chunk)
                            if total > info.sizes[name]:
                                raise C8Error("checksum_mismatch", f"{name} is larger than the archive says.")
                            digest.update(chunk)
                            sink.write(chunk)
                except (zipfile.BadZipFile, RuntimeError, EOFError) as exc:
                    raise C8Error("checksum_mismatch", f"{name} is damaged inside the archive.") from exc
                if total != entry["size"] or digest.hexdigest() != entry["sha256"]:
                    raise C8Error("checksum_mismatch", f"{name} does not match the checksum recorded in the manifest (corruption check).")
                if name == DB_MEMBER:
                    staged.db = target
                else:
                    staged.key, staged.key_sha256 = target, entry["sha256"]
                    _chmod_private(target)
    except OSError as exc:
        raise C8Error("staging_failed", f"Could not write the staging files ({type(exc).__name__}).") from exc
    return staged


def _sidecar_gate(staged: Staged) -> None:
    """Pure file-system check of the staging folder. Runs before SQLite ever opens the staged database, and again afterwards."""
    expected = {staged.db.name} | ({staged.key.name} if staged.key is not None and staged.key.parent == staged.db_dir else set())
    for entry in sorted(staged.db_dir.iterdir()):
        if entry.name in expected:
            continue
        if entry.name.startswith(staged.db.name + "-"):
            raise C8Error("sidecar_present", f"{entry.name} was found beside the staged database. It is not part of any archive and is never applied.")
        raise C8Error("unexpected_staging_file", f"Unexpected file {entry.name} in the staging folder.")


def _header_gate(staged: Staged) -> None:
    with open(staged.db, "rb") as handle:
        header = handle.read(100)
    if len(header) < 100 or not header.startswith(b"SQLite format 3\x00"):
        raise C8Error("integrity_failed", "The database member is not an SQLite database.")
    if header[18] == 2 or header[19] == 2:
        raise C8Error("wal_header", "The database member is flagged for write-ahead logging; archives made by this tool never are.")
    if header[18] != 1 or header[19] != 1:
        raise C8Error("integrity_failed", "The database member has an unexpected header.")


def _open_checks(staged: Staged) -> None:
    key_raw = staged.key.read_bytes() if staged.key is not None else None
    con = _open_immutable(staged.db)
    try:
        staged.state, staged.counts = _check_database(con, key_raw)
        staged.revision = _revision_of(con)
        staged.last_invoice_no = _last_invoice_no(con)
    finally:
        con.close()
    if staged.revision != staged.manifest["alembic_revision"]:
        raise C8Error("alembic_mismatch", "The database inside the archive is not at the revision its manifest states.")
    if staged.state != staged.manifest["auth_state"]:
        raise C8Error("state_mismatch", f"The manifest says the pair is {staged.manifest['auth_state']} but the database and key are {staged.state}.")


def _last_invoice_no(con: sqlite3.Connection) -> str | None:
    """Shown before trading resumes: an older backup can re-issue numbers that were already printed (design 7.2)."""
    row = con.execute("SELECT invoice_no FROM bills ORDER BY id DESC LIMIT 1").fetchone()
    return None if row is None else str(row[0])


def _upgrade_staged(staged: Staged) -> None:
    """Bring an older archive's STAGED database to the current revision in one transaction, then check it again in full.
    The live files are not involved: any failure here leaves them exactly as they were."""
    from app.services import schema_upgrade

    con = sqlite3.connect(staged.db, isolation_level=None)
    try:
        con.execute("BEGIN IMMEDIATE")
        schema_upgrade.upgrade_to_head(con, staged.revision)
        con.execute("UPDATE alembic_version SET version_num = ?", (EXPECTED_ALEMBIC_REVISION,))
        con.execute("COMMIT")
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise C8Error("upgrade_failed", f"The archive's database could not be upgraded to {EXPECTED_ALEMBIC_REVISION} "
                                        f"({type(exc).__name__}: {exc}). Nothing was restored.") from exc
    finally:
        con.close()
    _sidecar_gate(staged)
    key_raw = staged.key.read_bytes() if staged.key is not None else None
    con = _open_immutable(staged.db)
    try:
        _check_database(con, key_raw)
        if _revision_of(con) != EXPECTED_ALEMBIC_REVISION:
            raise C8Error("upgrade_failed", "The upgraded database is not at the current revision. Nothing was restored.")
    finally:
        con.close()


def _clear_sessions(staged: Staged) -> None:
    """A restored database must not bring back login sessions that may have been ended since the backup (settings rows only)."""
    con = sqlite3.connect(staged.db)
    try:
        con.execute("DELETE FROM settings WHERE key LIKE 'auth:session:%'")
        con.commit()
    except sqlite3.Error as exc:
        raise C8Error("integrity_failed", f"The staged database could not be prepared ({type(exc).__name__}).") from exc
    finally:
        con.close()


def _prepare(archive, db_dir, key_dir, *, clear_sessions: bool) -> tuple[Staged, VerifyResult]:
    """Container checks -> staged files (hash-checked) -> sidecar gate -> header gate -> immutable SQLite checks -> sidecar recheck."""
    info = _read_archive(archive)
    staged = _extract_members(archive, info, db_dir, key_dir)
    manifest = info.manifest
    members = sorted(manifest["members"])
    if staged.db is None:                                          # key-only archive: corruption check only, SQLite is never involved
        staged.key_format_valid = parse_key(staged.key.read_bytes()) is not None
        return staged, VerifyResult(manifest["kind"], manifest["auth_state"], False, "no_database_in_archive", members, {}, True,
                                    staged.key_format_valid, manifest["created_utc"])
    _sidecar_gate(staged)
    _header_gate(staged)
    _open_checks(staged)
    _sidecar_gate(staged)
    if staged.revision != EXPECTED_ALEMBIC_REVISION:          # also run by verify: it checks everything a restore would do
        _upgrade_staged(staged)
        _sidecar_gate(staged)
    if clear_sessions:
        _clear_sessions(staged)
        _sidecar_gate(staged)
    staged.final_sha256 = _sha256_file(staged.db)
    reason = {"ready": None, "not_configured": None, "key_missing": "pair_key_missing", "key_mismatch": "pair_key_mismatch"}[staged.state]
    return staged, VerifyResult(manifest["kind"], staged.state, reason is None, reason, members, staged.counts, False, None, manifest["created_utc"],
                                staged.revision, staged.last_invoice_no)


REFUSALS = {
    "no_database_in_archive": "This archive holds a key and no database, so there is nothing to restore. (To recover the key, unzip auth.key from it by hand.)",
    "pair_key_missing": "This archive's database has PINs but its key is missing, so it could never sign anybody in. Restore refused.",
    "pair_key_mismatch": "This archive's key does not match its database, so it could never sign anybody in. Restore refused.",
}


def _require_restorable(result: VerifyResult) -> None:
    if not result.restorable:
        raise C8Error(result.reason, REFUSALS[result.reason])


def verify_archive(archive) -> VerifyResult:
    """Everything a restore checks, with nothing restored: files go to a temporary staging folder that is removed again."""
    scratch = Path(tempfile.mkdtemp(prefix="axomkart-verify-"))
    try:
        return _prepare(archive, scratch, scratch, clear_sessions=False)[1]
    finally:
        _rmtree(scratch)


# =====================================================================
# writing archives
# =====================================================================
def _snapshot(db_path, out_path) -> None:
    """Transactionally consistent copy through SQLite's online backup API, so committed data that is still in the -wal is included.
    The live file is opened read-only; the copy is switched to rollback-journal mode so it is a single self-contained file."""
    try:
        with _no_litter(db_path):
            source = sqlite3.connect(_uri(db_path, "mode=ro"), uri=True, timeout=5)
            try:
                target = sqlite3.connect(out_path)
                try:
                    source.backup(target)
                    if target.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() != "delete":
                        raise C8Error("live_unreadable", "The database copy could not be made self-contained.")
                finally:
                    target.close()
            finally:
                source.close()
    except sqlite3.Error as exc:
        raise C8Error("live_unreadable", f"{db_path} could not be read as a database ({type(exc).__name__}).") from exc


def _verify_written(path) -> None:
    """Re-open the written archive and re-check its container rules and every member hash."""
    info = _read_archive(path, strict_schema=False)
    scratch = Path(tempfile.mkdtemp(prefix="axomkart-verify-"))
    try:
        _extract_members(path, info, scratch, scratch)
    finally:
        _rmtree(scratch)


def _write_archive(dest_dir: Path, prefix: str, kind: str, state: str, db_file: Path | None, key_raw: bytes | None, revision: str | None) -> Path:
    stamp = _utc_now().strftime("%Y%m%dT%H%M%SZ")
    n = 0
    while True:
        final = dest_dir / (f"{prefix}-{stamp}" + (f"-{n}" if n else "") + ".zip")
        partial = Path(str(final) + ".partial")
        if not final.exists() and not partial.exists():
            break
        n += 1
    members = {}
    if db_file is not None:
        members[DB_MEMBER] = {"size": db_file.stat().st_size, "sha256": _sha256_file(db_file)}
    if key_raw is not None:
        members[KEY_MEMBER] = {"size": len(key_raw), "sha256": hashlib.sha256(key_raw).hexdigest()}
    manifest = {"format": FORMAT, "format_version": FORMAT_VERSION, "kind": kind, "created_utc": _utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
                "schema_sha256": schema_sha256(revision), "alembic_revision": revision if db_file is not None else EXPECTED_ALEMBIC_REVISION,
                "auth_state": state, "members": members}
    try:
        with zipfile.ZipFile(partial, "x", zipfile.ZIP_DEFLATED) as zf:
            if db_file is not None:
                zf.write(db_file, DB_MEMBER)
            if key_raw is not None:
                zf.writestr(KEY_MEMBER, key_raw)
            zf.writestr(MANIFEST, json.dumps(manifest, indent=2))
        _chmod_private(partial)
        _verify_written(partial)
        os.rename(partial, final)
    except (OSError, zipfile.BadZipFile) as exc:
        with contextlib.suppress(OSError):
            partial.unlink()
        raise C8Error("write_failed", f"The archive could not be written ({type(exc).__name__}).") from exc
    except BaseException:
        with contextlib.suppress(OSError):
            partial.unlink()
        raise
    return final


def create_backup(db_path, key_path, dest) -> BackupResult:
    """Consistent snapshot of the live database plus its key. Refuses when the live pair does not match. Never writes to the live files."""
    db_path, key_path = Path(db_path), Path(key_path)
    dest_dir = check_dest(dest, db_path=db_path, key_path=key_path)
    if not db_path.is_file():
        raise C8Error("database_missing", f"There is no database at {db_path}.")
    _ensure_folder(dest_dir)
    try:
        key_raw = _read_key_bytes(key_path) if key_path.is_file() else None
    except OSError as exc:
        raise C8Error("live_unreadable", f"The key file could not be read ({type(exc).__name__}).") from exc
    scratch = Path(tempfile.mkdtemp(prefix=".axomkart-tmp-", dir=dest_dir))
    try:
        snapshot = scratch / DB_MEMBER
        _snapshot(db_path, snapshot)
        con = _open_immutable(snapshot)
        try:
            state, _ = _check_database(con, key_raw)
            revision = _revision_of(con)
            if revision != EXPECTED_ALEMBIC_REVISION:          # backups are written at the current revision only
                raise C8Error("alembic_mismatch", f"The database is at {revision}, not {EXPECTED_ALEMBIC_REVISION}. Take the "
                                                  "pre-upgrade backup with the previous version of AxomKart, then upgrade.")
        finally:
            con.close()
        if state == "key_missing":
            raise C8Error("live_key_missing", "The live database has PINs but its key file is missing or invalid, so a backup would not be usable. Backup refused.")
        if state == "key_mismatch":
            raise C8Error("live_key_mismatch", "The live key file does not match the live database, so a backup would not be usable. Backup refused.")
        path = _write_archive(dest_dir, "axomkart-backup", "backup", state, snapshot, key_raw if state == "ready" else None, revision)
    finally:
        _rmtree(scratch)
    return BackupResult(path=path, auth_state=state, members=sorted([DB_MEMBER, MANIFEST] + ([KEY_MEMBER] if state == "ready" else [])))


def _make_prerestore(db_path: Path, key_path: Path, dest_dir: Path) -> tuple[Path | None, str | None]:
    """Archive whatever exists live (any auth state) so it can always be recovered. Returns (path, sha256 of the key bytes) or (None, None)."""
    for live in (db_path, key_path):
        if live.exists() and not live.is_file():
            raise C8Error("live_unreadable", f"{live} exists but is not a file.")
    if not db_path.exists() and not key_path.exists():
        return None, None
    try:
        key_raw = _read_key_bytes(key_path) if key_path.exists() else None
    except OSError as exc:
        raise C8Error("live_unreadable", f"The live key file could not be read ({type(exc).__name__}).") from exc
    scratch = Path(tempfile.mkdtemp(prefix=".axomkart-tmp-", dir=dest_dir))
    try:
        snapshot, revision = None, None
        if db_path.exists():
            snapshot = scratch / DB_MEMBER
            _snapshot(db_path, snapshot)
            con = _open_immutable(snapshot)
            try:
                state = _pair_state_con(con, key_raw)
                try:
                    rows = con.execute("SELECT version_num FROM alembic_version").fetchall()
                    revision = rows[0][0] if len(rows) == 1 else None
                except sqlite3.Error:
                    revision = None
            except sqlite3.Error as exc:
                raise C8Error("live_unreadable", f"{db_path} is not a readable AxomKart database ({type(exc).__name__}).") from exc
            finally:
                con.close()
        else:
            state = "database_missing"
        path = _write_archive(dest_dir, "axomkart-prerestore", "prerestore", state, snapshot, key_raw, revision)
    finally:
        _rmtree(scratch)
    return path, (hashlib.sha256(key_raw).hexdigest() if key_raw is not None else None)


def _prerestore_holds_key(path, key_sha256: str) -> bool:
    try:
        with zipfile.ZipFile(path) as zf:
            return hashlib.sha256(zf.read(KEY_MEMBER)).hexdigest() == key_sha256
    except (OSError, KeyError, zipfile.BadZipFile):
        return False


# =====================================================================
# restore: new folder (default) and live replacement
# =====================================================================
def restore_to_folder(archive, target=None) -> RestoreResult:
    """Restore into a NEW (or empty) folder outside the project. The live database and key are never involved."""
    archive = Path(archive)
    folder = Path(target) if target is not None else Path(os.path.abspath(archive.parent)) / (archive.stem + "-restored")
    if not folder.is_absolute():
        raise C8Error("target_not_absolute", "The restore folder must be a full (absolute) path.")
    if _is_within(folder, PROJECT_ROOT):
        raise C8Error("target_inside_project", "The restore folder is inside the project folder. Use a folder outside it.")
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise C8Error("target_not_empty", f"{folder} already exists and is not empty. Choose a new folder.")
    _ensure_folder(folder.parent)
    stage = Path(tempfile.mkdtemp(prefix=".axomkart-restore-", dir=folder.parent))
    created = False
    try:
        staged, result = _prepare(archive, stage, stage, clear_sessions=True)
        _require_restorable(result)
        created = not folder.exists()
        folder.mkdir(exist_ok=True)
        _move(staged.db, folder / DB_MEMBER)
        files = [DB_MEMBER]
        if staged.key is not None:
            _move(staged.key, folder / KEY_MEMBER)
            files.append(KEY_MEMBER)
        _assert_no_sidecars(folder / DB_MEMBER)
        return RestoreResult(folder=folder, auth_state=staged.state, files=sorted(files))
    except (C8Error, OSError) as exc:
        for name in (DB_MEMBER, KEY_MEMBER):
            with contextlib.suppress(OSError):
                (folder / name).unlink()
        if created:
            with contextlib.suppress(OSError):
                folder.rmdir()
        if isinstance(exc, OSError):
            raise C8Error("restore_failed", f"The restore could not be completed ({type(exc).__name__}).") from exc
        raise
    finally:
        _rmtree(stage)


def _probe_rename(folder, stage) -> None:
    """Prove a file can be renamed into and out of this folder from its staging folder (same volume, permissions)."""
    first, second = Path(stage) / ".probe", Path(folder) / (".axomkart-probe-" + secrets.token_hex(3))
    try:
        first.write_bytes(b"x")
        os.rename(first, second)
        os.rename(second, first)
    except OSError as exc:
        raise C8Error("rename_not_possible", f"Files cannot be renamed inside {folder} ({type(exc).__name__}); live replacement cannot be guaranteed here.") from exc
    finally:
        for leftover in (first, second):
            with contextlib.suppress(OSError):
                leftover.unlink()


def _check_app_not_visible(db_path: Path, api_port: int | None) -> list:
    """Best-effort signs that the API is still running. It can see a listener on the loopback port and a held write lock. It CANNOT see
    an idle application that holds the files open: stopping the API is the operator's step, and on Windows a rename of an open file fails."""
    notices = []
    if api_port:
        try:
            socket.create_connection(("127.0.0.1", int(api_port)), timeout=1.0).close()
        except OSError:
            notices.append(f"No program answered on 127.0.0.1:{api_port}.")
        else:
            raise C8Error("app_may_be_running", f"Something is listening on 127.0.0.1:{api_port}, probably the AxomKart API. Stop it, then run this again.")
    else:
        notices.append("The loopback port check was skipped.")
    if db_path.exists():
        try:
            with _no_litter(db_path):
                holder = sqlite3.connect(_uri(db_path, "mode=ro"), uri=True)     # keeps the sidecars exactly as they are while we probe
                try:
                    holder.execute("SELECT COUNT(*) FROM sqlite_master").fetchall()
                    probe = sqlite3.connect(_uri(db_path, "mode=rw"), uri=True, timeout=0.3)
                    try:
                        probe.execute("BEGIN IMMEDIATE")
                        probe.execute("ROLLBACK")
                    finally:
                        probe.close()
                finally:
                    holder.close()
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                raise C8Error("app_may_be_running", "The live database is locked for writing right now: the API is probably running. Stop it, then run this again.") from exc
            raise C8Error("live_unreadable", f"The live database could not be opened ({type(exc).__name__}).") from exc
        except sqlite3.Error as exc:
            raise C8Error("live_unreadable", f"The live database could not be opened ({type(exc).__name__}).") from exc
        notices.append("The live database is not locked for writing.")
    notices.append("No sign of the application was found. This is NOT proof that it is stopped: stopping it is your step, and a program that only has the files open cannot be seen.")
    return notices


def _recover_live_db(db_path: Path) -> None:
    """After the pre-restore archive is safe: let SQLite recover and fold any live -wal into the main file, then insist no sidecar is left."""
    if db_path.exists():
        try:
            con = sqlite3.connect(_uri(db_path, "mode=rw"), uri=True, timeout=1.0)
            try:
                con.execute("BEGIN IMMEDIATE")
                con.execute("ROLLBACK")
                if con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    raise C8Error("app_may_be_running", "The live database is still in use by another program. Stop the API, then run this again.")
            finally:
                con.close()
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                raise C8Error("app_may_be_running", "The live database is still in use by another program. Stop the API, then run this again.") from exc
            raise C8Error("live_unreadable", f"The live database could not be recovered ({type(exc).__name__}).") from exc
        except sqlite3.Error as exc:
            raise C8Error("live_unreadable", f"The live database could not be recovered ({type(exc).__name__}).") from exc
    left = [p for p in _sidecars(db_path) if p.exists()]
    if left:
        raise C8Error("live_sidecars_remain", f"{', '.join(p.name for p in left)} remain beside the live database, so another program still has it open. Stop the API, then run this again.")


def _post_check(db_path: Path, key_path: Path, staged: Staged) -> None:
    _assert_no_sidecars(db_path)
    if _sha256_file(db_path) != staged.final_sha256:
        raise C8Error("post_check_failed", "The live database is not the file that was verified.")
    if staged.key is None:
        if key_path.exists():
            raise C8Error("post_check_failed", f"A key file is present at {key_path} although the restored database has no PINs.")
        key_raw = None
    else:
        key_raw = _read_key_bytes(key_path) if key_path.exists() else None
        if key_raw is None or hashlib.sha256(key_raw).hexdigest() != staged.key_sha256:
            raise C8Error("post_check_failed", f"The key file at {key_path} is not the one that was verified.")
    if pair_state(db_path, key_raw) != staged.state:
        raise C8Error("post_check_failed", "The live database and key do not verify as the expected pair.")


def _stray_aside(path: Path, tag: str, strays: list) -> None:
    """Something that is not ours is in the way of putting an original file back: move it aside (never delete it, never pair it)."""
    moved = path.with_name(path.name + ".stray-" + tag)
    _move(path, moved)
    strays.append(moved)


def _rollback(done: list, db_path: Path, inventory: set, tag: str, prerestore_path, staging: list) -> list:
    """Undo the forward renames in reverse. Returns the stray files that were set aside. Raises rollback_failed with exact manual steps."""
    strays, failed = [], []
    moved_sources = {src for src, _ in done}
    for sidecar in _sidecars(db_path):                              # sidecars that are not the original's must never meet either database
        if sidecar.exists() and (sidecar not in inventory or sidecar in moved_sources):
            try:
                _stray_aside(sidecar, tag, strays)
            except OSError:
                failed.append((sidecar, sidecar.with_name(sidecar.name + ".stray-" + tag), "set aside the unexpected file"))
    for src, dst in reversed(done):
        try:
            if os.path.lexists(src):
                _stray_aside(src, tag, strays)
            _move(dst, src)
        except OSError:
            failed.append((dst, src, "put back"))
    if failed:
        lines = ["The live files could not be put back automatically. NOTHING was deleted. Do this by hand, in this order:"]
        lines += [f"  {n}. {what}: move '{a}' to '{b}'" for n, (a, b, what) in enumerate(failed, 1)]
        lines.append(f"The old database and key are also recoverable from the pre-restore archive: {prerestore_path}")
        lines.append("Staging folders were left in place for inspection: " + ", ".join(str(p) for p in staging))
        raise C8Error("rollback_failed", "\n".join(lines), exit_code=4)
    return strays


def restore_live(archive, *, db_path, key_path, dest, confirmation, api_port: int | None = None, out=None) -> LiveRestoreResult:
    """Replace the live database and key from an archive. The operator must have stopped the API (typed confirmation).

    Order: confirmation -> verify and stage each file beside its own destination -> API/lock checks -> rename probes ->
    pre-restore archive, which must itself pass verify_archive (else refuse) -> live sidecar recovery -> swap by renames with rollback ->
    post-check -> cleanup.
    """
    say = out or (lambda _line: None)
    if confirmation != REQUIRED_CONFIRMATION:
        raise C8Error("confirmation_required", "Live replacement needs the exact confirmation text. Nothing was changed.")
    db_path, key_path = Path(os.path.abspath(db_path)), Path(os.path.abspath(key_path))
    dest_dir = check_dest(dest, db_path=db_path, key_path=key_path)
    db_dir, key_dir = db_path.parent, key_path.parent
    stages = []
    try:
        for folder in (db_dir, key_dir, dest_dir):
            _ensure_folder(folder)
        stage_db = Path(tempfile.mkdtemp(prefix=".axomkart-restore-", dir=db_dir))
        stages.append(stage_db)
        if _norm(key_dir) == _norm(db_dir):
            stage_key = stage_db
        else:
            stage_key = Path(tempfile.mkdtemp(prefix=".axomkart-restore-", dir=key_dir))
            stages.append(stage_key)
        staged, result = _prepare(archive, stage_db, stage_key, clear_sessions=True)
        _require_restorable(result)
        say(f"Archive verified (corruption check passed): kind {result.kind}, authentication state {result.auth_state}.")
        notices = _check_app_not_visible(db_path, api_port)
        for line in notices:
            say(line)
        _probe_rename(db_dir, stage_db)
        if stage_key != stage_db:
            _probe_rename(key_dir, stage_key)
        prerestore_path, old_key_sha = _make_prerestore(db_path, key_path, dest_dir)
        if prerestore_path is None:
            say("No pre-restore archive was made: there was no live database or key to preserve.")
        else:
            say(f"Pre-restore archive: {prerestore_path} (the old database and key are recoverable from it).")
            try:
                verify_archive(prerestore_path)         # the recovery copy must pass this tool's own checks; "valid but not restorable" does not raise
            except C8Error as exc:
                raise C8Error("prerestore_not_recoverable",
                              f"The pre-restore archive {prerestore_path} was written but did not pass this tool's own verification ({exc.code}: {exc}). "
                              f"The live files were NOT changed, and the archive was kept. Move the live database and key aside by hand, "
                              f"or fix the cause, then run this again.") from exc
        _recover_live_db(db_path)
        return _swap(staged, db_path, key_path, prerestore_path, old_key_sha, notices, stages, say)
    except C8Error as exc:
        if exc.code != "rollback_failed":
            for stage in stages:
                _rmtree(stage)
        raise
    except OSError as exc:
        for stage in stages:
            _rmtree(stage)
        raise C8Error("staging_failed", f"Live replacement could not start ({type(exc).__name__}). Nothing was changed.") from exc


def _swap(staged: Staged, db_path: Path, key_path: Path, prerestore_path, old_key_sha, notices: list, stages: list, say) -> LiveRestoreResult:
    tag = f"{int(time.time())}-{secrets.token_hex(3)}"
    done, replaced = [], []
    inventory = {p for p in [db_path, *_sidecars(db_path)] if p.exists()}

    def mv(src, dst):
        _move(src, dst)
        done.append((Path(src), Path(dst)))

    key_quarantine = None
    try:
        for original in sorted(inventory, key=lambda p: (p != db_path, p.name)):               # S1: the old database and its sidecars, together
            replacement = original.with_name(original.name + ".replaced-" + tag)
            mv(original, replacement)
            replaced.append(replacement)
        if key_path.exists():                                                                  # S2: the old key leaves the active path
            key_quarantine = key_path.with_name(key_path.name + ".replaced-" + tag)
            mv(key_path, key_quarantine)
        _assert_no_sidecars(db_path)                                                           # S3
        mv(staged.db, db_path)                                                                 # S4
        if staged.key is not None:
            mv(staged.key, key_path)                                                           # S5
        _assert_no_sidecars(db_path)                                                           # S6
        _post_check(db_path, key_path, staged)
    except (OSError, C8Error) as exc:
        say("Replacement failed; putting the original files back.")
        _rollback(done, db_path, inventory, tag, prerestore_path, stages)                       # raises rollback_failed (exit 4) if it cannot
        for stage in stages:
            _rmtree(stage)
        if isinstance(exc, C8Error):
            raise
        raise C8Error("swap_failed", f"Replacing the live files failed ({type(exc).__name__}: {exc}). The original files were put back unchanged.") from exc
    for stage in stages:                                                                        # S7: cleanup, only after the post-check passed
        _rmtree(stage)
    warnings, quarantine = [], []
    delete_old_key = key_quarantine is None or (prerestore_path is not None and _prerestore_holds_key(prerestore_path, old_key_sha))
    for item in replaced + ([key_quarantine] if key_quarantine else []):
        if item == key_quarantine and not delete_old_key:
            quarantine.append(item)
            warnings.append(f"The old key file was kept at {item} because the pre-restore archive could not be confirmed to hold the same key. "
                            f"Remove it only after checking the archive: {prerestore_path}")
            continue
        try:
            _delete(item)
        except OSError as exc:
            quarantine.append(item)
            warnings.append(f"Could not delete {item} ({type(exc).__name__}). It is an old file that is no longer in use; remove it once "
                            f"{prerestore_path} is confirmed to hold the old database and key.")
    for item in quarantine:
        say(f"Old file kept in quarantine: {item}")
    say(f"Live replacement complete. Authentication state: {staged.state}.")
    return LiveRestoreResult(db_path=db_path, key_path=key_path, prerestore_path=prerestore_path, auth_state=staged.state,
                             warnings=warnings, quarantine=quarantine, notices=notices)

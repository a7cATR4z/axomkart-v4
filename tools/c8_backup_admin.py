r"""Local backup and restore for AxomKart V4 (command line only; there is no web route for any of this).

    python tools\c8_backup_admin.py backup --dest <absolute-backup-folder>
    python tools\c8_backup_admin.py verify <absolute-backup-folder>\axomkart-backup-20261115T120000Z.zip
    python tools\c8_backup_admin.py restore ARCHIVE [--to NEWFOLDER]                  restore into a NEW folder; live files untouched (default)
    python tools\c8_backup_admin.py restore ARCHIVE --replace-live --dest D:\AxomKartBackups [--api-port 8000]

A backup holds the database AND its authentication key (they only work together). It is not encrypted: keep it on a protected drive.
The checksums inside an archive detect accidental corruption only; they do not protect against deliberate changes.
Replacing the live database needs the API STOPPED first (close the uvicorn window; with --reload, both processes). This tool cannot prove it
is stopped: it can only look for a listener on the loopback port and for a held write lock.

Exit codes: 0 done | 1 refused or failed, live files unchanged | 2 usage error | 3 archive valid but not restorable (e.g. key only) |
4 rollback failed, follow the printed steps | 5 done, but an old file could not be cleaned up (see the printed path).
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.services import auth  # noqa: E402
from app.services import backup_restore as br  # noqa: E402

DEFAULT_DATABASE_URL = "sqlite:///./backend/data/axomkart.db"


def resolve_live_paths(environ=None, cwd=None) -> tuple[Path, Path]:
    """The live database and key exactly as the application resolves them (a relative database URL is relative to the current folder)."""
    env = os.environ if environ is None else environ
    base = Path(cwd) if cwd is not None else Path.cwd()
    url = env.get("DATABASE_URL", DEFAULT_DATABASE_URL)
    prefix = "sqlite:///"
    raw = url[len(prefix):].split("?", 1)[0] if url.startswith(prefix) else ""
    if not raw or raw == ":memory:":
        raise br.C8Error("unsupported_database_url", "DATABASE_URL must be a file database such as sqlite:///C:/path/axomkart.db.")
    db = Path(raw)
    key = Path(env.get(auth.KEY_ENV) or auth.DEFAULT_KEY_FILE)
    absolute = lambda p: p if p.is_absolute() else Path(os.path.normpath(base / p))  # noqa: E731
    return absolute(db), absolute(key)


def _refused(out, exc: br.C8Error) -> int:
    out(f"Refused ({exc.code}): {exc}")
    return exc.exit_code


def _print_paths(out, db: Path, key: Path) -> None:
    out(f"Live database: {db}")
    out(f"Live key file: {key}")


def main(argv=None, *, input_fn=input, out=print, environ=None) -> int:
    parser = argparse.ArgumentParser(prog="c8_backup_admin", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    backup = sub.add_parser("backup")
    backup.add_argument("--dest", required=True, help="full path of the backup folder, outside the project")
    verify = sub.add_parser("verify")
    verify.add_argument("archive")
    restore = sub.add_parser("restore")
    restore.add_argument("archive")
    restore.add_argument("--to", help="a NEW folder to restore into (default: beside the archive)")
    restore.add_argument("--replace-live", action="store_true", help="replace the live database and key (asks for confirmation)")
    restore.add_argument("--dest", help="with --replace-live: folder for the pre-restore archive")
    restore.add_argument("--api-port", type=int, default=8000, help="loopback port to check for a running API (default 8000)")
    try:
        args = parser.parse_args(argv)
        if args.command == "restore":
            if args.replace_live and args.to:
                parser.error("--replace-live and --to cannot be combined")
            if args.replace_live and not args.dest:
                parser.error("--replace-live needs --dest (where the pre-restore archive is kept)")
            if args.dest and not args.replace_live:
                parser.error("--dest is only used with --replace-live")
    except SystemExit as exc:
        return 2 if exc.code else 0

    try:
        if args.command == "backup":
            db, key = resolve_live_paths(environ)
            _print_paths(out, db, key)
            result = br.create_backup(db, key, args.dest)
            out(f"Backup written: {result.path}")
            out(f"Authentication state: {result.auth_state} (members: {', '.join(result.members)})")
            out("Keep this archive on a protected drive: it holds customer data and the authentication key together, and it is not encrypted.")
            out("Its checksums detect accidental corruption only, not deliberate changes.")
            return 0

        if args.command == "verify":
            result = br.verify_archive(args.archive)
            out(f"Archive intact (corruption check passed): kind {result.kind}, authentication state {result.auth_state}, made {result.created_utc}.")
            out(f"Members: {', '.join(result.members)}")
            if result.counts:
                out("Row counts: " + ", ".join(f"{k} {v}" for k, v in result.counts.items()))
            if result.alembic_revision and result.alembic_revision != br.EXPECTED_ALEMBIC_REVISION:
                out(f"Schema revision {result.alembic_revision}: a restore upgrades a staged copy to {br.EXPECTED_ALEMBIC_REVISION} first.")
            if result.last_invoice_no:
                out(f"Last invoice number held in this archive: {result.last_invoice_no}. Compare it with the printed bill book "
                    "before trading: a restore can re-issue numbers printed after this backup.")
            if result.key_only:
                out("This archive contains a key and no database. It cannot be restored with this tool (to recover the key, unzip auth.key by hand).")
                out(f"Key format valid: {'yes' if result.key_format_valid else 'no'}")
                return 3
            if not result.restorable:
                out(br.REFUSALS[result.reason] + " It cannot be restored with this tool.")
                return 3
            out("It can be restored.")
            return 0

        if not args.replace_live:
            result = br.restore_to_folder(args.archive, args.to)
            out(f"Restored into a new folder: {result.folder} (authentication state: {result.auth_state}). The live files were not touched.")
            out("To look at it, start a separate copy of the API with:")
            out(f"  $env:DATABASE_URL = 'sqlite:///{(result.folder / br.DB_MEMBER).as_posix()}'")
            if br.KEY_MEMBER in result.files:
                out(f"  $env:AXOMKART_AUTH_KEY_FILE = '{result.folder / br.KEY_MEMBER}'")
            return 0

        db, key = resolve_live_paths(environ)
        _print_paths(out, db, key)
        info = br.verify_archive(args.archive)
        if not info.restorable:
            raise br.C8Error(info.reason, br.REFUSALS[info.reason])
        out(f"Archive: kind {info.kind}, authentication state {info.auth_state}, made {info.created_utc}.")
        out("Row counts: " + ", ".join(f"{k} {v}" for k, v in info.counts.items()))
        out("")
        out("STOP THE API FIRST. Close the uvicorn window (if it was started with --reload, both the parent and the child process must stop).")
        out("This tool cannot prove the API is stopped. It can only look for a listener on the loopback port and a held write lock.")
        out("A verified pre-restore archive of the current database and key is made first and its path is printed.")
        try:
            answer = input_fn(f"Type exactly: {br.REQUIRED_CONFIRMATION}  > ")
        except EOFError:
            out("No confirmation was given. Nothing was changed.")
            return 1
        result = br.restore_live(args.archive, db_path=db, key_path=key, dest=args.dest, confirmation=answer, api_port=args.api_port, out=out)
        out(f"Done. Authentication state: {result.auth_state}.")
        if result.auth_state == "not_configured":
            out("The restored database has no PINs yet: run tools\\m3_auth_admin.py setup-owner (it creates a fresh key).")
        for warning in result.warnings:
            out("WARNING: " + warning)
        return 5 if result.warnings else 0
    except br.C8Error as exc:
        return _refused(out, exc)


if __name__ == "__main__":
    sys.exit(main())

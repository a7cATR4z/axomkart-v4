r"""Local administration for M3 PIN authentication. Run it on the shop computer; there is no web route for any of this.

    python tools\m3_auth_admin.py status
    python tools\m3_auth_admin.py setup-owner --name Owner                 first owner (or the PIN of an existing owner) while NO user has a PIN
    python tools\m3_auth_admin.py emergency-reset --name Owner             new PIN for an owner who is locked out or has forgotten it
    python tools\m3_auth_admin.py emergency-reset --name Owner --new-key   key file lost: start a new key; EVERY user's PIN is discarded
    python tools\m3_auth_admin.py unlock --name Cashier                    clear a lockout early

PINs are typed at a hidden prompt (twice), never on the command line, and are never printed or logged.
The key file (backend\data\auth.key) is part of the database: BACK IT UP WITH EVERY BACKUP OF THE DATABASE.
A database restored without its key cannot sign anybody in.
"""
import argparse
import contextlib
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


@contextlib.contextmanager
def _real_db():
    from app.db.engine import engine
    from app.services.db import Db

    with engine.connect() as connection:
        yield Db(connection)


def _read_pin(reader, who: str) -> str:
    first = reader(f"New PIN for {who} (6 digits, hidden): ")
    if reader("Type the PIN again: ") != first:
        raise ValueError("The two PINs do not match. Nothing was changed.")
    return first


def main(argv=None, *, pin_reader=getpass.getpass, db_factory=_real_db, out=print) -> int:
    from app.services import auth
    from app.services.errors import ServiceError

    parser = argparse.ArgumentParser(prog="m3_auth_admin", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    for name in ("setup-owner", "emergency-reset", "unlock"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--name", required=True, help="the user's name, exactly as in the users list")
        if name == "emergency-reset":
            cmd.add_argument("--new-key", action="store_true", help="discard every PIN and start a new key (key file lost or wrong)")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0

    try:
        with db_factory() as db:
            if args.command == "status":
                out(f"authentication state: {auth.auth_state(db)}")
                out(f"key file: {auth.key_path()} ({'present' if auth.load_pepper() else 'missing or invalid'})")
            elif args.command == "setup-owner":
                pin = _read_pin(pin_reader, args.name)
                result = auth.setup_owner(db, args.name, pin)
                out(f"{'Created' if result['created'] else 'Set the PIN of'} owner '{args.name}'.")
                out(f"Key file: {auth.key_path()}")
                out("IMPORTANT: back up this key file together with the database. A database restored without it cannot sign anybody in.")
            elif args.command == "emergency-reset":
                pin = _read_pin(pin_reader, args.name)
                result = auth.emergency_reset_owner_pin(db, args.name, pin, new_key=args.new_key)
                out(f"New PIN set for owner '{args.name}'; their sessions were ended.")
                if result["new_key"]:
                    out("A NEW key was created and every other user's PIN was discarded: set each one again from the owner's screen.")
                    out("Back up the new key file together with the database.")
            elif args.command == "unlock":
                auth.unlock_by_name(db, args.name)
                out(f"'{args.name}' is unlocked.")
    except ServiceError as exc:
        out(f"Refused: {exc.detail}")
        return 1
    except ValueError as exc:
        out(str(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

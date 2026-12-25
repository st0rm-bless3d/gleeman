"""Start the server, or reset a password: python -m gleeman [password NAME]"""

from __future__ import annotations

import getpass
import logging
import os
import sqlite3
import sys
from pathlib import Path

import uvicorn

from gleeman import NAME, VERSION
from gleeman.accounts import SHORTEST, hash_password
from gleeman.store import Store
from gleeman.web import Program, create


def main() -> int:
    os.umask(0o002)
    folder = Path(os.environ.get(f"{NAME.upper()}_DATA", "/data"))
    if len(sys.argv) == 3 and sys.argv[1] == "password":
        password = getpass.getpass("New password: ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")
        if len(password) < SHORTEST:
            print(f"Use at least {SHORTEST} characters.")
            return 1
        store = Store(folder / f"{NAME.lower()}.db")
        with store:
            changed = store.run("UPDATE users SET password = ? WHERE name = ?", hash_password(password), sys.argv[2])
            store.run("DELETE FROM sessions WHERE user IN (SELECT id FROM users WHERE name = ?)", sys.argv[2])
        print("Changed." if changed else "There is no such account.")
        return 0 if changed else 1
    if len(sys.argv) > 1:
        print(__doc__)
        return 2
    logging.basicConfig(level=os.environ.get(f"{NAME.upper()}_LOG", "INFO").upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # These print whole addresses, and some services want their key in the address.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("gleeman").info("%s %s keeps its data in %s", NAME, VERSION, folder)
    try:
        program = Program(folder)
    except (OSError, sqlite3.OperationalError) as error:
        print(f"{NAME} cannot write its database in {folder}: {error}. The folder has to exist and belong to the user of the container.")
        return 1
    # The name of a user may come from a sign-in proxy, so the real address of the other side matters. See "Sign-in proxy" in the README.
    uvicorn.run(create(program), host="0.0.0.0", port=int(os.environ.get(f"{NAME.upper()}_PORT", "8270")), proxy_headers=False, access_log=False, server_header=False, log_config=None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

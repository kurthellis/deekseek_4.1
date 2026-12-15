"""Command-line fixture helper.

Usage:
  python -m app.seed [--data-dir DIR | --db PATH]            # seed if empty
  python -m app.seed --reset --confirm "RESET DEMO"          # backup + destructive demo reset
"""

import argparse
import json
import sys

from . import db as dbm
from .fixture import seed_if_empty
from .reporting import reset_demo
from .server import default_db_path


def main(argv=None):
    parser = argparse.ArgumentParser(description="Warehouse-001 fixture seeding / demo reset")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--db", default=None)
    parser.add_argument("--reset", action="store_true", help="destructively reset to the demo fixture (backs up first)")
    parser.add_argument("--confirm", default="", help='must be exactly "RESET DEMO" with --reset')
    args = parser.parse_args(argv)
    db_path = args.db or default_db_path(args.data_dir)
    dbm.init_db(db_path)
    if args.reset:
        result = reset_demo(db_path, args.confirm)
        print(json.dumps(result, indent=2))
        return 0
    seeded = seed_if_empty(db_path)
    print(json.dumps({"database": db_path, "seeded": seeded}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Project corrections are writer events. Records retain their captured names."""
import argparse
import json
import sqlite3
import sys
from collections import Counter

from . import ingest, ops, store
from .reclassify import correction_writer


def _preview(root, top, aliases, old, new, check=ops._no_check):
    updated = aliases.copy()
    store.change_alias(updated, old, new)
    before, after = Counter(), Counter()
    affected = 0
    for number in range(top + 1):
        check()
        path = root / f"agent{number}.db"
        if path.is_symlink():
            raise ValueError("Snapshot may not be a symlink")
        with ops._read(path) as db:
            store._check_number(db, number)
            for name, count, tokens in db.execute(f"""
                SELECT project, count(*), sum(token_count) FROM records
                WHERE kind='record' AND {store.visible(db)} GROUP BY project
            """):
                source = aliases.get(name, name) or store.OTHER_PROJECT
                target = updated.get(name, name) or store.OTHER_PROJECT
                before[source] += tokens
                after[target] += tokens
                if source != target:
                    affected += count
    return dict(affected=affected, tokens_before=before, tokens_after=after, aliases=updated)


def _replay(db, root, number, check):
    events = [line.value for line in ops._inbox_lines(root, contains=b'"project_alias"', check=check)
              if line.value.get("event") == "project_alias" and line.value["db_n"] == number]
    for event in sorted(events, key=store.correction_order):
        store.apply_alias(db, event)
    return events


def _apply(root, local, top, old, new):
    with correction_writer(root, local, top) as (lease, check):
        check()
        name = f"agent{top}.db"
        if ((root / name).is_symlink() or (local / name).is_symlink()
                or ops._ids(local / name) != ops._ids(root / name)):
            raise ValueError("Work DB and snapshot differ; ingest or rebuild first")
        with store.open_work_db(top, root=root, local=local) as db:
            # Recover an append interrupted before commit or publication.
            with db:
                events = _replay(db, root, top, check)
                aliases = store.project_aliases(db)
                report = _preview(root, top, aliases, old, new, check)
                if aliases != report["aliases"]:
                    event = ingest._new_event("project_alias", lease, top, old=old, new=new)
                    if events and store.correction_order(event) <= max(map(store.correction_order, events)):
                        raise ValueError("Project alias timestamp out of order")
                    ingest._append_event(root, local, event, check)
                    store.apply_alias(db, event)
                check()
            store.publish(db, top, root, local, check_writer=check)
            return report


def project_main(argv):
    parser = argparse.ArgumentParser(prog="mneme project", allow_abbrev=False)
    parser.add_argument("command", choices=["alias"])
    parser.add_argument("names", nargs="*", metavar="PROJECT")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true")
    mode.add_argument("--undo", metavar="OLD")
    parser.add_argument("--apply", action="store_true")
    try:
        args = parser.parse_intermixed_args(argv)
        if args.list or args.undo is not None:
            if args.names or (args.list and args.apply):
                parser.error("unexpected argument for --list or --undo")
            old, new = args.undo, None
        elif len(args.names) == 2:
            old, new = args.names
        else:
            parser.error("provide OLD NEW, --list or --undo OLD")
        root, local = ops._paths()
        top = store.active_number(root)
        if args.apply:
            if top is None:
                raise ValueError("Ingest records before applying aliases")
            report = _apply(root, local, top, old, new)
        else:
            aliases = {}
            if top is not None:
                path = root / f"agent{top}.db"
                if path.is_symlink():
                    raise ValueError("Snapshot may not be a symlink")
                with ops._read(path) as db:
                    aliases = store.project_aliases(db)
            report = {"aliases": aliases} if args.list else _preview(root, top if top is not None else -1,
                                                                      aliases, old, new)
        if not args.list:
            report["dry_run"] = not args.apply
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 0
    except SystemExit as status:
        return status.code
    except (ValueError, OSError, sqlite3.Error) as error:
        print(f"mneme project alias: {error}", file=sys.stderr)
        return 1

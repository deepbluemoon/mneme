"""Exclude historical copies through replayable writer events."""
import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from contextlib import contextmanager

from . import ingest, lock, ops, provenance, query, store
from .capture import ORCHESTRATOR_MARKER
from .importer import _external_import_turn


def _latest_corrections(root):
    corrections = defaultdict(dict)
    for line in ops._inbox_lines(root, contains=b'"reclassify"'):
        event = line.value
        if event.get("event") == "reclassify":
            targets = corrections[event["db_n"]]
            prior = targets.get(event["target_id"])
            if prior is None or store.correction_order(prior) < store.correction_order(event):
                targets[event["target_id"]] = event
    return corrections


def _plan(root, top, undo, corrections, check=ops._no_check, *, forget=None, undo_reason=None):
    originals, sender_ids, senders, candidates = set(), set(), defaultdict(list), []
    changes, skipped, compacted = defaultdict(dict), [], []
    for number in range(top + 1):
        check()
        path = root / f"agent{number}.db"
        if path.is_symlink():
            raise ValueError("Snapshot may not be a symlink")
        with ops._read(path) as db:
            try:
                store.check_schema(db)
            except store.LegacySchemaError:
                if number == top:
                    raise
                skipped.append(path.name)
                continue
            store._check_number(db, number)
            if forget is not None:
                for ident in sorted(forget):
                    row = db.execute("SELECT compacted FROM records WHERE id=? AND kind='record'", (ident,)).fetchone()
                    if row is not None:
                        changes[number][ident] = store.USER_FORGET
                        if row[0]:
                            compacted.append(ident)
                continue
            if undo:
                if store.has_exclusions(db):
                    for ident, reason in db.execute("SELECT target_id, reason FROM exclusions"):
                        if ident in undo and (undo_reason is None or reason == undo_reason):
                            changes[number][ident] = reason
                continue
            rows = db.execute(f"""SELECT id, actor, base_actor, turn_id, norm_sha256, content,
                                         session_id, created_at,
                                         strftime('%Y-%m-%dT%H:%M:%fZ', created_at, '-{provenance.WINDOW} seconds')
                                  FROM records WHERE kind='record' AND {store.visible(db)} ORDER BY id""")
            for ident, actor, base, turn, digest, content, session, created, start in rows:
                correction = corrections[number].get(ident)
                if correction and correction["action"] == "exclude" and correction["reason"] == store.USER_FORGET:
                    continue
                import_digest = digest or store.input_digest(content, min_chars=1)
                external = _external_import_turn(turn)
                marker = ORCHESTRATOR_MARKER.match(content)
                if not external:
                    originals.add(import_digest)
                    if base == "orchestrator" and not marker:
                        sender_ids.add(ident)
                        if digest:
                            senders[digest].append((created, session))
                if marker or external or actor == "unknown":
                    candidates.append((number, ident, import_digest if external else None, marker and marker[1],
                                       digest if actor == "unknown" else None, session, start, created))

    for number, ident, imported, marker, digest, session, start, created in candidates:
        if corrections[number].get(ident, {}).get("action") == "include":
            continue
        if imported and imported in originals:
            changes[number][ident] = "external_import"
        elif marker in sender_ids:
            changes[number][ident] = "orchestrator_marker"
        elif digest and start and any(start <= sent < created and source != session
                                      for sent, source in senders.get(digest, ())):
            changes[number][ident] = "orchestrator_copy"
    return changes, skipped, compacted


@contextmanager
def correction_writer(root, local, top):
    if (root / "inbox").is_symlink():
        raise ValueError("Inbox root may not be a symlink")
    state = local / "ingest-state.json"
    if state.exists() and json.loads(state.read_text(encoding="utf-8")).get("root") != str(root):
        raise ValueError("MNEME_LOCAL is already bound to another storage root")
    with lock.acquire(root, local, top, ingest._device_id(root, local)) as (lease, check_lease):
        def check():
            check_lease()
            if store.active_number(root) != top:
                raise ValueError("Active DB changed during reclassification")

        yield lease, check


def _apply(root, local, top, undo, *, forget=None, undo_reason=None):
    action = "include" if undo else "exclude"
    with correction_writer(root, local, top) as (lease, check):
        # Reuse a correction if its append succeeded before an interrupted publish.
        corrections = _latest_corrections(root)
        changes, skipped, compacted = _plan(root, top, undo, corrections, check,
                                            forget=forget, undo_reason=undo_reason)
        for number in changes:
            name = f"agent{number}.db"
            if (local / name).is_symlink() or ops._ids(local / name) != ops._ids(root / name):
                raise ValueError("Work DB and snapshot differ; ingest or rebuild first")
        for number, targets in changes.items():
            check()
            with store.open_work_db(number, root=root, local=local) as db:
                with db:
                    for ident, reason in targets.items():
                        event = corrections[number].get(ident)
                        if event is None or event["action"] != action or event["reason"] != reason:
                            event = ingest._new_event("reclassify", lease, number, target_id=ident,
                                                      reason=reason, action=action)
                            ingest._append_event(root, local, event, check)
                        if not db.execute("SELECT 1 FROM applied_events WHERE id=?", (event["id"],)).fetchone():
                            store.apply_correction(db, event)
                    check()
                store.publish(db, number, root, local, check_writer=check)
        return changes, skipped, compacted


def reclassify_main(argv, *, prog="mneme reclassify", undo_reason=None):
    parser = argparse.ArgumentParser(prog=prog, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--undo", nargs="+", metavar="ID")
    args = parser.parse_args(argv)
    undo = set(args.undo or [])
    dry_run = not (args.apply or undo)
    try:
        root, local = ops._paths()
        top = store.active_number(root)
        changes, skipped = {}, []
        if top is not None:
            changes, skipped, _ = (_plan(root, top, undo, _latest_corrections(root)) if dry_run
                                   else _apply(root, local, top, undo, undo_reason=undo_reason))
        report = {reason: {"count": 0, "examples": []} for reason in store.EXCLUSION_REASONS}
        for targets in changes.values():
            for ident, reason in targets.items():
                group = report[reason]
                group["count"] += 1
                if group["count"] <= 3:
                    group["examples"].append(ident)
        print(json.dumps({"dry_run": dry_run, "reasons": report, "skipped": skipped}))
        unhandled = undo.difference(ident for targets in changes.values() for ident in targets)
        if unhandled:
            print(f"{prog}: could not undo {', '.join(sorted(unhandled))}", file=sys.stderr)
            return 1
        return 0
    except (ValueError, OSError, sqlite3.Error) as error:
        print(f"{prog}: {error}", file=sys.stderr)
        return 1


def forget_main(argv):
    parser = argparse.ArgumentParser(prog="mneme forget", allow_abbrev=False)
    parser.add_argument("ids", nargs="*", metavar="ID")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--search", metavar="QUERY")
    mode.add_argument("--undo", nargs="+", metavar="ID")
    parser.add_argument("--project", metavar="PROJECT", help="Filter search by project")
    parser.add_argument("--apply", action="store_true", help="Hide the search results")
    parser.add_argument("--expect", type=int, metavar="N", help="Apply only if exactly N records match")
    try:
        args = parser.parse_args(argv)
        if sum((bool(args.ids), args.search is not None, bool(args.undo))) != 1:
            parser.error("provide record IDs, --search QUERY, or --undo ID")
        if args.search is None and (args.apply or args.project is not None):
            parser.error("--project and --apply require --search")
        if args.expect is not None and (not args.apply or args.expect < 0):
            parser.error("--expect requires --search with --apply and a non-negative count")
    except SystemExit as exit_status:
        return exit_status.code
    if args.undo:
        return reclassify_main(["--undo", *args.undo], prog=parser.prog, undo_reason=store.USER_FORGET)
    try:
        ids = set(args.ids)
        result = {}
        if args.search is not None:
            filters = {"limit": 30, "budget_tokens": 4000}
            if args.project is not None:
                filters["project"] = args.project
            result = query._search(args.search, None, filters, preview=True)
            result["hint"] = "Search checks the active DB. Use mneme forget with IDs for records in the previous DB."
            if not args.apply:
                print(json.dumps(result, ensure_ascii=False))
                return 0
            ids = {item["id"] for item in result["items"]}
            error = None
            if result["stale"]:
                error = "Search snapshot is stale; retry when it is available"
            elif result["truncated"]:
                error = "Search results are truncated; narrow the query or use explicit IDs"
            elif args.expect is not None and len(ids) != args.expect:
                error = f"Expected {args.expect} search matches, found {len(ids)}"
            if error:
                print(json.dumps(result, ensure_ascii=False))
                raise ValueError(error)

        changes, skipped, compacted = {}, [], []
        pending = set()
        if ids:
            root, local = ops._paths()
            top = store.active_number(root)
            if top is not None:
                changes, skipped, compacted = _apply(root, local, top, set(), forget=ids)
        hidden = {ident for targets in changes.values() for ident in targets}
        unhandled = ids - hidden
        if args.ids and unhandled:
            if (root / "inbox").is_symlink():
                raise ValueError("Inbox root may not be a symlink")
            pending = {
                line.value["id"] for line in ops._inbox_lines(root)
                if line.value["id"] in unhandled and "event" not in line.value and line.status != "skipped"
            }
        print(json.dumps({**result, "hidden": sorted(hidden), "pending": sorted(pending),
                          "missing": sorted(unhandled - pending), "skipped": skipped}, ensure_ascii=False))
        if pending:
            print("mneme forget: 아직 적재 전입니다. 다음 적재 뒤 다시 실행하세요", file=sys.stderr)
        if compacted:
            print("mneme forget: Some hidden records were already compacted. Existing summaries are unchanged.",
                  file=sys.stderr)
        return int(bool(unhandled))
    except (ValueError, OSError, sqlite3.Error) as error:
        print(f"mneme forget: {error}", file=sys.stderr)
        return 1

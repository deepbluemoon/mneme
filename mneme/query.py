"""Read detail records from one published snapshot."""
import argparse
import sqlite3
import sys
import warnings
from collections import Counter, OrderedDict
from contextlib import closing, contextmanager
from datetime import date
from threading import Lock

from . import envelope, loader, store
from .language import resolve_language
from .redact import redact_text

TEXT_FIELDS = ("session_id", "work_date", "agent", "project", "actor", "via")
FILTERS = (*TEXT_FIELDS, "from", "to", "scope")
COLUMNS = ("id", "kind", "created_at", "token_count", *TEXT_FIELDS)

_index_lock = Lock()
_indexes = OrderedDict()
_INDEX_LIMIT = 2


class QueryError(ValueError):
    def __init__(self, code="invalid_field"):
        super().__init__(code)
        self.code = code
        self.retryable = code == "snapshot_unavailable"


def _ref(value):
    if not isinstance(value, dict) or value.keys() != {"db_n", "id"}:
        raise QueryError()
    number, ident = value["db_n"], value["id"]
    if type(number) is not int or number < 0 or not isinstance(ident, str) or not envelope.UUID7.fullmatch(ident):
        raise QueryError()
    return number, ident


def _integer(args, name, default, maximum, *, minimum=1):
    value = args.get(name, default)
    if type(value) is not int or not minimum <= value <= maximum:
        raise QueryError()
    return value


def _filters(args, *options):
    if args.keys() - {*FILTERS, *options, "budget_tokens"}:
        raise QueryError()
    filters = {name: args[name] for name in FILTERS if name in args}
    try:
        for value in filters.values():
            if not isinstance(value, str):
                raise QueryError()
            value.encode("utf-8")
        if (filters.get("scope", "active") not in ("active", "previous_summary")
                or ("actor" in filters and filters["actor"] not in envelope.ACTORS)
                or ("via" in filters and filters["via"] not in envelope.VIA)):
            raise QueryError()
        if "work_date" in filters and date.fromisoformat(filters["work_date"]).isoformat() != filters["work_date"]:
            raise QueryError()
        for key in ("from", "to"):
            if key in filters:
                envelope.validate_timestamp(filters[key])
        if "from" in filters and "to" in filters and filters["from"] >= filters["to"]:
            raise QueryError()
    except ValueError:
        raise QueryError() from None
    return filters


@contextmanager
def _snapshot(filters, refs=(), *, paths=None, with_digest=False):
    payload = dict(db_n=None, snapshot_at=None, stale=False, warnings=[], items=[], truncated=False)
    try:
        root, cache = paths if paths is not None else loader.context_paths()
        with warnings.catch_warnings(record=True) as findings:
            warnings.simplefilter("always")
            active = loader.snapshot_number(root)
        if findings:
            payload["warnings"].append("unexpected_snapshot_file")
        archived = filters.get("scope") == "previous_summary"
        number = None if active is None or (archived and active == 0) else active - int(archived)
        if any(ref[0] != number for ref in refs):
            raise QueryError("record_unavailable")
        if number is None:
            yield None, payload, "", (), "", root
            return
        db, timestamp, stale = loader.open_snapshot(root, cache, number, archived=archived,
                                                    report_legacy=True, with_digest=with_digest)
        with closing(db):
            with warnings.catch_warnings(record=True) as current_findings:
                warnings.simplefilter("always")
                if loader.snapshot_number(root) != active:
                    raise QueryError("snapshot_unavailable")
            if current_findings and not findings:
                payload["warnings"].append("unexpected_snapshot_file")
            if archived:
                current, _, alias_stale = loader.open_snapshot(root, cache, active)
                with closing(current):
                    aliases = store.project_aliases(current)
                stale |= alias_stale
            else:
                aliases = store.project_aliases(db)
            payload.update(db_n=number, snapshot_at=timestamp, stale=stale)
            if stale:
                payload["warnings"].append("backfill_snapshot_stale" if archived else "active_snapshot_unavailable")
            columns = {row[1] for row in db.execute("PRAGMA table_info(records)")}
            expressions = {name: name if name in columns else "NULL" for name in COLUMNS}
            if aliases and "project" in columns:
                def resolved(name, kind):
                    label = aliases.get(name, name)
                    return None if kind == "record" and label == store.OTHER_PROJECT else label

                db.create_function("resolved", 2, resolved)
                expressions["project"] = "resolved(project, kind)"
            projection = ", ".join(f"{expr} AS {name}" for name, expr in expressions.items())
            clauses = ["kind = 'summary'"] if archived else [store.visible(db)]
            params = []
            for name in TEXT_FIELDS:
                if name in filters:
                    column = expressions[name]
                    value = filters[name]
                    if name == "project":
                        value = aliases.get(value, value)
                        if value == store.OTHER_PROJECT:
                            column = f"coalesce({column}, ?)"
                            params.append(store.OTHER_PROJECT)
                    clauses.append(f"{column} = ?")
                    params.append(value)
            for name, operator in (("from", ">="), ("to", "<")):
                if name in filters:
                    clauses.append(f"created_at {operator} ?")
                    params.append(filters[name])
            yield db, payload, " AND ".join(clauses), tuple(params), projection, root
    except store.LegacySchemaError:
        raise QueryError("legacy_schema") from None
    except QueryError:
        raise
    except loader.SNAPSHOT_ERRORS:
        raise QueryError("snapshot_unavailable") from None


def _public_row(row, number):
    item = dict(row, db_n=number)
    for name in (*TEXT_FIELDS, "content"):
        if isinstance(item.get(name), str):
            item[name] = redact_text(item[name], Counter())
    return item


def _fill(payload, rows, budget, *, more=False, detail=False, preview=False):
    items = payload["items"]

    def fits():
        return loader._tokens(envelope.encode(payload).decode()) <= budget

    for index, row in enumerate(rows):
        item = _public_row(row, payload["db_n"])
        if preview:
            item["content"] = item["content"][:80]
        truncated = payload["truncated"]
        if detail:
            content = item["content"]
            item["content"] = content[:4096]
            item["truncated"] = len(content) > 4096
            truncated = truncated or item["truncated"]
        payload["truncated"] = truncated or more or index + 1 < len(rows)
        items.append(item)
        if fits():
            # Only permanent omissions should carry forward to the next item.
            payload["truncated"] = truncated
            continue
        if detail:
            payload["truncated"] = item["truncated"] = True
            low, high = 1, len(item["content"]) - 1
            while low <= high:
                size = (low + high) // 2
                item["content"] = content[:size]
                if fits():
                    low = size + 1
                else:
                    high = size - 1
            if high:
                item["content"] = content[:high]
                continue
        items.pop()
        if not items:
            raise QueryError("output_budget_exceeded")
        more = True
        break
    payload["truncated"] |= more
    if not items and not fits():
        raise QueryError("output_budget_exceeded")
    return payload


def _build_index(db, archived):
    index = sqlite3.connect(":memory:", check_same_thread=False)
    try:
        index.execute("PRAGMA temp_store = MEMORY")
        try:
            index.execute("CREATE VIRTUAL TABLE prompts USING fts5(id UNINDEXED, content, tokenize='trigram')")
        except sqlite3.OperationalError:
            index.close()
            return None
        where = " WHERE kind = 'summary'" if archived else f" WHERE {store.visible(db)}"
        rows = db.execute(f"SELECT id, content FROM records{where}")
        # SQLite tokenizers stop at NUL. Map it in both inputs and verify the literal text afterward.
        with index:
            index.executemany("INSERT INTO prompts VALUES (?, ?)",
                              ((ident, redact_text(content, Counter()).replace("\x00", " "))
                               for ident, content in rows))
    except BaseException:
        index.close()
        raise
    return index


def _search_candidates(db, key, archived, query):
    if db is None or len(query) < 3:
        return None
    with _index_lock:
        if key not in _indexes:
            for old_key in tuple(_indexes):
                if old_key[:-1] == key[:-1]:
                    old_index = _indexes.pop(old_key)
                    if old_index is not None:
                        old_index.close()
            _indexes[key] = _build_index(db, archived)
            if len(_indexes) > _INDEX_LIMIT:
                _, oldest = _indexes.popitem(last=False)
                if oldest is not None:
                    oldest.close()
        _indexes.move_to_end(key)
        index = _indexes[key]
        if index is None:
            return None
        phrase = '"' + query.replace("\x00", " ").replace('"', '""') + '"'
        return {ident for ident, in index.execute("SELECT id FROM prompts WHERE prompts MATCH ?", (phrase,))}


def close_search_index():
    with _index_lock:
        for index in _indexes.values():
            if index is not None:
                index.close()
        _indexes.clear()


def search(query=None, *, paths=None, **args) -> dict:
    """Find literal substrings in a published snapshot and return the newest matching metadata."""
    return _search(query, paths, args)


def _search(query, paths, args, *, preview=False):
    filters = _filters(args, "limit")
    limit = _integer(args, "limit", 10, 30)
    budget = _integer(args, "budget_tokens", 2000, 4000)
    if not isinstance(query, str) or not 1 <= len(query) <= 256 or not query.strip():
        raise QueryError()
    try:
        query.encode("utf-8")
    except UnicodeError:
        raise QueryError() from None

    archived = filters.get("scope") == "previous_summary"
    with _snapshot(filters, paths=paths, with_digest=True) as (db, payload, where, params, projection, root):
        key = (root, payload["db_n"], archived, db.digest) if db is not None else None
        candidates = _search_candidates(db, key, archived, query)
        if db is None or (candidates is not None and not candidates):
            return _fill(payload, (), budget)
        if preview:
            where += " AND kind = 'record'"
            projection = "id, created_at, content"
        if candidates is not None:
            db.create_function("search_candidate", 1, candidates.__contains__)
            where += " AND search_candidate(id)"
        db.create_function("search_content", 1, lambda text: query in redact_text(text, Counter()))
        rows = db.execute(f"SELECT {projection} FROM records WHERE {where} AND search_content(content) "
                          "ORDER BY created_at DESC, id DESC LIMIT ?", (*params, limit + 1)).fetchall()
        return _fill(payload, rows[:limit], budget, more=len(rows) > limit, preview=preview)


def timeline(*, paths=None, **args) -> dict:
    """Return metadata in time order, prioritizing rows nearest an optional anchor."""
    filters = _filters(args, "anchor", "before", "after", "limit")
    budget = _integer(args, "budget_tokens", 2000, 4000)
    if "anchor" in args:
        anchor = _ref(args["anchor"])
        if "limit" in args:
            raise QueryError()
        before = _integer(args, "before", 5, 15, minimum=0)
        after = _integer(args, "after", 5, 15, minimum=0)
    else:
        anchor = None
        if args.keys() & {"before", "after"} or not filters.keys() & {"session_id", "work_date"}:
            raise QueryError()
        limit = _integer(args, "limit", 15, 31)

    refs = (anchor,) if anchor is not None else ()
    with _snapshot(filters, refs, paths=paths) as (db, payload, where, params, projection, _):
        select = f"SELECT {projection} FROM records WHERE {where}"
        if anchor is None:
            if db is None:
                return _fill(payload, (), budget)
            rows = db.execute(f"{select} ORDER BY created_at DESC, id DESC LIMIT ?", (*params, limit + 1)).fetchall()
            _fill(payload, rows[:limit], budget, more=len(rows) > limit)
        else:
            row = db.execute(f"{select} AND id = ?", (*params, anchor[1])).fetchone()
            if row is None:
                raise QueryError("record_unavailable")
            key = (*params, row["created_at"], row["id"])
            earlier = db.execute(f"{select} AND (created_at, id) < (?, ?) "
                                 "ORDER BY created_at DESC, id DESC LIMIT ?", (*key, before + 1)).fetchall()
            later = db.execute(f"{select} AND (created_at, id) > (?, ?) "
                               "ORDER BY created_at, id LIMIT ?", (*key, after + 1)).fetchall()
            rows = [row]
            for index in range(max(before, after)):
                if index < min(before, len(earlier)):
                    rows.append(earlier[index])
                if index < min(after, len(later)):
                    rows.append(later[index])
            _fill(payload, rows, budget, more=len(earlier) > before or len(later) > after)
        payload["items"].sort(key=lambda item: (item["created_at"], item["id"]))
        return payload


def get_records(ids=None, *, paths=None, **args) -> dict:
    """Return records in request order after checking every reference against the same scope."""
    filters = _filters(args)
    budget = _integer(args, "budget_tokens", 3000, 8000)
    if not isinstance(ids, list) or not 1 <= len(ids) <= 10:
        raise QueryError()
    refs = list(map(_ref, ids))
    if len(refs) != len(set(refs)):
        raise QueryError()
    with _snapshot(filters, refs, paths=paths) as (db, payload, where, params, projection, _):
        rows = []
        for _, ident in refs:
            row = db.execute(f"SELECT {projection}, content FROM records WHERE {where} AND id = ?",
                             (*params, ident)).fetchone()
            if row is None:
                raise QueryError("record_unavailable")
            rows.append(row)
        return _fill(payload, rows, budget, detail=True)


def _cli(argv, command, run):
    parser = loader._ContextParser(prog=f"mneme {command}", allow_abbrev=False)
    for name in FILTERS:
        parser.add_argument("--" + name.replace("_", "-"))
    parser.add_argument("--budget-tokens", type=int)
    if command == "timeline":
        parser.add_argument("--anchor", type=envelope.json_object, metavar="REF_JSON")
        for name in ("before", "after", "limit"):
            parser.add_argument("--" + name, type=int)
    elif command == "search":
        parser.add_argument("query", nargs="?")
        parser.add_argument("--limit", type=int)
    else:
        parser.add_argument("ids", type=envelope.json_object, nargs="+", metavar="REF_JSON")
    try:
        args = vars(parser.parse_args(argv))
        result = run(**{name: value for name, value in args.items() if value is not None})
    except QueryError as error:
        detail = {"code": error.code, "retryable": error.retryable}
        if command == "search" and not (args["query"] or "").strip():
            detail["hint"] = ("검색어가 필요합니다. mneme search <query>를 실행하세요."
                              if resolve_language() == "ko" else "A search query is required. Use mneme search <query>.")
        print(envelope.encode({"error": detail}).decode(), file=sys.stderr)
        return 2 if error.code == "invalid_field" else 1
    except ValueError:
        error = {"code": "invalid_field", "retryable": False}
        if command == "search":
            error["hint"] = ("검색어가 '-'로 시작하면 mneme search -- <query>를 실행하세요."
                             if resolve_language() == "ko" else
                             "Use mneme search -- <query> for a query that starts with '-'.")
        elif command == "get":
            error["hint"] = """Use mneme get '{"db_n":0,"id":"<id>"}' with db_n and id from search or timeline."""
        print(envelope.encode({"error": error}).decode(), file=sys.stderr)
        return 2
    except SystemExit as exit_status:
        return exit_status.code
    print(envelope.encode(result).decode())
    return 0


def timeline_main(argv):
    return _cli(argv, "timeline", timeline)


def get_main(argv):
    return _cli(argv, "get", get_records)


def search_main(argv):
    return _cli(argv, "search", search)

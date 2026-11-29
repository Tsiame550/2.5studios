"""Shared plumbing for admin tables: whitelisted sorting, pagination and safe CSV export.
Every list screen builds on `Table` so they all behave the same way."""
import csv
import io
from dataclasses import dataclass

from flask import request

PAGE_SIZES = (25, 50, 100)


@dataclass
class Page:
    rows: list
    total: int
    page: int
    per: int
    sort: str
    direction: str

    @property
    def pages(self):
        return max(1, -(-self.total // self.per))

    @property
    def first(self):
        return 0 if not self.total else (self.page - 1) * self.per + 1

    @property
    def last(self):
        return min(self.total, self.page * self.per)


def _int(value, default, low, high):
    try:
        return min(high, max(low, int(value)))
    except (TypeError, ValueError):
        return default


def paginate(db, select, count_sql, params, sorts, default_sort, default_dir="desc", per_default=50):
    """`sorts` maps the sort names a URL may use to SQL ORDER BY expressions. Anything else falls back to the
    default, so user input never reaches the query text."""
    sort = request.args.get("sort", default_sort)
    if sort not in sorts:
        sort = default_sort
    direction = "asc" if request.args.get("dir", default_dir).lower() == "asc" else "desc"
    per = _int(request.args.get("per"), per_default, 1, 100)
    if per not in PAGE_SIZES:
        per = per_default
    total = db.execute(count_sql, params).fetchone()[0]
    page = _int(request.args.get("page"), 1, 1, max(1, -(-total // per)))
    order = sorts[sort].replace("{dir}", direction.upper())
    rows = db.execute(f"{select} ORDER BY {order} LIMIT ? OFFSET ?", (*params, per, (page - 1) * per)).fetchall()
    return Page(rows, total, page, per, sort, direction)


def csv_cell(value):
    """Spreadsheet apps run cells that start with = + - @ as formulas; prefix them so they stay text."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def csv_response_body(header, rows):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    for row in rows:
        writer.writerow([csv_cell(c) for c in row])
    return out.getvalue()

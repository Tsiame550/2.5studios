"""Small display helpers shared by admin templates (exposed to them as functions, not global filters)."""
import re
from datetime import datetime, timezone

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def money(cents):
    return f"${(cents or 0) / 100:,.2f}"


def compact_money(cents):
    dollars = (cents or 0) / 100
    if dollars >= 1_000_000:
        return f"${dollars / 1_000_000:.1f}M"
    if dollars >= 1_000:
        return f"${dollars / 1_000:.1f}k"
    return f"${dollars:,.0f}"


def short_date(day):
    """'Mar 4' - built by hand because %-d does not work in Windows strftime."""
    return f"{MONTHS[day.month - 1]} {day.day}"


def rel_time(stamp):
    """'5m ago' for a UTC 'YYYY-MM-DD HH:MM:SS' stamp; falls back to a date after a week."""
    try:
        then = datetime.strptime(str(stamp)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return str(stamp)
    secs = int((datetime.now(timezone.utc) - then).total_seconds())
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{secs // 60}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    if secs < 7 * 86400:
        return f"{secs // 86400}d ago"
    return short_date(then) + ("" if then.year == datetime.now(timezone.utc).year else f", {then.year}")


def initials(name):
    parts = [p for p in re.split(r"[\W_]+", (name or "").strip()) if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    return (parts[0][:2] if parts else "?").upper()
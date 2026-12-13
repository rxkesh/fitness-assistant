"""Name search shared by the food and exercise catalogs."""

from sqlalchemy import ColumnElement, and_


def name_matches(column, query: str | None) -> ColumnElement[bool]:
    """Every word of the query must appear in the name, ignoring case and a plural
    ending, so "squats" finds "Barbell Back Squat" and "eggs" finds "Egg, whole"."""
    clauses = []
    for word in (query or "").split():
        if len(word) > 3 and word.lower().endswith("s"):
            word = word[:-1]
        escaped = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.append(column.ilike(f"%{escaped}%"))
    return and_(True, *clauses)

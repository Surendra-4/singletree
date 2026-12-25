"""Split a list into numbered pages."""


def paginate(items, page, per_page):
    """Return one page of the list `items` as a dict.

    Pages are numbered from 1 and hold `per_page` items each; the last
    page may hold fewer. The result has exactly these four keys:

        "items"     the items on this page, as a list, in their original order
        "page"      the page number that was asked for
        "pages"     the total number of pages (0 when `items` is empty)
        "has_next"  True when there is a page after this one, otherwise False

    A page past the last one is not an error: its "items" is an empty
    list and its "has_next" is False. A `page` or `per_page` below 1
    raises ValueError.

    paginate(["a", "b", "c", "d", "e"], 2, 2) returns
    {"items": ["c", "d"], "page": 2, "pages": 3, "has_next": True}.
    """
    if page < 1 or per_page < 1:
        raise ValueError("page and per_page must be at least 1")
    pages = len(items) // per_page
    start = (page - 1) * per_page
    return {
        "items": items[start : start + per_page],
        "page": page,
        "pages": pages,
        "has_next": page <= pages,
    }

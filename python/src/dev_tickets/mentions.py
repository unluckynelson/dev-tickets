"""@mentions in a ticket's description and its comments.

A mention is stored in the markdown as `@[Maya Okafor](mention:42)`: the person's id,
which the editor's picker takes from the team list, and their name as it read when it
was written. The id decides who is told, so a rename or two people with one name
cannot send it to the wrong person; the name is only what the text shows.

The token looks like a markdown link on purpose: any renderer that does not know it
still shows the name. Anywhere text leaves the app (the bell's line, the email) it is
turned back into plain `@Maya Okafor` by `plain`.

Only team members (`people.team`) can be mentioned. An id that is not on the team is
left in the text and tells nobody.
"""

from __future__ import annotations

import re

from . import people

TOKEN = re.compile(r"@\[([^\[\]\n]{1,150})\]\(mention:(\d{1,18})\)")
# A token inside code is an example being shown, not someone being called.
_CODE = re.compile(r"```.*?```|~~~.*?~~~|`[^`\n]*`", re.S)


def ids(text: str) -> set[int]:
    """The person ids mentioned in `text`, outside code."""
    return {int(m[2]) for m in TOKEN.finditer(_CODE.sub("", text or ""))}


def mentioned(text: str, before: str = "") -> list:
    """Team members mentioned in `text` and not already in `before` (an edit's old
    text), so an edit tells only the people it adds."""
    wanted = ids(text) - ids(before)
    if not wanted:
        return []
    return list(people.team().filter(pk__in=wanted))


def plain(text: str) -> str:
    """`@[Maya Okafor](mention:42)` as `@Maya Okafor`, for text read outside the app."""
    return TOKEN.sub(lambda m: f"@{m[1]}", text or "")

"""Read the native Codex read boundary. No writeback and no message content."""
from contextlib import closing
from dataclasses import dataclass
import sqlite3

import rounds
import threads
from account import fingerprint


def _valid(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and value == value.strip()


@dataclass(frozen=True)
class Boundary:
    first_unread: str | None
    published: str

    def covered(self, tid, turns):
        """Return proven reads and whether this snapshot needs no further lookup.

        A null unread marker covers only up to the published turn. A newer task
        may have finished before Codex published its receipt. UUID order, clocks
        and the absence of a row are not evidence of a read.
        """
        known = set()
        if self.first_unread is None and self.published in turns:
            known.add(self.published)
        others = turns - known - {self.first_unread, self.published}
        if not others:
            return known, True
        try:
            path = rounds._index_path(threads._home())
            if not path:
                return known, False
            # Only resolve ambiguous orderings. Look up exact indexed turn IDs
            # within this thread, including the bounds, in one read transaction.
            wanted = [*others, self.published]
            if self.first_unread and self.first_unread != self.published:
                wanted.append(self.first_unread)
            positions = {}
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.05)) as db:
                db.set_progress_handler(lambda: 1, 350000)
                db.execute("BEGIN")
                for i in range(0, len(wanted), 400):
                    part = wanted[i:i+400]
                    marks = ",".join("?" for _ in part)
                    rows = db.execute(f"""SELECT turn_id, rollout_ordinal FROM thread_turns
                        WHERE thread_id=? AND turn_id IN ({marks})""", (tid, *part))
                    for key, n in rows:
                        if type(n) is int and n >= 0:
                            positions[key] = n
            last = positions.get(self.published)
            limit = positions.get(self.first_unread) if self.first_unread else last
            if last is None or limit is None or limit > last:
                return known, False
            known.update(t for t in others if t in positions and positions[t] < limit)
            return known, len(positions) == len(wanted)
        except (OSError, sqlite3.Error, ValueError, RuntimeError):
            return known, False


def lookup(owner, tids):
    """Fetch one account's selected markers only. Older clients may lack this table."""
    if not owner or not tids:
        return {}
    ids = tuple(tids)
    marks = ",".join("?" for _ in ids)
    try:
        with closing(threads._db(threads._home(), timeout=.05)) as db:
            db.set_progress_handler(lambda: 1, 350000)
            rows = db.execute(f"""SELECT t.id, t.creator_user_id, t.creator_account_id,
                r.first_unread_turn, r.last_published_turn
                FROM threads AS t JOIN thread_read_receipts AS r ON r.thread_id=t.id
                WHERE t.archived=0 AND t.id IN ({marks})""", ids)
            return {tid: Boundary(first, last) for tid, user, account, first, last in rows
                    if fingerprint(user, account) == owner and _valid(last)
                    and (first is None or _valid(first))}
    except (OSError, sqlite3.Error, ValueError, TypeError, RuntimeError):
        return {}

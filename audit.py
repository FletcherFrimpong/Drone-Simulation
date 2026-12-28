"""The audit log: who asked any drone to do what, and what came of it, one JSON line per event in audit.log.

UK search teams keep paperwork for every flight, and the police need to know who tasked what. So every decision on a
phone's task (picture.py), every cockpit command, goto, search request, approval, refusal and stop (steer.py,
search_run.py), each time the sticks take over, battery swaps, changes of place and finds confirmed or called false
are written here as they happen:

    {"t": 1766832000.123, "time": "2026-12-27T10:40:00.123Z", "kind": "command", "drone": 0, "name": "land", "by": "Kwaw"}

flightlog.py turns the log into one record per flight. picture.py serves the last lines at GET /audit (this Mac only).

Only names are written (a phone's certificate name, the operator name the cockpit page asks for), never a secret,
a key or a certificate's contents. record() never raises: a full disk must not stop a Land.

Nothing is written until the program that owns the log calls start() (steer.py and picture.py do, when run): the
tests import those programs and drive them, and their made-up flights must never reach the real record.
"""
import json
import os
import sys
import threading
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

FILE = Path(__file__).parent / "audit.log"     # *.log is never committed
LOG = None                                     # where record() writes; None until start()
LONGEST = 400                                  # characters: a longer text field (a chat line) is cut short
_lock = threading.Lock()
_complained = False


def start(path=FILE):
    """Turns the log on, writing to path. Called once by each program that records (steer.py, picture.py)."""
    global LOG
    if Path(path) == FILE and "unittest" in sys.modules:   # a test imported steer.py or picture.py: keep the real log clean
        path = Path(tempfile.gettempdir()) / f"audit-test-{os.getpid()}.log"
    LOG = Path(path)


def stamp(t):
    """A time as ISO 8601 UTC with milliseconds, as the TAK apps write it."""
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _plain(value):
    """A field's value as something JSON can hold, short enough for one line."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return round(value, 7) if value == value and abs(value) != float("inf") else None
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value[:50]]
    if isinstance(value, dict):
        return {str(k)[:40]: _plain(v) for k, v in list(value.items())[:30]}
    return str(value)[:LONGEST]


def record(kind, /, **fields):
    """Adds one event to the log: {"t", "time", "kind", **fields}. Safe from any thread and any process (one append
    per line). Never raises; a failure is said once on stderr. Returns the line written (a dict), or None."""
    global _complained
    try:
        now = time.time()
        line = {"t": round(now, 3), "time": stamp(now), "kind": str(kind)[:40],
                **{str(k)[:40]: _plain(v) for k, v in fields.items() if k not in ("t", "time", "kind")}}
        if LOG is None:
            return line
        data = (json.dumps(line, ensure_ascii=False) + "\n").encode()
        with _lock:
            # O_APPEND with one write per line: steer.py (one per drone) and picture.py all add to the same file
            fd = os.open(LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
        return line
    except Exception as e:                      # never let the log stop the thing being logged
        if not _complained:
            _complained = True
            print(f"  audit log: could not write ({type(e).__name__}: {e}); carrying on without it", file=sys.stderr, flush=True)
        return None


def read(since=None, kinds=None, last=None, path=None):
    """The log's events as dicts, oldest first: only those at or after `since` (unix time), of the given kinds, and
    only the `last` few if asked. A line that cannot be read (cut short by a crash) is skipped."""
    path = Path(path or LOG or FILE)
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    kinds = set(kinds) if kinds else None
    out = []
    for text in lines:
        try:
            event = json.loads(text)
        except ValueError:
            continue
        if not isinstance(event, dict) or not isinstance(event.get("t"), (int, float)):
            continue
        if (since is None or event["t"] >= since) and (kinds is None or event.get("kind") in kinds):
            out.append(event)
    return out[-last:] if last else out


def watch_marks(hub):
    """Records every find confirmed or called false, from a phone's chat or the cockpit: both go through the finds
    hub's mark(n, state, by, now) (tak_finds.FindsHub), which this wraps. Returns the hub."""
    plain = hub.mark

    def mark(n, state, by, *rest, **named):
        out = plain(n, state, by, *rest, **named)
        found = out[0] if isinstance(out, tuple) and out else None
        if found is not None:
            record("find", n=n, state=state, by=by, drone=getattr(found, "drone", None),
                   lat=getattr(found, "lat", None), lon=getattr(found, "lon", None),
                   find_kind=getattr(found, "kind", "person"))
        return out
    hub.mark = mark
    return hub

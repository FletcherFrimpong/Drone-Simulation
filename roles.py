"""The role chain: who may ask a drone for a task from a phone, and who may approve a search in the cockpit.

certs/roles.txt (optional; certs/ is never committed), one person per line, the certificate name then their roles:

    kwaw      requester approver
    ama       requester               # may task the drones from iTAK, may not approve a search
    duty-inspector approver           # may approve searches in the cockpit only

- requester: may send tasks from a phone (GOTO markers, chat commands, SEARCH shapes) and confirm finds by chat.
- approver: may press Approve on a search in the cockpit, under the name the cockpit page asks for.

Searches are still approved only in the cockpit, never from a phone. Without roles.txt nothing changes: the people in
certs/taskers.txt may task, and anyone at the cockpit may approve (tak_tasking.py). The file is read on every use, so
an edit applies at once.

The approver's name is typed into the cockpit page, which only this Mac can open: it records who said they approved,
it is not a login. A requester is proven by the phone's certificate; an approver is trusted to be who they typed.
"""
from pathlib import Path

ROLES = Path(__file__).parent / "certs" / "roles.txt"
KNOWN = ("requester", "approver")


def load(path=None):
    """{name: {roles}} from roles.txt, or None when there is no file (the older taskers.txt rules then apply).
    Words after # are notes; unknown role words are ignored."""
    try:
        lines = Path(path or ROLES).read_text().splitlines()
    except OSError:
        return None
    people = {}
    for line in lines:
        words = line.split("#")[0].split()
        if words:
            people.setdefault(words[0], set()).update(w.lower() for w in words[1:] if w.lower() in KNOWN)
    return people


def requesters(path=None):
    """The names that may task a drone from a phone, or None when there is no roles.txt."""
    people = load(path)
    return None if people is None else {name for name, roles in people.items() if "requester" in roles}


def approve_refusal(by, path=None):
    """Why `by` (the cockpit operator's name) may not approve a search, or None. Always None without roles.txt."""
    people = load(path)
    if people is None:
        return None
    if "approver" not in people.get((by or "").strip(), set()):
        return f"only an approver in certs/roles.txt may approve a search ({by or 'nobody'} is not one): " \
               "reload the cockpit page to enter your name"
    return None

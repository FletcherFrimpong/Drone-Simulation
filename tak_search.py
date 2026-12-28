"""A search on the team's phones: the planned lines, the area the camera has covered so far, and GeoChat news to the
person who asked for it (approved, done, stopped). picture.py asks steer.py's GET /search each second and hands the
answer to Feed.update, which gives back the CoT events to send. Nothing here moves the drone.

- the plan: one open line (u-d-f) through the waypoints in flying order, uid <drone uid>.search.plan, amber, at the
  search height, sent while the search waits for approval and while it flies.
- the covered area: steer.py merges the cells seen into a few rectangles (search_run.patches); each is a pale green
  see-through outline (u-d-f, closed), uid <drone uid>.search.covered.<n>, redrawn every few seconds while flying.
- when the search ends the plan and the covered patches are taken off the phones (t-x-d-d): drawings do not go away
  when stale. In their place, if the search flew, the area searched is left as a "cleared" sector: the drawn shape as
  a closed, filled outline (u-d-f), uid <drone uid>.search.cleared.<search id>, shaded by its probability of detection
  (pod.py: green >= 0.8, amber 0.5 to 0.8, red < 0.5) and labelled "Cleared 78% POD". It stays for 12 hours (then it is
  taken off), until a later search covers the same area (that search's sector replaces it; one over the same shape
  shows the cumulative POD of both), or until the place changes.
The shapes are kept in picture.py's own shapes table, so a phone that joins late gets them and they are deleted with
the rest when the place changes or the hub closes.
"""
import json
import urllib.request
from xml.sax.saxutils import escape, quoteattr

import pod
import tak_shapes
import tak_tasking
from tak_shapes import argb, head, ll, style

STEER = "http://127.0.0.1:8091"
LIVE = ("PENDING", "APPROVED", "FLYING")
PLAN_COLOUR = argb(255, 255, 200, 0)          # amber, like the drone's route
COVER_LINE = argb(160, 90, 230, 130)          # pale green
COVER_FILL = argb(60, 90, 230, 130)           # mostly see-through: the map stays readable underneath
PLAN_EVERY = 20                               # seconds between resends of the plan (its stale time is 60)
COVER_EVERY = 4                               # seconds between redraws of the covered area
STALE = 60
ENDED = ("DONE", "STOPPED", "FAILED")         # a search that ended after flying leaves a cleared sector
KEEP_CLEARED = 12 * 3600                      # seconds a cleared sector stays on the phones (and its stale time)
REPLACES = 0.5                                # a newer sector covering this much of an older one replaces it
SAME_AREA = 0.9                               # each covering this much of the other: the same area searched again
CLEARED = {}                                  # uid -> {polygon, pod, ended}: every drone's sectors, shared by the Feeds
SHADE = {"good": (60, 200, 90), "fair": (255, 176, 46), "poor": (255, 90, 77)}   # green, amber, red


def fetch(base=STEER, opener=urllib.request.urlopen):
    """steer.py's GET /search as a dict; None when steer.py is not answering or is too old to know searches."""
    try:
        with opener(base + "/search", timeout=2) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return None


def plan_line(waypoints, hae, now, base_uid=tak_shapes.DRONE_UID, name="SEARCH"):
    """The search's planned path: an open line through [(lat, lon)], at hae metres (ellipsoid). None if under 2."""
    if len(waypoints) < 2:
        return None
    if tuple(waypoints[0]) == tuple(waypoints[-1]):   # a line that ends where it began would be read as closed
        waypoints = waypoints[:-1]
    links = "".join(f'<link point="{ll(lat, lon, hae)}"/>' for lat, lon in waypoints)
    return (head(f"{base_uid}.search.plan", "u-d-f", now, STALE, *waypoints[0], hae)
            + f'<detail>{links}<contact callsign={quoteattr(name + " plan")}/>' + style(PLAN_COLOUR, weight=2.0)
            + '<remarks>the drone\'s planned search path</remarks></detail></event>')


def covered_patch(corners, n, hae, now, base_uid=tak_shapes.DRONE_UID):
    """One covered rectangle [(lat, lon)] x 4 as a closed, filled outline (the first corner repeated closes it)."""
    links = "".join(f'<link point="{ll(lat, lon, hae)}"/>' for lat, lon in [*corners, corners[0]])
    lat = sum(c[0] for c in corners) / len(corners)
    lon = sum(c[1] for c in corners) / len(corners)
    return (head(f"{base_uid}.search.covered.{n}", "u-d-f", now, STALE, lat, lon, hae)
            + f'<detail>{links}<contact callsign="Searched"/>' + style(COVER_LINE, COVER_FILL, weight=1.0)
            + '<remarks>the drone\'s camera has seen this</remarks></detail></event>')


def cleared_area(polygon, p, hae, now, uid, name="SEARCH", remarks=""):
    """A searched sector [(lat, lon)] as a closed, filled outline shaded by its POD p, labelled "Cleared 78% POD"."""
    red, green, blue = SHADE[pod.grade(p)]
    links = "".join(f'<link point="{ll(lat, lon, hae)}"/>' for lat, lon in [*polygon, polygon[0]])
    lat = sum(c[0] for c in polygon) / len(polygon)
    lon = sum(c[1] for c in polygon) / len(polygon)
    label = f"Cleared {p * 100:.0f}% POD"
    return (head(uid, "u-d-f", now, KEEP_CLEARED, lat, lon, hae)
            + f'<detail>{links}<contact callsign={quoteattr(label)}/>'
            + style(argb(230, red, green, blue), argb(70, red, green, blue), weight=2.0, labels=True)
            + f'<remarks>{escape(remarks or name)}</remarks></detail></event>')


def _inside(polygon, lat, lon):
    """Whether (lat, lon) is inside polygon [(lat, lon)] (ray casting; flat is fine across a search area)."""
    hit = False
    for (a0, o0), (a1, o1) in zip(polygon, polygon[1:] + polygon[:1]):
        if (a0 > lat) != (a1 > lat) and lon < o0 + (lat - a0) * (o1 - o0) / (a1 - a0):
            hit = not hit
    return hit


def share(a, b, grid=12):
    """Roughly how much of polygon a (0..1) lies inside polygon b: the part of a grid over a that falls in both."""
    lats, lons = [p[0] for p in a], [p[1] for p in a]
    points = [(min(lats) + (i + 0.5) / grid * (max(lats) - min(lats)), min(lons) + (j + 0.5) / grid * (max(lons) - min(lons)))
              for i in range(grid) for j in range(grid)]
    points = [q for q in points if _inside(a, *q)] or [(sum(lats) / len(a), sum(lons) / len(a))]
    return sum(_inside(b, *q) for q in points) / len(points)


def results(s):
    """How far a search got, for the news: "100% flown, 97% covered, POD 0.78, lines 14 m apart (20% overlap)"."""
    p, plan = s.get("progress") or {}, s.get("plan") or {}
    out = [f"{min(p['index'], p['waypoints']) / p['waypoints'] * 100:.0f}% flown"] if p.get("waypoints") else []
    out.append(f"{(p.get('covered') or 0) * 100:.0f}% covered")
    if s.get("pod") is not None:
        out.append(f"POD {s['pod']:.2f}")
    if plan.get("spacing_m"):
        lap = f" ({s['overlap'] * 100:.0f}% overlap)" if s.get("overlap") is not None else ""
        out.append(f"lines {plan['spacing_m']:.0f} m apart{lap}")
    return ", ".join(out)


def news(s):
    """What to tell the person who asked, for a search's state (None: nothing new to say)."""
    name = s.get("name") or "SEARCH"
    covered = results(s)
    state = s.get("state")
    if state in ("APPROVED", "FLYING"):
        return f"Search '{name}' approved by {s.get('approved_by') or 'the cockpit'}: flying {(s.get('progress') or {}).get('passes', '?')} passes now."
    if state == "DONE":
        return f"Search '{name}' done: {covered}."
    if state in ("STOPPED", "FAILED"):
        return f"Search '{name}' {state.lower()}: {s.get('reason') or 'no reason given'}. {covered}."
    if state == "REFUSED":
        return f"Search '{name}' not flown: {s.get('reason') or 'refused in the cockpit'}."
    return None


class Feed:
    """Turns GET /search answers into CoT events for the phones. shapes: picture.py's {uid: (xml, when sent)}."""

    def __init__(self, shapes, drone_uid=tak_shapes.DRONE_UID, drone_callsign=tak_tasking.DRONE_CALLSIGN, cleared=None):
        self.shapes, self.uid, self.callsign = shapes, drone_uid, drone_callsign
        self.cleared = CLEARED if cleared is None else cleared   # shared, so one drone's sector can replace another's
        self.drawn = set()         # searches whose cleared sector has been drawn
        self.said = None           # (search id, "start" or "end") last announced; None until the first answer
        self.sent = {}             # uid -> when it was last sent
        self.plan_id = None        # the search whose plan is on the phones

    def mine(self):
        """This drone's plan and covered patches (not its cleared sectors, which outlive the search)."""
        return [u for u in self.shapes if u.startswith(self.uid + ".search.") and ".search.cleared." not in u]

    def update(self, status, tel, geoid, now):
        """The events to send now. status: GET /search (None when steer.py did not answer: nothing changes)."""
        if status is None:
            return []
        s, out = status.get("search"), self.prune(now)
        if self.said is None:      # just started: do not repeat news of a search that ended before
            self.said = (s["id"], "end") if s and s.get("state") not in LIVE else ("", "")
        if s:
            out += self.chat(s, tel, now)
        tel = tel or {}
        ground = (tel["amsl"] - tel.get("height", 0.0) + geoid) if tel.get("amsl") is not None else geoid
        if not s or s.get("state") not in LIVE:
            for uid in self.mine():
                self.shapes.pop(uid)
                out.append(tak_shapes.delete_event(uid, now))
            return out + (self.clear(s, ground, now) if s else [])
        hae = ground + (s.get("height") or 0.0)
        plan_uid = f"{self.uid}.search.plan"
        if plan_uid not in self.shapes or s.get("id") != self.plan_id or now - self.sent.get(plan_uid, 0) >= PLAN_EVERY:
            xml = plan_line([tuple(w) for w in s["plan"]["waypoints"]], hae, now, self.uid, s.get("name") or "SEARCH")
            self.plan_id = s.get("id")
            if xml:
                self.shapes[plan_uid], self.sent[plan_uid] = (xml, now), now
                out.append(xml)
        if s.get("state") == "FLYING" and now - self.sent.get("covered", 0) >= COVER_EVERY:
            self.sent["covered"] = now
            patches = status.get("covered") or []
            for n, corners in enumerate(patches):
                uid = f"{self.uid}.search.covered.{n}"
                xml = covered_patch([tuple(c) for c in corners], n, ground, now, self.uid)
                self.shapes[uid] = (xml, now)
                out.append(xml)
            for uid in self.mine():                    # fewer patches than last time: the extra ones come off
                if ".search.covered." in uid and int(uid.rsplit(".", 1)[1]) >= len(patches):
                    self.shapes.pop(uid)
                    out.append(tak_shapes.delete_event(uid, now))
        return out

    def prune(self, now):
        """Cleared sectors past their 12 hours come off the phones; ones the hub has dropped (the place changed) are
        forgotten."""
        out = []
        for uid, c in list(self.cleared.items()):
            if uid not in self.shapes:
                self.cleared.pop(uid)
            elif now - c["ended"] > KEEP_CLEARED:
                self.cleared.pop(uid)
                self.shapes.pop(uid)
                out.append(tak_shapes.delete_event(uid, now))
        return out

    def clear(self, s, hae, now):
        """Once a search that flew has ended: its cleared sector, replacing older sectors it covers (any drone's)."""
        sid, p, ended = s.get("id"), s.get("pod"), (s.get("times") or {}).get("ended") or now
        if s.get("state") not in ENDED or p is None or sid in self.drawn or now - ended > KEEP_CLEARED:
            return []
        self.drawn.add(sid)
        polygon, out, before = [tuple(c[:2]) for c in s["polygon"]], [], []
        for uid, c in list(self.cleared.items()):
            covered = share(c["polygon"], polygon)
            if uid in self.shapes and covered >= REPLACES:
                if covered >= SAME_AREA and share(polygon, c["polygon"]) >= SAME_AREA:
                    before.append(c["pod"])              # the same area searched again: the PODs add up
                self.cleared.pop(uid)
                self.shapes.pop(uid)
                out.append(tak_shapes.delete_event(uid, now))
        total = pod.cumulative(p, *before)
        name = s.get("name") or "SEARCH"
        again = f" (searched {len(before) + 1} times: this search alone POD {p:.2f})" if before else ""
        remarks = f"Search '{name}' {s['state'].lower()}: {results(s)}{again}. POD is the chance a person here would have been seen."
        uid = f"{self.uid}.search.cleared.{sid}"
        xml = cleared_area(polygon, total, hae, now, uid, name, remarks)
        self.shapes[uid] = (xml, now)
        self.cleared[uid] = {"polygon": polygon, "pod": total, "ended": ended}
        return out + [xml]

    def chat(self, s, tel, now):
        """GeoChat to the person who asked, once when the search starts flying and once when it ends."""
        stage = "start" if s.get("state") in ("APPROVED", "FLYING") else "end" if s.get("state") not in LIVE else None
        if stage is None or self.said == (s.get("id"), stage) or (stage == "start" and self.said == (s.get("id"), "end")):
            return []
        self.said = (s.get("id"), stage)
        text = news(s)
        if not text:
            return []
        at = (tel["lat"], tel["lon"]) if tel and tel.get("lat") is not None else None
        to = s.get("reply_to") or tak_tasking.ALL_CHAT
        callsign = s.get("callsign") if s.get("callsign") not in (None, "?") else None
        return [tak_tasking.chat_reply(to, text, now, callsign, at, drone_uid=self.uid, drone_callsign=self.callsign)]

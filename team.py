"""The team, as the cockpit sees it: everyone connected with iTAK, ATAK or WinTAK, and the team's GeoChat.

Pure helpers, no network: picture.py (the TAK hub) feeds every CoT event a phone sends into a TeamBook, and the
cockpit reads TeamBook.snapshot() as JSON. The cockpit's own chat lines go out to the phones as chat_event() XML.

What a TAK app sends about its user (its "self" report, a few times a minute, type a-f-G-U-C or similar):

    <event version="2.0" uid="ANDROID-7f3c..." type="a-f-G-U-C" how="m-g" time=... start=... stale=...>
      <point lat="57.1561" lon="-2.0802" hae="61.3" ce="9.9" le="9999999"/>
      <detail>
        <contact callsign="KWAW" endpoint="*:-1:stcp"/>      the name shown on the map; how to reach the phone
        <__group name="Cyan" role="Team Lead"/>             team colour and role (ATAK: Settings > My Preferences)
        <takv device="iPhone15,3" platform="iTAK" os="18.2" version="2.12.3"/>    which app and phone
        <status battery="84"/>                              the phone's battery, %
        <track course="212.0" speed="1.4"/>                 degrees from true north, m/s
        <precisionlocation altsrc="GPS" geopointsrc="GPS"/>
        <uid Droid="KWAW"/>
      </detail>
    </event>

A GeoChat line (type b-t-f; "b-t-f-d" and "b-t-f-r" are delivered and read receipts, not lines), as ATAK-CIV's
GeoChatService.java writes it, to the room every phone listens to, "All Chat Rooms":

    <event version="2.0" uid="GeoChat.<sender uid>.All Chat Rooms.<message id>" type="b-t-f" how="h-g-i-g-o" ...>
      <point .../>                                          where the sender was
      <detail>
        <__chat parent="RootContactGroup" groupOwner="false" messageId="<message id>"
                chatroom="All Chat Rooms" id="All Chat Rooms" senderCallsign="KWAW">
          <chatgrp uid0="<sender uid>" uid1="All Chat Rooms" id="All Chat Rooms"/>
        </__chat>
        <link uid="<sender uid>" type="a-f-G-U-C" relation="p-p"/>
        <remarks source="BAO.F.ATAK.<sender uid>" to="All Chat Rooms" time="...">the message</remarks>
      </detail>
    </event>
"""
import re
import threading
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from xml.sax.saxutils import escape, quoteattr

ALL_CHAT = "All Chat Rooms"         # ATAK-CIV GeoChatService.DEFAULT_CHATROOM_NAME: the room every TAK app shows
CHAT_KEEP = 50                      # chat lines the cockpit keeps
CHAT_MAX = 300                      # characters in one line from the cockpit
CHAT_STALE = 24 * 3600              # ATAK marks its own chat events stale a day ahead (GeoChatService: addDays(1))
PERSON_DEFAULT_STALE = 120          # a report without a readable stale time is believed for this long
PERSON_MAX_AGE = 15 * 60            # nobody is shown longer than this after their last report, whatever stale says

# TAK's 14 team colours (Meshtastic's atak.proto, enum Team; the names ATAK's "Team" setting offers), as CSS colours
# close to how ATAK draws them. Cyan is ATAK's default.
TEAM_COLOURS = {
    "white": "#ffffff", "yellow": "#ffff00", "orange": "#ff8000", "magenta": "#ff00ff", "red": "#ff0000",
    "maroon": "#800000", "purple": "#800080", "dark blue": "#00008b", "blue": "#0000ff", "cyan": "#00ffff",
    "teal": "#008080", "green": "#00ff00", "dark green": "#006400", "brown": "#8b4513",
}
DEFAULT_TEAM = "Cyan"
# ATAK's roles and the letters ATAK puts in the middle of the person's dot (ATAK-CIV user guide)
ROLES = {"Team Member": "", "Team Lead": "TL", "HQ": "HQ", "Sniper": "S", "Medic": "+",
         "Forward Observer": "FO", "RTO": "R", "K9": "K9"}
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def stamp(t):
    """A time as CoT writes it: UTC, ISO 8601, milliseconds, a Z on the end."""
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_time(text):
    """CoT's UTC time stamp as seconds since 1970; None if it cannot be read."""
    if not text:
        return None
    try:
        t = text.strip().rstrip("Z")
        if "." in t:
            whole, frac = t.split(".", 1)
            t = f"{whole}.{(frac + '000000')[:6]}"
            return datetime.strptime(t, "%Y-%m-%dT%H:%M:%S.%f").replace(tzinfo=timezone.utc).timestamp()
        return datetime.strptime(t, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except (ValueError, AttributeError):
        return None


def _event(xml_text):
    """The <event> element, or None for anything that is not one CoT event (or tries XML entity tricks)."""
    if not xml_text or "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:
        return None
    try:
        ev = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    return ev if ev.tag == "event" else None


def _float(value, lo=None, hi=None):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v or (lo is not None and v < lo) or (hi is not None and v > hi):
        return None
    return v


def _clean(text, limit):
    return CONTROL.sub("", str(text or "")).strip()[:limit]


def team_colour(name):
    """A TAK team's name ("Cyan", "Dark Blue", "dark_blue") as a CSS colour; ATAK's default Cyan if unknown."""
    key = str(name or "").strip().lower().replace("_", " ")
    return TEAM_COLOURS.get(key, TEAM_COLOURS["cyan"])


def role_letters(role):
    """The letters ATAK draws in a person's dot for their role: "TL" for Team Lead, "" for a Team Member."""
    return ROLES.get(str(role or "").strip(), "")


def parse_contact(xml_text):
    """A TAK app's report of its own user, as a dict:
    {uid, callsign, team, role, lat, lon, hae, battery, device, time, stale, course, speed, platform, endpoint}.
    None for anything else: a ping, a chat line, a marker someone dropped (markers carry no <__group> or <takv>)."""
    ev = _event(xml_text)
    if ev is None:
        return None
    kind = ev.get("type", "")
    detail, point = ev.find("detail"), ev.find("point")
    if not kind.startswith("a-") or detail is None or point is None:
        return None
    contact, group, takv = detail.find("contact"), detail.find("__group"), detail.find("takv")
    # a person is an atom with a contact and either a team or a TAK app behind it; a dropped marker has neither
    if contact is None or (group is None and takv is None):
        return None
    lat, lon = _float(point.get("lat"), -90, 90), _float(point.get("lon"), -180, 180)
    if lat is None or lon is None or (lat == 0 and lon == 0):
        return None
    hae = _float(point.get("hae"))
    status, track = detail.find("status"), detail.find("track")
    battery = _float(status.get("battery"), 0, 100) if status is not None else None
    device = None
    if takv is not None:
        device = " · ".join(_clean(takv.get(k), 40) for k in ("platform", "device") if takv.get(k)) or None
    uid = _clean(ev.get("uid"), 120)
    if not uid:
        return None
    return {
        "uid": uid,
        "callsign": _clean(contact.get("callsign"), 40) or uid,
        "team": _clean(group.get("name"), 20) if group is not None and group.get("name") else DEFAULT_TEAM,
        "role": _clean(group.get("role"), 30) if group is not None and group.get("role") else "Team Member",
        "lat": lat, "lon": lon, "hae": None if hae is None or hae >= 9999999 else hae,
        "battery": None if battery is None else int(round(battery)),
        "device": device,
        "platform": _clean(takv.get("platform"), 30) if takv is not None else None,
        "endpoint": _clean(contact.get("endpoint"), 60) or None,
        "course": _float(track.get("course"), 0, 360) if track is not None else None,
        "speed": _float(track.get("speed"), 0) if track is not None else None,
        "time": parse_time(ev.get("time")),
        "stale": parse_time(ev.get("stale")),
        "type": kind,
    }


def parse_chat(xml_text):
    """A GeoChat line (type b-t-f) as {id, from, from_uid, room, text, time}; None for anything else, receipts
    (b-t-f-d, b-t-f-r) included."""
    ev = _event(xml_text)
    if ev is None or ev.get("type") != "b-t-f":
        return None
    detail = ev.find("detail")
    if detail is None:
        return None
    chat, link, remarks = detail.find("__chat"), detail.find("link"), detail.find("remarks")
    text = _clean(remarks.text if remarks is not None else "", 1000)
    if chat is None or not text:
        return None
    uid = ev.get("uid", "")
    parts = uid.split(".")                      # GeoChat.<sender uid>.<room>.<message id>
    grp = chat.find("chatgrp")
    sender_uid = (link.get("uid") if link is not None else None) or \
        (grp.get("uid0") if grp is not None else None) or (parts[1] if len(parts) >= 4 else "")
    return {
        "id": _clean(chat.get("messageId") or (parts[-1] if len(parts) >= 4 else uid), 80),
        "from": _clean(chat.get("senderCallsign"), 40) or _clean(sender_uid, 40) or "?",
        "from_uid": _clean(sender_uid, 120),
        "room": _clean(chat.get("chatroom") or chat.get("id"), 60) or ALL_CHAT,
        "text": text,
        "time": parse_time((remarks.get("time") if remarks is not None else None) or ev.get("time")),
    }


def chat_event(text, sender_uid, sender_callsign, now, lat=None, lon=None, hae=None, message_id=None, to=None):
    """One line from the cockpit to the whole team ("All Chat Rooms"), as CoT XML, laid out as ATAK-CIV's
    GeoChatService writes its own. lat/lon: where the sender is (the drone, say); unknown is sent as 0,0 with
    TAK's "no idea" error of 9999999 m, which the apps accept for chat.
    to: (uid, callsign) of one person for a direct message, as iTAK / ATAK write one: the room is their callsign,
    chatgrp's uid1 is their uid, and <marti><dest callsign=.../></marti> tells a TAK server who it is for."""
    text = _clean(text, CHAT_MAX)
    if not text:
        raise ValueError("empty message")
    message_id = message_id or str(uuid.uuid4())
    if to:
        return direct_chat_event(text, sender_uid, sender_callsign, now, to, lat, lon, hae, message_id)
    if lat is not None and lon is not None:
        point = (f'<point lat="{float(lat):.7f}" lon="{float(lon):.7f}" '
                 f'hae="{float(hae) if hae is not None else 9999999.0:.1f}" ce="10.0" le="9999999.0"/>')
    else:
        point = '<point lat="0.0" lon="0.0" hae="9999999.0" ce="9999999.0" le="9999999.0"/>'
    room = ALL_CHAT
    return (f'<event version="2.0" uid={quoteattr(f"GeoChat.{sender_uid}.{room}.{message_id}")} type="b-t-f" '
            f'how="h-g-i-g-o" time="{stamp(now)}" start="{stamp(now)}" stale="{stamp(now + CHAT_STALE)}">'
            f'{point}<detail>'
            f'<__chat parent="RootContactGroup" groupOwner="false" messageId={quoteattr(message_id)} '
            f'chatroom={quoteattr(room)} id={quoteattr(room)} senderCallsign={quoteattr(sender_callsign)}>'
            f'<chatgrp uid0={quoteattr(sender_uid)} uid1={quoteattr(room)} id={quoteattr(room)}/></__chat>'
            f'<link uid={quoteattr(sender_uid)} type="a-f-G-U-C" relation="p-p"/>'
            f'<remarks source={quoteattr(f"BAO.F.ATAK.{sender_uid}")} to={quoteattr(room)} '
            f'time="{stamp(now)}">{escape(text)}</remarks></detail></event>')


def _point(lat, lon, hae):
    if lat is not None and lon is not None:
        return (f'<point lat="{float(lat):.7f}" lon="{float(lon):.7f}" '
                f'hae="{float(hae) if hae is not None else 9999999.0:.1f}" ce="10.0" le="9999999.0"/>')
    return '<point lat="0.0" lon="0.0" hae="9999999.0" ce="9999999.0" le="9999999.0"/>'


def direct_chat_event(text, sender_uid, sender_callsign, now, to, lat=None, lon=None, hae=None, message_id=None):
    """A GeoChat line to one person (to: (uid, callsign)), as iTAK / ATAK send a direct message (chat_event(to=...))."""
    text = _clean(text, CHAT_MAX)
    uid, callsign = _clean(to[0], 120), _clean(to[1], 40)
    if not text or not uid or not callsign:
        raise ValueError("empty message, or nobody to send it to")
    message_id = message_id or str(uuid.uuid4())
    return (f'<event version="2.0" uid={quoteattr(f"GeoChat.{sender_uid}.{uid}.{message_id}")} type="b-t-f" '
            f'how="h-g-i-g-o" time="{stamp(now)}" start="{stamp(now)}" stale="{stamp(now + CHAT_STALE)}">'
            f'{_point(lat, lon, hae)}<detail>'
            f'<__chat parent="RootContactGroup" groupOwner="false" messageId={quoteattr(message_id)} '
            f'chatroom={quoteattr(callsign)} id={quoteattr(uid)} senderCallsign={quoteattr(sender_callsign)}>'
            f'<chatgrp uid0={quoteattr(sender_uid)} uid1={quoteattr(uid)} id={quoteattr(uid)}/></__chat>'
            f'<link uid={quoteattr(sender_uid)} type="a-f-G-U-C" relation="p-p"/>'
            f'<remarks source={quoteattr(f"BAO.F.ATAK.{sender_uid}")} to={quoteattr(uid)} '
            f'time="{stamp(now)}">{escape(text)}</remarks>'
            f'<marti><dest callsign={quoteattr(callsign)}/></marti></detail></event>')


ALERT_UID = "cmd.alert"              # the command view's "Alert all": one uid, so a cancel takes the same alert off
ALERT_CALLSIGN = "Command"
ALERT_STALE = 30 * 60                # an alert nobody cancels lapses on the phones after half an hour


def alert_event(cancel, now, lat, lon, text=""):
    """The command view's emergency to every phone, as iTAK / ATAK's own Emergency button sends one: b-a-o-tbl
    ("911 Alert") with <emergency type="911 Alert">, or b-a-o-can with <emergency cancel="true"> to call it off.
    lat/lon: the command post."""
    text = _clean(text, CHAT_MAX)
    kind = "b-a-o-can" if cancel else "b-a-o-tbl"
    em = (f'<emergency cancel="true">{ALERT_CALLSIGN}</emergency>' if cancel
          else f'<emergency type="911 Alert">{ALERT_CALLSIGN}</emergency>')
    return (f'<event version="2.0" uid="{ALERT_UID}" type="{kind}" how="h-e" time="{stamp(now)}" start="{stamp(now)}" '
            f'stale="{stamp(now + (60 if cancel else ALERT_STALE))}">'
            f'<point lat="{float(lat):.7f}" lon="{float(lon):.7f}" hae="9999999.0" ce="10.0" le="9999999.0"/>'
            f'<detail><link uid="{ALERT_UID}" type="a-f-G-U-C" relation="p-p"/>'
            f'<contact callsign="{ALERT_CALLSIGN}"/>{em}'
            f'{f"<remarks>{escape(text)}</remarks>" if text else ""}</detail></event>')


class TeamBook:
    """The latest report from each person, dropped when it goes stale, and the last CHAT_KEEP chat lines.
    Safe to use from the hub's event loop and its HTTP thread at once."""

    def __init__(self, chat_keep=CHAT_KEEP):
        self.people = {}            # uid -> parse_contact() dict, with "seen" added
        self.chat = []              # oldest first
        self.chat_keep = chat_keep
        self.lock = threading.Lock()

    def add(self, xml_text, now):
        """Take one CoT event from a phone. Returns "person", "chat" or None (not something for the team view)."""
        if 'b-t-f' in xml_text:
            line = parse_chat(xml_text)
            if line:
                self.add_chat(line, now)
                return "chat"
            return None
        person = parse_contact(xml_text)
        if not person:
            return None
        person["seen"] = now
        with self.lock:
            self.people[person["uid"]] = person
        return "person"

    def add_chat(self, line, now, mine=False):
        line = {**line, "time": line.get("time") or now, "mine": mine}
        with self.lock:
            if any(c["id"] == line["id"] for c in self.chat):      # the same line relayed twice
                return False
            self.chat.append(line)
            del self.chat[:-self.chat_keep]
        return True

    def say(self, text, sender_uid, sender_callsign, now, to=None, **where):
        """The cockpit says something to the team (or, with to=(uid, callsign), to one person): returns the CoT XML
        to send, and keeps the line."""
        message_id = str(uuid.uuid4())
        xml = chat_event(text, sender_uid, sender_callsign, now, message_id=message_id, to=to, **where)
        self.add_chat({"id": message_id, "from": sender_callsign, "from_uid": sender_uid,
                       "room": _clean(to[1], 40) if to else ALL_CHAT, **({"to_uid": _clean(to[0], 120)} if to else {}),
                       "text": _clean(text, CHAT_MAX), "time": now}, now, mine=True)
        return xml

    def forget(self, uid):
        with self.lock:
            self.people.pop(uid, None)

    def tidy(self, now):
        with self.lock:
            for uid in [u for u, p in self.people.items() if self.expires(p) < now]:
                del self.people[uid]

    @staticmethod
    def expires(person):
        stale = person.get("stale")
        seen = person["seen"]
        until = stale if stale and stale > seen else seen + PERSON_DEFAULT_STALE
        return min(until, seen + PERSON_MAX_AGE)

    def snapshot(self, now):
        """What GET /team returns: {"people": [...], "chat": [...], "updated": now}."""
        self.tidy(now)
        with self.lock:
            people = sorted(self.people.values(), key=lambda p: (p["callsign"].lower(), p["uid"]))
            out = [{
                "uid": p["uid"], "callsign": p["callsign"], "team": p["team"], "colour": team_colour(p["team"]),
                "role": p["role"], "letters": role_letters(p["role"]),
                "lat": p["lat"], "lon": p["lon"], "hae": p["hae"], "course": p["course"], "speed": p["speed"],
                "battery": p["battery"], "device": p["device"],
                "age": round(max(0.0, now - (p["time"] if p["time"] and p["time"] <= now + 5 else p["seen"])), 1),
                "stale_in": round(self.expires(p) - now, 1),
            } for p in people]
            chat = [dict(c) for c in self.chat]
        return {"people": out, "chat": chat, "updated": now}

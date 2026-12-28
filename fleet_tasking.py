"""Tasking several drones from iTAK: which drone a marker or chat line is for, then that drone's own tak_tasking.Tasker
(with all its safety rules, kept per drone) decides, and picture.py sends the task to THAT drone's cockpit.

How a task finds its drone:
- a marker sent with iTAK's "Send To" to a drone's contact: that drone. A GOTO marker sent to nobody: drone 0.
- a chat message straight to a drone (its own chat room): that drone.
- a chat line in a shared room that starts with a drone's name: "drone2 goto me", "x500-2 land", "drone 2 hold".
  "drone" or "x500" alone means drone 0, as before there were several.
- "all land", "all rtl" (or "all home"), "all hold" in any room or to any drone: every drone. These only make things
  safer, so the per-person "too fast" limit and another person's goto claim do not hold them up; each drone still
  checks it is in the air and that no pilot is steering it from its cockpit, and answers for itself.
"""
import dataclasses
import re
import time
import xml.etree.ElementTree as ET

import drones
import geo
import search_plan
import tak_tasking

ALL = re.compile(r"\s*@?(?:drones?[\s,:]+)?all\b[\s,:]*(\w+(?:\s+home)?)\s*[.!]?\s*$", re.I)
SPLIT = re.compile(r"^\s*SEARCH\s+ALL\b", re.I)   # a shape named SEARCH ALL [height]: shared between every drone
ALL_KINDS = ("land", "home", "hold")          # what "all ..." may ask: only the things that make the sky safer
TRANSIT_STEP = 5.0         # metres: SEARCH ALL flies drone n's hop to its strip n * 5 m higher than the search, so
#                            drones climbing side by side from their parking spots pass one above the other


def aliases(d):
    """The names a shared-room message may start with for drone d: "drone2" / "drone 2" for X500-2 (n = 1); drone 0
    also keeps plain "drone". Its callsign's first word ("X500-2") is added by tak_tasking itself."""
    k = d["n"] + 1
    return (*(("drone",) if d["n"] == 0 else ()), f"drone{k}", f"drone {k}")


def battery_weights(fleet, tels):
    """Each drone's share of a SEARCH ALL area, in proportion to its battery: flying minutes left ("battery_min",
    when steer.py is the battery) if every drone reports them, else percent; None (equal shares) if any drone
    reports neither. Each share is at least a fifth of the fullest drone's, so a near-empty drone's strip is never
    too narrow to plan (which would refuse the whole area); its own battery check then refuses just its strip."""
    for key in ("battery_min", "battery"):
        got = [(tels.get(d["n"]) or {}).get(key) for d in fleet]
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in got) and max(got) > 0:
            return [max(float(v), max(got) / 5) for v in got]
    return None


class FleetTasker:
    """One tak_tasking.Tasker per drone, and the routing in front of them."""

    def __init__(self, allowed=None, centre=None, policy=None, fleet=None):
        self.fleet = fleet or drones.enabled()
        self.allowed, self.centre = allowed, centre
        self.policy = policy or tak_tasking.Policy()
        self.taskers = {d["n"]: tak_tasking.Tasker(allowed, centre, self.policy, d["uid"], d["callsign"], aliases(d)) for d in self.fleet}
        self.seen = {}                       # "all ..." event keys already acted on

    def grow(self, d):
        """A drone launched while the session runs (launcher.py): it gets its own Tasker, as the others did."""
        if d["n"] in self.taskers:
            return
        self.fleet = [*self.fleet, d]
        self.taskers[d["n"]] = tak_tasking.Tasker(self.allowed, self.centre, self.policy, d["uid"], d["callsign"], aliases(d))

    def target(self, xml_text):
        """Which drone an event is for: its n, "all", or None (not a task for any drone)."""
        if "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:
            return None
        try:
            ev = ET.fromstring(xml_text)
        except ET.ParseError:
            return None
        kind, detail = ev.get("type", ""), ev.find("detail")
        if ev.tag != "event" or detail is None:
            return None
        ours = drones.uids()
        if kind == "b-t-f":
            chat, remarks = detail.find("__chat"), detail.find("remarks")
            grp = chat.find("chatgrp") if chat is not None else None
            if chat is None or remarks is None or (grp is not None and grp.get("uid0") in ours):
                return None                  # not chat, or a drone's own answer passed back
            text = (remarks.text or "").strip()
            if ALL.match(text):
                return "all"
            to = {grp.get("uid1") if grp is not None else None, chat.get("id"), remarks.get("to")}
            for d in self.fleet:
                if d["uid"] in to or d["callsign"] in to:
                    return d["n"]
            best = (0, None)                 # the longest name the line starts with: "x500-2" beats "x500"
            for d in self.fleet:
                for name in (*aliases(d), d["callsign"].split()[0]):
                    if re.match(rf"\s*@?{re.escape(name)}\b", text, re.I) and len(name) > best[0]:
                        best = (len(name), d["n"])
            return best[1]
        if kind.startswith("u-d-"):          # a drawn shape (a SEARCH area): to the drone it was sent to, else drone 0
            uid = ev.get("uid", "")
            if any(uid == o or uid.startswith(o + ".") for o in ours):
                return None                  # a drone's own drawing (its search plan, covered area, fence) passed back
            contact = detail.find("contact")
            if contact is not None and SPLIT.match(contact.get("callsign") or ""):
                return "split"
            dests = {x.get("callsign") for x in detail.findall("marti/dest")} | {x.get("uid") for x in detail.findall("marti/dest")}
            for d in self.fleet:
                if d["uid"] in dests or d["callsign"] in dests:
                    return d["n"]
            return 0
        if kind.startswith("b-m-p-"):
            if any(x.get("uid") in ours for x in detail.findall("link")):
                return None                  # a drone's own home or destination marker
            dests = {x.get("callsign") for x in detail.findall("marti/dest")} | {x.get("uid") for x in detail.findall("marti/dest")}
            for d in self.fleet:             # sent to several drones: the lowest-numbered only, never two to one spot
                if d["uid"] in dests or d["callsign"] in dests:
                    return d["n"]
            return 0
        return None

    def handle(self, xml_text, sender, tels, steering, now=None, known=None):
        """[(n, tak_tasking.Outcome)] for each drone the event tasks (empty when it tasks none).
        tels, steering: {n: that drone's /status "tel"} and {n: its "steering"}."""
        now = time.time() if now is None else now
        where = self.target(xml_text)
        if where is None:
            return []
        if where == "all":
            return self.everyone(xml_text, sender, tels, steering, now, known)
        if where == "split":
            return self.shared_search(xml_text, sender, tels, steering, now, known)
        out = self.taskers[where].handle(xml_text, sender, tels.get(where), bool(steering.get(where)), now, known)
        return [(where, out)] if out else []

    def shared_search(self, xml_text, sender, tels, steering, now, known):
        """A SEARCH ALL shape: drone 0's tasker checks it as one search (who, how often, seen before, the whole area),
        then it is cut into one strip per drone (search_plan.split) and each strip is checked again for the drone
        that will fly it. Each drone's search still waits for Approve in that drone's own cockpit."""
        ev = ET.fromstring(xml_text)
        contact = ev.find("detail/contact")
        contact.set("callsign", SPLIT.sub("SEARCH", contact.get("callsign") or "", count=1))   # SEARCH ALL 25 -> SEARCH 25
        first = self.fleet[0]
        whole = self.taskers[0].handle(ET.tostring(ev, encoding="unicode"), sender, tels.get(0), bool(steering.get(0)), now, known)
        if whole is None or not whole.ok or whole.task.kind != "search" or len(self.fleet) < 2:
            return [(first["n"], whole)] if whole else []
        try:
            strips = [p["strip"] for p in search_plan.split(whole.task.polygon, len(self.fleet), whole.task.height,
                                                            weights=battery_weights(self.fleet, tels))]
        except ValueError as e:
            reason = f"Refused: {e}"
            return [(first["n"], dataclasses.replace(whole, ok=False, reason=reason, reply=tak_tasking.chat_reply(
                whole.task.reply_to, reason, now, None, None, drone_uid=first["uid"], drone_callsign=first["callsign"])))]
        allowed = tak_tasking.load_taskers() if self.allowed is None else self.allowed
        centre = self.centre or geo.centre_of(geo.current_place())
        out = []
        for d, strip in zip(self.fleet, strips):
            n, tel = d["n"], tels.get(d["n"])
            task = dataclasses.replace(whole.task, polygon=[tuple(p) for p in strip], transit_offset_m=n * TRANSIT_STEP,
                                       said=f"{whole.task.said} ({d['callsign']}: strip {n + 1} of {len(strips)})"[:80])
            ok, reason = tak_tasking.check(task, tel, bool(steering.get(n)), allowed, centre, self.policy)
            if ok:
                ok, reason = tak_tasking.search_summary(task, self.policy)
            at = (tel["lat"], tel["lon"]) if tel and tel.get("lat") is not None else None
            reply = tak_tasking.chat_reply(task.reply_to, f"Strip {n + 1} of {len(strips)}: {reason}", now,
                                           task.callsign if task.callsign != "?" else None, at,
                                           drone_uid=d["uid"], drone_callsign=d["callsign"])
            out.append((n, tak_tasking.Outcome(task, ok, reason, reply)))
        return out

    def everyone(self, xml_text, sender, tels, steering, now, known):
        """"all land" / "all rtl" / "all hold": the same order to every drone, each checked and answered by that drone."""
        first = self.fleet[0]
        # parse_task gives the sender, reply address, event key and the too-old check; "all" is the name it strips
        task = tak_tasking.parse_task(xml_text, sender, now, known, self.policy, first["uid"], first["callsign"], ("all", "drones all", "drone all"))
        said = ALL.match(ET.fromstring(xml_text).find("detail/remarks").text or "")     # target() has checked it is chat
        kind = tak_tasking.WORDS.get(said.group(1).lower().split()[0]) if said else None
        if said and said.group(1).lower().split()[-1] == "home":
            kind = "home"                    # "all come home", "all go home"
        if task is None or kind not in ALL_KINDS:
            return []
        self.seen = {k: t for k, t in self.seen.items() if now - t < self.policy.max_age * 2}
        if task.key in self.seen:
            return []
        self.seen[task.key] = now
        task = dataclasses.replace(task, kind=kind, problem="")
        allowed = tak_tasking.load_taskers() if self.allowed is None else self.allowed
        centre = self.centre or geo.centre_of(geo.current_place())
        done = []
        for d in self.fleet:
            tel = tels.get(d["n"])
            ok, reason = tak_tasking.check(task, tel, bool(steering.get(d["n"])), allowed, centre, self.policy)
            at = (tel["lat"], tel["lon"]) if tel and tel.get("lat") is not None else None
            reply = tak_tasking.chat_reply(task.reply_to, reason, now, task.callsign if task.callsign != "?" else None, at,
                                           drone_uid=d["uid"], drone_callsign=d["callsign"])
            done.append((d["n"], tak_tasking.Outcome(task, ok, reason, reply)))
        return done

"""Checks for tak_tasking.py: tasking the drone from iTAK markers and GeoChat. No simulator, phone or network needed.

    .venv/bin/python -m unittest discover tests

The CoT samples are shaped like what iTAK and ATAK send: a dropped spot marker (b-m-p-s-m) with the dropper in
<link parent_callsign>, a GeoChat message (b-t-f) with <__chat>, <chatgrp uid0 uid1> and the words in <remarks>.
"""
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import geo  # noqa: E402
import tak_tasking as tt  # noqa: E402

NOW = 1798300000.0
T = tt.stamp(NOW - 2)                       # sent two seconds ago
PHONE = "23131970-4D02-4092-A30A-8A49EBD04AA0"     # an iTAK device uid
CENTRE = geo.Flat(57.1553, -2.078)
AIR = {"lat": 57.1553, "lon": -2.078, "east": 0.0, "north": 0.0, "height": 30.0, "armed": True, "in_air": True,
       "battery": 80, "mode": "HOLD", "amsl": 37.6}
ALLOWED = {"kwaw"}


def marker(name, lat=57.1562, lon=-2.0790, kind="b-m-p-s-m", uid="9405e320-9356-41c4-8449-f46990aa17f8", t=T, extra=""):
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<event version="2.0" uid="{uid}" type="{kind}" time="{t}" start="{t}" stale="{tt.stamp(NOW + 86400)}" how="h-g-i-g-o">'
            f'<point lat="{lat}" lon="{lon}" hae="9999999.0" ce="9999999.0" le="9999999.0"/>'
            f'<detail><status readiness="true"/><archive/>'
            f'<link uid="{PHONE}" production_time="{t}" type="a-f-G-U-C" parent_callsign="Kwaw" relation="p-p"/>'
            f'<contact callsign="{name}"/><remarks/><color argb="-65536"/><precisionlocation altsrc="???"/>'
            f'<usericon iconsetpath="COT_MAPPING_SPOTMAP/b-m-p-s-m/-65536"/>{extra}</detail></event>')


def chat(text, to=tt.DRONE_UID, room=None, sender_uid=PHONE, callsign="Kwaw", t=T, msg="a1b2c3d4"):
    room = room or (tt.DRONE_CALLSIGN if to == tt.DRONE_UID else to)
    return (f'<event version="2.0" uid="GeoChat.{sender_uid}.{to}.{msg}" type="b-t-f" how="h-g-i-g-o" time="{t}" start="{t}" '
            f'stale="{tt.stamp(NOW + 120)}"><point lat="57.1550" lon="-2.0800" hae="9999999.0" ce="9999999.0" le="9999999.0"/>'
            f'<detail><__chat parent="RootContactGroup" groupOwner="false" messageId="{msg}" chatroom="{room}" id="{to}" senderCallsign="{callsign}">'
            f'<chatgrp uid0="{sender_uid}" uid1="{to}" id="{to}"/></__chat>'
            f'<link uid="{sender_uid}" type="a-f-G-U-C" relation="p-p"/>'
            f'<__serverdestination destinations="0.0.0.0:4242:tcp:{sender_uid}"/>'
            f'<remarks source="BAO.F.ATAK.{sender_uid}" to="{to}" time="{t}">{text}</remarks></detail></event>')


def parse(xml, sender="kwaw", **kw):
    return tt.parse_task(xml, sender, NOW, **kw)


class Markers(unittest.TestCase):
    def test_a_marker_named_goto_with_a_height_is_a_goto_there(self):
        task = parse(marker("GOTO 40"))
        self.assertEqual((task.kind, task.lat, task.lon, task.height, task.via), ("goto", 57.1562, -2.0790, 40.0, "marker"))
        self.assertEqual((task.reply_to, task.callsign, task.sender), (PHONE, "Kwaw", "kwaw"))

    def test_goto_names_people_type(self):
        for name, height in (("GOTO", None), ("goto", None), ("Go To 25", 25.0), ("GOTO 60m", 60.0), ("goto at 35 m", 35.0)):
            self.assertEqual(parse(marker(name)).height, height, name)

    def test_ordinary_markers_routes_and_positions_are_not_tasks(self):
        self.assertIsNone(parse(marker("R 1")))
        self.assertIsNone(parse(marker("GOTO the shop")))
        route = (f'<event version="2.0" uid="139a3009" type="b-m-r" how="h-e" time="{T}" start="{T}" stale="{T}">'
                 f'<point lat="57.1564" lon="-2.0758" hae="0.0" ce="0.0" le="0.0"/><detail><contact callsign="GOTO"/>'
                 f'<link uid="d71306c3" callsign="SP" type="b-m-p-w" point="57.1564, -2.0758"/></detail></event>')
        self.assertIsNone(parse(route))
        pli = (f'<event version="2.0" uid="{PHONE}" type="a-f-G-U-C" how="m-g" time="{T}" start="{T}" stale="{T}">'
               f'<point lat="57.1572" lon="-2.0816" hae="108.0" ce="9999999.0" le="9999999.0"/>'
               f'<detail><contact callsign="GOTO" endpoint="*:-1:stcp"/><__group name="Cyan" role="Team Member"/></detail></event>')
        self.assertIsNone(parse(pli))

    def test_a_marker_named_rtl_or_home_flies_home(self):
        self.assertEqual(parse(marker("RTL")).kind, "home")
        self.assertEqual(parse(marker("home")).kind, "home")

    def test_any_marker_sent_to_the_drone_is_a_goto(self):
        task = parse(marker("CP1", kind="b-m-p-w", extra=f'<marti><dest callsign="{tt.DRONE_CALLSIGN}"/></marti>'))
        self.assertEqual((task.kind, task.via), ("goto", "send-to"))

    def test_old_and_hostile_events_are_ignored(self):
        self.assertIsNone(parse(marker("GOTO", t=tt.stamp(NOW - 600))))     # replayed on reconnect
        self.assertIsNone(parse(marker("GOTO", lat=0, lon=0)))
        self.assertIsNone(parse('<!DOCTYPE x [<!ENTITY a "b">]>' + marker("GOTO")))
        self.assertIsNone(parse("<event><broken"))


class Chat(unittest.TestCase):
    def test_a_message_straight_to_the_drone(self):
        task = parse(chat("goto 57.157, -2.08 50"))
        self.assertEqual((task.kind, task.lat, task.lon, task.height, task.via), ("goto", 57.157, -2.08, 50.0, "chat"))
        self.assertEqual((task.reply_to, task.callsign), (PHONE, "Kwaw"))
        for words, kind in (("hold", "hold"), ("Stop", "hold"), ("land", "land"), ("RTL", "home"), ("go home", "home"),
                            ("take off", "takeoff"), ("help", "help")):
            self.assertEqual(parse(chat(words)).kind, kind, words)

    def test_in_a_shared_room_only_messages_naming_the_drone_count(self):
        self.assertIsNone(parse(chat("land", to=tt.ALL_CHAT)))                       # people talking to each other
        self.assertEqual(parse(chat("drone, land", to=tt.ALL_CHAT)).kind, "land")
        self.assertEqual(parse(chat("@X500 hold", to=tt.ALL_CHAT)).kind, "hold")
        self.assertIsNone(parse(chat("hold", to="ANDROID-0000000000000004")))       # a message to another person

    def test_goto_a_callsign_or_me(self):
        known = {"Ewurabena": (57.158, -2.083), PHONE: (57.1555, -2.0785)}
        task = parse(chat("goto ewurabena 45"), known=known)
        self.assertEqual((task.lat, task.lon, task.height), (57.158, -2.083, 45.0))
        self.assertEqual((parse(chat("goto me"), known=known).lat), 57.1555)
        self.assertEqual(parse(chat("goto nobody"), known=known).kind, "unknown")

    def test_words_it_does_not_know_get_help(self):
        task = parse(chat("do a barrel roll"))
        self.assertEqual(task.kind, "unknown")
        ok, reason = tt.check(task, AIR, False, ALLOWED, CENTRE)
        self.assertFalse(ok)
        self.assertIn("goto <lat> <lon>", reason)

    def test_the_drones_own_answers_are_not_tasks(self):
        echoed = tt.chat_reply(tt.ALL_CHAT, "drone land", NOW - 1)
        self.assertIsNone(parse(echoed))


class Rules(unittest.TestCase):
    def ok(self, task, tel=AIR, steering=False, allowed=ALLOWED, **policy):
        return tt.check(task, tel, steering, allowed, CENTRE, tt.Policy(**policy))

    def goto(self, lat=57.1562, lon=-2.0790, height=40.0, sender="kwaw"):
        return tt.Task("goto", sender, "Kwaw", PHONE, lat, lon, height)

    def test_a_goto_inside_every_limit_is_accepted(self):
        ok, reason = self.ok(self.goto())
        self.assertTrue(ok, reason)
        self.assertIn("40 m", reason)
        self.assertIn("north-west", reason)

    def test_only_people_on_the_list_may_task(self):
        self.assertFalse(self.ok(self.goto(), allowed=set())[0])                      # no taskers.txt: nobody
        ok, reason = self.ok(self.goto(sender="mallory"))
        self.assertFalse(ok)
        self.assertIn("mallory", reason)
        self.assertFalse(self.ok(self.goto(sender=None))[0])                          # the plain port, unless listed
        self.assertTrue(self.ok(self.goto(sender=None), allowed={tt.LOCAL})[0])

    def test_a_pilot_in_the_cockpit_always_wins(self):
        for kind in ("goto", "hold", "land", "home"):
            ok, reason = self.ok(tt.Task(kind, "kwaw", lat=57.1562, lon=-2.079, height=40), steering=True)
            self.assertFalse(ok, kind)
            self.assertIn("cockpit", reason)

    def test_only_in_the_air(self):
        ground = {**AIR, "armed": False, "in_air": False, "height": 0.0}
        self.assertFalse(self.ok(self.goto(), tel=ground)[0])
        self.assertFalse(self.ok(tt.Task("land", "kwaw"), tel=ground)[0])
        self.assertFalse(self.ok(self.goto(), tel=None)[0])                          # no link
        self.assertFalse(self.ok(tt.Task("takeoff", "kwaw"), tel=ground)[0])          # phones cannot start the motors...
        self.assertTrue(self.ok(tt.Task("takeoff", "kwaw"), tel=ground, allow_takeoff=True)[0])   # ...unless allowed

    def test_outside_the_fence_or_too_far_is_refused(self):
        north_edge = CENTRE.latlon(0, 9700)                                           # past EDGE_WARN, inside FENCE
        ok, reason = self.ok(self.goto(*north_edge), max_range=20000)
        self.assertFalse(ok)
        self.assertIn("fence", reason)
        ok, reason = self.ok(self.goto(*CENTRE.latlon(2500, 0)))
        self.assertFalse(ok)
        self.assertIn("2.5 km", reason)

    def test_height_limits(self):
        self.assertFalse(self.ok(self.goto(height=5))[0])
        self.assertFalse(self.ok(self.goto(height=200))[0])
        task = self.goto(height=None)
        self.assertTrue(self.ok(task)[0])
        self.assertEqual(tt.goal_height(task, AIR), 30.0)                             # keeps its present height
        self.assertEqual(tt.goal_height(task, {**AIR, "height": 3.0}), 10.0)          # but never below the least

    def test_low_battery_or_busy_drone_only_takes_safe_tasks(self):
        low = {**AIR, "battery": 12}
        self.assertFalse(self.ok(self.goto(), tel=low)[0])
        for kind in ("hold", "land", "home"):
            self.assertTrue(self.ok(tt.Task(kind, "kwaw"), tel=low)[0], kind)
        self.assertFalse(self.ok(self.goto(), tel={**AIR, "mode": "RETURN"})[0])
        self.assertFalse(self.ok(self.goto(), tel={**AIR, "mode": "LAND"})[0])

    def test_the_fence_is_inside_steer_pys(self):
        import steer
        self.assertLessEqual(tt.Policy().edge, steer.EDGE_STOP)
        import picture
        self.assertEqual((tt.DRONE_UID, tt.DRONE_TYPE), (picture.DRONE_UID, picture.DRONE_TYPE))


class TaskerAndReplies(unittest.TestCase):
    def tasker(self, allowed=ALLOWED):
        return tt.Tasker(allowed=allowed, centre=CENTRE)

    def test_every_task_is_answered_by_geochat_to_its_sender(self):
        out = self.tasker().handle(marker("GOTO 40"), "kwaw", AIR, False, NOW)
        self.assertTrue(out.ok, out.reason)
        self.assertEqual(out.height, 40.0)
        ev = ET.fromstring(out.reply)
        self.assertEqual(ev.get("type"), "b-t-f")
        self.assertEqual(ev.find("detail/__chat").get("senderCallsign"), tt.DRONE_CALLSIGN)
        self.assertEqual(ev.find("detail/__chat/chatgrp").get("uid0"), tt.DRONE_UID)
        self.assertEqual(ev.find("detail/__chat/chatgrp").get("uid1"), PHONE)
        self.assertEqual(ev.find("detail/marti/dest").get("callsign"), "Kwaw")
        self.assertEqual(ev.find("detail/remarks").text, out.reason)
        refused = self.tasker(allowed=set()).handle(chat("land"), "stranger", AIR, False, NOW)
        self.assertFalse(refused.ok)
        self.assertIn("not on the drone's tasking list", ET.fromstring(refused.reply).find("detail/remarks").text)
        self.assertIsNone(self.tasker().handle(chat("hello all", to=tt.ALL_CHAT), "kwaw", AIR, False, NOW))

    def test_the_same_event_twice_is_one_task(self):
        t = self.tasker()
        self.assertIsNotNone(t.handle(marker("GOTO 40"), "kwaw", AIR, False, NOW))
        self.assertIsNone(t.handle(marker("GOTO 40"), "kwaw", AIR, False, NOW + 1))

    def test_one_task_every_few_seconds_per_person(self):
        t = self.tasker()
        self.assertTrue(t.handle(chat("hold", msg="m1"), "kwaw", AIR, False, NOW).ok)
        fast = t.handle(chat("land", msg="m2"), "kwaw", AIR, False, NOW + 1)
        self.assertFalse(fast.ok)
        self.assertIn("Too fast", fast.reason)
        self.assertTrue(t.handle(chat("land", msg="m3"), "kwaw", AIR, False, NOW + 6).ok)

    def test_another_persons_goto_is_not_overridden_at_once_but_hold_always_works(self):
        t = self.tasker(allowed={"kwaw", "ewurabena"})
        self.assertTrue(t.handle(marker("GOTO 40"), "kwaw", AIR, False, NOW).ok)
        other = t.handle(chat("goto 57.157 -2.08", msg="m4"), "ewurabena", AIR, False, NOW + 2)
        self.assertFalse(other.ok)
        self.assertIn("kwaw tasked the drone", other.reason)
        self.assertTrue(t.handle(chat("hold", msg="m5"), "ewurabena", AIR, False, NOW + 9).ok)

    def test_replies_escape_text(self):
        xml = tt.chat_reply(PHONE, "a < b & c", NOW, "Kwaw", (57.1, -2.0), msg_id="x1")
        ev = ET.fromstring(xml)
        self.assertEqual(ev.find("detail/remarks").text, "a < b & c")
        self.assertEqual(ev.get("uid"), f"GeoChat.{tt.DRONE_UID}.{PHONE}.x1")

    def test_the_list_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "taskers.txt"
            path.write_text("kwaw\n# a note\n  ewurabena  # second pilot\n\n")
            self.assertEqual(tt.load_taskers(path), {"kwaw", "ewurabena"})
            self.assertEqual(tt.load_taskers(Path(d) / "missing.txt"), set())


class Execute(unittest.TestCase):
    def run_it(self, task, height=None, fail=None):
        sent = {}

        def opener(req, timeout):
            sent.update(url=req.full_url, body=json.loads(req.data), method=req.get_method())
            if fail:
                raise fail
            return io.BytesIO(b"{}")
        return tt.execute(task, height, opener=opener), sent

    def test_goto_posts_to_the_proposed_endpoint(self):
        (ok, _), sent = self.run_it(tt.Task("goto", "kwaw", lat=57.1562, lon=-2.079), 30.0)
        self.assertTrue(ok)
        self.assertEqual(sent["url"], "http://127.0.0.1:8091/goto")
        self.assertEqual(sent["body"], {"lat": 57.1562, "lon": -2.079, "alt": 30.0, "by": "kwaw"})

    def test_the_rest_use_the_cockpits_commands(self):
        for kind in ("hold", "land", "home"):
            (ok, _), sent = self.run_it(tt.Task(kind, "kwaw"))
            self.assertEqual((sent["url"], sent["body"]), ("http://127.0.0.1:8091/cmd", {"name": kind}))
        self.assertFalse(tt.execute(tt.Task("help", "kwaw"))[0])

    def test_a_refusal_from_steer_is_reported(self):
        err = urllib.error.HTTPError("http://127.0.0.1:8091/cmd", 409, "Conflict", {}, None)
        (ok, text), _ = self.run_it(tt.Task("land", "kwaw"), fail=err)
        self.assertFalse(ok)
        self.assertIn("409", text)


if __name__ == "__main__":
    unittest.main()

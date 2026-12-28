"""Checks for team.py: the team's positions and GeoChat from iTAK / ATAK, for the cockpit. No phone or network needed.

    .venv/bin/python -m unittest discover tests
"""
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import team  # noqa: E402

NOW = 1798300000.0          # a fixed moment, so the tests do not depend on the clock
T = team.stamp(NOW)

# iTAK on an iPhone: its own position report, as iTAK 2.x sends it (uid is a UUID, takv names iTAK)
ITAK_SELF = (
    f'<event version="2.0" uid="5C1E6F7A-2B33-4D8E-9A61-0F7C2D9B1E44" type="a-f-G-U-C" how="m-g" '
    f'time="{T}" start="{T}" stale="{team.stamp(NOW + 75)}">'
    '<point lat="57.1561234" lon="-2.0802345" hae="61.3" ce="9.9" le="9999999.0"/>'
    '<detail><contact callsign="KWAW" endpoint="*:-1:stcp"/>'
    '<__group name="Dark Blue" role="Team Lead"/>'
    '<takv device="iPhone15,3" platform="iTAK" os="18.2" version="2.12.3"/>'
    '<status battery="84"/><track course="212.0" speed="1.4"/>'
    '<precisionlocation altsrc="GPS" geopointsrc="GPS"/></detail></event>')

# ATAK on Android: its self report, with the Droid uid and the usual extras
ATAK_SELF = (
    f'<event version="2.0" uid="ANDROID-8f2a1c6d0e9b4a37" type="a-f-G-U-C" how="h-e" '
    f'time="{T}" start="{T}" stale="{team.stamp(NOW + 360)}">'
    '<point lat="57.1549" lon="-2.0791" hae="9999999.0" ce="9999999.0" le="9999999.0"/>'
    '<detail><takv os="34" version="5.3.0.4 (e5d1a2b9).1729012345-CIV" device="GOOGLE PIXEL 8" platform="ATAK-CIV"/>'
    '<contact endpoint="192.168.1.42:4242:tcp" callsign="MEDIC-2"/><uid Droid="MEDIC-2"/>'
    '<precisionlocation altsrc="DTED0" geopointsrc="USER"/><__group role="Medic" name="Red"/>'
    '<status battery="31"/><track course="0.0" speed="0.0"/></detail></event>')

# a marker a user dropped on the map: an atom with a callsign but no team or app behind it
MARKER = (
    f'<event version="2.0" uid="b1c2d3e4-marker" type="a-h-G" how="h-g-i-g-o" time="{T}" start="{T}" '
    f'stale="{team.stamp(NOW + 3600)}"><point lat="57.16" lon="-2.07" hae="0" ce="9999999" le="9999999"/>'
    '<detail><contact callsign="H.1"/><link uid="ANDROID-8f2a1c6d0e9b4a37" relation="p-p" type="a-f-G-U-C"/>'
    '</detail></event>')

# ATAK's GeoChat to everyone, laid out as ATAK-CIV's GeoChatService.java writes it
ATAK_CHAT = (
    f'<event version="2.0" uid="GeoChat.ANDROID-8f2a1c6d0e9b4a37.All Chat Rooms.6b0b8c1e-6a2f-4d1d-9a1e-3c4b5d6e7f80" '
    f'type="b-t-f" how="h-g-i-g-o" time="{T}" start="{T}" stale="{team.stamp(NOW + 86400)}">'
    '<point lat="57.1549" lon="-2.0791" hae="9999999.0" ce="9999999.0" le="9999999.0"/>'
    '<detail><__chat parent="RootContactGroup" groupOwner="false" messageId="6b0b8c1e-6a2f-4d1d-9a1e-3c4b5d6e7f80" '
    'chatroom="All Chat Rooms" id="All Chat Rooms" senderCallsign="MEDIC-2">'
    '<chatgrp uid0="ANDROID-8f2a1c6d0e9b4a37" uid1="All Chat Rooms" id="All Chat Rooms"/></__chat>'
    '<link uid="ANDROID-8f2a1c6d0e9b4a37" type="a-f-G-U-C" relation="p-p"/>'
    '<__serverdestination destinations="192.168.1.42:4242:tcp:ANDROID-8f2a1c6d0e9b4a37"/>'
    f'<remarks source="BAO.F.ATAK.ANDROID-8f2a1c6d0e9b4a37" to="All Chat Rooms" time="{T}">'
    'Casualty found by the ballroom &amp; moving them east</remarks></detail></event>')

# iTAK's GeoChat to the team room "Cyan" (no link element: the sender comes from chatgrp)
ITAK_TEAM_CHAT = (
    f'<event version="2.0" uid="GeoChat.5C1E6F7A-2B33-4D8E-9A61-0F7C2D9B1E44.Cyan.9d8c7b6a" type="b-t-f" '
    f'how="h-g-i-g-o" time="{T}" start="{T}" stale="{team.stamp(NOW + 86400)}">'
    '<point lat="57.1561234" lon="-2.0802345" hae="61.3" ce="9.9" le="9999999.0"/>'
    '<detail><__chat parent="TeamGroups" groupOwner="false" messageId="9d8c7b6a" chatroom="Cyan" id="Cyan" '
    'senderCallsign="KWAW"><chatgrp uid0="5C1E6F7A-2B33-4D8E-9A61-0F7C2D9B1E44" uid1="Cyan" id="Cyan"/></__chat>'
    f'<remarks source="BAO.F.iTAK.5C1E6F7A-2B33-4D8E-9A61-0F7C2D9B1E44" time="{T}">On my way</remarks>'
    '</detail></event>')

RECEIPT = ATAK_CHAT.replace('type="b-t-f"', 'type="b-t-f-r"')
PING = (f'<event version="2.0" uid="ANDROID-8f2a1c6d0e9b4a37-ping" type="t-x-c-t" how="m-g" time="{T}" start="{T}" '
        f'stale="{T}"><point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/><detail/></event>')


class Contact(unittest.TestCase):
    def test_itak_self_report(self):
        p = team.parse_contact(ITAK_SELF)
        self.assertEqual(p["uid"], "5C1E6F7A-2B33-4D8E-9A61-0F7C2D9B1E44")
        self.assertEqual((p["callsign"], p["team"], p["role"]), ("KWAW", "Dark Blue", "Team Lead"))
        self.assertAlmostEqual(p["lat"], 57.1561234)
        self.assertAlmostEqual(p["lon"], -2.0802345)
        self.assertAlmostEqual(p["hae"], 61.3)
        self.assertEqual(p["battery"], 84)
        self.assertEqual(p["device"], "iTAK · iPhone15,3")
        self.assertEqual(p["endpoint"], "*:-1:stcp")
        self.assertAlmostEqual(p["course"], 212.0)
        self.assertAlmostEqual(p["time"], NOW, places=2)
        self.assertAlmostEqual(p["stale"], NOW + 75, places=2)

    def test_atak_self_report_with_unknown_height(self):
        p = team.parse_contact(ATAK_SELF)
        self.assertEqual((p["callsign"], p["team"], p["role"], p["battery"]), ("MEDIC-2", "Red", "Medic", 31))
        self.assertIsNone(p["hae"])                         # 9999999 is TAK's "unknown"
        self.assertEqual(p["device"], "ATAK-CIV · GOOGLE PIXEL 8")

    def test_without_a_group_the_team_is_atak_default(self):
        xml = ITAK_SELF.replace('<__group name="Dark Blue" role="Team Lead"/>', "")
        p = team.parse_contact(xml)
        self.assertEqual((p["team"], p["role"]), ("Cyan", "Team Member"))

    def test_not_people(self):
        for xml in (MARKER, ATAK_CHAT, PING, "", "<event", "<notcot/>",
                    ITAK_SELF.replace('lat="57.1561234" lon="-2.0802345"', 'lat="0" lon="0"'),
                    ITAK_SELF.replace('lat="57.1561234"', 'lat="157.0"'),
                    '<!DOCTYPE x [<!ENTITY a "b">]>' + ITAK_SELF):
            self.assertIsNone(team.parse_contact(xml), xml[:60])


class Chat(unittest.TestCase):
    def test_atak_all_chat_rooms(self):
        c = team.parse_chat(ATAK_CHAT)
        self.assertEqual(c["from"], "MEDIC-2")
        self.assertEqual(c["from_uid"], "ANDROID-8f2a1c6d0e9b4a37")
        self.assertEqual(c["room"], "All Chat Rooms")
        self.assertEqual(c["text"], "Casualty found by the ballroom & moving them east")
        self.assertEqual(c["id"], "6b0b8c1e-6a2f-4d1d-9a1e-3c4b5d6e7f80")
        self.assertAlmostEqual(c["time"], NOW, places=2)

    def test_itak_team_room_without_link(self):
        c = team.parse_chat(ITAK_TEAM_CHAT)
        self.assertEqual((c["from"], c["room"], c["text"]), ("KWAW", "Cyan", "On my way"))
        self.assertEqual(c["from_uid"], "5C1E6F7A-2B33-4D8E-9A61-0F7C2D9B1E44")

    def test_receipts_and_others_are_not_lines(self):
        for xml in (RECEIPT, ITAK_SELF, PING, ATAK_CHAT.replace("Casualty found by the ballroom &amp; moving them east", "")):
            self.assertIsNone(team.parse_chat(xml))

    def test_cockpit_line_is_well_formed_geochat_that_we_read_back(self):
        xml = team.chat_event('Drone over the <beach> & "climbing"', "r101-cockpit", "Cockpit", NOW,
                              lat=57.1553, lon=-2.078, message_id="m-1")
        ev = ET.fromstring(xml)
        self.assertEqual(ev.get("type"), "b-t-f")
        self.assertEqual(ev.get("uid"), "GeoChat.r101-cockpit.All Chat Rooms.m-1")
        ch = ev.find("detail/__chat")
        self.assertEqual((ch.get("chatroom"), ch.get("id"), ch.get("senderCallsign"), ch.get("parent")),
                         ("All Chat Rooms", "All Chat Rooms", "Cockpit", "RootContactGroup"))
        grp = ch.find("chatgrp")
        self.assertEqual((grp.get("uid0"), grp.get("uid1")), ("r101-cockpit", "All Chat Rooms"))
        self.assertEqual(ev.find("detail/link").get("relation"), "p-p")
        self.assertEqual(ev.find("detail/remarks").get("source"), "BAO.F.ATAK.r101-cockpit")
        self.assertAlmostEqual(team.parse_time(ev.get("stale")) - NOW, team.CHAT_STALE, places=2)
        back = team.parse_chat(xml)
        self.assertEqual(back["text"], 'Drone over the <beach> & "climbing"')
        self.assertEqual((back["from"], back["room"], back["id"]), ("Cockpit", "All Chat Rooms", "m-1"))

    def test_cockpit_line_without_position_and_limits(self):
        ev = ET.fromstring(team.chat_event("x" * 1000 + "\x07", "u", "C", NOW))
        self.assertEqual(ev.find("point").get("ce"), "9999999.0")
        self.assertEqual(len(ev.find("detail/remarks").text), team.CHAT_MAX)
        with self.assertRaises(ValueError):
            team.chat_event("   \x00 ", "u", "C", NOW)


class Colours(unittest.TestCase):
    def test_team_colours(self):
        self.assertEqual(team.team_colour("Cyan"), "#00ffff")
        self.assertEqual(team.team_colour("Dark Blue"), "#00008b")
        self.assertEqual(team.team_colour("dark_green"), "#006400")
        self.assertEqual(team.team_colour("Nonsense"), "#00ffff")
        self.assertEqual(team.team_colour(None), "#00ffff")
        self.assertEqual(len(team.TEAM_COLOURS), 14)

    def test_role_letters(self):
        self.assertEqual(team.role_letters("Team Lead"), "TL")
        self.assertEqual(team.role_letters("Medic"), "+")
        self.assertEqual(team.role_letters("Team Member"), "")
        self.assertEqual(team.role_letters("Wizard"), "")


class Book(unittest.TestCase):
    def test_people_kept_latest_and_expire(self):
        book = team.TeamBook()
        self.assertEqual(book.add(ITAK_SELF, NOW), "person")
        self.assertEqual(book.add(ATAK_SELF, NOW), "person")
        moved = ITAK_SELF.replace('lat="57.1561234"', 'lat="57.1570000"').replace('battery="84"', 'battery="80"')
        book.add(moved, NOW + 10)
        snap = book.snapshot(NOW + 10)
        self.assertEqual([p["callsign"] for p in snap["people"]], ["KWAW", "MEDIC-2"])
        kwaw = snap["people"][0]
        self.assertAlmostEqual(kwaw["lat"], 57.157)
        self.assertEqual((kwaw["battery"], kwaw["colour"], kwaw["letters"]), (80, "#00008b", "TL"))
        self.assertAlmostEqual(kwaw["age"], 10.0)            # its own time stamp is NOW: 10 s old
        # iTAK's report goes stale 75 s after it was made; ATAK's after 360 s
        names = [p["callsign"] for p in book.snapshot(NOW + 100)["people"]]
        self.assertEqual(names, ["MEDIC-2"])
        self.assertEqual(book.snapshot(NOW + 400)["people"], [])

    def test_nobody_lingers_past_the_max_age(self):
        book = team.TeamBook()
        book.add(ITAK_SELF.replace(f'stale="{team.stamp(NOW + 75)}"', f'stale="{team.stamp(NOW + 99999)}"'), NOW)
        self.assertEqual(len(book.snapshot(NOW + team.PERSON_MAX_AGE - 1)["people"]), 1)
        self.assertEqual(book.snapshot(NOW + team.PERSON_MAX_AGE + 1)["people"], [])

    def test_chat_kept_once_and_capped(self):
        book = team.TeamBook(chat_keep=3)
        self.assertEqual(book.add(ATAK_CHAT, NOW), "chat")
        self.assertEqual(book.add(ATAK_CHAT, NOW), "chat")            # relayed twice: kept once
        self.assertEqual(len(book.snapshot(NOW)["chat"]), 1)
        self.assertIsNone(book.add(RECEIPT, NOW))
        self.assertIsNone(book.add(MARKER, NOW))
        self.assertIsNone(book.add(PING, NOW))
        for i in range(4):
            xml = book.say(f"line {i}", "r101-cockpit", "Cockpit", NOW + i)
            self.assertEqual(team.parse_chat(xml)["text"], f"line {i}")
        chat = book.snapshot(NOW + 5)["chat"]
        self.assertEqual([c["text"] for c in chat], ["line 1", "line 2", "line 3"])
        self.assertTrue(all(c["mine"] for c in chat))

    def test_snapshot_is_json(self):
        import json
        book = team.TeamBook()
        book.add(ITAK_SELF, NOW)
        book.add(ATAK_CHAT, NOW)
        data = json.loads(json.dumps(book.snapshot(NOW)))
        self.assertEqual(set(data), {"people", "chat", "updated"})
        self.assertEqual(data["chat"][0]["mine"], False)


if __name__ == "__main__":
    unittest.main()

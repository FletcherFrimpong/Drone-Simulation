"""The command view's team chat and emergency (chat_layer.js, picture.py chat_post and alert_post): a direct message
reaches only the phone it names, the old {"text"} body still goes to everyone, "Alert all" is a well-formed iTAK
911 Alert (and its cancel), and bad bodies are refused. No phone or network needed beyond 127.0.0.1."""
import asyncio
import io
import json
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
import picture  # noqa: E402
import team  # noqa: E402
from tests.test_picture import NOW, phone  # noqa: E402
from tests.test_relay import close, heard, hub_with  # noqa: E402


def post(handler, p, body):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    status, kind, out = handler(p, str(len(raw)), io.BytesIO(raw))
    return status, json.loads(out)


async def three_phones():
    """A hub with three phones; phones 2 and 3 have said who they are (Ama and Kofi)."""
    p, server, port, conns = await hub_with(3)
    p.loop = asyncio.get_running_loop()
    (r1, w1), (r2, w2), (r3, w3) = conns
    w2.write(phone(uid="phone-2", callsign="Ama").encode())
    w3.write(phone(uid="phone-3", callsign="Kofi").encode())
    await asyncio.gather(w2.drain(), w3.drain())
    await asyncio.sleep(0.2)
    await asyncio.gather(*(heard(r) for r, _ in conns))
    return p, server, conns


class ChatCommands(unittest.TestCase):
    """"confirm 1" / "false 1" / "look 1" typed in the command view's chat act on the find, as from a phone."""
    def setUp(self):
        from types import SimpleNamespace
        from tests.test_finds import feet, frame
        from tests.test_tak_finds import detections, hub
        self.finds = hub()                                     # its own temp folder and settings: no live session's files
        self.finds.update(detections(frame(NOW, [feet(320, 180)])), NOW)
        self.p = SimpleNamespace(finds=self.finds, loop=None, say=mock.Mock(), send=mock.Mock())

    def test_confirm_marks_the_find_for_the_command_view(self):
        self.assertEqual(picture.chat_command(self.p, "confirm 1", NOW), "#1 confirmed.")
        f = self.finds.book.get(1)
        self.assertEqual((f.state, f.by), ("confirmed", picture.COMMAND_VIEW))

    def test_false_marks_it_a_false_alarm(self):
        self.assertEqual(picture.chat_command(self.p, "False #1", NOW), "#1 marked a false alarm.")
        self.assertEqual(self.finds.book.get(1).state, "false")

    def test_look_sends_the_drone_back(self):
        with mock.patch.object(self.finds, "look", return_value=([], None)) as look:
            self.assertEqual(picture.chat_command(self.p, "look 1", NOW), "Looking again at #1.")
        look.assert_called_once_with(1, picture.COMMAND_VIEW, NOW)
        with mock.patch.object(self.finds, "look", return_value=([], "Could not look again at #1: no cockpit")):
            self.assertEqual(picture.chat_command(self.p, "look 1", NOW), "Could not look again at #1: no cockpit")

    def test_no_such_find_is_said_and_ordinary_chat_is_left_alone(self):
        self.assertEqual(picture.chat_command(self.p, "confirm 9", NOW), "There is no find #9.")
        self.assertIsNone(picture.chat_command(self.p, "everyone back to the car", NOW))
        self.assertEqual(self.finds.book.get(1).state, "possible")

    def test_the_page_is_told_and_a_direct_message_is_never_a_command(self):
        self.assertEqual(post(picture.chat_post, self.p, {"text": "confirm 1"}), (200, {"ok": True, "said": "#1 confirmed."}))
        said = post(picture.chat_post, self.p, {"text": "false 1", "to": {"uid": "phone-2", "callsign": "Ama"}})
        self.assertEqual(said, (200, {"ok": True}))
        self.assertEqual(self.finds.book.get(1).state, "confirmed")          # the direct message changed nothing


class Chat(unittest.TestCase):
    def test_a_direct_message_reaches_only_the_phone_it_names(self):
        async def run():
            p, server, conns = await three_phones()
            said = await asyncio.to_thread(post, picture.chat_post, p,
                                           {"text": "Ama, come back to the car", "to": {"uid": "phone-2", "callsign": "Ama"}})
            got = await asyncio.gather(*(heard(r) for r, _ in conns))
            close(server, conns)
            return said, got, p
        said, (got1, got2, got3), p = asyncio.run(run())
        self.assertEqual(said, (200, {"ok": True}))
        self.assertIn(b"come back to the car", got2)
        self.assertNotIn(b"come back to the car", got3)          # Kofi said who he is: not for him
        self.assertIn(b"come back to the car", got1)             # a phone not yet identified still gets it (picture.send)
        line = team.parse_chat(got2.decode())
        self.assertEqual(line["room"], "Ama")
        self.assertEqual(picture.destinations(got2.decode()), [(None, "Ama")])
        kept = p.book.chat[-1]
        self.assertEqual((kept["room"], kept["to_uid"], kept["mine"]), ("Ama", "phone-2", True))

    def test_the_old_body_still_goes_to_everyone(self):
        async def run():
            p, server, conns = await three_phones()
            said = await asyncio.to_thread(post, picture.chat_post, p, {"text": "all units, regroup"})
            got = await asyncio.gather(*(heard(r) for r, _ in conns))
            close(server, conns)
            return said, got
        said, got = asyncio.run(run())
        self.assertEqual(said, (200, {"ok": True}))
        for g in got:
            self.assertIn(b"all units, regroup", g)
            self.assertIn(b'chatroom="All Chat Rooms"', g)

    def test_bad_chat_bodies_are_refused(self):
        p = picture.Picture(50.3)
        for body in ({}, {"text": "  "}, {"text": 3}, {"text": "hi", "to": "Ama"}, {"text": "hi", "to": {"uid": "x"}},
                     {"text": "hi", "to": {"uid": "", "callsign": "Ama"}}, [1, 2], b"not json"):
            status, _ = post(picture.chat_post, p, body)
            self.assertEqual(status, 400, body)
        self.assertEqual(p.book.chat, [])

    def test_the_direct_event_is_as_itak_writes_one(self):
        ev = ET.fromstring(team.chat_event("hi", "r101-cockpit", "Cockpit", NOW, to=("phone-2", "Ama"), message_id="m1"))
        chat = ev.find("detail/__chat")
        self.assertEqual(ev.get("uid"), "GeoChat.r101-cockpit.phone-2.m1")
        self.assertEqual((chat.get("chatroom"), chat.get("id")), ("Ama", "phone-2"))
        self.assertEqual(chat.find("chatgrp").get("uid1"), "phone-2")
        self.assertEqual(ev.find("detail/marti/dest").get("callsign"), "Ama")

    def test_the_team_listing_names_the_phones_for_the_to_picker(self):
        async def run():
            p, server, conns = await three_phones()
            close(server, conns)
            return {u: c for u, c in p.who.values()}
        self.assertEqual(asyncio.run(run()), {"phone-2": "Ama", "phone-3": "Kofi"})


class Alert(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(picture.audit, "record")
        self.record = patcher.start()
        self.addCleanup(patcher.stop)
        self.p = picture.Picture(50.3, "aberdeen")

    def test_alert_all_is_an_itak_911_alert_from_command_at_the_command_post(self):
        status, said = post(picture.alert_post, self.p, {"kind": "911", "text": "Stop the search, come in", "by": "Kwaw"})
        self.assertEqual(status, 200)
        self.assertTrue(said["ok"])
        xml = self.p.command_alert["xml"]
        ev = ET.fromstring(xml)
        self.assertEqual((ev.get("type"), ev.get("uid")), ("b-a-o-tbl", "cmd.alert"))
        em = ev.find("detail/emergency")
        self.assertEqual((em.get("type"), em.text), ("911 Alert", "Command"))
        self.assertEqual(ev.find("detail/contact").get("callsign"), "Command")
        centre = picture.centre_of("aberdeen")
        self.assertAlmostEqual(float(ev.find("point").get("lat")), centre.lat0, places=5)
        alarm = picture.emergency(xml)                   # the hub's own reader takes it as a beacon
        self.assertEqual((alarm["kind"], alarm["who"], alarm["cancel"]), ("911 ALERT", "Command", False))
        self.assertEqual(self.record.call_args.args[0], "emergency")
        self.assertEqual(self.record.call_args.kwargs["by"], "Kwaw")
        self.assertIn("Stop the search", self.p.book.chat[-1]["text"])

    def test_it_is_placed_at_drone_0s_take_off_spot_once_known(self):
        self.p.home_at = (57.1, -2.05)
        post(picture.alert_post, self.p, {"kind": "911"})
        point = ET.fromstring(self.p.command_alert["xml"]).find("point")
        self.assertEqual((float(point.get("lat")), float(point.get("lon"))), (57.1, -2.05))

    def test_cancel_calls_it_off(self):
        post(picture.alert_post, self.p, {"kind": "911"})
        with mock.patch.object(self.p, "send_from_thread") as sent:
            status, said = post(picture.alert_post, self.p, {"kind": "cancel"})
        self.assertTrue(said["ok"])
        self.assertIsNone(self.p.command_alert)
        cancel = sent.call_args.args[0][0]
        ev = ET.fromstring(cancel)
        self.assertEqual((ev.get("type"), ev.get("uid")), ("b-a-o-can", "cmd.alert"))
        self.assertEqual(ev.find("detail/emergency").get("cancel"), "true")
        self.assertTrue(picture.emergency(cancel)["cancel"])
        self.assertEqual(self.record.call_args.kwargs["kind"], "CANCELLED")

    def test_bad_alert_bodies_are_refused(self):
        for body in ({}, {"kind": "help"}, {"kind": "911", "text": 5}, {"kind": "911", "text": "x" * 301}, b"[", [1]):
            status, _ = post(picture.alert_post, self.p, body)
            self.assertEqual(status, 400, body)
        status, said = post(picture.alert_post, self.p, {"kind": "cancel"})   # nothing to cancel
        self.assertIn("error", said)
        self.assertIsNone(self.p.command_alert)
        self.record.assert_not_called()

    def test_a_phone_that_joins_while_the_alert_is_on_gets_it(self):
        async def run():
            p, server, port, conns = await hub_with(0)
            post(picture.alert_post, p, {"kind": "911"})
            r, w = await asyncio.open_connection("127.0.0.1", port)
            got = await heard(r)
            close(server, [(r, w)])
            return got
        self.assertIn(b'type="b-a-o-tbl"', asyncio.run(run()))


if __name__ == "__main__":
    unittest.main()

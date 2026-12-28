"""Checks for tak_finds.py (finds on the phones and in the cockpit) and its hooks in picture.py and steer.py.
No simulator, detector, phone or outside network needed (picture.py's web server is tried on this Mac only).

    .venv/bin/python -m unittest discover tests
"""
import http.client
import json
import os
import socket
import sys
import tempfile
import time
import unittest
import unittest.mock
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))
import finds  # noqa: E402
import tak_finds  # noqa: E402
import tak_shapes  # noqa: E402
import team  # noqa: E402
from test_finds import FLAT, NOW, Level, feet, frame, unsure  # noqa: E402

UID = "aberdeen-sim-x500"


def hub(folder=None, allowed=("Kwaw",), book=None, settings=None):
    h = tak_finds.FindsHub(team_book=book, folder=folder or tempfile.mkdtemp(), allowed=set(allowed),
                           settings=settings or Path(tempfile.mkdtemp()) / "finds_settings.json")
    h.set_place("test", flat=FLAT, ground=Level())
    return h


def detections(*frames, running=True):
    return {"frames": list(frames), "running": running, "model": "yolo-test"}


def chat(text, sender_uid="ANDROID-kwaw", callsign="KWAW", now=NOW, message_id=None):
    return team.chat_event(text, sender_uid, callsign, now, message_id=message_id)


def kinds(events):
    return [ET.fromstring(x).get("type") for x in events]


class Markers(unittest.TestCase):
    def test_a_new_find_is_a_yellow_marker_and_one_chat_line(self):
        h = hub()
        out = h.update(detections(frame(NOW, [feet(320, 180)]), frame(NOW + 0.5, [feet(321, 180)])), NOW + 1, geoid=40.0)
        self.assertEqual(kinds(out), ["b-m-p-s-m", "b-t-f"])
        ev = ET.fromstring(out[0])
        self.assertEqual(ev.get("uid"), f"{UID}.find.1")
        self.assertEqual(ev.find("detail/contact").get("callsign"), "Person? #1")
        self.assertEqual(int(ev.find("detail/color").get("argb")), tak_finds.POSSIBLE_COLOUR)
        self.assertAlmostEqual(float(ev.find("point").get("hae")), 10.0 + 40.0)          # ground + geoid
        stale = team.parse_time(ev.get("stale")) - team.parse_time(ev.get("time"))
        self.assertAlmostEqual(stale, tak_finds.POSSIBLE_STALE, delta=1)
        self.assertIn("seen 2 times", ev.find("detail/remarks").text)
        self.assertEqual(ev.find("detail/link").get("uid"), UID)
        line = team.parse_chat(out[1])
        f = h.book.get(1)
        self.assertEqual(line["text"], f"Drone: possible person #1 at {f.lat:.4f}, {f.lon:.4f} (seen 2 times). "
                                       "Reply 'confirm 1' or 'false 1'.")
        self.assertEqual((line["room"], line["from_uid"]), (team.ALL_CHAT, UID))
        self.assertNotIn("jpg", out[0])                                                 # no pictures to phones

    def test_the_cockpit_chat_hears_the_announcement(self):
        book = team.TeamBook()
        h = hub(book=book)
        h.update(detections(frame(NOW, [feet(320, 180)])), NOW)
        self.assertIn("possible person #1", book.snapshot(NOW)["chat"][0]["text"])

    def test_unchanged_finds_are_resent_each_minute_not_each_poll(self):
        h = hub()
        h.update(detections(frame(NOW, [feet(320, 180)])), NOW)
        self.assertEqual(h.update(detections(frame(NOW, [feet(320, 180)])), NOW + 1), [])
        self.assertEqual(h.update(detections(frame(NOW + 2, [feet(320, 180)])), NOW + 2), [])      # seen again: wait
        self.assertEqual(kinds(h.update(None, NOW + 6)), ["b-m-p-s-m"])                          # 5 s on, it goes
        self.assertEqual(h.update(None, NOW + 30), [])
        self.assertEqual(kinds(h.update(None, NOW + 67)), ["b-m-p-s-m"])

    def test_confirmed_is_red_and_sent_at_once(self):
        h = hub()
        h.update(detections(frame(NOW, [feet(320, 180)])), NOW)
        f, out = h.mark(1, finds.CONFIRMED, "Kwaw", NOW + 1)
        self.assertEqual(kinds(out), ["b-m-p-s-m", "b-t-f"])
        ev = ET.fromstring(out[0])
        self.assertEqual(ev.find("detail/contact").get("callsign"), "Person #1")
        self.assertEqual(int(ev.find("detail/color").get("argb")), tak_finds.CONFIRMED_COLOUR)
        self.assertIn("Confirmed by Kwaw", ev.find("detail/remarks").text)
        self.assertEqual(team.parse_chat(out[1])["text"], "Drone: person #1 confirmed by Kwaw.")

    def test_false_and_expired_finds_are_deleted_from_the_phones(self):
        h = hub()
        h.update(detections(frame(NOW, [feet(320, 180), feet(320, 300)])), NOW)
        _, out = h.mark(1, finds.FALSE, "Kwaw", NOW + 1)
        delete = ET.fromstring(out[0])
        self.assertEqual(delete.get("type"), "t-x-d-d")
        self.assertEqual(delete.find("detail/link").get("uid"), f"{UID}.find.1")
        out = h.update(None, NOW + 601)
        self.assertEqual(kinds(out), ["t-x-d-d"])
        self.assertEqual(ET.fromstring(out[0]).find("detail/link").get("uid"), f"{UID}.find.2")
        self.assertEqual(h.update(None, NOW + 700), [])

    def test_a_late_phone_gets_every_live_find(self):
        h = hub()
        h.update(detections(frame(NOW, [feet(320, 180), feet(320, 300)])), NOW)
        h.mark(2, finds.FALSE, "Kwaw", NOW)
        self.assertEqual([ET.fromstring(x).get("uid") for x in h.current(NOW)], [f"{UID}.find.1"])

    def test_a_new_place_takes_the_old_finds_off(self):
        h = hub()
        h.update(detections(frame(NOW, [feet(320, 180)])), NOW)
        out = h.set_place("elsewhere", flat=FLAT, ground=Level(), now=NOW + 1)
        self.assertEqual(kinds(out), ["t-x-d-d"])
        self.assertEqual(h.book.listing(), [])

    def test_another_drone_names_its_own_finds(self):
        h = hub()
        out = h.update(detections(frame(NOW, [feet(320, 180)], drone=1)), NOW)
        self.assertTrue(ET.fromstring(out[0]).get("uid").endswith(".find.1"))
        self.assertNotEqual(ET.fromstring(out[0]).get("uid"), f"{UID}.find.1")

    def test_the_detector_state_is_kept_for_the_cockpit(self):
        h = hub()
        h.update(None, NOW)
        self.assertEqual(h.listing(NOW)["detector"], {"ok": False, "running": False, "model": ""})
        h.update(detections(), NOW)
        self.assertEqual(h.listing(NOW)["detector"], {"ok": True, "running": True, "model": "yolo-test"})


class Candidates(unittest.TestCase):
    """Nothing reaches the phones until it has held up (finds.py's persistence rule)."""

    def test_a_candidate_stays_off_the_phones(self):
        h = hub()
        self.assertEqual(h.update(detections(frame(NOW, [unsure(320, 180)])), NOW), [])
        self.assertEqual(h.current(NOW), [])
        [f] = h.listing(NOW)["finds"]
        self.assertEqual(f["state"], "candidate")

    def test_the_third_picture_sends_the_marker_and_the_chat_line(self):
        h = hub()
        h.update(detections(frame(NOW, [unsure(320, 180)]), frame(NOW + 1, [unsure(320, 180)])), NOW + 1)
        out = h.update(detections(frame(NOW + 2, [unsure(320, 180)])), NOW + 2)
        self.assertEqual(kinds(out), ["b-m-p-s-m", "b-t-f"])
        self.assertIn("seen 3 times", team.parse_chat(out[1])["text"])

    def test_a_forgotten_candidate_sends_nothing(self):
        h = hub()
        h.update(detections(frame(NOW, [unsure(320, 180)])), NOW)
        self.assertEqual(h.update(None, NOW + 120), [])
        self.assertEqual(h.listing(NOW + 120)["finds"], [])

    def test_a_candidate_called_false_goes_quietly(self):
        h = hub()
        h.update(detections(frame(NOW, [unsure(320, 180)])), NOW)
        f, out = h.mark(1, finds.FALSE, "Cockpit", NOW + 1)
        self.assertEqual((f.state, out), (finds.FALSE, []))

    def test_a_confirmed_candidate_goes_to_the_phones(self):
        h = hub()
        h.update(detections(frame(NOW, [unsure(320, 180)])), NOW)
        _, out = h.mark(1, finds.CONFIRMED, "Cockpit", NOW + 1)
        self.assertEqual(kinds(out), ["b-m-p-s-m", "b-t-f"])


class Settings(unittest.TestCase):
    def setUp(self):
        self.file = Path(tempfile.mkdtemp()) / "finds_settings.json"
        self.h = hub(settings=self.file)

    def post(self, body, now=NOW):
        return tak_finds.http_post(self.h, "/finds/settings", body, now)

    def test_change_and_keep(self):
        status, _, body, _ = self.post(b'{"min_score": 0.5, "min_frames": 2}')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["settings"]["min_score"], 0.5)
        self.assertEqual(json.loads(self.file.read_text()), {"min_score": 0.5, "min_frames": 2})
        again = hub(settings=self.file)                                   # a restart reads them back
        self.assertEqual((again.book.min_score, again.book.min_frames), (0.5, 2))
        self.assertEqual(self.h.listing(NOW)["settings"]["min_frames"], 2)

    def test_one_at_a_time(self):
        self.assertEqual(self.post(b'{"min_frames": 5}')[0], 200)
        self.assertEqual((self.h.book.min_score, self.h.book.min_frames), (0.35, 5))

    def test_bad_settings(self):
        for raw in (b'{"min_score": 0.1}', b'{"min_score": 1}', b'{"min_frames": 0}', b'{"min_frames": 11}',
                    b'{"min_score": "high"}', b"{}", b"[]", b"rubbish", b""):
            status, _, body, events = self.post(raw)
            self.assertEqual((status, events), (400, []), raw)
            self.assertIn("error", json.loads(body))
        self.assertFalse(self.file.exists())

    def test_a_broken_settings_file_is_the_defaults(self):
        self.file.write_text("not json")
        self.assertEqual(hub(settings=self.file).book.min_score, finds.MIN_SCORE)
        self.file.write_text('{"min_score": 5}')
        self.assertEqual(hub(settings=self.file).book.min_score, finds.MIN_SCORE)

    def test_fewer_pictures_sends_waiting_candidates(self):
        self.h.update(detections(frame(NOW, [unsure(320, 180)])), NOW)
        _, _, _, events = self.post(b'{"min_frames": 1}', NOW + 1)
        self.assertEqual(kinds(events), ["b-m-p-s-m", "b-t-f"])

    def test_the_threshold_applies_to_new_pictures(self):
        self.post(b'{"min_score": 0.6}')
        self.h.update(detections(frame(NOW, [unsure(320, 180, score=0.55)])), NOW)
        self.assertEqual(self.h.listing(NOW)["finds"], [])

    def test_settings_is_not_a_find_number(self):
        self.assertEqual(tak_finds.http_post(self.h, "/finds/settings", b'{"state": "false"}', NOW)[0], 400)


class Clues(unittest.TestCase):
    def test_a_clue_is_a_blue_marker_with_its_name(self):
        h = hub()
        out = h.update(detections(frame(NOW, [unsure(320, 180, score=0.8, label="backpack")])), NOW)
        ev = ET.fromstring(out[0])
        self.assertEqual(ev.find("detail/contact").get("callsign"), "Clue? #1 backpack")
        self.assertEqual(int(ev.find("detail/color").get("argb")), tak_finds.CLUE_COLOUR)
        self.assertIn("Possible backpack (a clue)", ev.find("detail/remarks").text)
        self.assertIn("possible clue #1, a backpack, at", team.parse_chat(out[1])["text"])
        _, out = h.mark(1, finds.CONFIRMED, "Kwaw", NOW + 1)
        ev = ET.fromstring(out[0])
        self.assertEqual(ev.find("detail/contact").get("callsign"), "Clue #1 backpack")
        self.assertEqual(int(ev.find("detail/color").get("argb")), tak_finds.CLUE_CONFIRMED_COLOUR)
        self.assertEqual(team.parse_chat(out[1])["text"], "Drone: clue (backpack) #1 confirmed by Kwaw.")

    def test_colours_in_the_names(self):
        h = hub()
        out = h.update(detections(frame(NOW, [unsure(320, 180, score=0.8, colour="red"),
                                              unsure(320, 300, score=0.8, label="umbrella", colour="blue")])), NOW)
        names = [ET.fromstring(x).find("detail/contact").get("callsign") for x in out if 'type="b-m-p-s-m"' in x]
        self.assertEqual(names, ["Person? #1 (red top)", "Clue? #2 umbrella (blue)"])
        self.assertIn("possible person #1 (red top) at", team.parse_chat(out[2])["text"])
        self.assertIn("Possible person in a red top seen", ET.fromstring(out[0]).find("detail/remarks").text)

    def test_where_in_the_picture(self):
        h = hub()
        out = h.update(detections(frame(NOW, [unsure(320, 180, score=0.8)])), NOW)
        text = ET.fromstring(out[0]).find("detail/remarks").text
        self.assertIn("at the middle: pixels 310-330 across, 120-180 down, of 640 x 360", text)
        self.assertIn("'look 1'", text)
        f = finds.Find(1, 0, 0, 0, 1, 0, NOW, NOW, box=[0, 300, 20, 350], frame=[640, 360])
        self.assertIn("at the bottom left", tak_finds.in_picture(f))
        f.box = [600, 0, 640, 40]
        self.assertIn("at the top right", tak_finds.in_picture(f))
        f.box = [600, 150, 640, 200]
        self.assertIn("at the right:", tak_finds.in_picture(f))
        f.frame = None
        self.assertEqual(tak_finds.in_picture(f), "")


class Queue(unittest.TestCase):
    def test_possible_then_candidates_newest_first_then_confirmed_then_false(self):
        h = hub()
        h.update(detections(frame(NOW, [feet(320, 180), feet(320, 300), feet(200, 300), feet(440, 300),
                                        unsure(100, 300), unsure(540, 300)])), NOW)
        h.mark(1, finds.CONFIRMED, "Kwaw", NOW)
        h.mark(2, finds.FALSE, "Kwaw", NOW)
        listed = [(f["n"], f["state"]) for f in h.listing(NOW)["finds"]]
        self.assertEqual(listed, [(4, "possible"), (3, "possible"), (6, "candidate"), (5, "candidate"),
                                  (1, "confirmed"), (2, "false")])
        f = h.listing(NOW)["finds"][0]
        for key in ("n", "lat", "lon", "ground_h", "uncertainty", "state", "kind", "label", "colour", "sightings",
                    "best_score", "drone", "snapshot", "box", "first_seen", "last_seen"):
            self.assertIn(key, f)
        self.assertNotIn("recent", f)


class Chat(unittest.TestCase):
    def setUp(self):
        self.h = hub()
        self.h.update(detections(frame(NOW, [feet(320, 180)])), NOW)

    def test_a_tasker_confirms_from_a_phone(self):
        everyone, back = self.h.chat(chat("Confirm 1"), "Kwaw", NOW + 2)
        self.assertIsNone(back)
        self.assertEqual(kinds(everyone), ["b-m-p-s-m", "b-t-f"])
        f = self.h.book.get(1)
        self.assertEqual((f.state, f.by), (finds.CONFIRMED, "Kwaw"))

    def test_false_from_a_phone(self):
        everyone, _ = self.h.chat(chat("false 1"), "Kwaw", NOW + 2)
        self.assertEqual(kinds(everyone), ["t-x-d-d", "b-t-f"])
        self.assertEqual(self.h.book.get(1).state, finds.FALSE)

    def test_someone_not_allowed_to_task_is_refused_privately(self):
        everyone, back = self.h.chat(chat("confirm 1"), "Stranger", NOW + 2)
        self.assertEqual(everyone, [])
        ev = ET.fromstring(back)
        self.assertEqual(ev.find("detail/__chat/chatgrp").get("uid1"), "ANDROID-kwaw")
        self.assertIn("Refused", ev.find("detail/remarks").text)
        self.assertEqual(self.h.book.get(1).state, finds.POSSIBLE)

    def test_the_plain_port_counts_as_this_mac(self):
        self.assertEqual(self.h.chat(chat("confirm 1"), None, NOW + 2)[0], [])
        h = hub(allowed=("this Mac",))
        h.update(detections(frame(NOW, [feet(320, 180)])), NOW)
        self.assertTrue(h.chat(chat("confirm 1"), None, NOW + 2)[0])

    def test_no_such_find(self):
        everyone, back = self.h.chat(chat("confirm 7"), "Kwaw", NOW + 2)
        self.assertEqual(everyone, [])
        self.assertIn("no find #7", ET.fromstring(back).find("detail/remarks").text)

    def test_other_chat_old_lines_and_repeats_are_not_commands(self):
        self.assertIsNone(self.h.chat(chat("hello all"), "Kwaw", NOW + 2))
        self.assertIsNone(self.h.chat(tak_shapes.home_marker(1, 2, 3, NOW), "Kwaw", NOW + 2))
        self.assertIsNone(self.h.chat(chat("confirm 1", now=NOW - 600), "Kwaw", NOW))
        line = chat("confirm 1", message_id="m1")
        self.assertIsNotNone(self.h.chat(line, "Kwaw", NOW + 2))
        self.assertIsNone(self.h.chat(line, "Kwaw", NOW + 3))


class LookAgain(unittest.TestCase):
    def setUp(self):
        self.h = hub()
        self.h.update(detections(frame(NOW, [feet(320, 180)])), NOW)
        self.asked = []

    def fake(self, ok=True, said="flying"):
        module = unittest.mock.Mock()
        module.request = lambda n, lat, lon, by: self.asked.append((n, lat, lon, by)) or (ok, said)
        return module

    def test_a_tasker_asks_the_drone_to_look_again(self):
        with unittest.mock.patch.dict(sys.modules, {"look_again": self.fake()}):
            everyone, back = self.h.chat(chat("look 1"), "Kwaw", NOW + 2)
        f = self.h.book.get(1)
        self.assertEqual(self.asked, [(0, f.lat, f.lon, "Kwaw")])
        self.assertIsNone(back)
        self.assertEqual(team.parse_chat(everyone[0])["text"], "Drone: looking again at #1 for Kwaw.")

    def test_a_refusal_goes_back_to_the_sender(self):
        with unittest.mock.patch.dict(sys.modules, {"look_again": self.fake(False, "too low")}):
            everyone, back = self.h.chat(chat("look again 1"), "Kwaw", NOW + 2)
        self.assertEqual(everyone, [])
        self.assertIn("Could not look again at #1: too low", ET.fromstring(back).find("detail/remarks").text)

    def test_not_built_yet(self):
        with unittest.mock.patch.dict(sys.modules, {"look_again": None}):    # import raises ImportError
            everyone, back = self.h.chat(chat("look 1"), "Kwaw", NOW + 2)
        self.assertEqual(everyone, [])
        self.assertIn("look again is not available yet", ET.fromstring(back).find("detail/remarks").text)

    def test_same_permission_as_confirm(self):
        with unittest.mock.patch.dict(sys.modules, {"look_again": self.fake()}):
            everyone, back = self.h.chat(chat("look 1"), "Stranger", NOW + 2)
            self.assertIn("Refused", ET.fromstring(back).find("detail/remarks").text)
            everyone, back = self.h.chat(chat("look 9"), "Kwaw", NOW + 3)
            self.assertIn("no find #9", ET.fromstring(back).find("detail/remarks").text)
        self.assertEqual(self.asked, [])


class Http(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.h = hub(folder=self.folder)
        name = finds.snapshot_name(NOW)
        (self.folder / name).write_bytes(b"\xff\xd8 a picture")
        self.h.update(detections(frame(NOW, [feet(320, 180)])), NOW)

    def test_the_list(self):
        status, kind, body = tak_finds.http_get(self.h, "/finds", NOW + 3)
        d = json.loads(body)
        self.assertEqual((status, kind), (200, "application/json"))
        [f] = d["finds"]
        self.assertEqual((f["n"], f["callsign"], f["state"], f["jpg"], f["age"]), (1, "Person? #1", "possible", "/finds/1.jpg", 3.0))
        self.assertEqual(f["uid"], f"{UID}.find.1")
        self.assertNotIn("weight", f)

    def test_a_deleted_picture_is_not_offered(self):
        """detector.py keeps the newest 500 pictures: a find whose picture has gone must not send the page to a 404."""
        (self.folder / finds.snapshot_name(NOW)).unlink()
        [f] = json.loads(tak_finds.http_get(self.h, "/finds", NOW)[2])["finds"]
        self.assertIsNone(f["jpg"])
        self.assertEqual(tak_finds.http_get(self.h, "/finds/1.jpg", NOW)[0], 404)

    def test_the_best_picture(self):
        self.assertEqual(tak_finds.http_get(self.h, "/finds/1.jpg", NOW), (200, "image/jpeg", b"\xff\xd8 a picture"))
        self.assertEqual(tak_finds.http_get(self.h, "/finds/2.jpg", NOW)[0], 404)

    def test_no_way_out_of_the_finds_folder(self):
        for path in ("/finds/../certs/ca.pem", "/finds/1.jpg/..", "/finds/%2e%2e/x.jpg", "/finds/1.JPG", "/finds/-1.jpg",
                     "/finds/1.jpg?x", "/finds/abc.jpg"):
            self.assertEqual(tak_finds.http_get(self.h, path, NOW)[0], 404, path)
        f = self.h.book.get(1)
        outside = Path(tempfile.mkdtemp()) / "1798300000000.jpg"
        outside.write_bytes(b"secret")
        for name in ("../" + outside.name, str(outside), "x.jpg", ""):
            f.snapshot = name
            self.assertEqual(tak_finds.http_get(self.h, "/finds/1.jpg", NOW)[0], 404, name)
        (self.folder / "1798300000001.jpg").symlink_to(outside)           # a link inside pointing outside
        f.snapshot = "1798300000001.jpg"
        self.assertEqual(tak_finds.http_get(self.h, "/finds/1.jpg", NOW)[0], 404)

    def test_the_cockpit_marks_a_find(self):
        status, _, body, events = tak_finds.http_post(self.h, "/finds/1", b'{"state": "confirmed"}', NOW)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["find"]["by"], "Cockpit")
        self.assertEqual(kinds(events), ["b-m-p-s-m", "b-t-f"])

    def test_bad_marks(self):
        self.assertEqual(tak_finds.http_post(self.h, "/finds/1", b'{"state": "maybe"}', NOW)[0], 400)
        self.assertEqual(tak_finds.http_post(self.h, "/finds/1", b"rubbish", NOW)[0], 400)
        self.assertEqual(tak_finds.http_post(self.h, "/finds/x", b'{"state": "false"}', NOW)[0], 400)
        self.assertEqual(tak_finds.http_post(self.h, "/finds/9", b'{"state": "false"}', NOW)[:2], (404, "application/json"))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class PictureServer(unittest.TestCase):
    """picture.py's own :8092 server, started on a spare port of this Mac, answering /finds."""

    @classmethod
    def setUpClass(cls):
        import picture
        cls.picture = picture.Picture(geoid=0.0)
        cls.picture.finds = hub()
        cls.picture.finds.update(detections(frame(time.time(), [feet(320, 180)])), time.time())
        cls.port = free_port()
        picture.serve_listing(cls.picture, cls.port)

    def ask(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request(method, path, body=body, headers={"Host": "127.0.0.1:8092", **(headers or {})})
        r = c.getresponse()
        return r.status, r.read()

    def test_the_list_and_marking(self):
        status, body = self.ask("GET", "/finds")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["finds"][0]["n"], 1)
        status, body = self.ask("POST", "/finds/1", b'{"state": "confirmed"}', {"Content-Length": "22"})
        self.assertEqual((status, json.loads(body)["find"]["state"]), (200, "confirmed"))

    def test_a_web_page_cannot_mark(self):
        status, _ = self.ask("POST", "/finds/1", b'{"state": "false"}', {"Origin": "http://evil.example", "Content-Length": "18"})
        self.assertEqual(status, 403)

    def test_the_cockpit_page_may_change_the_settings_itself(self):
        body = b'{"min_score": 0.4}'
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("POST", "/finds/settings", body=body, headers={"Host": "127.0.0.1:8092", "Origin": "http://localhost:8091",
                                                                 "Content-Length": str(len(body))})
        r = c.getresponse()
        self.assertEqual((r.status, json.loads(r.read())["settings"]["min_score"]), (200, 0.4))
        self.assertEqual(r.getheader("Access-Control-Allow-Origin"), "http://localhost:8091")

    def test_but_not_another_page_or_a_mark(self):
        self.assertEqual(self.ask("POST", "/finds/settings", b'{"min_frames": 2}', {"Origin": "http://evil.example",
                                                                                     "Content-Length": "17"})[0], 403)
        self.assertEqual(self.ask("POST", "/finds/1", b'{"state": "false"}', {"Origin": "http://localhost:8091",
                                                                             "Content-Length": "18"})[0], 403)

    def test_another_host_name_gets_nothing(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("GET", "/finds", headers={"Host": "evil.example:8092"})
        self.assertEqual(c.getresponse().status, 403)

    def test_the_old_paths_still_work(self):
        self.assertEqual(self.ask("GET", "/team")[0], 200)
        self.assertEqual(self.ask("GET", "/nothing")[0], 404)


class SteerProxy(unittest.TestCase):
    def test_finds_pass_through_steer(self):
        os.environ.setdefault("MAVLINK20", "1")
        import steer
        seen = []

        class Answer:
            status = 200
            headers = {"Content-Type": "image/jpeg"}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"jpeg"

        def opener(req, timeout):
            seen.append((req.full_url, req.get_method(), req.data))
            return Answer()
        with unittest.mock.patch("urllib.request.urlopen", opener):
            self.assertEqual(steer.ask_finds("/1.jpg"), (200, "image/jpeg", b"jpeg"))
            steer.ask_finds("/1", {"state": "false"})
        self.assertEqual(seen[0][:2], ("http://127.0.0.1:8092/finds/1.jpg", "GET"))
        self.assertEqual(seen[1], ("http://127.0.0.1:8092/finds/1", "POST", b'{"state": "false"}'))

    def test_a_missing_hub_is_an_empty_list(self):
        import steer

        def down(req, timeout):
            raise OSError("refused")
        with unittest.mock.patch("urllib.request.urlopen", down):
            status, kind, body = steer.ask_finds()
        self.assertEqual((status, json.loads(body)["finds"]), (200, []))


if __name__ == "__main__":
    unittest.main()

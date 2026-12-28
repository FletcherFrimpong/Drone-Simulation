"""picture.py's relay between phones: deletes reach the others, file shares are passed on, a direct message goes only
to the person it names, and a phone that joins late sees the others. No phone or network needed beyond 127.0.0.1."""
import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import picture  # noqa: E402
from tests.test_picture import NOW, phone  # noqa: E402


def delete(target):
    return (f'<event version="2.0" uid="del-1" type="t-x-d-d" how="h-g-i-g-o" time="{picture.stamp(NOW)}" '
            f'start="{picture.stamp(NOW)}" stale="{picture.stamp(NOW + 20)}"><point lat="0" lon="0" hae="0" ce="9999999" '
            f'le="9999999"/><detail><link uid="{target}" relation="none" type="none"/><__forcedelete/></detail></event>')


def share(dest=None):
    marti = f'<marti><dest callsign="{dest}"/></marti>' if dest else ""
    return (f'<event version="2.0" uid="share-1" type="b-f-t-r" how="h-e" time="{picture.stamp(NOW)}" '
            f'start="{picture.stamp(NOW)}" stale="{picture.stamp(NOW + 60)}"><point lat="0" lon="0" hae="0" ce="9999999" '
            f'le="9999999"/><detail><fileshare filename="a.zip" name="a" senderUrl="https://x/a" sha256="ab" '
            f'sizeInBytes="1" senderUid="phone-1" senderCallsign="Kwaw"/>{marti}</detail></event>')


def direct_chat(to_callsign):
    return (f'<event version="2.0" uid="GeoChat.phone-1.x.1" type="b-t-f" how="h-g-i-g-o" time="{picture.stamp(NOW)}" '
            f'start="{picture.stamp(NOW)}" stale="{picture.stamp(NOW + 86400)}"><point lat="57.1" lon="-2.0" hae="0" '
            f'ce="9999999" le="9999999"/><detail><__chat id="x" chatroom="{to_callsign}" senderCallsign="Kwaw">'
            f'<chatgrp uid0="phone-1" uid1="x" id="x"/></__chat><link uid="phone-1" type="a-f-G-U-C" relation="p-p"/>'
            f'<remarks source="BAO.F.ATAK.phone-1" to="x" time="{picture.stamp(NOW)}">hello</remarks>'
            f'<marti><dest callsign="{to_callsign}"/></marti></detail></event>')


async def hub_with(n):
    p = picture.Picture(50.3)
    server = await asyncio.start_server(p.client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    conns = [await asyncio.open_connection("127.0.0.1", port) for _ in range(n)]
    await asyncio.sleep(0.1)
    return p, server, port, conns


async def heard(reader, wait=0.4):
    try:
        return await asyncio.wait_for(reader.read(65536), wait)
    except asyncio.TimeoutError:
        return b""


def close(server, conns):
    for _, w in conns:
        w.close()
    server.close()


class Relay(unittest.TestCase):
    def test_a_delete_from_a_phone_reaches_the_others_and_clears_the_marker(self):
        async def run():
            p, server, _, conns = await hub_with(2)
            (r1, w1), (r2, w2) = conns
            w1.write(phone(uid="marker-1", kind="b-m-p-s-m").encode())
            await w1.drain()
            await heard(r2)
            w1.write(delete("marker-1").encode())
            await w1.drain()
            got = await heard(r2)
            close(server, conns)
            return got, p
        got, p = asyncio.run(run())
        self.assertIn(b't-x-d-d', got)
        self.assertNotIn("marker-1", p.entities)

    def test_a_phone_cannot_delete_our_drone(self):
        async def run():
            p, server, _, conns = await hub_with(2)
            (r1, w1), (r2, w2) = conns
            await heard(r2)                                    # anything the hub sends on joining
            w1.write(delete(picture.DRONE_UID).encode())
            await w1.drain()
            got = await heard(r2)
            close(server, conns)
            return got
        self.assertNotIn(b't-x-d-d', asyncio.run(run()))

    def test_a_file_share_is_passed_on(self):
        async def run():
            p, server, _, conns = await hub_with(2)
            (r1, w1), (r2, w2) = conns
            w1.write(share().encode())
            await w1.drain()
            got = await heard(r2)
            close(server, conns)
            return got
        self.assertIn(b'b-f-t-r', asyncio.run(run()))

    def test_a_direct_message_goes_only_to_the_person_named(self):
        async def run():
            p, server, _, conns = await hub_with(3)
            (r1, w1), (r2, w2), (r3, w3) = conns
            w2.write(phone(uid="phone-2", callsign="Ama").encode())
            w3.write(phone(uid="phone-3", callsign="Kofi").encode())
            await asyncio.gather(w2.drain(), w3.drain())
            await asyncio.sleep(0.2)
            await asyncio.gather(heard(r1), heard(r2), heard(r3))
            w1.write(direct_chat("Ama").encode())
            await w1.drain()
            got2, got3 = await asyncio.gather(heard(r2), heard(r3))
            close(server, conns)
            return got2, got3
        got2, got3 = asyncio.run(run())
        self.assertIn(b"hello", got2)
        self.assertNotIn(b"hello", got3)

    def test_a_phone_that_joins_late_sees_the_others(self):
        async def run():
            p, server, port, conns = await hub_with(1)
            (r1, w1), = conns
            w1.write(phone(uid="phone-1", callsign="Kwaw", stale=4102444800).encode())
            await w1.drain()
            await asyncio.sleep(0.2)
            r2, w2 = await asyncio.open_connection("127.0.0.1", port)
            got = await heard(r2)
            close(server, conns + [(r2, w2)])
            return got
        self.assertIn(b'uid="phone-1"', asyncio.run(run()))


if __name__ == "__main__":
    unittest.main()

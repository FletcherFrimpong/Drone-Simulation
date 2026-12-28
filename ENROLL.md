# One-scan iTAK sign-up (tak_enroll.py)

A phone scans one QR code. iTAK makes its own key, gets a certificate from the team CA on port **8446**, and joins
picture.py on **8089**. It's the same CA as tak_certs.py, so `certs/revoked.txt` and `phone_name()` work unchanged.

```
.venv/bin/python tak_enroll.py serve                       # the sign-up port, 8446 (leave it running)
.venv/bin/python tak_enroll.py invite Ama                  # one-time password + certs/invites/Ama.png
.venv/bin/python tak_enroll.py invite Ama --host 192.168.0.32 --hours 4
```

On the phone, go to iTAK > Settings > Network > Servers > + > **Scan QR** and point it at the picture.
picture.py can also run the port in-process with `tak_enroll.start("0.0.0.0")`, which returns a server that is
already running in a thread; `server.shutdown()` stops it.

## Rules

- The certificate's CN is always the invited name. Whatever name the phone's request carries is ignored.
- Each password works once and expires after 24 h (`--hours`). Making a new invite for the same name replaces
  the old one. `certs/enroll.json` keeps only a salted scrypt hash. The QR picture is deleted when it's used.
- A name in `certs/revoked.txt` can't be invited or signed. After 5 failed tries in 15 min, the address (and the
  name) gets HTTP 429.
- `enroll.log` records time, address, method, path and result for each request, never a body or password.
- tak_enroll.py never makes a CA. Run tak_certs.py first.

## What iTAK calls, and our answers

| Route | Answer | Source |
|---|---|---|
| `GET /Marti/api/tls/config` | `<ns2:certificateConfig …><nameEntries><nameEntry name="O" …/><nameEntry name="OU" …/></nameEntries>`, `text/plain` | OTS [certificate_enrollment_api.py](https://github.com/brian7704/OpenTAKServer/blob/master/opentakserver/blueprints/marti_api/certificate_enrollment_api.py). TAK Server [CertManagerApi.java](https://github.com/TAK-Product-Center/Server/blob/main/src/takserver-core/takserver-war/src/main/java/com/bbn/tak/tls/CertManagerApi.java). CoreConfig.xsd allows only `nameEntries` in this element, so validity isn't sent. We sign for 365 days. |
| `POST /Marti/api/tls/signClient/v2?clientUid=&version=` | Body: CSR as base64 DER (PEM also accepted). Basic auth: name and one-time password. Answer: `{"signedCert": "<PEM body, no BEGIN/END>", "ca0": "<CA>"}`. For `Accept` of `*/*`, `application/json` or none, it's `application/json`. For `text/plain`, it's the same JSON sent as `text/plain` (OTS: "iTAK expects a JSON response but with the Content-Type header set to text/plain"). For `application/xml`, it's `<enrollment><signedCert/><ca/></enrollment>`. | Same two files |
| `POST /Marti/api/tls/signClient` (old) | PKCS#12 holding `signedCert` and `ca0`, password `atakatak`, 3DES | TAK Server `signClientCert` |
| `GET /Marti/api/tls/profile/enrollment` | `204 No Content` (we have no settings package to give) | OTS `device_profile_marti_api.py` sends a zip here. 204 is our minimal stand-in. |

**QR content.** The QR holds the "TAK Registration" JSON, which TAKTracker
([issue #66](https://github.com/flighttactics/TAKTracker/issues/66), `QRCodeParser.swift`) attributes to ATAK's TAK
Registration plugin. iTAK 2.12.3's App Store notes say it "adds support for QR Code enrollment using predefined
JSON string format".

```
{"passphrase":"false","type":"registration","serverCredentials":{"connectionString":"HOST:8089:ssl"},
 "userCredentials":{"username":"NAME","password":"…","registrationId":"<uuid>"}}
```

The format has no field for the enrollment port. TAK clients use 8446 by default, and TAKTracker's
`DEFAULT_CSR_PORT` is 8446. The older iTAK QR is the CSV `name,host,8089,SSL`, which OpenTAKServer's
`/api/itak_qr_string` uses. It carries no password, so iTAK would ask for one.

The QR is drawn by `qr_png.py`, a plain-Python encoder (byte mode, level M). There's no QR library in .venv. The
tests decode its output with OpenCV.

## Will iTAK accept our own (self-signed) CA on 8446?

**Probably not as things stand. Not tested on a phone.**

- OpenTAKServer's docs say: "In order to use a QR code for iTAK enrollment, your server must be configured with a
  signed certificate from Let's Encrypt or a similar trusted certificate authority"
  ([docs](https://docs.opentakserver.io/certificate_enrollment.html)). In
  [OTS #226](https://github.com/brian7704/OpenTAKServer/issues/226), the maintainer advises putting Let's Encrypt
  on 443 and 8446 only. 8443 and 8089 stay on the server's own CA. Users there report that "scan QR, then
  username and password" works on that setup.
- The reason: a server package (tak_certs.py) brings `truststore-root.p12`, so iTAK trusts our CA. A QR code
  brings no CA. During sign-up iTAK can only use iOS's own trust, and a private CA fails that.
- After sign-up, 8089 works with our CA. The `ca0` in the answer gives iTAK the CA it then trusts for the stream.
  That matches OTS, where 8089 is self-signed.

What can be done, from least to most setup:

1. **Install our CA on the iPhone** (unverified that iTAK honours it). AirDrop `certs/ca.pem` renamed to `ca.cer`.
   Never send `ca.key`. Install it under Settings > General > VPN & Device Management. Then turn it on under
   Settings > General > About > Certificate Trust Settings > full trust. iOS then trusts our CA system-wide. If iTAK
   uses iOS's default trust check for 8446, the QR then works. Our server certificate already meets iOS's rules
   (SAN, serverAuth EKU, RSA 2048, SHA-256, 800 days, under 825). The catch: every phone needs this step first,
   which is close to the effort of the server package.
2. **Let's Encrypt for a hostname on 8446 only.** Get a hostname, which can resolve to the Mac's LAN address. Get a
   certificate for it with the DNS-01 challenge, so nothing has to be open to the internet. Save it as
   `certs/enroll_public.pem` (full chain) and `certs/enroll_public.key`, and tak_enroll.py serves it on 8446. Also
   remake `server.pem` for that hostname (`tak_certs.py <name> --host thehostname`) and invite with
   `--host thehostname`. Port 8089 stays on the team CA. This is OTS's recommended setup. Renewal comes every 90
   days. None of this is set up.
3. **Fall back to the server package** (`tak_certs.py NAME`, AirDrop the zip). It works today without public trust.

## Not verified on a real iPhone

- Whether iTAK 2.12.3 reads this exact JSON. The format comes from TAKTracker and ATAK. iTAK's own spec isn't public.
- Whether iTAK accepts our private CA on 8446 with or without the installed profile.
- Which `Accept` header iTAK sends. All three answers are served.
- Whether iTAK calls anything else after enrolling, such as `profile/enrollment` or 8443 routes we don't serve.
  `enroll.log` will show it.

## Scan to watch (tak_join.py) vs QR enrollment (tak_enroll.py)

Two different QR codes:

| | **Scan to watch** (tak_join.py, port 8097) | **QR enrollment** (tak_enroll.py, port 8446) |
|---|---|---|
| Scanned with | the iPhone's own Camera app | iTAK > Servers > + > Scan QR |
| QR holds | a link: `http://<host>:8097/join/<token>` | TAK Registration JSON with a one-time password |
| What arrives | the same `<name>_iTAK.zip` as tak_certs.py (config.pref, legacy-3DES .p12, team CA) | a certificate signed for iTAK's own key |
| Trust problem | none: the zip brings the team CA, like the AirDrop package | iTAK may refuse our private CA on 8446 (above) |
| Lasts | 15 min; the page view is free, the first zip download spends it, a repeat within 60 s is allowed (iOS fetches twice) | 24 h, one sign-up |

In the cockpit: **INVITE** (top right, beside SOUND) > name > **Make QR**. The newcomer scans it, taps the link,
taps **Open in iTAK**, then picks iTAK in the share sheet. The list under the QR shows who was invited and whether
their link was used; **Remove** adds them to `certs/revoked.txt` and kills their link, and picture.py closes their
open connection at once (it also refuses every later connect: `Picture.client` checks `revoked()` on each one).
From the terminal: `tak_join.py invite NAME [--host IP] [--minutes 15] [--replace]`, `tak_join.py revoke NAME`.

- picture.py `--lan` opens 8097 (`tak_join.start()`); invites go through its 127.0.0.1:8092 API (`/join/invite`,
  `/join/revoke`, `/join/people`), which steer.py passes on with its usual Host / Origin checks and audit lines.
- Viewers can't task: tasking (`tak_tasking.Tasker.handle`), confirming or calling finds false and "look"
  (`tak_finds`) all check `tak_tasking.load_taskers()`: certs/taskers.txt, or roles.txt's requesters. Scan to watch
  never writes either file, so an invited person can watch the map, video and finds and chat, nothing more.
- The link is plain HTTP on the Wi-Fi and the zip holds their private key: show the QR only to the person it is for.
  Only a SHA-256 of each token is kept (`certs/join.json`); `join.log` shows paths with the token cut to 6 characters.
  Unknown links are 404, used or expired 410, and 5 bad links from one address in 15 min give 429.
- Not yet verified on a real iPhone: whether Safari offers iTAK in the download's share sheet for a `.zip`
  (it may save to Files > Downloads first, then iTAK > Servers > + > Upload Server Package), and whether
  Safari fetches the zip twice.

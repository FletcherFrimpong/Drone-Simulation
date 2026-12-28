"""Certificates for the team picture's encrypted link (picture.py, port 8089), and a connection file for each person.

    .venv/bin/python tak_certs.py Kwaw                       # makes certs/packages/Kwaw_iTAK.zip
    .venv/bin/python tak_certs.py Ama --host 192.168.0.32    # the address phones use to reach this Mac

AirDrop the zip to the iPhone (it lands in Files > Downloads), then in iTAK: Settings > Network > Servers > + >
Upload Server Package, and pick it. iTAK sets up the server from it, so nobody types a username or password (the
other choices, "Connect with credentials" and "Scan QR", enrol on port 8446, which this setup does not have).
The layout and settings match OpenTAKServer's iTAK package, which is known to work: a flat zip, cert/ paths. Each person gets their own certificate, so one lost phone can be cut off alone (delete
certs/people/<name>.* and add the name to certs/revoked.txt).

Everything lands in certs/, which git ignores: ca.key there is the key to the whole team, so it never leaves this Mac.
The first run makes the team's own certificate authority (CA) and this Mac's server certificate; later runs reuse them,
and remake the server certificate only when --host changes.

The .p12 files use the older encryption (3DES, SHA-1) that iOS imports reliably, as OpenTAKServer's packages do.
"""
import argparse
import datetime as dt
import ipaddress
import re
import secrets
import socket
import zipfile
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CERTS = Path(__file__).parent / "certs"
SSL_PORT = 8089
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,31}$")


def now():
    return dt.datetime.now(dt.timezone.utc)


def new_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def save_key(key, path):
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                       serialization.NoEncryption()))
    path.chmod(0o600)


def load_key(path):
    return serialization.load_pem_private_key(path.read_bytes(), password=None)


def save_cert(cert, path):
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def load_cert(path):
    return x509.load_pem_x509_certificate(path.read_bytes())


def name(cn):
    return x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Drone sim team"),
                      x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def issue(ca_key, ca_cert, key, cn, days, usage, sans=()):
    """A certificate for key, signed by the team CA."""
    b = (x509.CertificateBuilder().subject_name(name(cn)).issuer_name(ca_cert.subject)
         .public_key(key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now() - dt.timedelta(minutes=5)).not_valid_after(now() + dt.timedelta(days=days))
         .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
         .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=True, content_commitment=False,
                                      data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                      crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
         .add_extension(x509.ExtendedKeyUsage([usage]), critical=False)
         .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
         .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False))
    if sans:
        b = b.add_extension(x509.SubjectAlternativeName(list(sans)), critical=False)
    return b.sign(ca_key, hashes.SHA256())


def team_ca(folder=None):
    """The team's certificate authority: made once, kept in certs/ (or folder, for the tests)."""
    folder = Path(folder or CERTS)
    key_path, cert_path = folder / "ca.key", folder / "ca.pem"
    if key_path.exists() and cert_path.exists():
        return load_key(key_path), load_cert(cert_path)
    key = new_key()
    cn = "Drone sim team CA"
    cert = (x509.CertificateBuilder().subject_name(name(cn)).issuer_name(name(cn))
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now() - dt.timedelta(minutes=5)).not_valid_after(now() + dt.timedelta(days=5 * 365))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=False, content_commitment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                         crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    save_key(key, key_path)
    save_cert(cert, cert_path)
    print("  made the team's certificate authority (certs/ca.pem)")
    return key, cert


def server_cert(ca_key, ca_cert, host, folder=None):
    """This Mac's certificate for port 8089, naming the address phones use. Remade when the address changes."""
    folder = Path(folder or CERTS)
    key_path, cert_path = folder / "server.key", folder / "server.pem"
    try:
        sans = [x509.IPAddress(ipaddress.ip_address(host))]
    except ValueError:
        sans = [x509.DNSName(host)]
    sans += [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    if key_path.exists() and cert_path.exists():
        old = load_cert(cert_path)
        try:
            names = old.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        except x509.ExtensionNotFound:
            names = []
        if all(s in names for s in sans) and old.not_valid_after_utc > now() + dt.timedelta(days=30):
            return
    key = new_key()
    # 825 days at most: iOS refuses server certificates that last longer
    cert = issue(ca_key, ca_cert, key, host, 800, ExtendedKeyUsageOID.SERVER_AUTH, sans)
    save_key(key, key_path)
    save_cert(cert, cert_path)
    print(f"  made this Mac's server certificate for {host}")


def legacy(password):
    """The older .p12 encryption iOS imports reliably."""
    return (serialization.PrivateFormat.PKCS12.encryption_builder()
            .kdf_rounds(2048)
            .key_cert_algorithm(pkcs12.PBES.PBESv1SHA1And3KeyTripleDESCBC)
            .hmac_hash(hashes.SHA1())
            .build(password.encode()))


def config_pref(host, person, password):
    """iTAK's settings file: one encrypted server, and where its two certificate files are."""
    return f"""<?xml version='1.0' standalone='yes'?>
<preferences>
<preference version="1" name="cot_streams">
<entry key="count" class="class java.lang.Integer">1</entry>
<entry key="description0" class="class java.lang.String">Drone sim</entry>
<entry key="enabled0" class="class java.lang.Boolean">true</entry>
<entry key="connectString0" class="class java.lang.String">{host}:{SSL_PORT}:ssl</entry>
</preference>
<preference version="1" name="com.atakmap.app_preferences">
<entry key="displayServerConnectionWidget" class="class java.lang.Boolean">true</entry>
<entry key="caLocation" class="class java.lang.String">cert/truststore-root.p12</entry>
<entry key="caPassword" class="class java.lang.String">{password}</entry>
<entry key="clientPassword" class="class java.lang.String">{password}</entry>
<entry key="certificateLocation" class="class java.lang.String">cert/{person}.p12</entry>
</preference>
</preferences>
"""


def make_package(person, host, folder=None):
    """certs/packages/<person>_iTAK.zip: config.pref, <person>.p12 (their certificate) and truststore-root.p12
    (the team CA, so iTAK trusts this Mac). Laid out flat, as OpenTAKServer's iTAK packages are."""
    folder = Path(folder or CERTS)    # certs/; tak_join.py's tests pass a temp folder
    for d in (folder, folder / "people", folder / "packages"):
        d.mkdir(exist_ok=True)
        d.chmod(0o700)
    ca_key, ca_cert = team_ca(folder)
    server_cert(ca_key, ca_cert, host, folder)
    key = new_key()
    cert = issue(ca_key, ca_cert, key, person, 365, ExtendedKeyUsageOID.CLIENT_AUTH)
    save_cert(cert, folder / "people" / f"{person}.pem")
    password = secrets.token_urlsafe(12)
    client_p12 = pkcs12.serialize_key_and_certificates(person.encode(), key, cert, [ca_cert], legacy(password))
    trust_p12 = pkcs12.serialize_key_and_certificates(b"truststore-root", None, None, [ca_cert], legacy(password))
    out = folder / "packages" / f"{person}_iTAK.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("config.pref", config_pref(host, person, password))
        z.writestr(f"{person}.p12", client_p12)
        z.writestr("truststore-root.p12", trust_p12)
    out.chmod(0o600)
    return out


def this_macs_address():
    """The address other devices on the Wi-Fi reach this Mac at (no packet is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.168.0.1", 9))
        return s.getsockname()[0]


def main():
    p = argparse.ArgumentParser(description="Make an iTAK connection file for one person.")
    p.add_argument("person", help="their name or callsign: letters, numbers, spaces, - _ . (up to 32)")
    p.add_argument("--host", help="the address phones use to reach this Mac (default: its Wi-Fi address)")
    a = p.parse_args()
    if not NAME_OK.match(a.person):
        p.error("use letters, numbers, spaces, - _ or . (up to 32 characters)")
    host = a.host or this_macs_address()
    out = make_package(a.person, host)
    print(f"connection file for {a.person}: {out}\n"
          f"  AirDrop it to their iPhone, then in iTAK: Settings > Network > Servers > + > Upload Server Package.\n"
          f"  It connects to {host}:{SSL_PORT}; picture.log shows the phone joining, or why it was turned away.\n"
          f"  It holds their private key: send it only to them, and delete it from wherever it was sent through.")


if __name__ == "__main__":
    main()

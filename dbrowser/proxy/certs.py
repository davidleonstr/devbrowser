"""Certificate authority for HTTPS interception.

A local CA signs one certificate per host. All leaf certificates share ONE key pair, so the browser can be
told to accept only that key (--ignore-certificate-errors-spki-list): your system trust store is not
touched and certificate errors for real sites are not disabled.

Needs the optional 'cryptography' package. Without it `ready` stays False and HTTPS is only tunnelled.
"""
import base64
import datetime
import hashlib
import ipaddress
import os
import re
import shutil
import ssl
import threading
import time
from pathlib import Path
from types import SimpleNamespace

class CertAuthority:
    def __init__(self, directory):
        self.dir = Path(directory)
        self.ready = False
        self.error = ""
        self.spki = ""                      # base64 sha256 of the shared leaf public key
        self._ctx = {}
        self._lock = threading.Lock()
        self.ca_cert_path = self.dir / "ca.pem"
        self._ca_key_path = self.dir / "ca.key"
        self._leaf_key_path = self.dir / "leaf.key"
        try:
            self._init()
        except ImportError:
            self.error = "The 'cryptography' package is not installed (pip install cryptography)."
        except Exception as e:              # never prevent the browser from starting
            self.error = "%s: %s" % (type(e).__name__, e)

    # ------------------------------------------------------------------ setup
    def _init(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
        self._m = SimpleNamespace(x509=x509, hashes=hashes, ser=serialization, rsa=rsa,
                                  eku=ExtendedKeyUsageOID, oid=NameOID)
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "hosts").mkdir(exist_ok=True)

        fresh = False
        if self.ca_cert_path.exists() and self._ca_key_path.exists():
            self._ca_key = self._load_key(self._ca_key_path)
            self._ca_cert = x509.load_pem_x509_certificate(self.ca_cert_path.read_bytes())
        else:
            fresh = True
            self._ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            self._ca_cert = self._make_ca(self._ca_key)
            self._save_key(self._ca_key, self._ca_key_path)
            self.ca_cert_path.write_bytes(self._ca_cert.public_bytes(serialization.Encoding.PEM))
        if fresh:                           # old leaf certificates belong to the previous CA
            for p in (self.dir / "hosts").glob("*.pem"):
                try:
                    p.unlink()
                except OSError:
                    pass

        if self._leaf_key_path.exists():
            self._leaf_key = self._load_key(self._leaf_key_path)
        else:
            self._leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            self._save_key(self._leaf_key, self._leaf_key_path)
        der = self._leaf_key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.spki = base64.b64encode(hashlib.sha256(der).digest()).decode()
        self.ready = True

    def _load_key(self, path):
        return self._m.ser.load_pem_private_key(Path(path).read_bytes(), password=None)

    def _save_key(self, key, path):
        s = self._m.ser
        Path(path).write_bytes(key.private_bytes(s.Encoding.PEM, s.PrivateFormat.PKCS8, s.NoEncryption()))
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _make_ca(self, key):
        m = self._m
        x509 = m.x509
        name = x509.Name([x509.NameAttribute(m.oid.COMMON_NAME, "DevBrowser Proxy CA"),
                          x509.NameAttribute(m.oid.ORGANIZATION_NAME, "DevBrowser")])
        now = datetime.datetime.now(datetime.timezone.utc)
        return (x509.CertificateBuilder()
                .subject_name(name).issuer_name(name)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=3650))
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                             content_commitment=False, key_encipherment=False,
                                             data_encipherment=False, key_agreement=False,
                                             encipher_only=False, decipher_only=False), critical=True)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                .sign(key, m.hashes.SHA256()))

    def _make_leaf(self, host):
        m = self._m
        x509 = m.x509
        try:
            san = x509.IPAddress(ipaddress.ip_address(host))
        except ValueError:
            san = x509.DNSName(host)
        now = datetime.datetime.now(datetime.timezone.utc)
        return (x509.CertificateBuilder()
                .subject_name(x509.Name([x509.NameAttribute(m.oid.COMMON_NAME, host[:64])]))
                .issuer_name(self._ca_cert.subject)
                .public_key(self._leaf_key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(days=1))
                .not_valid_after(now + datetime.timedelta(days=365))
                .add_extension(x509.SubjectAlternativeName([san]), critical=False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=True,
                                             content_commitment=False, data_encipherment=False,
                                             key_agreement=False, key_cert_sign=False, crl_sign=False,
                                             encipher_only=False, decipher_only=False), critical=True)
                .add_extension(x509.ExtendedKeyUsage([m.eku.SERVER_AUTH]), critical=False)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(self._leaf_key.public_key()),
                               critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self._ca_key.public_key()),
                               critical=False)
                .sign(self._ca_key, m.hashes.SHA256()))

    # ------------------------------------------------------------------ API
    def server_context(self, host):
        """SSLContext (server side) presenting a certificate for `host`."""
        with self._lock:
            ctx = self._ctx.get(host)
            if ctx is not None:
                return ctx
            safe = re.sub(r"[^A-Za-z0-9_.-]", "_", host)[:100] or "host"
            path = self.dir / "hosts" / (safe + ".pem")
            stale = path.exists() and (time.time() - path.stat().st_mtime) > 300 * 86400
            if stale or not path.exists():
                enc = self._m.ser.Encoding.PEM
                path.write_bytes(self._make_leaf(host).public_bytes(enc) + self._ca_cert.public_bytes(enc))
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(path), str(self._leaf_key_path))
            ctx.set_alpn_protocols(["http/1.1"])
            self._ctx[host] = ctx
            return ctx

    def export_ca(self, dest):
        shutil.copyfile(self.ca_cert_path, dest)
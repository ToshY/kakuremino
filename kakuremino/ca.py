"""Certificate authority for the forward proxy: signs a certificate for each host it intercepts."""

import datetime
import ipaddress
import os
import ssl
import tempfile
from collections import OrderedDict
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CA_CERT_FILE = "kakuremino-ca.pem"
CA_KEY_FILE = "kakuremino-ca-key.pem"
CA_VALIDITY = datetime.timedelta(days=3650)
LEAF_VALIDITY = datetime.timedelta(days=365)
MAX_CACHED_HOSTS = 1000


class CertificateAuthority:
    def __init__(self, key: ec.EllipticCurvePrivateKey, cert: x509.Certificate):
        self.key = key
        self.cert = cert
        self.cert_pem = cert.public_bytes(serialization.Encoding.PEM)
        self._contexts: OrderedDict[str, ssl.SSLContext] = OrderedDict()

    @classmethod
    def load_or_create(cls, directory: Path | None) -> "CertificateAuthority":
        if directory is not None:
            cert_path, key_path = directory / CA_CERT_FILE, directory / CA_KEY_FILE
            if cert_path.exists() and key_path.exists():
                key = serialization.load_pem_private_key(
                    key_path.read_bytes(), password=None
                )
                if not isinstance(key, ec.EllipticCurvePrivateKey):
                    raise ValueError(f"{key_path}: expected an EC private key")
                return cls(key, x509.load_pem_x509_certificate(cert_path.read_bytes()))

        key, cert = _create_ca()
        if directory is not None:
            directory.mkdir(parents=True, exist_ok=True)
            _write_private(
                directory / CA_KEY_FILE,
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                ),
            )
            (directory / CA_CERT_FILE).write_bytes(
                cert.public_bytes(serialization.Encoding.PEM)
            )
        return cls(key, cert)

    def context_for(self, host: str) -> ssl.SSLContext:
        context = self._contexts.get(host)
        if context is not None:
            self._contexts.move_to_end(host)
            return context

        key = ec.generate_private_key(ec.SECP256R1())
        cert = self._sign_leaf(host, key)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        # Debian's Python (the image's) leaves the minimum to the system's OpenSSL configuration.
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        # SSLContext loads certificates only from files: a private temp dir (0700), removed once loaded.
        with tempfile.TemporaryDirectory(prefix="kakuremino-certs-") as directory:
            path = Path(directory) / "leaf.pem"
            path.write_bytes(
                cert.public_bytes(serialization.Encoding.PEM)
                + key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            context.load_cert_chain(path)
        # Only HTTP/1.1 is spoken to clients; the engine picks its own protocol upstream.
        context.set_alpn_protocols(["http/1.1"])

        self._contexts[host] = context
        if len(self._contexts) > MAX_CACHED_HOSTS:
            self._contexts.popitem(last=False)
        return context

    def _sign_leaf(
        self, host: str, key: ec.EllipticCurvePrivateKey
    ) -> x509.Certificate:
        now = datetime.datetime.now(datetime.UTC)
        try:
            san: x509.GeneralName = x509.IPAddress(ipaddress.ip_address(host))
        except ValueError:
            san = x509.DNSName(host)
        return (
            x509.CertificateBuilder()
            .subject_name(
                x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host[:64])])
            )
            .issuer_name(self.cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + LEAF_VALIDITY)
            .add_extension(x509.SubjectAlternativeName([san]), critical=False)
            .add_extension(
                x509.BasicConstraints(ca=False, path_length=None), critical=True
            )
            .add_extension(
                x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
            )
            # Required by strict verifiers (e.g. Python 3.13's default VERIFY_X509_STRICT).
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(
                    self.key.public_key()
                ),
                critical=False,
            )
            .sign(self.key, hashes.SHA256())
        )


def _create_ca() -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Kakuremino proxy CA")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + CA_VALIDITY)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    return key, cert


def _write_private(path: Path, data: bytes) -> None:
    """A file left at `path` (other permissions, a symlink) is removed, never written through."""
    path.unlink(missing_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as file:
        file.write(data)

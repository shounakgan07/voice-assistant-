"""Generate a self-signed certificate covering this machine's private addresses.

Why this is needed at all: browsers only expose getUserMedia in a secure
context. Over plain HTTP the microphone is unavailable from every origin except
localhost, and no per-site setting changes that. Serving the app to another
device therefore requires TLS, even on a trusted private network.

Self-signed means each client sees a warning once and has to accept it. Once
accepted the origin is a secure context and the microphone works. This is a
development convenience, not a security measure — it encrypts the transport but
proves nothing about identity.

Every private IPv4 on the machine is added as a SAN, so the same certificate
covers localhost, the LAN and any ZeroTier/Tailscale address without needing to
know them ahead of time.

    python make_cert.py            # writes certs/dev-cert.pem + certs/dev-key.pem
    python make_cert.py --print    # show the addresses that would be covered
"""

import ipaddress
import socket
import subprocess
import sys
from pathlib import Path

CERT_DIR = Path(__file__).parent / "certs"
CERT_FILE = CERT_DIR / "dev-cert.pem"
KEY_FILE = CERT_DIR / "dev-key.pem"
DAYS = 825  # the longest span current browsers accept for a leaf certificate


def _enumerate_interfaces() -> set[str]:
    """Every IPv4 address on every interface, via the OS.

    The socket-level tricks below find only interfaces the hostname resolves to
    or that carry a default route. Overlay networks satisfy neither: a ZeroTier
    or Tailscale address is on its own interface with no default route, so it
    stays invisible and the certificate silently omits exactly the address the
    remote device will connect to. Asking the OS directly is the only reliable
    way to see them.
    """
    if sys.platform == "win32":
        command = [
            "powershell", "-NoProfile", "-Command",
            "Get-NetIPAddress -AddressFamily IPv4 | Select-Object -ExpandProperty IPAddress",
        ]
    else:
        command = ["sh", "-c", "ip -4 -o addr show 2>/dev/null | awk '{print $4}' | cut -d/ -f1 || ifconfig"]

    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return set()

    found = set()
    for token in result.stdout.replace(",", " ").split():
        token = token.strip()
        try:
            ipaddress.IPv4Address(token)
        except ValueError:
            continue
        found.add(token)
    return found


def local_addresses() -> list[str]:
    """Private IPv4 addresses on this machine."""
    found = _enumerate_interfaces()
    hostname = socket.gethostname()

    try:
        for _, _, _, _, sockaddr in socket.getaddrinfo(hostname, None, socket.AF_INET):
            found.add(sockaddr[0])
    except socket.gaierror:
        pass

    # A UDP connect to an off-machine address reveals the outbound interface
    # without sending anything, so this works offline too.
    for probe in ("10.255.255.255", "192.168.255.255", "172.31.255.255", "8.8.8.8"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((probe, 1))
            found.add(sock.getsockname()[0])
        except OSError:
            pass
        finally:
            sock.close()

    usable = []
    for address in found:
        try:
            parsed = ipaddress.IPv4Address(address)
        except ValueError:
            continue
        if parsed.is_private and not parsed.is_loopback and not parsed.is_link_local:
            usable.append(address)
    return sorted(usable)


def build_config(addresses: list[str], hostname: str) -> str:
    entries = ["DNS.1 = localhost", f"DNS.2 = {hostname}", "IP.1 = 127.0.0.1"]
    for i, address in enumerate(addresses, start=2):
        entries.append(f"IP.{i} = {address}")

    return f"""[req]
distinguished_name = dn
x509_extensions = ext
prompt = no

[dn]
CN = {hostname}
O = Clinical Dictation (development)

[ext]
basicConstraints = CA:FALSE
keyUsage = digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = @alt

[alt]
{chr(10).join(entries)}
"""


def main() -> int:
    hostname = socket.gethostname()
    addresses = local_addresses()

    if "--print" in sys.argv:
        print(f"hostname: {hostname}")
        for address in addresses:
            print(f"  {address}")
        return 0

    CERT_DIR.mkdir(exist_ok=True)
    config_path = CERT_DIR / "openssl.cnf"
    config_path.write_text(build_config(addresses, hostname), encoding="utf-8")

    command = [
        "openssl", "req", "-x509", "-nodes",
        "-newkey", "rsa:2048",
        "-keyout", str(KEY_FILE),
        "-out", str(CERT_FILE),
        "-days", str(DAYS),
        "-config", str(config_path),
    ]

    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        print("openssl failed:\n" + result.stderr, file=sys.stderr)
        return 1

    print(f"wrote {CERT_FILE}")
    print(f"wrote {KEY_FILE}")
    print("\ncovers:")
    print(f"  localhost, {hostname}, 127.0.0.1")
    for address in addresses:
        print(f"  {address}")
    print(
        "\nSelf-signed: each device must accept the warning once. After that the"
        "\norigin is a secure context and the microphone works."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

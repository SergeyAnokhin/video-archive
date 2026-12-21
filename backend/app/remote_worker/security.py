"""Who may talk to the worker: a client-address allow-list plus a shared token.

The worker listens on every interface (the backend lives on another host), so
two independent checks guard it: the caller's IP must be allowed, and the
request must carry the worker's token. Without an explicit `--allow-from`
list only loopback and private/CGNAT ranges are accepted, never the open
internet.
"""

from __future__ import annotations

import hmac
import ipaddress

Network = ipaddress.IPv4Network | ipaddress.IPv6Network

# Loopback, RFC 1918, link-local, IPv6 unique-local, and 100.64/10 (CGNAT,
# which Tailscale also uses).
DEFAULT_NETWORKS: tuple[Network, ...] = tuple(
    ipaddress.ip_network(cidr)
    for cidr in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "100.64.0.0/10",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)


def parse_networks(values: list[str]) -> list[Network]:
    """`10.0.0.5`, `192.168.1.0/24`, ... Raises `ValueError` on junk."""
    networks: list[Network] = []
    for raw in values:
        raw = raw.strip()
        if raw:
            networks.append(ipaddress.ip_network(raw, strict=False))
    return networks


def is_allowed_address(client_host: str | None, networks: list[Network] | None) -> bool:
    """`networks=None` means the default private ranges."""
    if not client_host:
        return False
    try:
        address = ipaddress.ip_address(client_host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    candidates = DEFAULT_NETWORKS if networks is None else networks
    return any(address.version == network.version and address in network for network in candidates)


def token_matches(expected: str, header_value: str | None) -> bool:
    if not expected or not header_value:
        return False
    scheme, _, supplied = header_value.partition(" ")
    if scheme.lower() != "bearer":
        return False
    return hmac.compare_digest(expected.encode("utf-8"), supplied.strip().encode("utf-8"))

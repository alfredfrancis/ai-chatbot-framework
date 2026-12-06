"""Outbound requests to addresses users choose: remote MCP servers, their OAuth endpoints, a user's model server.

These requests leave from the app's own process, which reaches what sandboxes can't (deploy/sandbox-firewall.sh):
the database, Redis, the Docker proxy, the cloud's metadata address. So a user's URL may only reach public
addresses, unless the operator lists more in ACF_ALLOW_PRIVATE_HOSTS. Every request, each redirect hop included,
resolves its host once, checks every address, and connects to the address it checked, so a second DNS answer can't
send the connection elsewhere (DNS rebinding). Through an HTTP proxy the proxy connects; the host is still checked
here first.
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import socket
import urllib.request
from dataclasses import dataclass
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

import httpx

from acf import config

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class AddressError(ValueError):
    """A user's URL that this server won't connect to; the message is for the user."""


def blocked(host: str) -> AddressError:
    return AddressError(
        f"{host} is on a private network, which connections from this server can't reach. "
        "An administrator can allow it with ACF_ALLOW_PRIVATE_HOSTS."
    )


def is_public(ip: IPAddress) -> bool:
    """A globally routable unicast address. An IPv6 address that carries an IPv4 one (mapped, 6to4, Teredo,
    NAT64) must carry a public one too."""
    if isinstance(ip, ipaddress.IPv6Address):
        inner = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if inner is None and ip in _NAT64:
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inner is not None and not is_public(inner):
            return False
    return ip.is_global and not ip.is_multicast


@dataclass(frozen=True)
class _Allowed:
    everything: bool
    hosts: frozenset[str]
    networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]


@functools.lru_cache(maxsize=8)
def _parse(raw: str) -> _Allowed:
    hosts: set[str] = set()
    networks = []
    for entry in (e.strip().lower() for e in raw.split(",")):
        if not entry:
            continue
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            hosts.add(entry.rstrip("."))
    return _Allowed("*" in hosts, frozenset(hosts - {"*"}), tuple(networks))


def _allowed() -> _Allowed:
    return _parse(config.settings.allow_private_hosts)


def _host_allowed(host: str) -> bool:
    allowed = _allowed()
    return allowed.everything or host.lower().rstrip(".") in allowed.hosts


def _address_allowed(ip: IPAddress) -> bool:
    return is_public(ip) or any(ip.version == n.version and ip in n for n in _allowed().networks)


def _pick(host: str, addresses: list[str]) -> str:
    """The address to connect to; every address the host has must be allowed, as any of them may be used."""
    if not addresses:
        raise OSError(f"no address for {host}")
    for a in addresses:
        if not _address_allowed(ipaddress.ip_address(a)):
            raise blocked(host)
    return addresses[0]


async def _resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(i[4][0]) for i in infos))


async def pin(host: str, port: int) -> str | None:
    """The checked address to connect to, or None for a host the operator allows by name. Raises AddressError
    for a blocked address and OSError when the host doesn't resolve."""
    if _host_allowed(host):
        return None
    try:
        return _pick(host, [str(ipaddress.ip_address(host))])
    except ValueError as e:
        if isinstance(e, AddressError):
            raise
    return _pick(host, await _resolve(host, port))


def _target(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not host:
        raise AddressError("The address must start with http:// or https:// and name a server.")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise AddressError("The address has an invalid port.") from None
    return host, port


def check_url(url: str) -> None:
    """Raise AddressError unless url may be used, for a URL another library connects to. Blocking (DNS): for
    sync routes and worker threads; check_url_async otherwise."""
    host, port = _target(url)
    if _host_allowed(host):
        return
    try:
        _pick(host, list(dict.fromkeys(str(i[4][0]) for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))))
    except OSError:
        raise AddressError(f"Could not find {host}. Check the address.") from None


async def check_url_async(url: str) -> None:
    host, port = _target(url)
    try:
        await pin(host, port)
    except OSError:
        raise AddressError(f"Could not find {host}. Check the address.") from None


def _proxy(scheme: str, host: str) -> str | None:
    """The proxy the environment sets for this URL (HTTP(S)_PROXY, ALL_PROXY, NO_PROXY), as httpx would use."""
    proxies = urllib.request.getproxies()
    proxy = proxies.get(scheme) or proxies.get("all")
    if not proxy or urllib.request.proxy_bypass(host):
        return None
    return proxy


@functools.cache
def _transport_class(hx: ModuleType) -> type:
    """A guarded transport for httpx or httpx2 (the MCP SDK's fork): the same code over either module."""

    class GuardedTransport(hx.AsyncBaseTransport):
        def __init__(self, **kwargs: Any):
            self._kwargs = kwargs
            self._inner: dict[str, Any] = {}

        def _transport(self, key: str, **extra: Any) -> Any:
            if key not in self._inner:
                self._inner[key] = hx.AsyncHTTPTransport(**self._kwargs, **extra)
            return self._inner[key]

        async def handle_async_request(self, request: Any) -> Any:
            url = request.url
            host = url.host
            try:
                address = await pin(host, url.port or (443 if url.scheme == "https" else 80))
            except OSError as e:
                raise hx.ConnectError(f"Could not resolve {host}", request=request) from e
            proxy = _proxy(url.scheme, host)
            if proxy:
                return await self._transport(f"proxy {proxy}", proxy=proxy).handle_async_request(request)
            if address is None:
                return await self._transport("direct").handle_async_request(request)
            pinned = hx.Request(
                request.method,
                url.copy_with(host=address),
                headers=request.headers,  # keeps Host
                stream=request.stream,
                extensions={**request.extensions, "sni_hostname": host},  # TLS checks the name, not the address
            )
            # A pool per host name: a TLS connection checked for one name never carries another name's requests.
            return await self._transport(f"host {host}").handle_async_request(pinned)

        async def aclose(self) -> None:
            for t in self._inner.values():
                await t.aclose()

    return GuardedTransport


def transport(hx: ModuleType = httpx, **kwargs: Any) -> Any:
    """An AsyncBaseTransport of module hx (httpx or httpx2) that only reaches allowed addresses."""
    return _transport_class(hx)(**kwargs)


def client(**kwargs: Any) -> httpx.AsyncClient:
    """An httpx.AsyncClient for a user-chosen URL."""
    return httpx.AsyncClient(transport=transport(httpx), **kwargs)

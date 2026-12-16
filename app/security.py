"""Validacao de URL (anti-SSRF) e saneamento de nomes de arquivo."""
from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlparse

ALLOWED_SCHEMES = {"http", "https"}
BLOCKED_HOSTS = {"localhost", "localhost.localdomain", "metadata.google.internal"}


class InvalidUrl(ValueError):
    """URL recusada por politica de seguranca."""


def _is_public(ip: ipaddress._BaseAddress) -> bool:
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_url(url: str, *, resolve_dns: bool = True, allow_private_ips: bool = False) -> str:
    """Valida e normaliza a URL. Levanta InvalidUrl quando nao pode ser usada."""
    if not url or not url.strip():
        raise InvalidUrl("URL vazia.")

    url = url.strip()
    parsed = urlparse(url)

    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise InvalidUrl("Somente http:// e https:// sao aceitos.")
    if not parsed.netloc:
        raise InvalidUrl("URL sem host.")

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise InvalidUrl("URL sem host valido.")
    if host in BLOCKED_HOSTS:
        raise InvalidUrl("Host bloqueado.")

    if not allow_private_ips:
        try:
            ip_literal = ipaddress.ip_address(host)
        except ValueError:
            ip_literal = None
        if ip_literal is not None and not _is_public(ip_literal):
            raise InvalidUrl("IP interno bloqueado.")

    if resolve_dns and not allow_private_ips:
        try:
            infos = socket.getaddrinfo(host, None)
        except socket.gaierror as exc:
            raise InvalidUrl(f"Host nao resolve: {host}") from exc
        for info in infos:
            addr = info[4][0]
            try:
                ip = ipaddress.ip_address(addr)
            except ValueError:
                continue
            if not _is_public(ip):
                raise InvalidUrl("Host aponta para rede interna (bloqueado).")

    return url


def safe_filename(name: str, fallback: str = "video") -> str:
    """Remove caracteres perigosos e limita o tamanho do nome."""
    name = (name or "").strip()
    name = re.sub(r"[^\w\s.\-]", "", name, flags=re.UNICODE)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = fallback
    return name[:120]


def domain_of(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host
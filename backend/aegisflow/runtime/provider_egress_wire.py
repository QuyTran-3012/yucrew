"""Giá trị origin, phân loại địa chỉ và framing HTTP cho egress."""

import ipaddress
import queue
import re
import socket
import threading
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit


class EgressError(Exception):
    def __init__(self, code: str, *, sent: bool = True):
        self.sent = sent
        self.code = (
            code
            if code
            in (
                "origin_invalid",
                "address_refused",
                "connect_failed",
                "tls_failed",
                "redirect_refused",
                "path_refused",
                "too_large",
                "timeout",
                "protocol",
            )
            else "protocol"
        )
        super().__init__(self.code)


def public_address(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
        denied = (
            "64:ff9b:1::/48",
            "100::/64",
            "2001:db8::/32",
            "3fff::/20",
            "5f00::/16",
            "2001::/32",
            "2002::/16",
            "192.88.99.0/24",
        )
        if any(ip in net for net in map(ipaddress.ip_network, denied) if net.version == ip.version):
            return False
        if isinstance(ip, ipaddress.IPv6Address):
            if "%" in value:
                return False
            if ip.ipv4_mapped:
                return public_address(str(ip.ipv4_mapped))
            if ip in ipaddress.IPv6Network("64:ff9b::/96"):
                return public_address(str(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)))
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return False
        if isinstance(ip, ipaddress.IPv6Address):
            if ip.is_site_local or "%" in value:
                return False
            embedded = ()
            if ip.sixtofour:
                embedded = (ip.sixtofour,)
            elif ip.teredo:
                embedded = ip.teredo
            elif ip.packed[8:12].hex() in ("00005efe", "02005efe"):
                embedded = (ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF),)
            return all(public_address(str(item)) for item in embedded)
        return True
    except ValueError:
        return False


def clean_path(value: str, code: str) -> str:
    path, sep, query = value.partition("?")
    if sep and (
        not query
        or not re.fullmatch(r"[A-Za-z0-9._~%=&-]+", query)
        or re.search(r"%(?![0-9a-fA-F]{2})", query)
    ):
        raise EgressError(code)
    decoded = unquote(path)
    value = path
    if (
        not value.startswith("/")
        or value.startswith("//")
        or not re.fullmatch(r"/[A-Za-z0-9._~/%-]*", value)
        or re.search(r"%(?![0-9a-fA-F]{2})", value)
        or re.search(r"%2f|%5c|%25", value, re.I)
        or not re.fullmatch(r"/[A-Za-z0-9._~/-]*", decoded)
        or any(part in (".", "..") for part in decoded.split("/"))
        or "//" in decoded
    ):
        raise EgressError(code)
    return decoded + (sep + query if sep else "")


@dataclass(frozen=True, init=False)
class Origin:
    host: str
    port: int
    prefix: str

    def __init__(self, value: str):
        try:
            if any(ord(c) < 33 or ord(c) == 127 for c in value) or "\\" in value:
                raise ValueError
            url = urlsplit(value)
            if (
                url.scheme != "https"
                or not url.hostname
                or url.username is not None
                or url.password is not None
                or "?" in value
                or "#" in value
            ):
                raise ValueError
            host = url.hostname.encode("idna").decode("ascii").lower()
            if (
                re.fullmatch(r"[0-9.]+", host)
                or len(host) > 253
                or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", p) for p in host.split("."))
            ):
                raise ValueError
            try:
                ipaddress.ip_address(host)
            except ValueError:
                pass
            else:
                raise ValueError
            port = url.port if url.port is not None else 443
            if not 1 <= port <= 65535 or url.netloc.endswith(":"):
                raise ValueError
            prefix = clean_path(url.path or "/", "origin_invalid").rstrip("/")
            object.__setattr__(self, "host", host)
            object.__setattr__(self, "port", port)
            object.__setattr__(self, "prefix", prefix)
        except (ValueError, UnicodeError):
            raise EgressError("origin_invalid") from None


@dataclass(frozen=True)
class Trust:
    addresses: tuple[str, ...] = ()
    ca_file: str | None = None


@dataclass(frozen=True)
class Limits:
    headers: int = 32768
    body: int = 16 * 1024 * 1024
    connect: float = 10
    idle: float = 60
    total: float = 600


_DNS_SLOTS = threading.BoundedSemaphore(8)


def resolve(resolver, host, port, timeout):
    if not _DNS_SLOTS.acquire(blocking=False):
        raise EgressError("timeout")
    result = queue.Queue(maxsize=1)

    def lookup():
        try:
            result.put(tuple(resolver(host, port, type=socket.SOCK_STREAM)))
        except Exception:
            result.put(None)
        finally:
            _DNS_SLOTS.release()

    threading.Thread(target=lookup, daemon=True).start()
    try:
        addresses = result.get(timeout=timeout)
    except queue.Empty:
        raise EgressError("timeout") from None
    if addresses is None:
        raise EgressError("connect_failed")
    return addresses


def read_headers(file, limit):
    headers, total = [], 0
    while True:
        line = file.readline(limit + 1)
        total += len(line)
        if total > limit:
            raise EgressError("too_large")
        if line == b"\r\n":
            return tuple(headers)
        name, sep, value = line.rstrip(b"\r\n").partition(b":")
        if (
            not line.endswith(b"\r\n")
            or not sep
            or not re.fullmatch(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
            or any(c < 32 and c != 9 or c == 127 for c in value)
        ):
            raise EgressError("protocol")
        headers.append((name.decode("ascii").lower(), value.decode("latin1").strip()))


def framing(headers):
    lengths = [v for k, v in headers if k == "content-length"]
    transfers = [v for k, v in headers if k == "transfer-encoding"]
    if len(lengths) > 1 or len(transfers) > 1 or lengths and transfers:
        raise EgressError("protocol")
    if lengths and (not re.fullmatch(r"[0-9]{1,12}", lengths[0])):
        raise EgressError("protocol")
    if transfers and transfers != ["chunked"]:
        raise EgressError("protocol")
    return int(lengths[0]) if lengths else None, bool(transfers)


class Response:
    def __init__(self, sock, timer, file, status, headers, body_limit):
        self.sock, self.timer, self.file, self.status = sock, timer, file, status
        self.length, self.chunked = framing(headers)
        self.body_limit = body_limit
        if self.length is not None and self.length > body_limit:
            raise EgressError("too_large")
        if any(k == "content-encoding" and v.lower() != "identity" for k, v in headers):
            raise EgressError("protocol")
        hops = {v.strip().lower() for k, value in headers if k == "connection" for v in value.split(",")}
        token = r"[!#$%&'*+.^_`|~0-9A-Za-z-]+"
        media = (
            r"(?:application/json|text/event-stream|text/plain)"
            rf'(?:\s*;\s*{token}=(?:{token}|"[\x20-\x21\x23-\x7e]*"))*'
        )
        names = ("retry-after", "retry-after-ms", "x-should-retry", "request-id", "x-request-id")
        self.headers = tuple(
            (k, v)
            for k, v in headers
            if k not in hops
            and len(v) <= 256
            and all(32 <= ord(c) <= 126 for c in v)
            and (
                (k == "content-type" and re.fullmatch(media, v, re.I))
                or k in names
                or k.startswith(("anthropic-ratelimit-", "x-ratelimit-"))
            )
        )

    def chunks(self):
        try:
            left = self.length
            received = 0
            while left is None or left:
                if self.chunked:
                    line = self.file.readline(128)
                    if not re.fullmatch(rb"[0-9a-fA-F]{1,12}\r\n", line):
                        raise EgressError("protocol")
                    left = int(line, 16)
                    if not left:
                        if self.file.read(2) != b"\r\n":
                            raise EgressError("protocol")
                        return
                while left is None or left:
                    data = self.file.read1(min(left, 65536) if left is not None else 65536)
                    if not data:
                        if self.timer.finished.is_set():
                            raise EgressError("timeout")
                        if left:
                            raise EgressError("protocol")
                        return
                    if left is not None:
                        left -= len(data)
                    received += len(data)
                    if received > self.body_limit:
                        raise EgressError("too_large")
                    yield data
                if not self.chunked:
                    return
                if self.file.read(2) != b"\r\n":
                    raise EgressError("protocol")
                left = None
        except TimeoutError:
            raise EgressError("timeout") from None
        except OSError:
            raise EgressError("timeout" if self.timer.finished.is_set() else "protocol") from None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.timer.cancel()
        self.file.close()
        self.sock.close()

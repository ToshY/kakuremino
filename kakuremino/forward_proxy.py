"""HTTP forward proxy: every request, HTTPS included, goes through Kakuremino's engines.

After a CONNECT the proxy terminates TLS with a certificate from its own CA: passing the tunnel through
would forward the client's own TLS fingerprint, which is what gets blocked.
"""

import asyncio
import base64
import binascii
import logging
import ssl
import uuid

import h11

from kakuremino.auth import is_valid_key, keys_configured
from kakuremino.ca import CertificateAuthority
from kakuremino.core.models import FetchRequest, FetchResult
from kakuremino.core.router import AllEnginesFailed, NoRoute, Router
from kakuremino.core.safety import TargetNotAllowed, TargetUnresolvable
from kakuremino.log import fields, safe_url, trace_id

logger = logging.getLogger(__name__)

READ_TIMEOUT = 60  # Seconds for a request's head, and again for its body.
# Seconds for a connection's first request head: until it has one (and its key), it holds a connection
# slot without doing anything.
FIRST_HEAD_TIMEOUT = 10
WRITE_TIMEOUT = 60
# Seconds to flush what's left on close: a client that stops reading mustn't keep the socket open.
CLOSE_TIMEOUT = 5
# Defaults; create_app passes the configured `limits` (request_body_mb, proxy_connections).
MAX_BODY_BYTES = 16 * 1024 * 1024
MAX_CONNECTIONS = 256

# Hop-by-hop headers (RFC 9110 §7.6.1), plus Host, which the engine derives from the URL.
HOP_BY_HOP = {
    "connection",
    "proxy-connection",
    "keep-alive",
    "proxy-authorization",
    "proxy-authenticate",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "host",
}


class ProxyError(Exception):
    def __init__(
        self, status: int, message: str, headers: list[tuple[str, str]] | None = None
    ):
        super().__init__(message)
        self.status = status
        self.headers = headers or []


class ForwardProxy:
    def __init__(
        self,
        router: Router,
        ca: CertificateAuthority,
        max_body_bytes: int = MAX_BODY_BYTES,
        max_connections: int = MAX_CONNECTIONS,
        max_per_client: int = MAX_CONNECTIONS,
    ):
        self.router = router
        self.ca = ca
        self.max_body_bytes = max_body_bytes
        self.max_connections = max_connections
        self.max_per_client = max_per_client
        self.server: asyncio.Server | None = None
        self.connections = 0
        # Open connections per client IP address.
        self.per_client: dict[str, int] = {}

    async def start(self, host: str, port: int) -> None:
        self.server = await asyncio.start_server(self._handle_client, host, port)
        logger.info("forward proxy listening on %s", self.port)

    @property
    def port(self) -> int:
        assert self.server is not None
        return int(self.server.sockets[0].getsockname()[1])

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        client = str(peer[0]) if peer else ""
        reason = None
        if self.connections >= self.max_connections:
            reason = "too many"
        elif self.per_client.get(client, 0) >= self.max_per_client:
            reason = "too many from one client"
        if reason is not None:
            logger.warning(
                "forward proxy connection refused", extra=fields(reason=reason)
            )
            writer.write(
                b"HTTP/1.1 503 Service Unavailable\r\n"
                b"Content-Length: 0\r\nConnection: close\r\n\r\n"
            )
            writer.transport.close()
            return
        self.connections += 1
        self.per_client[client] = self.per_client.get(client, 0) + 1
        try:
            tunnel = await self._serve(reader, writer, origin=None)
            if tunnel is not None:
                # CONNECT accepted: speak TLS as `tunnel` and serve the requests inside it.
                await writer.start_tls(self.ca.context_for(tunnel[0]))
                await self._serve(reader, writer, origin=tunnel)
        except (ConnectionError, TimeoutError, ssl.SSLError, h11.ProtocolError) as e:
            logger.debug("proxy connection closed: %s", e)
        finally:
            self.connections -= 1
            self.per_client[client] -= 1
            if not self.per_client[client]:
                del self.per_client[client]
            if reader.at_eof():
                # The client is gone; don't wait for a TLS close_notify that won't come.
                writer.transport.abort()
            else:
                writer.close()
                try:
                    await asyncio.wait_for(writer.wait_closed(), CLOSE_TIMEOUT)
                except (ConnectionError, ssl.SSLError, TimeoutError):
                    writer.transport.abort()

    async def _serve(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        origin: tuple[str, int] | None,
    ) -> tuple[str, int] | None:
        """Serve requests until the connection closes; return (host, port) after a CONNECT."""
        conn = h11.Connection(h11.SERVER)
        first = origin is None
        while True:
            # One deadline for the whole request head, so a client can't keep the connection
            # (unauthenticated) by sending a byte every few seconds; a short one for the first.
            async with asyncio.timeout(FIRST_HEAD_TIMEOUT if first else READ_TIMEOUT):
                event = await _next_event(conn, reader)
            first = False
            if not isinstance(event, h11.Request):
                return None
            method = event.method.decode("ascii")
            target = event.target.decode("ascii", errors="replace")
            headers = [
                (k.decode("latin-1"), v.decode("latin-1")) for k, v in event.headers
            ]

            request_id = uuid.uuid4().hex
            token = trace_id.set(request_id)
            url = target
            try:
                if origin is None:
                    _check_proxy_auth(headers)
                if method == "CONNECT" and origin is None:
                    tunnel = _parse_authority(target)
                    async with asyncio.timeout(READ_TIMEOUT):
                        # Read to its end, then ignored.
                        await _read_body(conn, reader, self.max_body_bytes)
                    await _send(writer, conn, h11.Response(status_code=200, headers=[]))
                    return tunnel
                url = _request_url(target, origin)
                async with asyncio.timeout(READ_TIMEOUT):
                    body = await _read_body(conn, reader, self.max_body_bytes)
                result = await self._fetch(method, url, headers, body)
                await _send_result(writer, conn, result, head=method == "HEAD")
                status = result.response.status
            except ProxyError as e:
                await _send_error(writer, conn, e)
                status, url = e.status, target
            except (ConnectionError, TimeoutError, ssl.SSLError, h11.ProtocolError):
                raise  # The connection itself is broken: _handle_client closes it.
            except Exception:
                # A bug, or a plugin engine raising something unexpected: answer, don't vanish.
                logger.exception(
                    "proxy request failed",
                    extra=fields(method=method, url=safe_url(url)),
                )
                await _send_error(writer, conn, ProxyError(502, "internal error"))
                status = 502
            finally:
                trace_id.reset(token)
            logger.info(
                f"proxy {method} {status}",
                extra=fields(
                    trace_id=request_id, method=method, url=safe_url(url), status=status
                ),
            )

            if conn.our_state is h11.MUST_CLOSE or conn.their_state is h11.MUST_CLOSE:
                return None
            conn.start_next_cycle()

    async def _fetch(
        self, method: str, url: str, headers: list[tuple[str, str]], body: bytes
    ) -> FetchResult:
        names = {name.lower() for name, _ in headers}
        if {"content-length", "transfer-encoding"} <= names:
            # Two ways to frame one body (RFC 9112 6.1): passing both on invites a desync.
            raise ProxyError(400, "Content-Length and Transfer-Encoding together")
        merged: dict[str, str] = {}
        for name, value in headers:
            if name.lower() not in HOP_BY_HOP:
                merged[name] = f"{merged[name]}, {value}" if name in merged else value
        try:
            request = FetchRequest.model_validate(
                {
                    "url": url,
                    "method": method,
                    "headers": merged,
                    "body": body or None,
                    # The client follows redirects itself: it must see them.
                    "follow_redirects": False,
                }
            )
        except ValueError as e:
            raise ProxyError(400, f"invalid request: {e}") from e
        try:
            return await self.router.fetch(request)
        except (TargetNotAllowed, NoRoute) as e:
            raise ProxyError(403, str(e)) from e
        except (TargetUnresolvable, AllEnginesFailed) as e:
            raise ProxyError(502, str(e)) from e


async def _next_event(conn: h11.Connection, reader: asyncio.StreamReader) -> h11.Event:
    while True:
        event = conn.next_event()
        if event is h11.NEED_DATA:
            data = await asyncio.wait_for(reader.read(65536), READ_TIMEOUT)
            conn.receive_data(data)
            continue
        if event is h11.PAUSED:
            return h11.ConnectionClosed()
        assert not isinstance(event, type)  # the remaining sentinels are handled above
        return event


async def _read_body(
    conn: h11.Connection, reader: asyncio.StreamReader, max_bytes: int
) -> bytes:
    chunks: list[bytes] = []
    size = 0
    while True:
        event = await _next_event(conn, reader)
        if isinstance(event, h11.Data):
            size += len(event.data)
            if size > max_bytes:
                raise ProxyError(413, f"request body over {max_bytes} bytes")
            chunks.append(bytes(event.data))
        elif isinstance(event, h11.EndOfMessage):
            return b"".join(chunks)
        else:
            raise ProxyError(400, "unexpected end of request")


async def _send(
    writer: asyncio.StreamWriter, conn: h11.Connection, *events: h11.Event
) -> None:
    for event in events:
        data = conn.send(event)
        if data:
            writer.write(data)
    # A client that never reads its response mustn't hold the connection (and the body) forever.
    await asyncio.wait_for(writer.drain(), WRITE_TIMEOUT)


async def _send_result(
    writer: asyncio.StreamWriter, conn: h11.Connection, result: FetchResult, head: bool
) -> None:
    response = result.response
    headers = [
        (name, value)
        for name, value in response.headers.items()
        if name not in HOP_BY_HOP and name != "set-cookie"
    ]
    headers += [("set-cookie", cookie) for cookie in response.cookies]
    headers.append(("x-kakuremino-engine", result.engine))
    has_body = not head and response.status >= 200 and response.status not in (204, 304)
    if has_body:
        headers.append(("content-length", str(len(response.body))))
    events: list[h11.Event] = [
        h11.Response(status_code=response.status, headers=headers)
    ]
    if has_body and response.body:
        events.append(h11.Data(data=response.body))
    events.append(h11.EndOfMessage())
    await _send(writer, conn, *events)


async def _send_error(
    writer: asyncio.StreamWriter, conn: h11.Connection, error: ProxyError
) -> None:
    if conn.our_state is not h11.SEND_RESPONSE:
        raise ConnectionError(f"cannot report error mid-response: {error}")
    body = f"Kakuremino: {error}\n".encode()
    headers = [
        ("content-type", "text/plain; charset=utf-8"),
        ("content-length", str(len(body))),
        *error.headers,
    ]
    if conn.their_state is not h11.DONE:
        headers.append(("connection", "close"))
    await _send(
        writer,
        conn,
        h11.Response(status_code=error.status, headers=headers),
        h11.Data(data=body),
        h11.EndOfMessage(),
    )


def _check_proxy_auth(headers: list[tuple[str, str]]) -> None:
    if not keys_configured():
        return
    value = next((v for k, v in headers if k.lower() == "proxy-authorization"), "")
    scheme, _, encoded = value.partition(" ")
    password = ""
    if scheme.lower() == "basic":
        try:
            password = base64.b64decode(encoded).decode("utf-8").partition(":")[2]
        except (binascii.Error, UnicodeDecodeError):
            pass
    if not is_valid_key(password):
        raise ProxyError(
            407,
            "proxy authentication required: use an API key as the password",
            [("proxy-authenticate", 'Basic realm="kakuremino"')],
        )


def _parse_authority(target: str) -> tuple[str, int]:
    host, _, port = target.rpartition(":")
    host = host.strip("[]")
    if not host or not (port.isascii() and port.isdigit() and 0 < int(port) < 65536):
        raise ProxyError(400, f"invalid CONNECT target {target!r}")
    return host, int(port)


def _request_url(target: str, origin: tuple[str, int] | None) -> str:
    if origin is None:
        if not target.startswith("http://"):
            raise ProxyError(
                400, "this is a proxy: send absolute http:// URLs or use CONNECT"
            )
        return target
    host, port = origin
    if ":" in host:
        host = f"[{host}]"
    authority = host if port == 443 else f"{host}:{port}"
    return f"https://{authority}{target if target.startswith('/') else '/' + target}"

"""Route the three stock apps without exposing their credentials to browsers."""

import asyncio
import base64
from contextlib import asynccontextmanager
from hmac import compare_digest
import json
import ipaddress
import os
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit
import zlib

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.background import BackgroundTask
from starlette.websockets import WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

SECRETS = Path("/run/secrets")
MUXIMUX = "http://127.0.0.1:19140"
UPSTREAMS = {
    "openclaw": "http://127.0.0.1:19131",
    "opencode": "http://127.0.0.1:19132",
    "vs-code": "http://127.0.0.1:19133",
    "webobsidian": "http://127.0.0.1:19134",
    "knowledge": "http://127.0.0.1:19134",
}
MUX_READ_API = {
    "api/appearance", "api/apps", "api/auth/status", "api/config", "api/health",
    "api/health/status", "api/icons", "api/system/info", "api/themes", "api/version",
}
APP_CONFIG_READS = {"api/apps", "api/config"}
SERVER_PORT = os.environ["PORTAL_PORT"]
PORTAL_HOSTS = {f"{host}:{SERVER_PORT}" for host in ("127.0.0.1", "localhost", os.environ["TAILSCALE_IP"])}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
HOP = {
    "connection", "host", "content-length", "keep-alive", "proxy-authenticate",
    "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade",
}
SENSITIVE = {"authorization", "x-workspace-gateway"}
WS_HEADERS = {
    "sec-websocket-extensions", "sec-websocket-key", "sec-websocket-protocol",
    "sec-websocket-version",
}
SECRET_FIELDS = {
    "accesstoken", "apikey", "authorization", "cookie", "extraheaders", "headers",
    "password", "refreshtoken", "secret", "token", "xapikey",
}
VAULT_AUTH = {
    "auth/login", "auth/logout", "auth/setup", "auth/change-password", "api/shares", "share",
}


def secret(name):
    return (SECRETS / name).read_text().strip()


def path_is_valid(path):
    decoded = unquote(path)
    return "\\" not in decoded and not any(segment in {".", ".."} for segment in decoded.split("/"))


def target_url(base, path, query=b"", *, websocket=False):
    parts = urlsplit(base)
    scheme = "ws" if websocket else parts.scheme
    return urlunsplit((scheme, parts.netloc, "/" + path.lstrip("/"), query.decode("ascii"), ""))


def same_origin(headers):
    origin = urlsplit(headers.get("origin") or headers.get("referer") or "")
    return origin.scheme in {"http", "https"} and origin.netloc.lower() == headers.get("host", "").lower()


def public_request_allowed(headers, *, same_site_required=False):
    if headers.get("host", "").lower() not in PORTAL_HOSTS:
        return False
    if headers.get("sec-fetch-site") == "cross-site":
        return False
    if same_site_required or "origin" in headers:
        try:
            return same_origin(headers)
        except ValueError:
            return False
    return True


def forwarded_headers(headers, *, app_name=None, websocket=False):
    ignored = HOP | SENSITIVE | {"accept-encoding", "x-real-ip", "forwarded", "remote-user", "x-remote-user", "tailscale-user-login", "tailscale-user-name", "tailscale-user-profile-pic", "cf-access-authenticated-user-email"}
    ignored |= set(headers.get("connection", "").lower().replace(" ", "").split(","))
    if websocket:
        ignored |= WS_HEADERS | {"origin"}
    if app_name is not None:
        ignored |= {"cookie", "origin", "referer"}

    result = {
        key: value for key, value in headers.items()
        if key.lower() not in ignored and not key.lower().startswith("x-forwarded-")
    }
    if headers.get("authorization"):
        result["Authorization"] = headers["authorization"]
    if headers.get("cookie"):
        result["Cookie"] = headers["cookie"]
    if headers.get("origin") and (not websocket or app_name is not None):
        result["Origin"] = headers["origin"]
    result["Accept-Encoding"] = "identity"
    if app_name is None:
        result["Host"] = headers["host"]
    else:
        result["X-Forwarded-Prefix"] = f"/proxy/{'knowledge' if app_name == 'webobsidian' else app_name}"
        for key in ("x-forwarded-host", "x-forwarded-proto"):
            if headers.get(key):
                result[key] = headers[key]
    return result


def response_headers(headers, *, app_name=None):
    result = []
    for name, value in headers.multi_items():
        if name.lower() in HOP:
            continue
        if app_name is not None:
            if name == "x-frame-options" and app_name not in {"openclaw", "opencode"}:
                value = "SAMEORIGIN"
            elif name == "content-security-policy" and app_name not in {"openclaw", "opencode"}:
                clauses = [clause.strip() for clause in value.split(";") if clause.strip()]
                value = "; ".join([clause for clause in clauses if not clause.startswith("frame-ancestors ")]
                                  + ["frame-ancestors 'self'"])
            elif name == "location":
                location = urlsplit(value)
                prefix = f"/proxy/{'knowledge' if app_name == 'webobsidian' else app_name}"
                if location.netloc == urlsplit(UPSTREAMS[app_name]).netloc:
                    value = prefix + (location.path or "/") + (f"?{location.query}" if location.query else "")
                elif value.startswith("/") and not value.startswith(("//", prefix)):
                    value = prefix + value
            elif name == "referrer-policy" and app_name == "webobsidian":
                value = "same-origin"
        result.append((name.encode("latin-1"), value.encode("latin-1")))
    return result


def strip_proxy_headers(value):
    if isinstance(value, list):
        return [strip_proxy_headers(item) for item in value]
    if isinstance(value, dict):
        return {key: strip_proxy_headers(item) for key, item in value.items() if key != "proxy_headers"}
    return value


async def deflated(response):
    compressor = zlib.compressobj(level=1)
    async for chunk in response.aiter_bytes():
        if encoded := compressor.compress(chunk):
            yield encoded
    yield compressor.flush()


def stream_response(upstream, *, app_name=None, pass_through_assets=False):
    headers = response_headers(upstream.headers, app_name=app_name)
    if pass_through_assets:
        # code-server knows its mount prefix. Compressed assets pass through
        # Muximux's generic HTML/JS rewriting without an additional prefix.
        removed = {b"content-encoding", b"etag", b"content-md5", b"content-digest", b"accept-ranges"}
        headers = [(key, value) for key, value in headers if key not in removed]
        headers.append((b"content-encoding", b"deflate"))
    stream = deflated(upstream) if pass_through_assets else upstream.aiter_raw()
    result = StreamingResponse(stream, status_code=upstream.status_code,
                               background=BackgroundTask(upstream.aclose))
    result.raw_headers = headers
    return result


class VaultSession:
    def __init__(self, client):
        self.client = client
        self.cookie = ""
        self.lock = asyncio.Lock()

    async def get(self, rejected=""):
        async with self.lock:
            if self.cookie and self.cookie != rejected:
                return self.cookie
            upstream = UPSTREAMS["webobsidian"]
            password = secret("vault-password")
            response = await self.client.post(upstream + "/auth/login", json={"password": password})
            token = response.cookies.get("webobsidian_token")
            if response.status_code != 200 or not token or any(c in token for c in "\r\n;"):
                raise RuntimeError("The Vault service rejected its machine credential")
            self.cookie = "webobsidian_token=" + token
            if response.json().get("mustChangePassword"):
                raise RuntimeError("The Vault service needs its existing settings restored")
            return self.cookie


@asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(timeout=httpx.Timeout(90, connect=8), trust_env=False) as client:
        app.state.client = client
        app.state.vault = VaultSession(client)
        yield


async def health(request: Request):
    return PlainTextResponse("ok")


async def browser(request: Request):
    headers = request.headers
    path = request.path_params["path"]
    if not path_is_valid(path):
        return PlainTextResponse("Invalid path", status_code=400)
    first, _, extra = path.partition("/")
    if first == "bridge":
        app_name, _, subpath = extra.partition("/")
        if not compare_digest(headers.get("x-workspace-gateway", ""), secret("gateway-token")):
            return PlainTextResponse("Use the Workspace portal", status_code=403)
        return await private_app(request, app_name, subpath)

    address = ipaddress.ip_address(request.client.host)
    if not address.is_loopback and (not isinstance(address, ipaddress.IPv4Address)
            or address not in ipaddress.ip_network("100.64.0.0/10")):
        return PlainTextResponse("Only local or Tailscale connections are accepted", status_code=403)
    if not public_request_allowed(headers, same_site_required=request.method not in SAFE_METHODS):
        return PlainTextResponse("Request did not originate from the Workspace portal", status_code=403)
    if path == "api/logs/recent" and request.method in {"GET", "HEAD"}:
        return JSONResponse([])
    if first == "proxy":
        if extra.split("/", 1)[0] not in UPSTREAMS:
            return PlainTextResponse("Unknown app", status_code=404)
    elif request.method not in {"GET", "HEAD"} or (first == "api" and path not in MUX_READ_API):
        return PlainTextResponse("Unavailable portal route", status_code=404)
    client = request.app.state.client
    try:
        proxy_headers = forwarded_headers(headers)
        proxy_headers["X-Forwarded-For"] = request.client.host
        upstream = await send(client, MUXIMUX, path, request, proxy_headers)
        if path in APP_CONFIG_READS and upstream.status_code == 200:
            async with aclosing_response(upstream):
                data = json.loads(await upstream.aread())
            return JSONResponse(strip_proxy_headers(data), headers={"Cache-Control": "no-store"})
        if (first == "proxy" and extra.split("/", 1)[0] == "opencode"
                and upstream.status_code == 200
                and upstream.headers.get("content-type", "").partition(";")[0] == "text/html"):
            # Muximux rewrites root-relative Request objects by cloning their body stream.
            # Chromium cannot send that stream to an HTTP/1.1 upstream (ALPN failure).
            # Buffer the body when the URL is rewritten, preserving ordinary fetch options.
            original = b'var _F=window.fetch;window.fetch=function(i,o){if(typeof i==="string")i=R(i);else if(i instanceof URL)i=R(i.href);else if(i instanceof Request){var n=R(i.url);if(n!==i.url)i=new Request(n,i)}return _F.call(this,i,o)};'
            replacement = b'var _F=window.fetch;window.fetch=async function(i,o){if(typeof i==="string")i=R(i);else if(i instanceof URL)i=R(i.href);else if(i instanceof Request){var n=R(i.url);if(n!==i.url){var b=i.body?await i.clone().arrayBuffer():undefined;i=new Request(n,{method:i.method,headers:i.headers,body:b,credentials:i.credentials,mode:i.mode,cache:i.cache,redirect:i.redirect,referrer:i.referrer,referrerPolicy:i.referrerPolicy,integrity:i.integrity,keepalive:i.keepalive,signal:i.signal})}}return _F.call(this,i,o)};'
            async with aclosing_response(upstream):
                content = await upstream.aread()
            if original in content:
                content = content.replace(original, replacement, 1)
            headers = [(k, v) for k, v in response_headers(upstream.headers)
                       if k not in {b"content-length", b"content-encoding", b"etag", b"content-md5", b"content-digest"}]
            headers.append((b"content-length", str(len(content)).encode("ascii")))
            result = Response(content, status_code=upstream.status_code)
            result.raw_headers = headers
            return result
        return stream_response(upstream)
    except (httpx.HTTPError, ValueError):
        return PlainTextResponse("Workspace portal is starting", status_code=503)


@asynccontextmanager
async def aclosing_response(response):
    try:
        yield response
    finally:
        await response.aclose()


async def send(client, base, path, request, headers):
    content = await request.body() if request.method not in {"GET", "HEAD"} else None
    prepared = client.build_request(
        request.method, target_url(base, path, request.scope["query_string"]),
        content=content, headers=headers,
        # OAuth device authorization waits for the user to approve it.
        timeout=httpx.Timeout(290, connect=8) if path.endswith("/oauth/callback") else httpx.Timeout(90, connect=8),
    )
    return await client.send(prepared, stream=True)


async def private_headers(app_name, source, state, *, websocket=False):
    headers = forwarded_headers(source, app_name=app_name, websocket=websocket)
    if app_name == "opencode":
        text = (Path("/private-keys") / "opencode-server.env").read_text()
        password = next(line.split("=", 1)[1].strip() for line in text.splitlines()
                        if line.startswith("OPENCODE_SERVER_PASSWORD="))
        credential = base64.b64encode(("opencode:" + password).encode()).decode()
        headers["Authorization"] = "Basic " + credential
    if app_name == "openclaw":
        hops = [part.strip() for part in source.get("x-forwarded-for", "").split(",")]
        client = hops[0] if hops and hops[0] not in {"127.0.0.1", "::1", ""} else os.environ["TAILSCALE_IP"]
        address = ipaddress.ip_address(client)
        if not isinstance(address, ipaddress.IPv4Address) or address not in ipaddress.ip_network("100.64.0.0/10"):
            raise RuntimeError("Client is not on the private network")
        headers.pop("Authorization", None)
        headers.pop("Cookie", None)
        headers["X-Forwarded-For"] = client
        headers["X-Forwarded-User"] = "tailnet-user"
        headers["X-Forwarded-Host"] = source.get("x-forwarded-host", "")
        headers["X-Forwarded-Proto"] = source.get("x-forwarded-proto", "")
    if app_name == "webobsidian":
        headers["Cookie"] = await state.vault.get()
    return headers


async def private_app(request, app_name, path):
    if app_name not in UPSTREAMS:
        return PlainTextResponse("Unknown app", status_code=404)
    native_path = unquote(path).strip("/")
    if app_name == "webobsidian" and native_path == "api/shares" and request.method == "GET":
        return JSONResponse({"shares": []})
    if app_name == "webobsidian" and any(
            native_path == private or native_path.startswith(private + "/") for private in VAULT_AUTH
    ):
        return PlainTextResponse("Unavailable app route", status_code=403)
    state = request.app.state
    client = state.client
    if app_name == "openclaw":
        path = "proxy/openclaw/" + path
    try:
        headers = await private_headers(app_name, request.headers, state)
        upstream = await send(client, UPSTREAMS[app_name], path, request, headers)
        if app_name == "webobsidian" and upstream.status_code == 401 and request.method in {"GET", "HEAD"}:
            await upstream.aclose()
            headers["Cookie"] = await state.vault.get(headers["Cookie"])
            upstream = await send(client, UPSTREAMS[app_name], path, request, headers)
    except (httpx.HTTPError, OSError, RuntimeError, ValueError):
        return PlainTextResponse("This app is starting. Reload this tab in a few seconds.", status_code=503)
    if app_name == "opencode" and request.method == "GET" and (
            native_path == "config" or native_path.startswith("config/") or
            native_path == "provider" or native_path.startswith("provider/")):
        content_type = upstream.headers.get("content-type", "").partition(";")[0]
        if content_type == "application/json" and not upstream.is_error:
            async with aclosing_response(upstream):
                try:
                    data = json.loads(await upstream.aread())
                except ValueError:
                    return JSONResponse({"detail": "Invalid OpenCode response"}, status_code=502)
            hidden_values = [
                (Path("/private-keys") / "hive-api-key").read_text().strip(),
                (Path("/private-keys") / "opencode-server.env").read_text().split("=", 1)[1].strip(),
            ]
            def redact(value):
                if isinstance(value, list):
                    return [redact(item) for item in value]
                if isinstance(value, dict):
                    return {
                        key: redact(item) for key, item in value.items()
                        if key.lower().replace("_", "").replace("-", "") not in SECRET_FIELDS
                    }
                if isinstance(value, str):
                    for secret_value in hidden_values:
                        if secret_value:
                            value = value.replace(secret_value, "[redacted]")
                return value
            return JSONResponse(redact(data), status_code=upstream.status_code,
                                headers={"Cache-Control": "no-store"})
    mime = upstream.headers.get("content-type", "").partition(";")[0]
    browser_assets = (app_name == "vs-code" and upstream.status_code == 200
                      and request.headers.get("user-agent", "").startswith("Mozilla/")
                      and (mime in {"text/html", "text/css", "application/json", "text/xml", "application/xml"}
                           or "javascript" in mime))
    return stream_response(upstream, app_name=app_name, pass_through_assets=browser_assets)


async def copy_sockets(browser_ws, app_ws):
    async def to_app():
        while True:
            event = await browser_ws.receive()
            if event["type"] == "websocket.disconnect":
                break
            data = event.get("bytes")
            await app_ws.send(data if data is not None else event["text"])

    async def to_browser():
        async for data in app_ws:
            if isinstance(data, bytes):
                await browser_ws.send_bytes(data)
            else:
                await browser_ws.send_text(data)

    tasks = {asyncio.create_task(to_app()), asyncio.create_task(to_browser())}
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def browser_socket(ws: WebSocket):
    path = ws.path_params["path"]
    first, _, extra = path.partition("/")
    app_name, _, subpath = extra.partition("/")
    headers = ws.headers
    query = ws.scope["query_string"]
    options = {
        "subprotocols": [part.strip() for part in headers.get("sec-websocket-protocol", "").split(",") if part.strip()] or None,
        "max_size": 33554432,
        "open_timeout": 15,
        "proxy": None,
    }
    try:
        if app_name not in UPSTREAMS or not path_is_valid(path):
            return
        if first == "bridge" and compare_digest(headers.get("x-workspace-gateway", ""), secret("gateway-token")):
            options["additional_headers"] = await private_headers(app_name, headers, ws.app.state, websocket=True)
            if app_name == "openclaw":
                subpath = "proxy/openclaw/" + subpath
            target = target_url(UPSTREAMS[app_name], subpath, query, websocket=True)
            connection = connect(target, **options)
        elif first == "proxy" and public_request_allowed(headers, same_site_required=True):
            address = ipaddress.ip_address(ws.client.host)
            if not address.is_loopback and (not isinstance(address, ipaddress.IPv4Address)
                    or address not in ipaddress.ip_network("100.64.0.0/10")):
                return
            outgoing = forwarded_headers(headers, websocket=True)
            outgoing["X-Forwarded-For"] = ws.client.host
            outgoing.pop("Host", None)
            options.update(additional_headers=outgoing, origin=headers.get("origin"), host="127.0.0.1", port=19140)
            target = target_url("http://" + headers["host"], path, query, websocket=True)
            connection = connect(target, **options)
        else:
            return
        async with connection as upstream:
            await ws.accept(subprotocol=upstream.subprotocol)
            await copy_sockets(ws, upstream)
    except (OSError, RuntimeError, ValueError, TimeoutError, WebSocketDisconnect, WebSocketException):
        pass
    finally:
        try:
            await ws.close()
        except (RuntimeError, OSError):
            pass


app = Starlette(routes=[
    Route("/healthz", health),
    WebSocketRoute("/{path:path}", browser_socket),
    Route("/{path:path}", browser, methods=["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"]),
], lifespan=lifespan)

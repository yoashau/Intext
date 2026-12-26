"""Shared, bounded HTTP connections with dynamic proxy support and cancellation."""

from __future__ import annotations

import asyncio
import atexit
import ctypes
import fnmatch
import importlib.util
import ipaddress
import json
import os
import re
import ssl
import sys
import threading
import urllib.parse
from concurrent.futures import CancelledError, Future
from contextlib import aclosing
from typing import Callable

from .translate import TranslationError

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_SUPPORTED_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})
_REWRITE_SOCKS_SCHEMES = frozenset({"socks", "socks4", "socks4a"})


def _socks_available() -> bool:
    return importlib.util.find_spec("socksio") is not None


def _is_socks_url(url: str | None) -> bool:
    if not url:
        return False
    return urllib.parse.urlsplit(url).scheme.lower() in {"socks5", "socks5h"}


def _normalize_proxy_url(raw: str, *, default_scheme: str = "http") -> str | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if "://" not in text:
        text = f"{default_scheme}://{text}"
    parsed = urllib.parse.urlsplit(text)
    scheme = parsed.scheme.lower()
    if scheme in _REWRITE_SOCKS_SCHEMES:
        scheme = "socks5"
        text = urllib.parse.urlunsplit((scheme, parsed.netloc, parsed.path, parsed.query, parsed.fragment))
        parsed = urllib.parse.urlsplit(text)
    if scheme not in _SUPPORTED_PROXY_SCHEMES or not parsed.hostname:
        return None
    return text


def _pick_proxy_candidate(candidates: list[str | None]) -> str | None:
    socks_fallback: str | None = None
    has_socks = _socks_available()
    for candidate in candidates:
        if not candidate:
            continue
        if _is_socks_url(candidate) and not has_socks:
            if socks_fallback is None:
                socks_fallback = candidate
            continue
        return candidate
    return socks_fallback


def _host_matches_bypass(host: str, port: int | None, rules: list[str]) -> bool:
    target = str(host or "").strip().lower().strip("[]")
    if not target:
        return False
    for raw in rules:
        rule = str(raw or "").strip().lower()
        if not rule:
            continue
        if rule == "*":
            return True
        if rule == "<local>":
            if ("." not in target and ":" not in target) or target in {"localhost", "::1"}:
                return True
            continue
        if rule.startswith("http://"):
            rule = rule[7:]
        elif rule.startswith("https://"):
            rule = rule[8:]
        # Strip optional :port for non-IPv6, non-CIDR rules.
        if "/" not in rule and rule.count(":") == 1 and not rule.startswith("["):
            rule_host, rule_port = rule.rsplit(":", 1)
            if rule_port.isdigit():
                if port is not None and int(rule_port) != port:
                    continue
                rule = rule_host
        rule = rule.strip("[]")
        if not rule:
            continue
        if "/" in rule:
            try:
                if ipaddress.ip_address(target) in ipaddress.ip_network(rule, strict=False):
                    return True
            except ValueError:
                pass
            continue
        if "*" in rule or "?" in rule:
            if fnmatch.fnmatchcase(target, rule):
                return True
            if rule.startswith("*.") and target == rule[2:]:
                return True
            continue
        if target == rule:
            return True
        if rule.startswith(".") and target.endswith(rule):
            return True
        if target.endswith("." + rule):
            return True
    return False


def _parse_proxy_server(raw: str) -> dict[str, str]:
    text = str(raw or "").strip()
    if not text:
        return {}
    proxies: dict[str, str] = {}
    if "=" not in text and ";" not in text:
        normalized = _normalize_proxy_url(text, default_scheme="http")
        if normalized:
            proxies["http"] = normalized
            proxies["https"] = normalized
        return proxies
    for entry in text.split(";"):
        entry = entry.strip()
        if not entry or "=" not in entry:
            continue
        protocol, address = entry.split("=", 1)
        proto = protocol.strip().lower()
        addr = address.strip()
        if not addr:
            continue
        if proto in {"http", "https"}:
            normalized = _normalize_proxy_url(addr, default_scheme="http")
        elif proto in {"socks", "socks4", "socks4a", "socks5", "socks5h"}:
            normalized = _normalize_proxy_url(addr, default_scheme="socks5")
        else:
            continue
        if normalized:
            proxies[proto] = normalized
    socks_url = _pick_proxy_candidate([proxies.get("socks5h"), proxies.get("socks5"), proxies.get("socks"), proxies.get("socks4")])
    if socks_url:
        proxies.setdefault("http", socks_url)
        proxies.setdefault("https", socks_url)
    return proxies


def _parse_winhttp_proxy_string(proxy_str: str) -> str | None:
    text = str(proxy_str or "").strip()
    if not text:
        return None
    socks_fallback: str | None = None
    has_socks = _socks_available()
    for entry in text.split(";"):
        item = entry.strip()
        if not item:
            continue
        upper = item.upper()
        if upper == "DIRECT":
            return None
        parts = item.split(None, 1)
        if len(parts) == 2:
            kind, addr = parts[0].upper(), parts[1].strip()
        else:
            kind, addr = "PROXY", parts[0].strip()
        if not addr:
            continue
        if kind in {"PROXY", "HTTP"}:
            url = _normalize_proxy_url(addr, default_scheme="http")
        elif kind == "HTTPS":
            url = _normalize_proxy_url(addr, default_scheme="https")
        elif kind in {"SOCKS", "SOCKS4", "SOCKS5"}:
            url = _normalize_proxy_url(addr, default_scheme="socks5")
        else:
            continue
        if not url:
            continue
        if _is_socks_url(url) and not has_socks:
            if socks_fallback is None:
                socks_fallback = url
            continue
        return url
    return socks_fallback


def _get_winhttp_ie_proxy_config() -> tuple[bool, str | None]:
    if sys.platform != "win32":
        return False, None
    from ctypes import wintypes

    class _IEProxyConfig(ctypes.Structure):
        _fields_ = (
            ("fAutoDetect", wintypes.BOOL),
            ("lpszAutoConfigUrl", ctypes.c_void_p),
            ("lpszProxy", ctypes.c_void_p),
            ("lpszProxyBypass", ctypes.c_void_p),
        )

    try:
        winhttp = ctypes.WinDLL("winhttp", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        winhttp.WinHttpGetIEProxyConfigForCurrentUser.argtypes = [ctypes.POINTER(_IEProxyConfig)]
        winhttp.WinHttpGetIEProxyConfigForCurrentUser.restype = wintypes.BOOL
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        kernel32.GlobalFree.restype = ctypes.c_void_p
        config = _IEProxyConfig()
        if not winhttp.WinHttpGetIEProxyConfigForCurrentUser(ctypes.byref(config)):
            return False, None
        try:
            auto_detect = bool(config.fAutoDetect)
            auto_url = ctypes.wstring_at(config.lpszAutoConfigUrl) if config.lpszAutoConfigUrl else None
            return auto_detect, auto_url or None
        finally:
            for ptr in (config.lpszAutoConfigUrl, config.lpszProxy, config.lpszProxyBypass):
                if ptr:
                    kernel32.GlobalFree(ptr)
    except Exception:
        return False, None


def _parse_windows_registry_proxies() -> tuple[dict[str, str], list[str], str | None, bool]:
    if sys.platform != "win32":
        return {}, [], None, False
    import winreg

    proxies: dict[str, str] = {}
    overrides: list[str] = []
    auto_config_url: str | None = None
    auto_detect = False
    proxy_enable = False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            try:
                proxy_enable = bool(winreg.QueryValueEx(key, "ProxyEnable")[0])
            except OSError:
                proxy_enable = False
            if proxy_enable:
                try:
                    raw_server = str(winreg.QueryValueEx(key, "ProxyServer")[0] or "")
                except OSError:
                    raw_server = ""
                proxies = _parse_proxy_server(raw_server)
                try:
                    raw_override = str(winreg.QueryValueEx(key, "ProxyOverride")[0] or "")
                except OSError:
                    raw_override = ""
                overrides = [part.strip() for part in raw_override.split(";") if part.strip()]
            try:
                raw_pac = str(winreg.QueryValueEx(key, "AutoConfigURL")[0] or "").strip()
                if raw_pac:
                    auto_config_url = raw_pac
            except OSError:
                auto_config_url = None
    except OSError:
        return {}, [], None, False
    if not proxy_enable and not proxies:
        ie_auto_detect, ie_pac_url = _get_winhttp_ie_proxy_config()
        auto_detect = ie_auto_detect
        if not auto_config_url and ie_pac_url:
            auto_config_url = ie_pac_url
    return proxies, overrides, auto_config_url, auto_detect


def _resolve_winhttp_pac_proxy(target_url: str, auto_config_url: str | None, auto_detect: bool) -> str | None:
    if sys.platform != "win32" or (not auto_config_url and not auto_detect):
        return None
    from ctypes import wintypes

    WINHTTP_AUTO_PROXY_CONFIG_URL = 0x00000002
    WINHTTP_AUTO_PROXY_AUTO_DETECT = 0x00000001
    WINHTTP_AUTO_DETECT_TYPE_DHCP = 0x00000001
    WINHTTP_AUTO_DETECT_TYPE_DNS_A = 0x00000002
    WINHTTP_ACCESS_TYPE_NO_PROXY = 1

    class _AutoProxyOptions(ctypes.Structure):
        _fields_ = (
            ("dwFlags", wintypes.DWORD),
            ("dwAutoDetectFlags", wintypes.DWORD),
            ("lpszAutoConfigUrl", wintypes.LPCWSTR),
            ("lpvReserved", ctypes.c_void_p),
            ("dwReserved", wintypes.DWORD),
            ("fAutoLogonIfChallenged", wintypes.BOOL),
        )

    class _ProxyInfo(ctypes.Structure):
        _fields_ = (
            ("dwAccessType", wintypes.DWORD),
            ("lpszProxy", ctypes.c_void_p),
            ("lpszProxyBypass", ctypes.c_void_p),
        )

    session = None
    try:
        winhttp = ctypes.WinDLL("winhttp", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        winhttp.WinHttpOpen.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ]
        winhttp.WinHttpOpen.restype = ctypes.c_void_p
        winhttp.WinHttpCloseHandle.argtypes = [ctypes.c_void_p]
        winhttp.WinHttpCloseHandle.restype = wintypes.BOOL
        winhttp.WinHttpGetProxyForUrl.argtypes = [
            ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(_AutoProxyOptions), ctypes.POINTER(_ProxyInfo),
        ]
        winhttp.WinHttpGetProxyForUrl.restype = wintypes.BOOL
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        kernel32.GlobalFree.restype = ctypes.c_void_p

        session = winhttp.WinHttpOpen("Intext/1.0", WINHTTP_ACCESS_TYPE_NO_PROXY, None, None, 0)
        if not session:
            return None
        options = _AutoProxyOptions()
        if auto_config_url:
            options.dwFlags |= WINHTTP_AUTO_PROXY_CONFIG_URL
            options.lpszAutoConfigUrl = auto_config_url
        if auto_detect:
            options.dwFlags |= WINHTTP_AUTO_PROXY_AUTO_DETECT
            options.dwAutoDetectFlags = WINHTTP_AUTO_DETECT_TYPE_DHCP | WINHTTP_AUTO_DETECT_TYPE_DNS_A
        info = _ProxyInfo()
        if not winhttp.WinHttpGetProxyForUrl(session, target_url, ctypes.byref(options), ctypes.byref(info)):
            return None
        try:
            if not info.lpszProxy:
                return None
            raw_proxy = ctypes.wstring_at(info.lpszProxy)
            return _parse_winhttp_proxy_string(raw_proxy)
        finally:
            if info.lpszProxy:
                kernel32.GlobalFree(info.lpszProxy)
            if info.lpszProxyBypass:
                kernel32.GlobalFree(info.lpszProxyBypass)
    except Exception:
        return None
    finally:
        if session:
            try:
                winhttp.WinHttpCloseHandle(session)
            except Exception:
                pass


def _env_value(*names: str) -> str:
    for name in names:
        value = os.environ.get(name)
        if value:
            return value
    return ""


def _resolve_static_proxy_for_url(url: str) -> tuple[bool, str | None, str | None, bool]:
    """Return (resolved, proxy_url, pac_url, auto_detect) without blocking on PAC."""
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname or ""
    try:
        port = parsed.port
    except ValueError:
        port = None

    # Priority 1: Environment variables (case-insensitive).
    env_http = _env_value("http_proxy", "HTTP_PROXY")
    env_https = _env_value("https_proxy", "HTTPS_PROXY")
    env_all = _env_value("all_proxy", "ALL_PROXY")
    if env_http or env_https or env_all:
        raw_no_proxy = _env_value("no_proxy", "NO_PROXY")
        no_proxy_rules = [part.strip() for part in raw_no_proxy.split(",") if part.strip()]
        if _host_matches_bypass(host, port, no_proxy_rules):
            return True, None, None, False
        raw_candidates: list[str] = []
        if scheme == "http" and env_http:
            raw_candidates.append(env_http)
        elif scheme == "https" and env_https:
            raw_candidates.append(env_https)
        if env_all:
            raw_candidates.append(env_all)
        normalized = [_normalize_proxy_url(item, default_scheme="http") for item in raw_candidates]
        return True, _pick_proxy_candidate(normalized), None, False

    # Priority 2: Windows Registry static proxy & ProxyOverride.
    proxies, overrides, auto_config_url, auto_detect = _parse_windows_registry_proxies()
    if proxies:
        if _host_matches_bypass(host, port, overrides):
            return True, None, None, False
        picked = _pick_proxy_candidate([proxies.get(scheme), proxies.get("all")])
        return True, picked, None, False

    # Priority 3: PAC / AutoDetect (if configured).
    if auto_config_url or auto_detect:
        return False, None, auto_config_url, auto_detect
    return True, None, None, False


def _resolve_proxy_for_url(url: str) -> str | None:
    resolved, proxy_url, auto_config_url, auto_detect = _resolve_static_proxy_for_url(url)
    if resolved:
        return proxy_url
    return _resolve_winhttp_pac_proxy(url, auto_config_url, auto_detect)


def _has_ssl_error(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ssl.SSLError):
            return True
        current = current.__cause__ or current.__context__
    return False


class CancellationToken:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = False
        self._callbacks: set[Callable[[], object]] = set()

    def check(self) -> None:
        with self._lock:
            if self._cancelled:
                raise CancelledError()

    def subscribe(self, callback: Callable[[], object]) -> Callable[[], None]:
        with self._lock:
            cancelled = self._cancelled
            if not cancelled:
                self._callbacks.add(callback)
        if cancelled:
            callback()

        def remove() -> None:
            with self._lock:
                self._callbacks.discard(callback)

        return remove

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            callbacks = tuple(self._callbacks)
            self._callbacks.clear()
        for callback in callbacks:
            callback()


class PooledHttpClient:
    """One lazy I/O loop and bounded pool per app with dynamic proxy switching.

    Translation workers retain their synchronous API. Cancelling their token
    cancels the actual asynchronous request, including a queued pool wait.
    """

    def __init__(self, max_concurrency: int = 2, *, transport=None, trust_env: bool = True) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be positive")
        self._limit = max_concurrency
        self._transport = transport
        self._trust_env = trust_env
        self._lock = threading.Lock()
        self._closed = False
        self._loop = None
        self._thread = None
        self._pending: set[Future] = set()
        self._clients: dict[str | None, object] = {}
        self._client_users: dict[object, int] = {}
        self._retired_clients: set[object] = set()
        self._ssl_context: ssl.SSLContext | None = None
        self._semaphore = None

    def _run(self, loop) -> None:
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
            loop.run_until_complete(loop.shutdown_asyncgens())
        finally:
            loop.close()

    def _discard(self, future: Future) -> None:
        with self._lock:
            self._pending.discard(future)

    def reset_connections(self) -> None:
        """Retire cached pools so the next request picks up new proxy settings."""
        with self._lock:
            if self._closed or self._loop is None or self._loop.is_closed():
                return
            loop = self._loop
        try:
            asyncio.run_coroutine_threadsafe(self._retire_all_clients(), loop)
        except RuntimeError:
            pass

    async def _retire_client(self, client) -> None:
        if self._client_users.get(client, 0) <= 0:
            self._retired_clients.discard(client)
            self._client_users.pop(client, None)
            await client.aclose()
        else:
            self._retired_clients.add(client)

    async def _retire_all_clients(self) -> None:
        clients = list(self._clients.values())
        self._clients.clear()
        for client in clients:
            await self._retire_client(client)

    async def _resolve_proxy(self, url: str, timeout: float) -> str | None:
        resolved, proxy_url, auto_config_url, auto_detect = _resolve_static_proxy_for_url(url)
        if resolved:
            return proxy_url
        pac_timeout = min(3.0, max(0.1, float(timeout)))
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(_resolve_winhttp_pac_proxy, url, auto_config_url, auto_detect),
                timeout=pac_timeout,
            )
        except (TimeoutError, OSError):
            return None

    async def _acquire_client(self, url: str, timeout: float):
        import httpx

        if self._ssl_context is None:
            self._ssl_context = ssl.create_default_context()
        if self._transport is not None or not self._trust_env:
            proxy_url: str | None = None
            client = self._clients.get(None)
            if client is None:
                client = httpx.AsyncClient(
                    verify=self._ssl_context,
                    trust_env=False,
                    limits=httpx.Limits(
                        max_connections=self._limit,
                        max_keepalive_connections=self._limit,
                        keepalive_expiry=30,
                    ),
                    transport=self._transport,
                )
                self._clients[None] = client
        else:
            proxy_url = await self._resolve_proxy(url, timeout)
            if proxy_url is not None and _is_socks_url(proxy_url) and not _socks_available():
                raise TranslationError(
                    "当前系统配置了 SOCKS 代理，但缺少 SOCKS 支持组件，请改用 HTTP 代理或重新安装。"
                )
            client = self._clients.get(proxy_url)
            if client is None:
                # Keep at most the direct pool (None) and the active proxy pool.
                stale_keys = [key for key in self._clients if key is not None and key != proxy_url]
                for key in stale_keys:
                    stale = self._clients.pop(key)
                    await self._retire_client(stale)
                client = httpx.AsyncClient(
                    verify=self._ssl_context,
                    trust_env=False,
                    proxy=proxy_url,
                    limits=httpx.Limits(
                        max_connections=self._limit,
                        max_keepalive_connections=self._limit,
                        keepalive_expiry=30,
                    ),
                )
                self._clients[proxy_url] = client
        self._client_users[client] = self._client_users.get(client, 0) + 1
        return client, proxy_url

    async def _release_client(self, client) -> None:
        if client is None:
            return
        remaining = self._client_users.get(client, 0) - 1
        if remaining > 0:
            self._client_users[client] = remaining
            return
        self._client_users.pop(client, None)
        if client in self._retired_clients:
            self._retired_clients.discard(client)
            await client.aclose()

    def post_json(self, url: str, headers: dict[str, str], body: dict, timeout: float,
                  *, cancellation: CancellationToken | None = None) -> dict:
        if cancellation is not None:
            cancellation.check()
        with self._lock:
            if self._closed:
                raise CancelledError()
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                self._thread = threading.Thread(target=self._run, args=(self._loop,),
                                                name="Intext HTTP", daemon=True)
                self._thread.start()
            future = asyncio.run_coroutine_threadsafe(self._post(url, headers, body, timeout), self._loop)
            self._pending.add(future)
        future.add_done_callback(self._discard)
        unsubscribe = cancellation.subscribe(future.cancel) if cancellation is not None else None
        try:
            result = future.result()
            if cancellation is not None:
                cancellation.check()
            return result
        finally:
            if unsubscribe is not None:
                unsubscribe()

    async def _post(self, url, headers, body, timeout):
        import httpx

        status = None
        proxy_url: str | None = None
        client = None
        secret = headers.get("Authorization", "").removeprefix("Bearer ")
        try:
            # The deadline includes queueing and the complete response, rather
            # than restarting a socket timeout for every chunk of a slow body.
            async with asyncio.timeout(timeout):
                if self._semaphore is None:
                    self._semaphore = asyncio.Semaphore(self._limit)
                async with self._semaphore:
                    client, proxy_url = await self._acquire_client(url, timeout)
                    request = client.build_request("POST", url, headers=headers, json=body, timeout=timeout)
                    origin = (request.url.scheme, request.url.raw_host, request.url.port)
                    for _ in range(client.max_redirects + 1):
                        async with aclosing(await client.send(request, stream=True, follow_redirects=False)) as response:
                            request = response.next_request
                            if request is None:
                                status = response.status_code
                                chunks = bytearray()
                                async for chunk in response.aiter_bytes():
                                    chunks.extend(chunk)
                                    if len(chunks) > MAX_RESPONSE_BYTES:
                                        raise TranslationError("模型返回内容过大")
                                raw = chunks.decode("utf-8", errors="replace")
                                break
                            if (request.url.scheme, request.url.raw_host, request.url.port) != origin:
                                raise TranslationError("接口重定向到其他地址，请在设置中填写最终接口地址。")
                    else:
                        raise TranslationError("接口重定向次数过多，请检查接口地址。")
        except httpx.ProxyError as exc:
            raise TranslationError("无法连接代理服务器，请检查代理软件或系统代理设置") from exc
        except (httpx.TimeoutException, TimeoutError) as exc:
            if status is not None and not 200 <= status < 300:
                raise TranslationError(_http_message(status, "")) from exc
            raise TranslationError("请求超时") from exc
        except httpx.HTTPError as exc:
            if status is not None and not 200 <= status < 300:
                raise TranslationError(_http_message(status, "")) from exc
            if _has_ssl_error(exc):
                raise TranslationError("TLS 证书验证失败，请检查代理或系统时间") from exc
            if proxy_url is not None and isinstance(exc, httpx.ConnectError):
                raise TranslationError("无法连接代理或模型服务，请检查代理设置") from exc
            raise TranslationError("无法连接模型服务") from exc
        finally:
            if client is not None:
                await self._release_client(client)
        if not 200 <= status < 300:
            raise TranslationError(_http_message(status, raw, secret=secret))
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise TranslationError("模型返回的不是 JSON") from exc
        if not isinstance(payload, dict):
            raise TranslationError("模型返回的内容无法读取")
        return payload

    async def _shutdown(self) -> None:
        current = asyncio.current_task()
        tasks = [task for task in asyncio.all_tasks() if task is not current]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        clients = list(self._clients.values()) + list(self._retired_clients)
        self._clients.clear()
        self._retired_clients.clear()
        self._client_users.clear()
        seen: set[int] = set()
        for client in clients:
            if id(client) in seen:
                continue
            seen.add(id(client))
            await client.aclose()

    def close(self, *, wait: bool = True) -> None:
        with self._lock:
            if self._closed:
                thread = self._thread
                shutdown = None
            else:
                self._closed = True
                thread = self._thread
                pending = tuple(self._pending)
                shutdown = self._loop
        if shutdown is not None:
            for future in pending:
                future.cancel()
            done = asyncio.run_coroutine_threadsafe(self._shutdown(), shutdown)
            done.add_done_callback(lambda _: shutdown.call_soon_threadsafe(shutdown.stop))
        if wait and thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)


_default_client = PooledHttpClient()
atexit.register(lambda: _default_client.close(wait=False))


def default_http_client() -> PooledHttpClient:
    return _default_client


def _redact_secret(detail: str) -> str:
    detail = re.sub(r"(?i)bearer\s+\S+", "Bearer [redacted]", detail)
    return re.sub(r"\bsk-[A-Za-z0-9_\-]{8,}", "[redacted]", detail)


def _http_message(status: int, detail: str, *, secret: str = "") -> str:
    if secret:
        detail = detail.replace(secret, "[redacted]")
    compact = " ".join(_redact_secret(detail).split())
    if len(compact) > 180:
        compact = compact[:180] + "…"
    return f"模型请求失败（{status}）：{compact}" if compact else f"模型请求失败（{status}）"

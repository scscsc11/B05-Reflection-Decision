"""Client for the configured model gateway's JSON chat-completions interface."""

import http.client
import json
import math
import os
import socket
import ssl
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import BadStatusLine, HTTPException, RemoteDisconnected
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

if __package__:
    from .scene_io import reject_json_constant, unique_object
else:
    from scene_io import reject_json_constant, unique_object

MAX_RESPONSE_BYTES = 1_048_576
DEFAULT_MAX_OUTPUT_TOKENS = 512
LAST_USAGE: dict[str, int] = {}
LAST_FINISH_REASON: str | None = None
LAST_RAW_CONTENT = ""

_CONN_LOCK = threading.Lock()
_CONN_POOL: dict[tuple[str, str, int], tuple[http.client.HTTPConnection, float]] = {}
_SSL_CONTEXT: ssl.SSLContext | None = None
_CONN_MAX_IDLE_S = 25.0
_GATEWAY_STRIP_OPTS: dict[tuple[str, str, int], set[str]] = {}


def _set_tcp_nodelay(conn: http.client.HTTPConnection) -> None:
    sock = getattr(conn, "sock", None)
    if sock is not None:
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass


def _get_ssl_context() -> ssl.SSLContext:
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        _SSL_CONTEXT = ssl.create_default_context()
    return _SSL_CONTEXT


def _close_conn(conn: http.client.HTTPConnection | None) -> None:
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


class ModelError(RuntimeError):
    """The gateway is unavailable or returned an unusable response."""

    def __init__(self, message: str, *, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def retry_delay(value: str | None) -> float:
    if value is not None:
        try:
            seconds = float(value)
        except ValueError:
            try:
                timestamp = parsedate_to_datetime(value)
                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(tzinfo=timezone.utc)
                seconds = (timestamp - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                return 0.25
        # Treat a large positive delay as outside the budget instead of capping it.
        if not math.isnan(seconds):
            return max(0.0, seconds)
    return 0.25


class RejectRedirects(HTTPRedirectHandler):
    """Keep the authorization header on the configured gateway."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def parse_json(payload):
    return json.loads(payload, parse_constant=reject_json_constant, object_pairs_hook=unique_object)


def extract_json_object(content: str) -> dict:
    """Parse a JSON object even when the model wraps it in prose or a code fence."""
    text = content.strip()
    fence = chr(96) * 3
    if text.startswith(fence):
        text = text[len(fence):]
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.lstrip("\r\n")
        if text.rstrip().endswith(fence):
            text = text.rstrip()[:-len(fence)]
        text = text.strip()

    candidates = [text]
    for start, char in enumerate(text):
        if char != "{":
            continue
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(text)):
            current = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif current == "\\":
                    escaped = True
                elif current == '"':
                    in_string = False
            elif current == '"':
                in_string = True
            elif current == "{":
                depth += 1
            elif current == "}":
                depth -= 1
                if depth == 0:
                    candidates.append(text[start:index + 1])
                    break
        if len(candidates) > 20:
            break

    for candidate in candidates:
        try:
            value = parse_json(candidate)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict):
            return value
    raise ModelError("The model message is not a JSON object.")


@dataclass(frozen=True)
class ModelClient:
    endpoint: str
    model: str
    api_key: str = field(repr=False)
    use_json_schema: bool = False
    timeout: float = 120.0

    @classmethod
    def from_env(cls):
        names = ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY")
        values = {name: os.environ.get(name, "").strip() for name in names}
        missing = [name for name in names if not values[name]]
        if missing:
            raise ModelError(f"Missing model configuration: {', '.join(missing)}.")
        base_url = values["LLM_BASE_URL"].rstrip("/")
        try:
            parsed = urlsplit(base_url)
            if (
                parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.query or parsed.fragment
            ):
                raise ValueError
            _ = parsed.port
        except ValueError:
            raise ModelError("LLM_BASE_URL must be an HTTP(S) gateway base URL.") from None
        try:
            timeout = float(os.environ.get("LLM_TIMEOUT_SECONDS", "120"))
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError
        except ValueError:
            raise ModelError("LLM_TIMEOUT_SECONDS must be positive and finite.") from None
        return cls(
            endpoint=f"{base_url}/chat/completions",
            model=values["LLM_MODEL"],
            api_key=values["LLM_API_KEY"],
            use_json_schema=os.environ.get("LLM_USE_JSON_SCHEMA") == "1",
            timeout=timeout,
        )

    def warmup_connection(self, timeout: float = 2.0) -> bool:
        """Pre-establish a bare TCP/TLS socket into the Keep-Alive pool (no HTTP/LLM request)."""
        parsed = urlsplit(self.endpoint)
        scheme = parsed.scheme.lower()
        host = parsed.hostname or ""
        if not host or scheme not in ("http", "https"):
            return False
        port = parsed.port or (443 if scheme == "https" else 80)
        pool_key = (scheme, host, port)
        with _CONN_LOCK:
            existing = _CONN_POOL.get(pool_key)
            if existing is not None and monotonic() - existing[1] <= _CONN_MAX_IDLE_S:
                return True
        conn: http.client.HTTPConnection | None = None
        try:
            if scheme == "https":
                conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=_get_ssl_context())
            else:
                conn = http.client.HTTPConnection(host, port, timeout=timeout)
            conn.connect()
            _set_tcp_nodelay(conn)
            with _CONN_LOCK:
                old = _CONN_POOL.get(pool_key)
                if old is not None and monotonic() - old[1] <= _CONN_MAX_IDLE_S:
                    _close_conn(conn)
                    return True
                if old is not None:
                    _close_conn(old[0])
                _CONN_POOL[pool_key] = (conn, monotonic())
            return True
        except Exception:
            _close_conn(conn)
            return False

    def complete(
        self, stage: str, instructions: str, data: dict, schema: dict,
        *, budget: float | None = None,
        max_output_tokens: int | None = None,
        enable_thinking: bool | None = None,
        temperature: float | None = None,
        use_json_schema: bool | None = None,
    ) -> dict:
        """Send one request and decode the assistant's JSON object."""
        global LAST_FINISH_REASON, LAST_RAW_CONTENT
        try:
            max_tokens = int(os.environ.get("LLM_MAX_OUTPUT_TOKENS", str(DEFAULT_MAX_OUTPUT_TOKENS)))
        except ValueError:
            raise ModelError("LLM_MAX_OUTPUT_TOKENS must be a positive integer.") from None
        if max_tokens <= 0:
            raise ModelError("LLM_MAX_OUTPUT_TOKENS must be a positive integer.")
        if max_output_tokens is not None and max_output_tokens > 0:
            max_tokens = min(max_tokens, int(max_output_tokens))

        payload = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": [
                {
                    "role": "system",
                    "content": f"{instructions}\nReturn only JSON matching this schema: "
                    + json.dumps(schema, ensure_ascii=False, separators=(",", ":")),
                },
                {"role": "user", "content": json.dumps(data, ensure_ascii=False, separators=(",", ":"))},
            ],
        }
        if temperature is not None:
            payload["temperature"] = float(temperature)

        if enable_thinking is not None:
            payload["enable_thinking"] = bool(enable_thinking)
        else:
            thinking = os.environ.get("LLM_ENABLE_THINKING")
            if thinking is not None:
                payload["enable_thinking"] = thinking.strip().lower() in ("1", "true", "yes", "on")
            elif stage == "processor_reflection":
                payload["enable_thinking"] = False

        # v1.6: grammar-constrained json_schema decoding adds 3-5x latency on Qwen gateways
        # (~1.5-1.8s vs ~0.31s). Default it OFF for processor_reflection unless explicitly requested.
        effective_json_schema = (
            bool(use_json_schema)
            if use_json_schema is not None
            else (False if stage == "processor_reflection" else self.use_json_schema)
        )
        if effective_json_schema:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": stage, "strict": True, "schema": schema},
            }

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Connection": "keep-alive",
        }

        timeout = self.timeout if budget is None else min(self.timeout, budget)
        if timeout <= 0:
            raise ModelError("Model-call time budget exhausted.")
        deadline = monotonic() + timeout

        parsed = urlsplit(self.endpoint)
        scheme = parsed.scheme.lower()
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "https" else 80)
        path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        pool_key = (scheme, host, port)

        stripped_before = _GATEWAY_STRIP_OPTS.get(pool_key)
        if stripped_before:
            for opt_k in stripped_before:
                payload.pop(opt_k, None)
        body_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        raw = bytearray()
        with _CONN_LOCK:
            for attempt in range(2):
                rem = deadline - monotonic()
                if rem <= 0:
                    raise ModelError("Model gateway request timed out.")
                pooled = _CONN_POOL.pop(pool_key, None)
                conn = None
                if pooled is not None:
                    c_obj, c_ts = pooled
                    if monotonic() - c_ts <= _CONN_MAX_IDLE_S:
                        conn = c_obj
                    else:
                        _close_conn(c_obj)
                reused = conn is not None
                if conn is None:
                    if scheme == "https":
                        conn = http.client.HTTPSConnection(host, port, timeout=rem, context=_get_ssl_context())
                    else:
                        conn = http.client.HTTPConnection(host, port, timeout=rem)
                else:
                    conn.timeout = rem
                    if getattr(conn, "sock", None) is not None:
                        try:
                            conn.sock.settimeout(rem)
                            _set_tcp_nodelay(conn)
                        except OSError:
                            _close_conn(conn)
                            continue

                try:
                    if getattr(conn, "sock", None) is None:
                        conn.connect()
                        _set_tcp_nodelay(conn)
                    conn.request("POST", path, body=body_bytes, headers=headers)
                    response = conn.getresponse()
                    status = response.status
                    if not (200 <= status < 300):
                        retry_hdr = response.getheader("Retry-After")
                        _close_conn(conn)
                        # If a gateway rejects optional vendor fields with HTTP 400, strip them once and remember.
                        if (
                            status == 400
                            and attempt == 0
                            and stage == "processor_reflection"
                            and any(k in payload for k in ("enable_thinking", "response_format"))
                        ):
                            strip_set = _GATEWAY_STRIP_OPTS.setdefault(pool_key, set())
                            for opt_k in ("enable_thinking", "response_format"):
                                if opt_k in payload:
                                    payload.pop(opt_k, None)
                                    strip_set.add(opt_k)
                            body_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                            continue
                        delay = retry_delay(retry_hdr) if status in (429, 502, 503, 504) else None
                        raise ModelError(f"Model gateway returned HTTP {status}.", retry_after=delay)

                    raw.clear()
                    while True:
                        chunk = response.read(16_384)
                        if monotonic() >= deadline:
                            raise TimeoutError
                        if not chunk:
                            break
                        raw.extend(chunk)
                        if len(raw) > MAX_RESPONSE_BYTES:
                            _close_conn(conn)
                            raise ModelError("Model gateway response exceeded the size limit.")

                    conn_hdr = (response.getheader("Connection") or "").lower()
                    if "close" in conn_hdr or response.will_close:
                        _close_conn(conn)
                    else:
                        _CONN_POOL[pool_key] = (conn, monotonic())
                    break
                except ModelError:
                    raise
                except (RemoteDisconnected, BrokenPipeError, ConnectionResetError, BadStatusLine):
                    _close_conn(conn)
                    if reused and attempt == 0:
                        continue
                    raise ModelError("Could not complete the model gateway request.") from None
                except (TimeoutError, socket.timeout):
                    _close_conn(conn)
                    raise ModelError("Model gateway request timed out.") from None
                except (OSError, HTTPException):
                    _close_conn(conn)
                    raise ModelError("Could not complete the model gateway request.") from None

        try:
            envelope = parse_json(raw)
        except (ValueError, RecursionError):
            raise ModelError("Model gateway response is not valid JSON.") from None

        usage = envelope.get("usage") if isinstance(envelope, dict) else None
        LAST_USAGE.clear()
        if isinstance(usage, dict):
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                if type(usage.get(key)) is int and usage[key] >= 0:
                    LAST_USAGE[key] = usage[key]
        try:
            choice = envelope["choices"][0]
            LAST_FINISH_REASON = choice.get("finish_reason")
            content = choice["message"]["content"]
        except (TypeError, KeyError, IndexError):
            raise ModelError("Model gateway response is missing message content.") from None
        if not isinstance(content, str) or not content.strip():
            raise ModelError("Model gateway returned empty message content.")

        global LAST_RAW_CONTENT
        LAST_RAW_CONTENT = content[:4000]
        return extract_json_object(content)

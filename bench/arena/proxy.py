"""A recording reverse proxy between a harness and llama-server.

It passes requests and responses through unchanged, streamed responses chunk by chunk as they
come, and writes one line per call to `calls.jsonl` in the log directory: what was asked, what
came back, and the token counts and timings llama-server reported. The first model call's body
is kept whole in `first_request.json`. Only the paths a harness needs are forwarded; anything
else (slot actions, for one) is refused and recorded, so nothing in an attempt can change the
model server.

When a client goes away before its answer is complete, the proxy closes its own request to the
server at once, as llama-server would notice a client of its own that left: the server then
stops work on it, and its one slot is free for the next request.

Standard library only. It runs in its own container: `python3 -I proxy.py --port P
--upstream http://HOST:PORT --log DIR`. A file `ready` appears in DIR once it listens. On
SIGTERM it records the calls still in flight as unfinished and exits. An error of its own is
printed after a line that starts with PROXY_FAULT, which the rig looks for.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import re
import select
import signal
import socket
import sys
import threading
import time
import traceback
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)
MODEL_PATHS = frozenset(
    {"/v1/chat/completions", "/chat/completions", "/v1/completions", "/completions", "/completion"}
)
ALLOWED = frozenset(
    {("POST", path) for path in MODEL_PATHS}
    | {("GET", path) for path in ("/health", "/v1/health", "/props", "/models", "/v1/models")}
    | {("POST", path) for path in ("/tokenize", "/detokenize", "/apply-template")}
)
UPSTREAM_TIMEOUT_S = 3600.0
WATCH_S = 0.25  # how often a request in flight looks whether its client is still there
PROXY_FAULT = "PROXY FAULT"
HEAD_CHARS = 1500  # how much of a message or an answer a line of the log keeps
PARAM_CHARS = 300  # how much of each other request field
BODY_LIMIT = 16 << 20  # a response body kept for parsing beyond this is not parsed

# Text that is a tool call printed instead of made: the formats small models fall back to.
TEXT_TOOL_CALL = re.compile(
    r"<tool_call>|<function[=>]|<invoke\b|\[TOOL_CALLS\]|<\|tool_call"
    r'|"name"\s*:\s*"[^"]*"\s*,\s*"(?:arguments|parameters)"\s*:',
    re.IGNORECASE,
)


def _head(text: str, limit: int = HEAD_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + f"... [{len(text) - limit} more chars]"


def _text_of(content: Any) -> str:
    """The text of a message's content: a string, or a list of parts as OpenAI allows."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    return ""


def describe_request(body: bytes) -> dict[str, Any]:
    """What a log line says about a request body."""
    try:
        request = json.loads(body)
    except ValueError:
        return {"request_json": False}
    if not isinstance(request, dict):
        return {"request_json": False}
    messages = [item for item in request.get("messages") or () if isinstance(item, dict)]
    tools = [item for item in request.get("tools") or () if isinstance(item, dict)]
    last = messages[-1] if messages else {}
    params = {
        key: _head(json.dumps(value), PARAM_CHARS)
        for key, value in request.items()
        if key not in ("messages", "tools", "prompt")
    }
    return {
        "stream": bool(request.get("stream")),
        "messages": len(messages),
        "roles": [message.get("role") for message in messages],
        "tools": len(tools),
        "tool_names": [(tool.get("function") or {}).get("name") for tool in tools],
        "params": params,
        "structured": _structured(request),
        "last_message": {
            "role": last.get("role"),
            "content": _head(_text_of(last.get("content"))),
            "tool_calls": len(last.get("tool_calls") or ()),
        },
    }


def _names_a_tool(content: str) -> bool:
    """Whether an answer in a schema is an action on a tool. Singletree's JSON action is
    `{"thought", "tool", "args"}` and its final answer `{"thought", "final"}`."""
    try:
        action = json.loads(content)
    except ValueError:
        return False
    return isinstance(action, dict) and isinstance(action.get("tool"), str)


def _structured(request: dict[str, Any]) -> bool:
    """Whether the request asks for output in a schema or grammar: the answer is then an action
    the harness parses from text, which the proxy cannot tell from a final answer."""
    response_format = request.get("response_format")
    kind = response_format.get("type") if isinstance(response_format, dict) else None
    return kind in ("json_schema", "json_object") or bool(
        request.get("grammar") or request.get("json_schema")
    )


class Reading:
    """A copy of a response, parsed as it streams past."""

    def __init__(self, content_type: str, encoding: str) -> None:
        encoding = encoding.lower()
        self.stream = content_type.startswith("text/event-stream")
        self.decoder = (
            zlib.decompressobj(zlib.MAX_WBITS | 32) if encoding in ("gzip", "deflate") else None
        )
        self.parsable = encoding in ("", "identity", "gzip", "deflate")
        self.buffer = b""
        self.size = 0
        self.pieces = 0  # streamed deltas with text: about a token each, as llama-server streams
        self.content: list[str] = []
        self.reasoning: list[str] = []
        self.calls: dict[int, dict[str, str]] = {}
        self.finish_reason: str | None = None
        self.usage: dict[str, Any] | None = None
        self.timings: dict[str, Any] | None = None
        self.error: str | None = None

    def feed(self, data: bytes) -> None:
        self.size += len(data)
        if not self.parsable or len(self.buffer) > BODY_LIMIT:
            return
        self.buffer += self.decoder.decompress(data) if self.decoder else data
        if self.stream:
            *lines, self.buffer = self.buffer.split(b"\n")
            for line in lines:
                self._event_line(line.strip())

    def finish(self) -> None:
        if not self.parsable:
            return
        if self.stream:
            self._event_line(self.buffer.strip())
            return
        try:
            self._chunk(json.loads(self.buffer), whole=True)
        except ValueError:
            self.error = "the response is not JSON"

    def _event_line(self, line: bytes) -> None:
        if not line.startswith(b"data:"):
            return
        payload = line[5:].strip()
        if payload == b"[DONE]":
            return
        try:
            self._chunk(json.loads(payload), whole=False)
        except ValueError:
            self.error = "a streamed event is not JSON"

    def _chunk(self, chunk: Any, *, whole: bool) -> None:
        if not isinstance(chunk, dict):
            return
        if isinstance(chunk.get("error"), dict | str):
            self.error = _head(json.dumps(chunk["error"]), PARAM_CHARS)
        self.usage = chunk.get("usage") or self.usage
        self.timings = chunk.get("timings") or self.timings
        if isinstance(chunk.get("content"), str):  # llama.cpp's own /completion
            self.content.append(chunk["content"])
        for choice in chunk.get("choices") or ():
            if not isinstance(choice, dict):
                continue
            self.finish_reason = choice.get("finish_reason") or self.finish_reason
            if isinstance(choice.get("text"), str):  # /v1/completions
                self.content.append(choice["text"])
            part = choice.get("message" if whole else "delta")
            if isinstance(part, dict):
                self._part(part, whole=whole)

    def _part(self, part: dict[str, Any], *, whole: bool) -> None:
        self.content.append(_text_of(part.get("content")))
        self.reasoning.append(str(part.get("reasoning_content") or ""))
        if not whole and (self.content[-1] or self.reasoning[-1] or part.get("tool_calls")):
            self.pieces += 1
        for number, call in enumerate(part.get("tool_calls") or ()):
            if not isinstance(call, dict):
                continue
            # A streamed call comes in pieces that carry its index; a whole one is in order.
            index = number if whole else call.get("index", number)
            function = call.get("function") or {}
            seen = self.calls.setdefault(index, {"name": "", "arguments": ""})
            seen["name"] += str(function.get("name") or "")
            arguments = function.get("arguments") or ""
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments)
            seen["arguments"] += arguments

    def summary(self, *, structured: bool) -> dict[str, Any]:
        content, reasoning = "".join(self.content), "".join(self.reasoning)
        if self.calls:
            kind = "tool_call"
        elif structured and content.strip():
            kind = "structured_tool_call" if _names_a_tool(content) else "structured"
        elif TEXT_TOOL_CALL.search(content):
            kind = "text_tool_call"
        else:
            kind = "text" if content.strip() else "empty"
        timings = self.timings or {}
        usage = self.usage or {}
        if timings:
            cached = int(timings.get("cache_n") or 0)
            prompt = cached + int(timings.get("prompt_n") or 0)
            generated = int(timings.get("predicted_n") or 0)
            source = "timings"
        else:
            details = usage.get("prompt_tokens_details") or {}
            cached = int(details.get("cached_tokens") or 0)
            prompt = int(usage.get("prompt_tokens") or 0)
            generated = int(usage.get("completion_tokens") or 0)
            source = "usage" if usage else None
        if source is None and self.pieces:  # an answer cut off before the server counted it
            generated, source = self.pieces, "pieces"
        return {
            "kind": kind,
            "finish_reason": self.finish_reason,
            "content": _head(content),
            "reasoning_chars": len(reasoning),
            "tool_calls": [
                {"name": call["name"], "arguments": _head(call["arguments"], 500)}
                for _, call in sorted(self.calls.items())
            ],
            "prompt_tokens": prompt,
            "cached_tokens": cached,
            "generated_tokens": generated,
            "tokens_from": source,
            "prompt_ms": timings.get("prompt_ms"),
            "predicted_ms": timings.get("predicted_ms"),
            "usage": usage or None,
            "response_error": self.error,
        }


class CallLog:
    """`calls.jsonl` and `first_request.json`, written from every handler thread."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.lock = threading.Lock()
        self.count = 0
        self.model_calls = 0
        self.open: dict[int, dict[str, Any]] = {}

    def start(self, line: dict[str, Any], body: bytes) -> dict[str, Any]:
        with self.lock:
            self.count += 1
            line["n"] = self.count
            if line.get("model_call"):
                self.model_calls += 1
                line["model_call_n"] = self.model_calls
                if self.model_calls == 1:
                    (self.directory / "first_request.json").write_bytes(body)
            self.open[self.count] = line
        return line

    def finish(self, line: dict[str, Any]) -> None:
        with self.lock:
            if self.open.pop(line["n"], None) is not None:
                self._write(line)

    def finish_all(self) -> None:
        """Record the calls still in flight: the attempt ended while they ran. Their handler
        threads may still be adding to their lines, so a copy of each is written (a dict's copy
        is one step for the interpreter; serialising a dict that changes meanwhile can fail)."""
        with self.lock:
            for line in [dict(line) for line in self.open.values()]:
                line["unfinished"] = True
                line.setdefault("seconds", round(time.time() - line["t"], 3))
                self._write(line)
            self.open.clear()

    def _write(self, line: dict[str, Any]) -> None:
        with (self.directory / "calls.jsonl").open("a", encoding="utf-8") as calls:
            calls.write(json.dumps(line) + "\n")


def _gone(connection: socket.socket) -> bool:
    """Whether the client closed its end: the socket reads as ready, with nothing to read."""
    try:
        ready, _, _ = select.select([connection], [], [], 0)
        return bool(ready) and connection.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A client that breaks its connection mid-request is its own affair; anything else is
        the proxy's fault, marked for the rig."""
        error = sys.exc_info()[1]
        if isinstance(error, ConnectionError):
            sys.stderr.write(f"a client broke its connection: {error!r}\n")
            return
        sys.stderr.write(f"{PROXY_FAULT} while handling a request from {client_address}\n")
        traceback.print_exc()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    upstream: tuple[str, int] = ("127.0.0.1", 8081)
    log: CallLog
    client_left = False  # set by the request's watcher or by a failed write

    def do_GET(self) -> None:
        self._forward()

    def do_POST(self) -> None:
        self._forward()

    def do_PUT(self) -> None:
        self._forward()

    def do_DELETE(self) -> None:
        self._forward()

    # Never forwarded, but recorded as refused, as any other path is.
    def do_HEAD(self) -> None:
        self._forward()

    def do_OPTIONS(self) -> None:
        self._forward()

    def do_PATCH(self) -> None:
        self._forward()

    def log_message(self, format: str, *args: Any) -> None:
        """The call log says it all; the default line per request on stderr is not wanted."""

    def _read_body(self) -> bytes:
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            parts = []
            while size := int(self.rfile.readline().split(b";")[0].strip() or b"0", 16):
                parts.append(self.rfile.read(size))
                self.rfile.readline()
            while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                continue
            return b"".join(parts)
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _forward(self) -> None:
        started = time.monotonic()
        body = self._read_body()
        path = urlsplit(self.path).path
        line: dict[str, Any] = {
            "t": round(time.time(), 3),
            "method": self.command,
            "path": self.path,
            "model_call": path in MODEL_PATHS,
            "request_bytes": len(body),
        }
        if line["model_call"]:
            line.update(describe_request(body))
        line = self.log.start(line, body)
        try:
            if (self.command, path) not in ALLOWED:
                line["blocked"] = True
                self._answer(403, b"the arena's proxy does not forward this path\n")
                return
            self._relay(body, line, started)
        finally:
            line["seconds"] = round(time.monotonic() - started, 3)
            self.log.finish(line)

    def _answer(self, status: int, text: bytes) -> None:
        self.send_response_only(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(text)

    def _watch(self, upstream: http.client.HTTPConnection, left: threading.Event) -> None:
        """Close the request to the server as soon as the client has gone (see the docstring at
        the top). Ends when the relay ends, which sets `left` too."""
        while not left.wait(WATCH_S):
            if _gone(self.connection):
                self.client_left = True
                left.set()
                sock = upstream.sock
                if sock is not None:
                    with contextlib.suppress(OSError):  # the relay may have closed it already
                        sock.shutdown(socket.SHUT_RDWR)

    def _relay(self, body: bytes, line: dict[str, Any], started: float) -> None:
        headers = {
            key: value
            for key, value in self.headers.items()
            if key.lower() not in HOP_BY_HOP and key.lower() not in ("host", "content-length")
        }
        upstream = http.client.HTTPConnection(*self.upstream, timeout=UPSTREAM_TIMEOUT_S)
        self.client_left = False
        left = threading.Event()
        try:
            try:
                upstream.request(self.command, self.path, body=body or None, headers=headers)
                threading.Thread(target=self._watch, args=(upstream, left), daemon=True).start()
                response = upstream.getresponse()
            except (OSError, http.client.HTTPException) as error:
                if self.client_left:
                    line["client_gone"] = True
                    self.close_connection = True
                else:
                    line["upstream_error"] = f"{type(error).__name__}: {error}"
                    self._answer(502, b"the model server did not answer\n")
                return
            line["status"] = response.status
            reading = Reading(
                response.getheader("Content-Type", ""), response.getheader("Content-Encoding", "")
            )
            length = response.getheader("Content-Length")
            self.send_response_only(response.status, response.reason)
            for key, value in response.getheaders():
                if key.lower() not in HOP_BY_HOP:
                    self.send_header(key, value)
            if length is None:
                self.send_header("Transfer-Encoding", "chunked")
            try:
                self.end_headers()
            except OSError:
                self.client_left = True
            ended = False
            while not self.client_left:
                try:
                    data = response.read1(65536)
                except (OSError, http.client.HTTPException) as error:
                    if not self.client_left:
                        line["upstream_reset"] = f"{type(error).__name__}: {error}"
                    break
                if not data:
                    ended = not self.client_left
                    break
                if reading.size == 0:
                    line["first_byte_s"] = round(time.monotonic() - started, 3)
                reading.feed(data)
                self._send(
                    f"{len(data):X}\r\n".encode() + data + b"\r\n" if length is None else data
                )
            if ended and length is None:
                self._send(b"0\r\n\r\n")
            if self.client_left:
                line["client_gone"] = True
            if not ended or self.client_left:
                self.close_connection = True  # the client's answer is cut short
            reading.finish()
            line["response_bytes"] = reading.size
            if line["model_call"]:
                line.update(reading.summary(structured=bool(line.get("structured"))))
        finally:
            left.set()
            upstream.close()

    def _send(self, data: bytes) -> None:
        """Write to the client (unbuffered); one that has gone is noted, and the relay stops."""
        try:
            self.wfile.write(data)
        except OSError:
            self.client_left = True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--upstream", required=True, help="http://HOST:PORT of llama-server")
    parser.add_argument("--log", type=Path, required=True, help="directory for the call log")
    args = parser.parse_args(argv)
    upstream = urlsplit(args.upstream)
    Handler.upstream = (upstream.hostname or "", upstream.port or 80)
    Handler.log = CallLog(args.log)
    server = Server(("", args.port), Handler)

    def stop(signum: int, frame: object) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    (args.log / "ready").write_text(f"{args.upstream}\n")
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        Handler.log.finish_all()
    return 0


if __name__ == "__main__":
    sys.exit(main())

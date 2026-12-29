#!/usr/bin/env python3
"""Forgers MCP server (stdio, JSON-RPC lines). Stdlib only.

Bundles the Python core (forgers_pkg) next to this file, so the adapter
dir works copied anywhere Python 3.10+ exists. Every request is wrapped:
a bad request or core error returns a JSON-RPC/tool error and the loop
continues; the server never crashes the host's prompt path.
Tools: forgers_ping, forgers_read, forgers_write, forgers_replace,
forgers_grep, forgers_glob, forgers_hash, forgers_check.
"""
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from failopen import run_failopen  # noqa: E402
from forgers_pkg.cli import execute_op  # noqa: E402

TOOLS = [
    {"name": "forgers_ping", "description": "Ping the bundled forgers core.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "forgers_read", "description": "Read a text file (BOM-proof).",
     "inputSchema": {"type": "object", "required": ["file"], "properties": {
         "file": {"type": "string"}, "head": {"type": "integer"},
         "tail": {"type": "integer"}, "lines": {"type": "string"},
         "full": {"type": "boolean"}}}},
    {"name": "forgers_write", "description": "Atomically write a text file.",
     "inputSchema": {"type": "object", "required": ["file", "text"], "properties": {
         "file": {"type": "string"}, "text": {"type": "string"}}}},
    {"name": "forgers_replace", "description": "Replace exact text (count-guarded).",
     "inputSchema": {"type": "object", "required": ["file", "old", "new"], "properties": {
         "file": {"type": "string"}, "old": {"type": "string"},
         "new": {"type": "string"}, "count": {"type": "integer"}}}},
    {"name": "forgers_grep", "description": "Regex search over files.",
     "inputSchema": {"type": "object", "required": ["pattern"], "properties": {
         "pattern": {"type": "string"}, "files": {"type": "array", "items": {"type": "string"}},
         "glob": {"type": "string"}, "ignore_case": {"type": "boolean"}}}},
    {"name": "forgers_glob", "description": "Glob paths under a root.",
     "inputSchema": {"type": "object", "required": ["pattern"], "properties": {
         "pattern": {"type": "string"}, "patterns": {"type": "array", "items": {"type": "string"}},
         "root": {"type": "string"}}}},
    {"name": "forgers_hash", "description": "SHA-256 of files.",
     "inputSchema": {"type": "object", "required": ["files"], "properties": {
         "files": {"type": "array", "items": {"type": "string"}}}}},
    {"name": "forgers_check", "description": "Check files decode as clean text.",
     "inputSchema": {"type": "object", "required": ["files"], "properties": {
         "files": {"type": "array", "items": {"type": "string"}}}}},
]


def _op_for(name, args):
    args = args or {}
    if name == "forgers_ping":
        return {"op": "ping"}
    if name == "forgers_read":
        return {"op": "read", **args}
    if name == "forgers_write":
        return {"op": "write", **args}
    if name == "forgers_replace":
        return {"op": "replace", **args}
    if name == "forgers_grep":
        return {"op": "grep", **args}
    if name == "forgers_glob":
        return {"op": "glob", **args}
    if name == "forgers_hash":
        return {"op": "hash", **args}
    if name == "forgers_check":
        return {"op": "check", **args}
    raise ValueError(f"unknown tool {name!r}")


def _call_tool(name, args):
    op = _op_for(name, args)
    out = run_failopen(lambda: execute_op(op), default=None, limit=30.0)
    if out is None:
        raise RuntimeError("forgers core failed or timed out (fail-open: no-op)")
    return {"content": [{"type": "text", "text": str(out)}]}


def handle(req):
    rid = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}
    if method == "initialize":
        proto = params.get("protocolVersion") or "2024-11-05"
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": proto,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "forgers", "version": "0.1.0"}}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name", "")
        try:
            result = _call_tool(name, params.get("arguments") or {})
            return {"jsonrpc": "2.0", "id": rid, "result": result}
        except Exception as exc:
            return {"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": f"forgers error: {exc}"}],
                "isError": True}}
    if rid is None:
        return None  # notification (e.g. notifications/initialized): no reply
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def main():
    for line in sys.stdin.buffer:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue  # bad line: skip, never crash the host
        try:
            resp = handle(req) if isinstance(req, dict) else None
        except BaseException:
            resp = None
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())

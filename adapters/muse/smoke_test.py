#!/usr/bin/env python3
"""Mock-ctx smoke + fail-open tests for this adapter. Stdlib only.

Covers: core ping via bundled package; MCP initialize/tools/list/
tools/call over the real stdio server; forced-throw fail-open (prompt
proceeds); forced-timeout fail-open; hook subprocess always exit 0.
Writes only under _smoke_tmp/ inside this adapter dir, removed at end.
Run: python smoke_test.py   (exit 0 = pass)
"""
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
TMP = os.path.join(HERE, "_smoke_tmp")
FAILURES = []


def check(label, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + label + (f" :: {detail}" if detail and not cond else ""))
    if not cond:
        FAILURES.append(label)


def mcp_roundtrip(payloads, env_extra=None):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    p = subprocess.Popen(
        [sys.executable, os.path.join(HERE, "mcp_server.py")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env, cwd=HERE,
    )
    try:
        for req in payloads:
            p.stdin.write(json.dumps(req) + "\n")
            p.stdin.flush()
        p.stdin.close()
        lines = [l for l in p.stdout.read().splitlines() if l.strip()]
        p.wait(timeout=30)
        return [json.loads(l) for l in lines]
    finally:
        if p.poll() is None:
            p.kill()


def hook_run(env_extra=None):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    t0 = time.time()
    r = subprocess.run(
        [sys.executable, os.path.join(HERE, "hook_userprompt.py")],
        input='{"prompt":"hello"}', capture_output=True, text=True,
        timeout=20, env=env, cwd=HERE,
    )
    return r, time.time() - t0


def main():
    shutil.rmtree(TMP, ignore_errors=True)
    os.makedirs(TMP)
    try:
        # 1. Bundled core reachable (mock ctx = plain import + execute_op)
        from failopen import run_failopen
        from forgers_pkg.cli import execute_op
        check("core-ping", run_failopen(lambda: execute_op({"op": "ping"})) == "pong")

        # 2. Fail-open: forced throw -> default, prompt proceeds
        os.environ["FORGERS_ADAPTER_FORCE_THROW"] = "1"
        v = run_failopen(lambda: execute_op({"op": "ping"}), default="allow")
        del os.environ["FORGERS_ADAPTER_FORCE_THROW"]
        check("failopen-throw", v == "allow", repr(v))

        # 3. Fail-open: forced timeout -> default fast, prompt proceeds
        os.environ["FORGERS_ADAPTER_FORCE_TIMEOUT"] = "1"
        os.environ["FORGERS_ADAPTER_TIMEOUT_S"] = "0.3"
        t0 = time.time()
        v = run_failopen(lambda: execute_op({"op": "ping"}), default="allow")
        dt = time.time() - t0
        del os.environ["FORGERS_ADAPTER_FORCE_TIMEOUT"]
        del os.environ["FORGERS_ADAPTER_TIMEOUT_S"]
        check("failopen-timeout", v == "allow" and dt < 5, f"v={v!r} dt={dt:.2f}s")

        # 4. MCP over stdio: initialize, tools/list, ping call, write+read+replace+hash
        target = os.path.join(TMP, "note.txt")
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                        "clientInfo": {"name": "smoke", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "forgers_ping", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "forgers_write",
                        "arguments": {"file": target, "text": "alpha beta\n"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "forgers_read", "arguments": {"file": target}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
             "params": {"name": "forgers_replace",
                        "arguments": {"file": target, "old": "beta", "new": "gamma"}}},
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
             "params": {"name": "forgers_hash", "arguments": {"files": [target]}}},
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
             "params": {"name": "forgers_grep",
                        "arguments": {"pattern": "gamma", "files": [target]}}},
        ]
        resps = mcp_roundtrip(reqs)
        by_id = {r.get("id"): r for r in resps}
        check("mcp-initialize", by_id.get(1, {}).get("result", {}).get("serverInfo", {}).get("name") == "forgers")
        tools = by_id.get(2, {}).get("result", {}).get("tools", [])
        check("mcp-tools-list", len(tools) >= 8, f"tools={len(tools)}")
        def text_of(i):
            try:
                return by_id[i]["result"]["content"][0]["text"]
            except Exception:
                return ""
        check("mcp-ping", text_of(3) == "pong", text_of(3))
        check("mcp-read-after-write", "alpha beta" in text_of(5), text_of(5))
        check("mcp-replace-grep", "gamma" in text_of(8), text_of(8))
        check("mcp-hash", len(text_of(7).strip()) >= 12, text_of(7))
        check("mcp-no-crash-on-notification", 1 in by_id and 8 in by_id)

        # 5. MCP fail-open: forced throw inside server -> error result, loop alive
        resps2 = mcp_roundtrip(
            [{"jsonrpc": "2.0", "id": 9, "method": "tools/call",
              "params": {"name": "forgers_ping", "arguments": {}}}],
            env_extra={"FORGERS_ADAPTER_FORCE_THROW": "1"})
        check("mcp-failopen-throw", len(resps2) == 1 and "result" in resps2[0], repr(resps2))

        # 6. Hook subprocess: normal, forced-throw, forced-timeout all exit 0 (allow)
        r, _ = hook_run()
        check("hook-normal-allow", r.returncode == 0, f"rc={r.returncode} err={r.stderr[:200]}")
        r, _ = hook_run({"FORGERS_ADAPTER_FORCE_THROW": "1"})
        check("hook-throw-allow", r.returncode == 0, f"rc={r.returncode}")
        r, dt = hook_run({"FORGERS_ADAPTER_FORCE_TIMEOUT": "1", "FORGERS_ADAPTER_TIMEOUT_S": "0.3"})
        check("hook-timeout-allow", r.returncode == 0 and dt < 10, f"rc={r.returncode} dt={dt:.2f}s")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
        for junk in (TMP + ".pre-edit.bak",):
            try:
                os.remove(junk)
            except OSError:
                pass
    print(f"smoke: {'ALL PASS' if not FAILURES else 'FAILURES=' + ','.join(FAILURES)}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())

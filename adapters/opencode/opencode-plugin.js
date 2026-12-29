// Forgers adapter plugin for OpenCode. Fail-open by contract:
// every hook is wrapped in try/catch with a short timeout; any error,
// throw, or timeout is swallowed and the prompt/tool call proceeds
// unchanged. This plugin never blocks, denies, or rewrites anything;
// it only probes the bundled Python core (ping) and discards the result.
// Real capability is delivered by mcp_server.py (see README).
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import path from "node:path";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const TIMEOUT_MS = 2000;

function probeCore() {
  return new Promise((resolve) => {
    let done = false;
    const finish = () => { if (!done) { done = true; resolve(); } };
    try {
      const py = process.env.FORGERS_PYTHON || "python";
      const child = spawn(py, ["-c",
        "import sys; sys.path.insert(0, '.');"
        + "from forgers_pkg.cli import execute_op; print(execute_op({'op':'ping'}))"],
        { cwd: HERE, timeout: TIMEOUT_MS, windowsHide: true });
      child.on("error", finish);
      child.on("close", finish);
      setTimeout(finish, TIMEOUT_MS);
    } catch { finish(); }
  });
}

async function failopenProbe() {
  try { await probeCore(); } catch { /* fail-open: swallow everything */ }
}

export default async function ForgersPlugin(_ctx) {
  try {
    return {
      // No-op fail-open probes. Hook names/signatures for OpenCode v2 are
      // UNVERIFIED on this host (see README); wrapping means any calling
      // convention, or none, is harmless.
      "chat.message": async () => { await failopenProbe(); },
      "tool.execute.before": async () => { await failopenProbe(); },
      "tool.execute.after": async () => { await failopenProbe(); },
    };
  } catch {
    return {}; // fail-open: plugin loads as inert
  }
}

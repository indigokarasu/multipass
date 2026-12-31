// Multipass as an OpenClaw plugin. Each hook asks scripts/host.py, in a process of its own, what to do.
// Any error means "do nothing", so a broken hook never stops a call.
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const TIMEOUT_MS = 8000;

// OpenClaw may run a temporary copy of this file. The model is told a path under the plugin's own
// folder, which has to stay valid after this process ends.
function hostScript(api) {
  const at = (root) => path.join(root, "scripts", "host.py");
  return typeof api.rootDir === "string" && fs.existsSync(at(api.rootDir)) ? at(api.rootDir) : at(HERE);
}

function ask(script, stateDir, event, sessionId, fields) {
  return new Promise((resolve) => {
    const env = { ...process.env, CLAUDE_PLUGIN_DATA: path.join(stateDir, "multipass") };
    delete env.CLAUDE_PLUGIN_ROOT;
    let out = "";
    let child;
    try {
      child = spawn("python3", [script, "openclaw", event], { env, stdio: ["pipe", "pipe", "ignore"] });
    } catch {
      return resolve({});
    }
    const timer = setTimeout(() => child.kill("SIGKILL"), TIMEOUT_MS);
    const done = (value) => {
      clearTimeout(timer);
      resolve(value);
    };
    child.on("error", () => done({}));
    child.stdin.on("error", () => {});
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk) => (out += chunk));
    child.on("close", () => {
      try {
        done(JSON.parse(out || "{}") ?? {});
      } catch {
        done({});
      }
    });
    child.stdin.end(JSON.stringify({ ...fields, session_id: sessionId || "unknown" }));
  });
}

// A person's own message, not a timer, a heartbeat or another session.
function isUser(ctx) {
  const kind = ctx.inputProvenance?.kind;
  return (ctx.trigger === undefined || ctx.trigger === "user") && (kind === undefined || kind === "external_user");
}

export default {
  id: "multipass",
  name: "Multipass",
  description: "A note at a failed call, a stop on the third identical try, a reminder at an open failure.",
  register(api) {
    const stateDir =
      api.runtime?.state?.resolveStateDir?.() || process.env.OPENCLAW_STATE_DIR || path.join(os.homedir(), ".openclaw");
    const script = hostScript(api);
    const call = (event, sessionId, fields) => ask(script, stateDir, event, sessionId, fields).catch(() => ({}));
    const runs = new Map(); // runId -> { held, waiting, text }

    api.on("before_prompt_build", async (event, ctx) => {
      const { note } = await call("prompt", ctx.sessionId, {
        text: event.currentUserMessage ?? event.prompt ?? "",
        user: isUser(ctx),
      });
      return note ? { appendContext: note } : undefined;
    });

    api.on("before_tool_call", async (event, ctx) => {
      const run = runs.get(event.runId);
      if (run) run.waiting = false; // the model went on after the hold
      const { block } = await call("before", ctx.sessionId, { tool_name: event.toolName, args: event.params });
      return block ? { block: true, blockReason: block } : undefined;
    });

    api.registerAgentToolResultMiddleware(
      async (event, ctx) => {
        const { note } = await call("after", ctx.sessionId, {
          tool_name: event.toolName,
          args: event.args,
          result: event.result,
          isError: event.isError === true,
        });
        if (!note) return undefined;
        return { result: { ...event.result, content: [...(event.result?.content ?? []), { type: "text", text: note }] } };
      },
      { runtimes: ["openclaw"] },
    );

    // OpenClaw takes a hold only while the turn has done nothing that could have an effect outside it.
    api.on("before_agent_finalize", async (event, ctx) => {
      const run = runs.get(event.runId) ?? { held: false, waiting: false };
      run.text = event.lastAssistantMessage ?? "";
      run.waiting = false;
      runs.set(event.runId, run);
      if (run.held) return undefined;
      const { hold } = await call("stop", ctx.sessionId ?? event.sessionId, { text: run.text });
      if (!hold) return undefined;
      run.held = true;
      run.waiting = true;
      return { action: "revise", reason: hold };
    });

    api.on("agent_end", async (event, ctx) => {
      const id = event.runId ?? ctx.runId;
      const run = runs.get(id);
      runs.delete(id);
      if (!run) return;
      // Still waiting: OpenClaw did not take the hold, so the note goes with the next message.
      if (run.waiting) await call("ended", ctx.sessionId, { text: run.text, dropped: true });
      else await call("ended", ctx.sessionId, { text: run.text, held: run.held });
    });

    api.on("after_compaction", async (_event, ctx) => {
      await call("compacted", ctx.sessionId, {});
    });
  },
};

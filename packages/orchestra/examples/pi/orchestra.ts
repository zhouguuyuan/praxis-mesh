import { execFile, execFileSync } from "node:child_process";
import { homedir } from "node:os";
import { join } from "node:path";
import type { ExtensionAPI } from "@mariozechner/pi-coding-agent";
import { Type } from "typebox";

// 只信任用户安装的 CLI，不从当前项目或模型参数选择可执行文件。
const cli = join(homedir(), ".local/bin/orchestra");
const provider = "orchestra";
// Orchestra 以 Pi 执行 Sub 时设置这两个变量：只注册该目标 alias，不注册派工工具，防止嵌套派发。
const worker = process.env.ORCHESTRA_PI_SUB === "1";
const model = worker ? process.env.ORCHESTRA_PI_MODEL ?? "" : "agentos-superior";
const flags = ["sub", "--harness", "pi", "--host-channel", "gateway"];
const local = /^http:\/\/127\.0\.0\.1:\d+$/;
// Pi 的 bash 工具没有宿主标识；宿主模式写入后，经 bash 调用的 orchestra/PraxisMesh 子进程据此派发 Pi 无头 Sub。
if (!worker) Object.assign(process.env, { ORCHESTRA_HOST: "pi", ORCHESTRA_HOST_CHANNEL: "gateway" });

function endpoint() {
  if (worker) {
    const url = process.env.ORCHESTRA_URL ?? "";
    // 单目标 alias 或 Sub 池别名（由网关按池顺序、准入与冷却选择）。
    if (local.test(url) && /^(agentos-target-[A-Za-z0-9._-]+|agentos-subordinate)$/.test(model)) return url;
    console.error("Orchestra Sub 入口无效；未注册模型。");
    return "orchestra-unavailable://localhost";
  }
  try {
    const url = execFileSync(cli, ["url"], { encoding: "utf8", timeout: 5000 }).trim();
    if (local.test(url) && new URL(url).port !== "0") return url;
  } catch { /* 保留模型注册，避免 Pi 静默选择其他已登录的提供方。 */ }
  console.error("Orchestra 本机地址不可用，请检查 orchestra url 后重启 Pi。");
  return "orchestra-unavailable://localhost";
}

export default function orchestra(pi: ExtensionAPI) {
  const baseUrl = endpoint();
  pi.registerProvider(provider, {
    baseUrl, api: "anthropic-messages", apiKey: "local-gateway",
    models: [{ id: model, name: worker ? `Orchestra Sub ${model}` : "Orchestra Super", reasoning: true, input: ["text"],
      contextWindow: 258000, maxTokens: 32000,
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 } }],
  });

  pi.on("before_provider_request", (event, ctx) => {
    if (ctx.model?.provider !== provider || ctx.model.id !== model) return;
    const body = event.payload as Record<string, unknown>;
    // Pi 不认识池别名，默认会发送旧式 budget_tokens。按本轮档位适配，不改历史消息。
    const level = pi.getThinkingLevel();
    const { thinking, ...rest } = body;
    return { ...rest, metadata: { user_id: `pi-${ctx.sessionManager.getSessionId()}` },
      ...(level === "off" ? {} : { thinking: { type: "adaptive" },
        output_config: { ...(body.output_config as object), effort: level === "minimal" ? "low" : level } }) };
  });
  if (worker) return;

  pi.registerCommand("sub-plan", {
    description: "只看完整 Sub 池和派工方式，不启动任务",
    async handler(_, ctx) {
      const plan = await pi.exec(cli, [...flags, "--dispatch-plan"], { timeout: 5000 });
      if (plan.code !== 0) throw new Error(plan.stderr || "无法读取派工计划");
      const rows = JSON.parse(plan.stdout).targets;
      ctx.ui.notify(rows.map((t: any) => `${t.target_id}: ${t.requested_model} (${t.recommended ?? "不可用"})`).join("\n"), "info");
    },
  });

  // 一个工具调用对应一次 CLI 任务。使用 Pi 的并行工具执行，不维护第二个队列或选模器。
  let active = 0;
  pi.registerTool({
    name: "orchestra_sub", label: "Orchestra Sub",
    description: "在本项目通过本机 Orchestra 完整池派发一个独立无头任务。不是沙箱。任务写明目标、独占文件或只读范围、验收命令及预算。",
    promptSnippet: "独立调查、实现或验证：通过 Orchestra 派发 Pi 无头 Sub，由网关选模并返回收据",
    promptGuidelines: ["对于可拆分的实质任务，尽早使用 orchestra_sub，资源允许时同轮并行派发 2–4 个互不重叠的子任务。小任务直接完成。Super 负责整合和验证；失败、拒绝或状态不明时不得重放。"],
    parameters: Type.Object({ task: Type.String({ minLength: 1 }),
      timeout: Type.Optional(Type.Integer({ minimum: 1, maximum: 3600 })) }),
    async execute(_id, { task, timeout = 600 }, signal, _update, ctx) {
      if (ctx.model?.provider !== provider || !baseUrl.startsWith("http://")) throw new Error("需要可用的 Orchestra 网关宿主");
      if (active >= 4) throw new Error("本会话已有四个在途 Sub；本任务未启动");
      signal?.throwIfAborted();
      active++;
      try {
        const args = [...flags, "--cwd", ctx.cwd, "--timeout", String(timeout), "--gateway-url", baseUrl];
        const receipt = await new Promise<string>((resolve, reject) => {
          const child = execFile(cli, args, { cwd: ctx.cwd, encoding: "utf8", maxBuffer: 4 * 1024 * 1024,
            killSignal: "SIGINT" }, (err, stdout, stderr) => {
            signal?.removeEventListener("abort", cancel);
            try {
              const r = JSON.parse(stdout);
              // CLI 验证各原生协议；这里仍要同时检查外层退出码和收据，不从模型自述判断。
              if (err || r.status !== "success" || r.error || r.permission_denials?.length || r.is_error ||
                  r.worker !== "pi" || r.native_cli !== "pi" || r.native_exit_code !== 0 || r.stop_reason !== "stop") {
                reject(new Error(`Sub 未完成，不可自动重放：${stdout.slice(0, 16000)}`));
              } else resolve(stdout.trim());
            } catch {
              reject(new Error(`Sub 无有效收据，执行状态未知，不可重放：${stderr.slice(0, 1024) || err?.code || "invalid JSON"}`));
            }
          });
          // 让 Orchestra 以 KeyboardInterrupt 清理它自己启动的子进程。
          const cancel = () => child.kill("SIGINT");
          signal?.addEventListener("abort", cancel, { once: true });
          child.stdin!.on("error", () => { /* 早退错误由上面的 CLI 退出码与收据报告。 */ });
          child.stdin!.end(task);
        });
        return { content: [{ type: "text", text: receipt }], details: {} };
      } finally { active--; }
    },
  });
}

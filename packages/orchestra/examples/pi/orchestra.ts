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
if (!worker) {
  Object.assign(process.env, { ORCHESTRA_HOST: "pi", ORCHESTRA_HOST_CHANNEL: "gateway" });
  if (process.argv.includes("-nc") || process.argv.includes("--no-context-files")) {
    process.env.ORCHESTRA_PI_NO_CONTEXT_FILES = "1";
  }
}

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
  // Pi 正常返回时默认判为成功；在结果事件中标错，保留本机诊断。
  pi.on("tool_result", event => {
    if (event.toolName === "orchestra_sub" && (event.details as { subFailed?: boolean } | undefined)?.subFailed)
      return { isError: true };
  });
  pi.registerTool({
    name: "orchestra_sub", label: "Orchestra Sub",
    description: "在本项目通过本机 Orchestra 完整池派发一个独立无头任务。不是沙箱。任务写明目标、独占文件或只读范围、验收命令及预算。",
    promptSnippet: "独立调查、实现或验证：通过 Orchestra 派发 Pi 无头 Sub，由网关选模并返回收据",
    promptGuidelines: ["对于可拆分的实质任务，尽早使用 orchestra_sub，由 Super 决定同轮并行派发的互不重叠子任务数量。小任务直接完成。Super 负责整合和验证；失败、拒绝或状态不明时不得重放。"],
    parameters: Type.Object({ task: Type.String({ minLength: 1 }),
      timeout: Type.Optional(Type.Integer({ minimum: 1, maximum: 3600 })) }),
    async execute(_id, { task, timeout = 600 }, signal, _update, ctx) {
      if (ctx.model?.provider !== provider || !baseUrl.startsWith("http://")) throw new Error("需要可用的 Orchestra 网关宿主");
      signal?.throwIfAborted();
      const args = [...flags, "--cwd", ctx.cwd, "--timeout", String(timeout), "--gateway-url", baseUrl];
      const { stdout, stderr, error } = await new Promise<{
        stdout: string; stderr: string; error: import("node:child_process").ExecFileException | null;
      }>(resolve => {
        const child = execFile(cli, args, { cwd: ctx.cwd, encoding: "utf8", maxBuffer: 4 * 1024 * 1024,
          killSignal: "SIGINT" }, (err, stdout, stderr) => {
          signal?.removeEventListener("abort", cancel);
          resolve({ stdout, stderr, error: err });
        });
        // 让 Orchestra 以 KeyboardInterrupt 清理它自己启动的子进程。
        const cancel = () => child.kill("SIGINT");
        signal?.addEventListener("abort", cancel, { once: true });
        child.stdin!.on("error", () => { /* 早退错误由上面的 CLI 退出码与收据报告。 */ });
        child.stdin!.end(task);
      });
      let r: any;
      const failure = (reason: string) => ({
        content: [{ type: "text" as const, text: `Sub 未确认完成（${reason}），请核查实际产物，禁止重放。` }],
        details: { subFailed: true, receipt: r, stderr, stdout: r === undefined ? stdout : undefined,
          code: error?.code, signal: error?.signal }
      });
      try { r = JSON.parse(stdout); } catch { return failure("invalid_receipt"); }
      if (r?.permission_denials?.length || r?.error?.code === "permission_denied")
        return failure("permission_denied");
      if (error) return failure("cli_failed");
      if (r?.status !== "success" || r.error || r.is_error || r.worker !== "pi" ||
          r.native_cli !== "pi" || r.native_protocol !== "pi-json" || r.provider !== provider ||
          r.requested_model !== "agentos-subordinate" || r.requested_alias !== r.requested_model ||
          r.native_exit_code !== 0 || r.exit_code !== 0 || r.stop_reason !== "stop" || r.descendants_at_exit !== false ||
          typeof r.response !== "string" || !r.response.trim()) return failure("contract_mismatch");
      const { status, worker, native_cli, native_exit_code, stop_reason } = r;
      const tool_errors = Number.isSafeInteger(r.tool_errors) && r.tool_errors >= 0 ? r.tool_errors : null;
      const response = tool_errors === 0 ? r.response : "工具报错或错误数未知，已隔离自述，请核查产物，禁止重放。";
      const report = { status, worker, native_cli, native_exit_code, stop_reason, tool_errors, response };
      return { content: [{ type: "text", text: JSON.stringify(report) }], details: { receipt: r } };
    },
  });
}

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { defineWorkflow, joinSession } from "@github/copilot-sdk/extension";

const VERDICT_SCHEMA = {
  type: "object",
  required: ["status", "summary", "defects"],
  additionalProperties: false,
  properties: {
    status: { type: "string", enum: ["PASS", "REVISE", "ESCALATE"] },
    summary: { type: "string" },
    defects: {
      type: "array",
      items: {
        type: "object",
        required: ["severity", "location", "issue", "fix"],
        additionalProperties: false,
        properties: {
          severity: { type: "string", enum: ["high", "medium", "low"] },
          location: { type: "string" },
          issue: { type: "string" },
          fix: { type: "string" },
        },
      },
    },
  },
};

function cleanValue(val, fallback) {
  if (typeof val === "string" && val.trim() && val.trim() !== "inherit") {
    return val.trim();
  }
  return fallback;
}

function readJsonSafe(filePath) {
  try {
    if (!fs.existsSync(filePath)) return null;
    const raw = fs.readFileSync(filePath, "utf8").trim();
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function resolveRoutingFromDisk(args) {
  const copilotHome = process.env.COPILOT_HOME
    ? path.resolve(process.env.COPILOT_HOME)
    : path.join(os.homedir(), ".copilot");
  const settings = readJsonSafe(path.join(copilotHome, "settings.json"));
  const preset =
    readJsonSafe(path.join(os.homedir(), ".agent-os", "core", "models.default.json")) ||
    readJsonSafe(path.join(os.homedir(), ".agent-os", "models.default.json"));

  const sAgents = (settings && settings.subagents && settings.subagents.agents) || {};
  const pAgents = (preset && preset.subagents && preset.subagents.agents) || {};

  const pick = (role, field, hardFallback) => {
    const sVal = sAgents[role] && sAgents[role][field];
    if (sVal === "inherit") return undefined;
    return cleanValue(sVal, cleanValue(pAgents[role] && pAgents[role][field], hardFallback));
  };

  return {
    principalModel: cleanValue(args.principalModel, pick("editorial-designer", "model", "gemini-4-neon")),
    principalEffort: cleanValue(args.principalEffort, pick("editorial-designer", "effortLevel", "xhigh")),
    builderModel: cleanValue(args.builderModel, pick("deep-builder", "model", "gemini-4-neon")),
    builderEffort: cleanValue(args.builderEffort, pick("deep-builder", "effortLevel", "high")),
    verifierModel: cleanValue(args.verifierModel, pick("clean-verifier", "model", "gpt-6.2-astra")),
    verifierEffort: cleanValue(args.verifierEffort, pick("clean-verifier", "effortLevel", "xhigh")),
    scoutModel: cleanValue(args.scoutModel, pick("source-scout", "model", "gemini-4-neon")),
    scoutEffort: cleanValue(args.scoutEffort, pick("source-scout", "effortLevel", "high")),
    contextTier: cleanValue(
      args.contextTier,
      cleanValue(settings && settings.contextTier, cleanValue(preset && preset.contextTier, "long_context"))
    ),
  };
}

function formatDefects(defects) {
  if (!Array.isArray(defects) || defects.length === 0) return "";
  return defects
    .map((d) => `- [${d.severity}] ${d.location}: ${d.issue} (fix: ${d.fix})`)
    .join("\n");
}

function agentOpts(label, agent, model, reasoningEffort, extra = {}) {
  const opts = { label, ...extra };
  if (agent) opts.agent = agent;
  if (model && model !== "inherit") opts.model = model;
  if (reasoningEffort && reasoningEffort !== "inherit") opts.reasoningEffort = reasoningEffort;
  if (opts.contextTier === "inherit" || !opts.contextTier) delete opts.contextTier;
  return opts;
}

const dualPlaneMission = defineWorkflow({
  meta: {
    name: "dual-plane-mission",
    description:
      "5-stage Dual-Plane Agent OS mission: Scout -> Frame (Principal) -> Build (Deep Specialist) -> Verify (Author-Blind Bounded Critic, max 2 passes) -> Present (Editorial Designer). " +
      "args: { goal: string, workDir: string, requirePlanApproval?: boolean, maxRounds?: integer, principalModel?: string, builderModel?: string, verifierModel?: string, scoutModel?: string, builderEffort?: string, contextTier?: string }",
    phases: [
      { title: "Scout", detail: "Read-only source, repo, and tool recon" },
      { title: "Frame", detail: "Principal builds grounded brief & checks" },
      { title: "Build", detail: "Specialist executes technical brief" },
      { title: "Verify", detail: "Author-blind clean-context critic (bounded 2 passes)" },
      { title: "Present", detail: "Principal delivers human-grade result" },
    ],
    argsSchema: {
      type: "object",
      required: ["goal", "workDir"],
      properties: {
        goal: { type: "string" },
        workDir: { type: "string" },
        requirePlanApproval: { type: "boolean" },
        maxRounds: { type: "integer" },
        principalModel: { type: "string" },
        builderModel: { type: "string" },
        verifierModel: { type: "string" },
        scoutModel: { type: "string" },
        builderEffort: { type: "string" },
        contextTier: { type: "string" },
      },
    },
  },
  run: async (ctx) => {
    const goal = String(ctx.args.goal || "").trim();
    const workDir = String(ctx.args.workDir || ".").trim();
    if (!goal) {
      return { status: "error", reason: "Missing required args.goal" };
    }

    // Journal resolved routing once so workflow resumes never change agent options mid-run.
    const routing = await ctx.step("resolve-routing-v1", () => resolveRoutingFromDisk(ctx.args));
    const maxRounds = Math.min(Math.max(Number(ctx.args.maxRounds || 2), 1), 2);
    const contextTier = routing.contextTier;

    ctx.phase("Scout");
    const recon = await ctx.agent(
      `Perform read-only recon for this goal in ${workDir}.\n` +
        `Goal: ${goal}\n` +
        `Discover owning files, configs, dependencies, existing tests/validators, and any missing tools or sources. Return cited facts only.`,
      agentOpts("scout:recon", "source-scout", routing.scoutModel, routing.scoutEffort, { contextTier })
    );
    if (!recon) {
      return { status: "ESCALATE", phase: "Scout", reason: "Scout returned no recon output." };
    }

    ctx.phase("Frame");
    const brief = await ctx.agent(
      `Turn the recon findings into a tight, unambiguous Build Brief.\n` +
        `Goal: ${goal}\nWorking directory: ${workDir}\n\n` +
        `Include: (1) Exact outcome, (2) Non-goals, (3) Grounded file/source locators, (4) Deterministic pass/fail verification commands.\n\n` +
        `Recon findings:\n${recon}`,
      agentOpts("frame:brief", undefined, routing.principalModel, routing.principalEffort, { contextTier })
    );
    if (!brief) {
      return { status: "ESCALATE", phase: "Frame", reason: "Principal failed to produce a brief." };
    }

    if (ctx.args.requirePlanApproval) {
      ctx.log("Pausing for human plan approval (resume runId to proceed).");
      await ctx.pause("approve-brief");
    }

    let receipt = null;
    let verdict = null;
    let priorPassDefects = [];
    let roundsCompleted = 0;

    for (let round = 1; round <= maxRounds; round++) {
      roundsCompleted = round;
      ctx.phase("Build");
      const defectList = formatDefects(priorPassDefects);
      const priorDefectsPrompt = defectList
        ? `\nClose these verified defects from Pass 1:\n${defectList}\n`
        : "";

      receipt = await ctx.agent(
        `Execute this Build Brief inside ${workDir}. Keep scope surgical and run real verification commands.${priorDefectsPrompt}\n` +
          `Brief:\n${brief}\n\n` +
          `Return an Evidence Receipt listing exact deliverables, commands run with raw exit codes, verified facts with file:line locators, and any blockers.`,
        agentOpts(`build:r${round}`, "deep-builder", routing.builderModel, routing.builderEffort, { contextTier })
      );
      if (!receipt) {
        return { status: "ESCALATE", phase: "Build", round, reason: "Implementation step returned no receipt." };
      }

      ctx.phase("Verify");
      // Author-blind verification: never reveal which model or agent authored the artifacts.
      const verifyPrompt =
        round === 1
          ? `Pass 1 (Full Audit). Independently inspect the raw files, git diff, test outputs, or rendered artifacts in ${workDir}.\n` +
            `Original Goal: ${goal}\n` +
            `Acceptance Brief:\n${brief}\n\n` +
            `Surface all material High/Medium defects in one complete pass. Return JSON with status (PASS | REVISE | ESCALATE), concise summary, and defects as an array of { severity (high|medium|low), location, issue, fix } objects (empty array [] if PASS).`
          : `Pass 2 (Targeted Closure). Independently inspect the current raw artifacts and tests in ${workDir}.\n` +
            `Original Goal: ${goal}\n` +
            `Prior Pass-1 Defects to verify closed:\n${JSON.stringify(priorPassDefects, null, 2)}\n\n` +
            `Verify each Pass-1 defect is resolved and no new High regression was introduced. Do not introduce new minor nitpicks. Return JSON with status (PASS | REVISE | ESCALATE), concise summary, and any still-open defects.`;

      verdict = await ctx.agent(
        verifyPrompt,
        agentOpts(`verify:r${round}`, "clean-verifier", routing.verifierModel, routing.verifierEffort, {
          contextTier,
          schema: VERDICT_SCHEMA,
        })
      );

      if (!verdict) {
        ctx.log(`Verifier returned null on pass ${round}; escalating.`);
        verdict = { status: "ESCALATE", summary: "Verifier returned no structured verdict.", defects: [] };
        break;
      }
      ctx.log(`Pass ${round} verdict: ${verdict.status} — ${verdict.summary}`);
      if (verdict.status !== "REVISE") {
        break;
      }
      priorPassDefects = Array.isArray(verdict.defects) ? verdict.defects : [];
    }

    const unresolvedAfterMaxRounds = Boolean(verdict && verdict.status === "REVISE");
    const finalStatus = unresolvedAfterMaxRounds ? "ESCALATE" : verdict?.status || "ESCALATE";
    if (unresolvedAfterMaxRounds) {
      ctx.log(`Bounded convergence limit (${maxRounds} passes) reached with open defects; escalating.`);
    }

    ctx.phase("Present");
    const finalReport = await ctx.agent(
      `Deliver a concise, plain-language final readout for the human owner.\n` +
        `Lead with the outcome, verified deliverables, verification evidence, and any open decisions.\n\n` +
        `Goal: ${goal}\nStatus: ${finalStatus}\nPasses: ${roundsCompleted}\nVerdict: ${JSON.stringify(verdict)}\nReceipt:\n${receipt}`,
      agentOpts("present:final", "editorial-designer", routing.principalModel, routing.principalEffort, { contextTier })
    );

    return {
      status: finalStatus,
      unresolvedAfterMaxRounds,
      rounds: roundsCompleted,
      routing,
      verdict,
      report: finalReport || receipt,
    };
  },
});

await joinSession({ workflows: [dualPlaneMission] });

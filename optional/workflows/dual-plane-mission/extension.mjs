import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { defineWorkflow, joinSession } from "@github/copilot-sdk/extension";

const text = { type: "string" };
const strings = { type: "array", items: text };
function record(properties) {
  return { type: "object", additionalProperties: false, required: Object.keys(properties), properties };
}
const BRIEF_SCHEMA = record({ summary: text, acceptance_checks: strings, required_files: strings });
const RECEIPT_SCHEMA = record({
  summary: text, state_fingerprint: text, deliverables: strings,
  file_hashes: { type: "array", items: record({ path: text, sha256: text }) },
  status: { type: "string", enum: ["completed", "blocked", "partial"] },
  checks_executed: { type: "array", items: record({ command: text, exit_code: { type: "integer" } }) },
});

function digest(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

// Verify the exact snapshots used to key the build and independent review calls.
function assessRun(brief, receipt, verdict, project) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "agent-os-evidence-"));
  try {
    for (const [kind, bytes] of Object.entries({ brief, receipt, verdict })) {
      fs.writeFileSync(path.join(root, `${kind}.json`), bytes, { mode: 0o600 });
    }
    const python = process.env.AGENT_OS_PYTHON || (process.platform === "win32" ? "python" : "python3");
    const script = path.join(os.homedir(), ".agent-os", "core", "verifiers", "check_artifact.py");
    const result = spawnSync(python, ["-I", "-B", script, "status", root, "--json", "--root", project], { encoding: "utf8" });
    if (result.error) throw result.error;
    if (![0, 1].includes(result.status) || !result.stdout) {
      throw new Error(result.stderr || "Mission evaluation unavailable.");
    }
    const assessment = JSON.parse(result.stdout);
    return { ...assessment, accepted: result.status === 0 && assessment.state === "verified" };
  } finally {
    for (const name of ["brief", "receipt", "verdict"]) fs.rmSync(path.join(root, `${name}.json`), { force: true });
    fs.rmdirSync(root);
  }
}

const VERDICT_SCHEMA = {
  type: "object",
  required: ["status", "summary", "defects", "checks_run", "state_fingerprint"],
  additionalProperties: false,
  properties: {
    status: { type: "string", enum: ["PASS", "REVISE", "ESCALATE"] },
    summary: { type: "string" },
    checks_run: strings,
    state_fingerprint: text,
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
  if (!fs.existsSync(filePath)) return null;
  const raw = fs.readFileSync(filePath, "utf8").trim();
  return raw ? JSON.parse(raw) : null;
}

function resolveRoutingFromDisk(args) {
  const copilotHome = process.env.COPILOT_HOME
    ? path.resolve(process.env.COPILOT_HOME)
    : path.join(os.homedir(), ".copilot");
  const settings = readJsonSafe(path.join(copilotHome, "settings.json"));
  const preset = readJsonSafe(path.join(os.homedir(), ".agent-os", "core", "models.default.json"));

  const sAgents = (settings && settings.subagents && settings.subagents.agents) || {};
  const pAgents = (preset && preset.subagents && preset.subagents.agents) || {};

  const pick = (role, field, hardFallback) => {
    const sVal = sAgents[role] && sAgents[role][field];
    if (sVal === "inherit") return undefined;
    return cleanValue(sVal, cleanValue(pAgents[role] && pAgents[role][field], hardFallback));
  };

  return {
    principalModel: args.principalModel || process.env.AGENT_OS_PRINCIPAL_MODEL || settings?.model || preset?.principalModel,
    principalEffort: args.principalEffort || (settings && settings.effortLevel) || (preset && preset.effortLevel) || "xhigh",
    builderModel: cleanValue(args.builderModel, pick("deep-builder", "model", "gpt-6.2-astra")),
    builderEffort: cleanValue(args.builderEffort, pick("deep-builder", "effortLevel", "xhigh")),
    verifierModel: cleanValue(args.verifierModel, pick("clean-verifier", "model", "gpt-6.2-astra")),
    verifierEffort: cleanValue(args.verifierEffort, pick("clean-verifier", "effortLevel", "xhigh")),
    scoutModel: cleanValue(args.scoutModel, pick("source-scout", "model", "gpt-6.2-sol")),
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
        principalEffort: { type: "string" },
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
    const workDir = path.resolve(String(ctx.args.workDir || ".").trim());
    if (!goal) {
      return { status: "error", reason: "Missing required args.goal" };
    }

    // Journal resolved routing once so workflow resumes never change agent options mid-run.
    const routing = await ctx.step("resolve-routing-v3", () => resolveRoutingFromDisk(ctx.args));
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
        `Summarize the outcome, non-goals and grounded locators. List exact required command strings in acceptance_checks. ` +
        `List promised output files as workDir-relative paths in required_files; use [] for non-file results.\n\n` +
        `Recon findings:\n${recon}`,
      agentOpts("frame:brief", undefined, routing.principalModel, routing.principalEffort, { contextTier, schema: BRIEF_SCHEMA })
    );
    if (!brief?.summary?.trim() || !brief.acceptance_checks?.length || !brief.acceptance_checks.every(c => c.trim())
        || !Array.isArray(brief.required_files)) {
      return { status: "ESCALATE", phase: "Frame", reason: "Principal failed to produce a brief." };
    }

    const plan = { mission_id: ctx.runId, outcome: goal, work_dir: workDir, summary: brief.summary,
      acceptance_checks: brief.acceptance_checks, required_files: brief.required_files, review_required: true };
    if (ctx.args.requirePlanApproval) {
      ctx.log(`Review this plan before resuming: ${JSON.stringify(plan)}`);
      await ctx.pause(`approve-brief-${digest(JSON.stringify(plan))}`);
    }

    let receipt = null;
    let verdict = null;
    let evidence = null;
    let checkDelivery = null;
    let priorPassDefects = [];
    let roundsCompleted = 0;

    for (let round = 1; round <= maxRounds; round++) {
      roundsCompleted = round;
      ctx.phase("Build");
      const defectList = formatDefects(priorPassDefects);
      const priorDefectsPrompt = defectList
        ? `\nClose these verified defects from Pass 1:\n${defectList}\n`
        : "";
      const identity = { mission_id: ctx.runId, round };
      const briefBytes = JSON.stringify({ ...plan, round, summary: plan.summary + priorDefectsPrompt });
      const briefHash = digest(briefBytes);

      receipt = await ctx.agent(
        `Execute this Build Brief inside ${workDir}. Keep scope surgical and run real verification commands.\n` +
          `Brief ${briefHash}:\n${briefBytes}\n\n` +
          `Include every required relative path in deliverables and its final SHA-256 in file_hashes (empty for non-file work). ` +
          `Return each required command verbatim with its actual exit code, a reproducible state_fingerprint ` +
          `(revision or content digest of the result), verified facts and blockers. Never claim unexecuted checks.`,
        agentOpts(`build:r${round}`, "deep-builder", routing.builderModel, routing.builderEffort, { contextTier, schema: RECEIPT_SCHEMA })
      );
      if (receipt?.status !== "completed" || !receipt.state_fingerprint?.trim()) {
        return { status: "ESCALATE", phase: "Build", round, reason: receipt?.summary || "Missing completed receipt or revision." };
      }

      const receiptBytes = JSON.stringify({ ...receipt, ...identity, brief_sha256: briefHash });
      const receiptHash = digest(receiptBytes);
      ctx.phase("Verify");
      // Author-blind verification: never reveal which model or agent authored the artifacts.
      const verifyPrompt =
        round === 1
          ? `Pass 1 (Full Audit). Independently inspect the raw files, git diff, test outputs, or rendered artifacts in ${workDir}.\n` +
            `Original Goal: ${goal}\n` +
            `Acceptance Brief:\n${JSON.stringify(brief)}\n\n` +
            `Surface all material High/Medium defects in one complete pass. Return JSON with status (PASS | REVISE | ESCALATE), concise summary, and defects as an array of { severity (high|medium|low), location, issue, fix } objects (empty array [] if PASS).`
          : `Pass 2 (Targeted Closure). Independently inspect the current raw artifacts and tests in ${workDir}.\n` +
            `Original Goal: ${goal}\nAcceptance checks: ${JSON.stringify(brief.acceptance_checks)}\n` +
            `Prior Pass-1 Defects to verify closed:\n${JSON.stringify(priorPassDefects, null, 2)}\n\n` +
            `Verify each Pass-1 defect is resolved and no new High regression was introduced. Do not introduce new minor nitpicks. Return JSON with status (PASS | REVISE | ESCALATE), concise summary, and any still-open defects.`;

      verdict = await ctx.agent(
        verifyPrompt + `\nCheck the user-visible result, including ${JSON.stringify(plan.required_files)}. ` +
          `Review snapshot ${receiptHash}. List actual checks_run. Independently determine state_fingerprint: ` +
          `compare the current revision or content digest with ${JSON.stringify(receipt.state_fingerprint)}. Report the observed value.`,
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
      if (verdict.status === "PASS") {
        const verdictBytes = JSON.stringify({ ...verdict, ...identity, receipt_sha256: receiptHash });
        // The records are replayable; the files on disk are not.
        checkDelivery = () => assessRun(briefBytes, receiptBytes, verdictBytes, workDir);
        evidence = checkDelivery();
        if (!evidence.accepted) {
          return { status: "ESCALATE", phase: "Verify", round, evidence };
        }
      }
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
        `Goal: ${goal}\nStatus: ${finalStatus}\nPasses: ${roundsCompleted}\nVerdict: ${JSON.stringify(verdict)}\nReceipt:\n${JSON.stringify(receipt)}`,
      agentOpts("present:final", "editorial-designer", undefined, undefined, { contextTier })
    );

    if (!finalReport?.trim()) {
      return { status: "ESCALATE", phase: "Present", reason: "No final report was delivered.", evidence };
    }
    if (checkDelivery && plan.required_files.length) {
      evidence = checkDelivery();
      if (!evidence.accepted) return { status: "ESCALATE", phase: "Present", evidence };
    }
    return {
      status: finalStatus,
      unresolvedAfterMaxRounds,
      rounds: roundsCompleted,
      routing,
      verdict,
      evidence,
      report: finalReport,
    };
  },
});

await joinSession({ workflows: [dualPlaneMission] });

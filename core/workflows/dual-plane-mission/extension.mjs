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

function formatDefects(defects) {
  if (!Array.isArray(defects) || defects.length === 0) return "";
  return defects
    .map((d) => `- [${d.severity}] ${d.location}: ${d.issue} (fix: ${d.fix})`)
    .join("\n");
}

function agentOpts(label, agent, model, reasoningEffort, extra = {}) {
  const opts = { label, ...extra };
  if (agent) opts.agent = agent;
  if (model) opts.model = model;
  if (reasoningEffort) opts.reasoningEffort = reasoningEffort;
  return opts;
}

const dualPlaneMission = defineWorkflow({
  meta: {
    name: "dual-plane-mission",
    description:
      "5-stage Dual-Plane Agent OS mission: Scout -> Frame (Principal) -> Build (Deep Specialist) -> Verify (Clean-Context Critic) -> Present (Editorial Designer). " +
      "args: { goal: string, workDir: string, requirePlanApproval?: boolean, maxRounds?: integer, principalModel?: string, builderModel?: string, verifierModel?: string, scoutModel?: string, builderEffort?: string }",
    phases: [
      { title: "Scout", detail: "Read-only source, repo, and tool recon" },
      { title: "Frame", detail: "Principal builds grounded brief & checks" },
      { title: "Build", detail: "Specialist executes technical brief" },
      { title: "Verify", detail: "Clean-context critic inspects raw artifacts" },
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
      },
    },
  },
  run: async (ctx) => {
    const goal = String(ctx.args.goal || "").trim();
    const workDir = String(ctx.args.workDir || ".").trim();
    if (!goal) {
      return { status: "error", reason: "Missing required args.goal" };
    }

    const maxRounds = Math.min(Math.max(Number(ctx.args.maxRounds || 2), 1), 3);
    const principalModel = ctx.args.principalModel || "gemini-4-neon";
    const builderModel = ctx.args.builderModel || "gpt-6.2-astra";
    const verifierModel = ctx.args.verifierModel || "gpt-6.2-astra";
    const scoutModel = ctx.args.scoutModel || "gpt-6.2-sol";
    const builderEffort = ctx.args.builderEffort || "xhigh";
    const contextTier = ctx.args.contextTier || "long_context";

    ctx.phase("Scout");
    const recon = await ctx.agent(
      `Perform read-only recon for this goal in ${workDir}.\n` +
        `Goal: ${goal}\n` +
        `Discover owning files, configs, dependencies, existing tests/validators, and any missing tools or sources. Return cited facts only.`,
      agentOpts("scout:recon", "source-scout", scoutModel, "high", { contextTier })
    );
    if (!recon) {
      return { status: "escalate", phase: "Scout", reason: "Scout returned no recon output." };
    }

    ctx.phase("Frame");
    const brief = await ctx.agent(
      `Turn the recon findings into a tight, unambiguous Build Brief for a deep technical specialist.\n` +
        `Goal: ${goal}\nWorking directory: ${workDir}\n\n` +
        `Include: (1) Exact outcome, (2) Non-goals, (3) Grounded file/source locators, (4) Deterministic pass/fail verification commands.\n\n` +
        `Recon findings:\n${recon}`,
      agentOpts("frame:brief", undefined, principalModel, "xhigh", { contextTier })
    );
    if (!brief) {
      return { status: "escalate", phase: "Frame", reason: "Principal failed to produce a brief." };
    }

    if (ctx.args.requirePlanApproval) {
      ctx.log("Pausing for human plan approval (resume runId to proceed).");
      await ctx.pause("approve-brief");
    }

    let receipt = null;
    let verdict = null;
    let roundsCompleted = 0;

    for (let round = 1; round <= maxRounds; round++) {
      roundsCompleted = round;
      ctx.phase("Build");
      const defectList = verdict ? formatDefects(verdict.defects) : "";
      const priorDefects = defectList
        ? `\nFix these verified defects from round ${round - 1}:\n${defectList}\n`
        : "";

      receipt = await ctx.agent(
        `Execute this Build Brief inside ${workDir}. Keep scope surgical and run real verification commands.${priorDefects}\n` +
          `Brief:\n${brief}\n\n` +
          `Return an Evidence Receipt listing exact deliverables, commands run with raw exit codes, verified facts with file:line locators, and any blockers.`,
        agentOpts(`build:r${round}`, "deep-builder", builderModel, builderEffort, { contextTier })
      );
      if (!receipt) {
        return { status: "escalate", phase: "Build", round, reason: "Builder returned no receipt." };
      }

      ctx.phase("Verify");
      verdict = await ctx.agent(
        `You have zero shared history with the builder. Independently inspect the raw files, git diff, test outputs, or rendered artifacts in ${workDir}.\n` +
          `Original Goal: ${goal}\n` +
          `Builder Receipt (treat claims as hypotheses until verified):\n${receipt}\n\n` +
          `Return JSON with status (PASS | REVISE | ESCALATE), concise summary, and defects as an array of { severity (high|medium|low), location, issue, fix } objects (empty array [] if PASS).`,
        agentOpts(`verify:r${round}`, "clean-verifier", verifierModel, "xhigh", {
          contextTier,
          schema: VERDICT_SCHEMA,
        })
      );

      if (!verdict) {
        ctx.log(`Verifier returned null on round ${round}; escalating.`);
        verdict = { status: "ESCALATE", summary: "Verifier returned no structured verdict.", defects: [] };
        break;
      }
      ctx.log(`Round ${round} verdict: ${verdict.status} — ${verdict.summary}`);
      if (verdict.status !== "REVISE") {
        break;
      }
    }

    ctx.phase("Present");
    const finalReport = await ctx.agent(
      `Deliver a concise, plain-language final readout for the human owner.\n` +
        `Lead with the outcome, verified deliverables, verification evidence, and any open decisions.\n\n` +
        `Goal: ${goal}\nRounds: ${roundsCompleted}\nVerdict: ${JSON.stringify(verdict)}\nReceipt:\n${receipt}`,
      agentOpts("present:final", "editorial-designer", principalModel, "xhigh", { contextTier })
    );

    return {
      status: verdict?.status || "ESCALATE",
      rounds: roundsCompleted,
      verdict,
      report: finalReport || receipt,
    };
  },
});

await joinSession({ workflows: [dualPlaneMission] });

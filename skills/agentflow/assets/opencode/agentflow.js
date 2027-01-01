// agentflow guard rails for opencode. Only touches af-* agents.
// A small window is lost to one careless read, and a model cannot see its own
// step count, so neither is left to the prompt.
const MAX_READ_LINES = Number(process.env.AGENTFLOW_READ_LINES || 200)
const MAX_OUTPUT_CHARS = Number(process.env.AGENTFLOW_OUTPUT_CHARS || 10000)
// The step limit is enforced here and not with opencode's own "steps" setting. That one only asks
// the model to stop (tools stay usable), through an assistant message that llama-server can take
// for the start of the model's own reply.
const STEPS = { "af-engineer": {{ENGINEER_STEPS}}, "af-grunt": {{GRUNT_STEPS}} }
const GRACE = 3
const AF = {{AF_JSON}}
const CHANGES_FILES = /^(sed -i|rm|mv|cp|tee|git (commit|checkout|reset|restore|stash|push))\b/
const HANDOVER_STEPS = 2
const HANDOVER_FILL = 0.7

// Tool definitions are the largest part of every prompt here: bash and task alone cost about
// 2,200 tokens per launch, and 700 when shortened. The local profile shortens them. opencode applies this to every agent in
// the project, not only af-*.
const TRIM = {{TRIM}}
const SHORT = {
  bash: "Run a shell command in the project folder. Heredocs work. Use the read, grep and glob tools, where you have them, for looking at files. Commit or push only when told to.",
  task: "Start a subagent and wait for its report. Put everything it needs in prompt, because it sees nothing else. Leave task_id unset for a fresh agent.",
}

export const Agentflow = async ({ client }) => {
  const sessions = new Map() // sessionID -> { agent, step, tokens, limit }
  const mine = (id) => {
    const s = sessions.get(id)
    return s && s.agent.startsWith("af-") ? s : undefined
  }

  return {
    config: async (cfg) => {
      // secretary -> engineer -> grunt needs two levels. opencode allows one by default.
      cfg.subagent_depth = Math.max(cfg.subagent_depth ?? 1, 2)
    },

    "chat.message": async (input) => {
      if (input.agent) sessions.set(input.sessionID, { agent: input.agent, step: 0, tokens: 0, limit: 0 })
    },

    "chat.params": async (input) => {
      const s = mine(input.sessionID)
      if (!s || input.agent !== s.agent) return
      s.step++
      // Ends the session. The ledger treats it as an engineer that died and sends a new one.
      if (s.step > STEPS[s.agent] + GRACE) await client.session.abort({ path: { id: input.sessionID } })
      s.limit = (input.model.limit?.context ?? 0) - (input.model.limit?.output ?? 0)
    },

    event: async ({ event }) => {
      if (event.type !== "message.updated") return
      const info = event.properties?.info
      const s = info?.role === "assistant" && mine(info.sessionID)
      if (!s || !info.tokens) return
      const t = info.tokens
      const used = t.input + t.output + (t.reasoning ?? 0) + (t.cache?.read ?? 0) + (t.cache?.write ?? 0)
      if (used) s.tokens = used
    },

    // A grunt gets its order and nothing else, so drop AGENTS.md / CLAUDE.md.
    "experimental.chat.system.transform": async (input, output) => {
      if (mine(input.sessionID)?.agent !== "af-grunt") return
      output.system.forEach((text, i) => {
        output.system[i] = text.split("\nInstructions from: ")[0]
      })
    },

    "tool.definition": async (input, output) => {
      if (TRIM && SHORT[input.toolID]) output.description = SHORT[input.toolID]
    },

    "tool.execute.before": async (input, output) => {
      const s = mine(input.sessionID)
      if (!s) return
      const saving = input.tool === "bash" && String(output.args.command).includes("af.py")
      if (s.step > STEPS[s.agent] && !saving)
        throw new Error("Out of steps, tools are off. Reply now with your final report as plain text.")
      // opencode's own refusal dumps the rule list, which costs tokens and teaches nothing. A small
      // model repeats the call. Say what to do instead. The permission rules stay as a backstop.
      const command = String(output.args.command ?? "").trim()
      if (input.tool === "bash" && s.agent === "af-secretary" && !command.startsWith(AF))
        throw new Error(
          `The secretary never looks at the project, an engineer will. Your only commands start with: ${AF}\n` +
            `New request from the user? Save it: ${AF} add <<'EOF'\n(their exact words)\nEOF\nAlready saved? Run: ${AF} next`,
        )
      if (input.tool === "bash" && s.agent !== "af-secretary" && (command.startsWith(AF + " run") || command.startsWith(AF + " next")))
        throw new Error("Only the secretary uses run and next. To get a change made, start an af-grunt subagent with an order.")
      if (input.tool === "bash" && s.agent === "af-engineer" && CHANGES_FILES.test(command))
        throw new Error("Engineers do not change files or git state. Put the exact change in an order for an af-grunt.")
      if (input.tool !== "read") return
      output.args.limit = Math.min(output.args.limit || MAX_READ_LINES, MAX_READ_LINES)
    },

    "tool.execute.after": async (input, output) => {
      const s = mine(input.sessionID)
      if (!s || typeof output?.output !== "string") return
      if (output.output.length > MAX_OUTPUT_CHARS) {
        const half = MAX_OUTPUT_CHARS / 2
        output.output = output.output.slice(0, half) + "\n[... cut, narrow your search ...]\n" + output.output.slice(-half)
      }
      const max = STEPS[s.agent]
      if (!max) return
      const left = max - s.step
      if (s.agent === "af-grunt") {
        if (left <= 1) output.output += "\n[last step: send your report now]"
        return
      }
      const full = s.limit ? s.tokens / s.limit : 0
      output.output += `\n[step ${s.step} of ${max}, window ${Math.round(full * 100)}% full]`
      if (left <= HANDOVER_STEPS || full >= HANDOVER_FILL)
        output.output += " You are almost out. Run done if finished, otherwise save your handover NOW."
    },
  }
}

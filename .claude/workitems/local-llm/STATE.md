---
workitem: local-llm
title: local-llm skill: set up and manage a local LLM backend
status: in-progress
created: 2027-01-01
updated: 2027-01-01
approved: 2027-01-01 "Looks good to me"
agentcontext: no
---

# State: local-llm skill: set up and manage a local LLM backend

## Next action

User checks the approval form in interactive OpenCode; tune the abliterated model if wanted; then Verification 4 (a UI change shows in drift) and `status done`.

## Questions

<!-- One block per question, in this shape. Status is open (needs asking), proposed
(asked, with a suggestion, awaiting the user), confirmed (the user answered: quote them)
or withdrawn (no longer matters: say why). Silence is not confirmation.

### Q1: Which clients should be limited?
- Status: proposed
- Why it matters: per-key limits need a schema change; per-IP limits do not.
- Suggestion: per API key, because shared office IPs would otherwise be punished.
- User said:
- Decision:
-->

### Q1: Backend
- Status: confirmed
- Why it matters: it changes the plan.
- Suggestion: as in the draft the user commented on.
- User said: "(1) Yes, but please include the UI as mentioned above. ... we want to be ABLE to use the skill to manage things but not be forced to ONLY use it to do so (though ideally it should detect drift when invoked more than once)."
- Decision: LM Studio with UI; llama.cpp only if needed; drift detection.

### Q2: Ollama
- Status: confirmed
- Why it matters: it changes the plan.
- Suggestion: as in the draft the user commented on.
- User said: "(2) Yes."
- Decision: Left installed and unmanaged; covered by tidy.

### Q3: Agent
- Status: confirmed
- Why it matters: it changes the plan.
- Suggestion: as in the draft the user commented on.
- User said: "(3) OpenCode seems reasonable. Worth offering options and advice if not a clear winner."
- Decision: OpenCode by default, with options.

### Q4: Web search
- Status: confirmed
- Why it matters: it changes the plan.
- Suggestion: as in the draft the user commented on.
- User said: "(4) DDG should be fine. Offer SearXNG + docker installation as an option, but don't go for it by default."
- Decision: DuckDuckGo; SearXNG optional.

### Q5: Claude callout confirmation
- Status: confirmed
- Why it matters: it changes the plan.
- Suggestion: as in the draft the user commented on.
- User said: "(5) Every time is probably overkill, but at least once per session, and maybe every 10 callouts or if "minutes in claude per hour" goes above about 20%, reconfirm."
- Decision: The gate in contracts.md.

### Q6: Platforms
- Status: confirmed
- Why it matters: it changes the plan.
- Suggestion: as in the draft the user commented on.
- User said: "(6) Yes"
- Decision: Windows, macOS and Linux; Windows tested.

### Q7: Deletion
- Status: confirmed
- Why it matters: it changes the plan.
- Suggestion: as in the draft the user commented on.
- User said: "(7) Yes. Also if possible, identify who might be USING the gguf if anyone, especially for stuff that's found scattered around the place."
- Decision: Permanent after preview, showing used_by.

### Q8: Prompt injection
- Status: confirmed
- Why it matters: it changes the plan.
- Suggestion: as in the draft the user commented on.
- User said: "MITIGATE with a content embedding for retrieved context + a per-content START end END UUID marker to ensure content is complete and whole and implausible to forge the end of. Include this in system prompt for the installed setup if possible."
- Decision: UUID envelope plus instructions file.

### Q9: Speed and expert loading
- Status: confirmed
- Why it matters: it changes the plan.
- Suggestion: as in the draft the user commented on.
- User said: "Check rather than assume. Also check the web for approaches and flags that might be able to make "the relevant experts only" load into fast RAM"
- Decision: tune measures, including llama.cpp's expert cache.

### Q10: Advice freshness
- Status: confirmed
- Why it matters: it changes the plan.
- Suggestion: as in the draft the user commented on.
- User said: "Advice should be rechecked each time, ideally in a sandbox"
- Decision: Tool-restricted claude -p on every run.

## Progress

- [x] 1. Skeleton and detect: verified on this machine.
- [x] 2. tidy: verified on this machine (scan only; nothing deleted).
- [x] 3. Install and server lifecycle: installed, and start/stop verified with a small embedding model.
- [x] 4. Models and tune: real run chose llama.cpp, 64k, 38 tok/s.
- [x] 5. MCP tools, envelope and gate: tested; one real `web_search` returned enveloped results.
- [ ] 6. Agent and drift: search, edit, gate fallback, drift and stop verified. Left: whether the interactive OpenCode window shows the approval form (needs the user).
- [x] 7. Advice: tests and one real run passed.
- [x] 8. SKILL.md and README: `validate` ok.

<!-- During implementation: one line per plan step, ticked as its Verify passes. -->

## Log

- Deviation: `server stop` force-closes LM Studio if it does not close (it only goes to the tray); the `--force` flag is gone.
- Deviation: `models get` downloads from Hugging Face itself (checksummed, into LM Studio's folder) because `lms get` is interactive.
- Deviation: `approve-claude` also requires an interactive terminal.
- Deviation: extra module `llm/net.py`; extra test overrides `LOCAL_LLM_NO_SYSTEM_PROBE`, `_RAM_BYTES`, `_PROCESSES`, `_LISTENING`, `_ELICIT_WAIT`, `_HF_URL`, `_GITHUB_URL`, `_NPM`, `_WINGET`.
- Deviation: changed `tests/test_installer.py`, which assumed the repository had exactly two skills.
- Fixed while building: `tidy` skipped folders named `library`, which showed live Ollama models as orphans.

- 2027-01-01: Created.
- 2027-01-01: Plan approved by the user: "Looks good to me"
- 2027-01-01: ready -> in-progress
- Fixed while testing on this machine: `tidy` counted the process that launched it as a user of any model it named.
- Measured via Ollama: `gpt-oss:20b` 35 tok/s at 32k, 33 tok/s at 64k, tool call ok. Ollama's default is 4096 and silently truncates long prompts. `deepseek-r1:8b` made no tool call in 3 tries; the user's rule had it deleted.
- On the user's yes, set the user variable OLLAMA_CONTEXT_LENGTH=32768 and restarted Ollama; `ollama ps` shows 32768 for gpt-oss:20b.
- `server stop` also stops the OpenCode background service. After stop: no related process, 0 MiB of VRAM in use.
- Abliterated model downloaded and checksummed, not tuned: Claude Code killed the run for low system memory. Do not run it as a background task; close other applications first.
- All three skills installed to `~/.claude/skills`. OpenCode reads them from there; `agent configure` now hides claude.ai-synced skills and denies the local model `localllm advice` and `tune`. Checked: the local model listed, loaded and ran `workitem`.
- With the llama.cpp backend, Verification 4 (a UI change shows in drift) does not apply as written: the LM Studio UI does not control the running server.
- Added auto mode (user asked): `agent configure --auto`, `assets/guard.js`, on for this machine. Verified on OpenCode 2.7.0 with Qwen3.6: loads, allows reads and edits, model judges the unclear, `rm` asks. Not seen: the prompt as shown in the interactive window.
- SKILL.md setup steps now cover auto mode choice, the end-to-end check and the lessons from this machine; installed.

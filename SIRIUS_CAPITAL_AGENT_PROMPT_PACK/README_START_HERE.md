# SIRIUS CAPITAL — VS Code Coding-Agent Prompt Pack

This pack is designed to prevent context loss while avoiding one oversized implementation prompt.

## Files

- `AGENTS.md` — persistent, concise instructions for the coding agent. Keep this in the repository root.
- `docs/PROJECT_CONTEXT.md` — compact master context of the complete product and architecture.
- `docs/architecture/SIRIUS_CAPITAL_MEGA_ARCHITECTURE_V3_2.docx` — authoritative 19-section architecture document.
- `docs/architecture/SIRIUS_CAPITAL_MEGA_ARCHITECTURE_V3_2.md` — searchable text companion preserving all sections and tables.
- `docs/research/VCP_WORKSHOP_ORIGINAL_46P.pdf` — original user-supplied strategy workshop, preserved for later authorized phases.
- `docs/PHASED_ROLLOUT.md` — all phases and gates, but only Phase 0 is currently authorized.
- `prompts/PHASE_0_BUILD_PROMPT.md` — detailed requirements for the only active phase.
- `prompts/START_PHASE_0.txt` — short launcher message to paste into the VS Code coding agent.
- `starter/PREVIOUS_STAGE0_STARTER_REFERENCE.zip` — earlier Stage 0 scaffold for inspection/reuse; not an instruction to overwrite the current repository.

## How to use in VS Code

1. Open the intended SIRIUS CAPITAL repository in VS Code.
2. Copy `AGENTS.md` into the repository root.
3. Copy the `docs/` folder into the repository root, preserving its structure.
4. Copy `prompts/PHASE_0_BUILD_PROMPT.md` into `prompts/` in the repository.
5. Keep the old Stage 0 project/source available for inspection. Do not overwrite the repo just because the reference ZIP exists.
6. Open your coding agent and send it the entire contents of `prompts/PHASE_0_BUILD_PROMPT.md` as the current task.
7. Paste `prompts/START_PHASE_0.txt` into the agent. It instructs the agent to read the persistent context and execute the detailed Phase 0 prompt only.
8. Review the Phase 0 report and run the live test locally using your own Upstox token in `.env`.
9. Do not send Phase 1 until Phase 0 passes and you explicitly approve it.

## Update prompting after each phase

Do not keep appending every future requirement to the current prompt. At the end of a phase, review the report and approve or request corrections. Then prepare one narrowly scoped prompt for the next phase using `docs/PHASED_ROLLOUT.md` and the corresponding sections of the full V3.2 architecture. The complete architecture stays in the repository, so no future requirement is lost even though the current prompt remains small.

## Current authorization

**Phase 0 only.** One company (Reliance Industries), one Upstox MarketDataAdapter, date window starting 2023-07-21, eight Stage 0 tables, raw immutable data, split/bonus-adjusted output, corporate-action invariants, three readiness writes and a validation report. No FilingAdapter, scanners, pattern detection, fundamental analysis, documents, calls, or frontend.

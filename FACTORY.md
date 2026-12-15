# FACTORY.md — ForgeGate 4-Seat Autonomous Dark Factory

## 1. Factory Overview & Design Philosophy

**ForgeGate** is a reusable, domain-agnostic 4-seat software factory built natively in **Band Desktop (`v0.6.3`)**. Any team can stand up this exact factory on a completely unrelated backend, CLI, or full-stack specification using only `FACTORY.md` and `mandates/*.md`, because **zero problem-specific endpoints, schemas, error codes, or domain terms appear anywhere in the mandates**.

Our design separates specification decomposition, code construction, adversarial test/spec verification, and release hygiene across four distinct Band Desktop seats communicating via literal `@handle` room messages:

| Seat Display Name | Band Handle | Mandate File | Harness & Model | Primary Responsibility |
| :--- | :--- | :--- | :--- | :--- |
| **`Planner`** | `@w48669664/planner` | `mandates/planner.md` | `Codex` (`gpt-6-luna`, `high`) | Sequential stage gating, full-spec decomposition (including unshipped spec clauses), work assignment, and stage freeze coordination. |
| **`Builder`** | `@w48669664/builder` | `mandates/builder.md` | `Codex` (`gpt-6-luna`, `high`) | Scoped implementation inside the active `stage-N/` folder, offline-capable `Dockerfile` + `RUN.md`, and atomic unamended Git commits. |
| **`Checker`** | `@w48669664/checker` | `mandates/checker.md` | `Codex` (`gpt-6-luna`, `high`) | Zero-trust independent verification: runs the test harness sequentially (one run at a time, isolated container mode before sign-off) and audits source code against full spec requirements beyond sample tests. |
| **`Auditor`** | `@w48669664/auditor` | `mandates/auditor.md` | `Codex` (`gpt-6-luna`, `high`) | Cold-start offline container startup audit, nested-`.git` / secret / credential hygiene check, UI quality check when applicable, and final stage sign-off. |

---

## 2. How Another Team Can Stand Up This Factory

1. **Prerequisites**:
   - Band Desktop `0.6.3+` signed in on macOS / Linux / WSL2.
   - `codex` CLI (`0.172.0+`) authenticated (`codex login status`), Python `3.12+`, Git, and a running Docker / OrbStack daemon.
2. **Create the 4 Seats in Band Desktop (`Agents -> New Band Agent`)**:
   - Create `Planner`, `Builder`, `Checker`, and `Auditor`, loading each seat's `mandates/<seat>.md` into its **Instructions**.
   - On **Runtime**, select `Codex` on `This Device`, model `gpt-6-luna`, set **Working directory** to the absolute path of your target result repository, and under **Advanced** set **Approval policy** to `Never ask — run what tool access allows` and **Codex tool access** to `Full access` so the band operates unattended without pausing for human prompts.
3. **Create a Fresh Band Room (`Rooms -> New room`)**:
   - Add all 4 seats (`Planner`, `Builder`, `Checker`, `Auditor`) to one fresh room with empty prior memory.
4. **Dispatch**:
   - Post a single kickoff prompt naming the workspace paths, specification files (`stage-1.md` .. `stage-4.md`), and target stage folders (`stage-1/` .. `stage-4/`). Send **zero** human steering messages after dispatch.

---

## 3. Core Design Choices & Failure Recovery Mechanics

1. **Strict Stage-by-Stage Causal Isolation (Anti-Overshoot & Spec Integrity)**:
   - `Planner` never opens `stage-(N+1).md` until `stage-N/` has passed both `Checker`'s isolated verification and `Auditor`'s hygiene check and its commit is frozen.
   - Once `stage-(N+1).md` is opened, `Builder` copies `stage-N/` forward into `stage-(N+1)/` (explicitly stripping any nested `.git` folder if present) and never modifies `stage-1/..stage-N/` again. This guarantees earlier stage folders never overshoot subsequent stage suites.
2. **Spec-First Adversarial Review (Defeating Sparse Sample Checks)**:
   - Sample tests typically exercise <10% of a specification. `Checker` is mandated not merely to run automated checks, but to compare the committed implementation clause-by-clause against the delegated specification (boundary conditions, concurrency locks, latency budgets, persistence/restart semantics, and error contracts) without editing source files itself.
   - When `Checker` or `Auditor` finds a defect, it posts the concrete failing command, log excerpt, or violated spec clause in the room to `@Builder`. `Builder` fixes the defect, creates a new forward Git commit (never amending or squashing), and re-submits the new revision hash.
3. **Single-Flight Check Execution & Latency Protection**:
   - `Checker` executes at most one container build/test run at a time to prevent CPU/memory contention on local hardware from causing false sub-second latency timeouts.
   - All final stage sign-offs run in isolated container network mode (`--mode isolated`, internal Docker network with zero outbound internet access) so hidden runtime network dependencies are caught and eliminated before a stage is frozen.

---

## 4. Hardware, Runtime Environment & Cost Ledger

- **Host Hardware**: Apple MacBook Pro (`Apple M4`, `arm64`, `24 GB` unified memory), macOS, OrbStack Docker Engine (`29.8.2`, native `linux/arm64` cached `python:3.12-slim` and `df-harness-runner:latest`).
- **Harness & Model**: Band Desktop `v0.6.3` driving `codex-cli 0.172.0` (`gpt-6-luna`).
- **Out-of-Pocket API Spend**: **`$0.00` marginal API billing** (executed under existing flat-rate ChatGPT login session with zero pay-per-token API key usage; equivalent reference token accounting is recorded automatically in `usage.json` via `python -m harness usage`).

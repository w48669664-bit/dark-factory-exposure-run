# FACTORY.md — ForgeGate 4-Seat Autonomous Dark Factory

## 1. Factory Overview & Design Philosophy

**ForgeGate** is a reusable, domain-agnostic 4-seat software factory built natively in **Band Desktop (`v0.6.3`)**. Any team can stand up this exact factory on a completely unrelated backend, CLI, or full-stack specification using only `FACTORY.md` and `mandates/*.md`, because **zero problem-specific endpoints, schemas, error codes, or domain terms appear anywhere in the mandates** (`harness` official mandate check: `0` problems).

Our design separates specification decomposition, code construction, adversarial test/spec verification, and release hygiene across four distinct Band Desktop seats communicating via literal `@handle` room messages:

| Seat Display Name | Band Handle | Mandate File | Harness & Model | Primary Responsibility |
| :--- | :--- | :--- | :--- | :--- |
| **`Planner`** | `@w48669664/planner` | `mandates/planner.md` | `Codex` (`gpt-6.3-astra`, `medium`/`high`) | Sequential stage gating, full-spec decomposition (including unshipped spec clauses), work assignment, and stage freeze coordination. |
| **`Builder`** | `@w48669664/builder` | `mandates/builder.md` | `Codex` (`gpt-6.3-astra`, `medium`/`high`) | Scoped implementation inside the active `stage-N/` folder, offline-capable `Dockerfile` + `RUN.md`, and atomic unamended Git commits. |
| **`Checker`** | `@w48669664/checker` | `mandates/checker.md` | `Codex` (`gpt-6.3-astra`, `medium`/`high`) | Zero-trust independent verification: runs the test harness sequentially (one run at a time, isolated container mode before sign-off) and builds independent adversarial spec, migration, replay, and latency checks beyond sample tests. |
| **`Auditor`** | `@w48669664/auditor` | `mandates/auditor.md` | `Codex` (`gpt-6.3-astra`, `medium`/`high`) | Cold-start offline container startup audit (`RUN.md` verbatim), outbound-network block check, nested-`.git` / secret / credential hygiene check, browser UI verification, and final stage sign-off. |

> **Model transition note**: The four Band Desktop Codex sessions initially opened on `gpt-6-luna` on `2026-12-16` and ran `gpt-6.3-astra` (`medium`/`high` effort) through completion on `2026-12-20`. Because `python -m harness usage` reports each session's final active model, all four mandate headers declare `Model: gpt-6.3-astra` (`usage.review` flags: none).

---

## 2. How Another Team Can Stand Up This Factory

1. **Prerequisites**:
   - Band Desktop `0.6.3+` signed in on macOS / Linux / WSL2.
   - `codex` CLI (`0.172.0+`) authenticated (`codex login status`), Python `3.12+`, Git, and a running Docker / OrbStack daemon.
2. **Create the 4 Seats in Band Desktop (`Agents -> New Band Agent`)**:
   - Create `Planner`, `Builder`, `Checker`, and `Auditor`, loading each seat's `mandates/<seat>.md` into its **Instructions**.
   - On **Runtime**, select `Codex` on `This Device`, set **Working directory** to the absolute path of your target result repository, and under **Advanced** set **Approval policy** to `Never ask — run what tool access allows` and **Codex tool access** to `Full access` so the band operates unattended without pausing for human prompts.
3. **Create a Fresh Band Room (`Rooms -> New room`)**:
   - Add all 4 seats (`Planner`, `Builder`, `Checker`, `Auditor`) to one fresh room with empty prior memory.
4. **Dispatch**:
   - Post a single neutral kickoff prompt per stage (or naming `stage-1.md` .. `stage-4.md` up front) specifying workspace paths, frozen prior commits, and target `stage-N/` directory. Send **zero** human steering, hints, approvals, or reruns after dispatch.

---

## 3. Core Design Choices & Real Defects Caught / Recovered

1. **Strict Stage-by-Stage Causal Isolation (Anti-Overshoot & Spec Integrity)**:
   - `Planner` never opens `stage-(N+1).md` until `stage-N/` has passed both `Checker`'s isolated verification and `Auditor`'s hygiene check and its commit is frozen.
   - `Builder` copies `stage-N/` forward into `stage-(N+1)/` (explicitly checking for zero nested `.git` directories) and never touches earlier frozen stage folders. Every folder below `stage-4/` cleanly failed its next-stage overshoot probe (`0/12`, `0/6`, `0/6`).
2. **Spec-First Adversarial Review (Defeating `<10%` Sample Check Coverage)**:
   - Sample suites expose only `3%–9%` of the graded checks. `Checker` writes standalone checks outside the repository for migrations, replay idempotency, graph cycles, historical reads, and `180k`-scale `1s` latency budgets — never editing source files under `stage-N/`.
   - Verified autonomous catch-and-fix loops preserved unamended in Git history:
     - **Stage 1 (`fe83545 -> f7b5a01 -> 78d32f7 -> 7916ab4 -> 12df89d -> 5675bb7`)**: `Checker` caught 5 rounds of unshipped edge cases (impossible imported plans, plans required to close an exposure, same-day plans and zero-severity fixes, imported plans validated against scan evidence). All fixed forward by `Builder` until `8/8` isolated passed.
     - **Stage 2 (`6326679 -> d1379cd -> 505dfff`)**: Even after shipped checks passed, `Checker` caught `180k`-exposure latency failures (`1s` budget). `Builder` reused fix searches, cached fleet totals between writes (`d1379cd`), and switched paginated exposure reads to seek queries (`505dfff`) — verified at `25 ms` planning and `22 ms` summaries before `Auditor` approved offline build, `SIGKILL` persistence, and Chromium UI.
     - **Stage 3 (`7401b07 -> 6648e98 -> 62cc504`)**: Official isolated suite passed `8/8`, `12/12`, `6/6` on `7401b07`, yet `Checker`'s independent cycle/chain stress scripts exposed coordinated planning blowup. `Builder` added equivalence pruning (`6648e98`) and simultaneous version-constraint propagation with bounded minimum-upgrade search (`62cc504`), bringing tested cycle cases down to `3.7 ms` and `18.6 ms`, plus two migrations and `19` exact replays.
     - **Stage 4 (`3c7e9c5`)**: Delivered in one clean commit (`6` files, `+1,925` lines) matching `860` independent ordered read-day/knowledge-day replay combinations; independently approved by `Checker` (`32/32` isolated checks, `3` migrations, `29` replays) and `Auditor` (verbatim `RUN.md` offline build, `/health 200`, outbound block check, dashboard states, restart persistence, clean worktree).
3. **Single-Flight Check Execution & Hygiene Protection**:
   - `Checker` executes one Docker build/test run at a time (`DOCKER_BUILDKIT=0 --mode isolated`) with zero concurrent heavy CPU tasks so timing checks reflect real service performance.
   - `Auditor` runs `RUN.md` commands verbatim in clean `--network=none` containers, verifies outbound TCP blocking, cleans up temporary containers/volumes/images, and confirms zero nested `.git` directories or secrets.

---

## 4. Verified Stage Matrix (`final-all-isolated-20261220`, `--mode isolated`)

| Stage Folder | Frozen Commit SHA | Tree Hash | Cumulative Suites Passed | Overshoot Probe | Status |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `stage-1/` | `5675bb7e2b22567c26336b897fae592fbe8530b9` | `f9668416...` | `1: 8/8` | `2: fail (0/12)` | Claimed `stage 1` (`100%`) |
| `stage-2/` | `505dfff04196246f457bb29caac739dd6db2a53a` | `857ad468...` | `1: 8/8`, `2: 12/12` | `3: fail (0/6)` | Claimed `stage 2` (`100%`) |
| `stage-3/` | `62cc5040ba9de78948835bcea0762553616065b7` | `0b12aa1a...` | `1: 8/8`, `2: 12/12`, `3: 6/6` | `4: fail (0/6)` | Claimed `stage 3` (`100%`) |
| `stage-4/` | `3c7e9c51e48f2a4ed7809a891da4e257e746c0c8` | `616812a9...` | `1: 8/8`, `2: 12/12`, `3: 6/6`, `4: 6/6` | None (final) | Claimed `stage 4` (`100%`) |

- **Git integrity**: `14` forward commits (`bcbd555` -> `3c7e9c5`), `0` amends/squashes on `stage-1..4/`, `0` nested `.git` directories, `0` secret scan findings.
- **Standalone offline smoke**: `stage-4` `DOCKER_BUILDKIT=0 docker build --network=none` + `GET /health` -> `{"status":"ok"}`.

---

## 5. Hardware, Measured Runtime & Cost Ledger

- **Host Hardware**: Apple MacBook Pro (`Apple M4`, `arm64`, `24 GB` unified memory), macOS, OrbStack Docker Engine (`29.8.2`, cached `python:3.12-slim` and `df-harness-runner:latest`).
- **Harness & Runtime**: Band Desktop `v0.6.3` driving `codex-cli 0.172.0` (`4` seats, room `7f0a9cf8-aec4-4589-9f61-3438ffc63438`).
- **Stage Delivery Wall-Clock Windows (`CST / UTC+8`)**:
  - `Stage 1` (`fe83545` -> `5675bb7`, `2026-12-16`): `13:38` -> `18:00` (with 5 forward review/fix commits).
  - `Stage 2` (`6326679` -> `505dfff`, `2026-12-20`): `09:38` -> `09:53` (~`15 min` incl. `180k` latency fix + `Auditor` UI/SIGKILL sign-off).
  - `Stage 3` (`7401b07` -> `62cc504`, `2026-12-20`): `09:54` -> `10:14` (~`20 min` incl. 2 rounds of cycle-planning pruning + `Auditor` sign-off).
  - `Stage 4` (`3c7e9c5`, `2026-12-20`): `10:16` -> `10:29` (~`13 min` incl. `860`-combo replay check + `Auditor` offline/UI audit).
- **Token Usage (`usage.json` — `python -m harness usage`, `4` sessions, `2026-12-16T05:23:22Z` to `2026-12-20T02:28:56Z`)**:
  - **Model**: `gpt-6.3-astra`
  - **Uncached input tokens**: `4,093,910`
  - **Cached input read tokens**: `196,780,944`
  - **Cache write tokens**: `0`
  - **Output tokens**: `496,182`
  - **Marginal API spend**: **`$0.00`** (executed under an existing flat-rate ChatGPT login session with zero pay-per-token API keys; `gpt-6.3-astra` is marked `unpriced` in `harness/usage.py`'s price table, so we do not fabricate a reference dollar figure).

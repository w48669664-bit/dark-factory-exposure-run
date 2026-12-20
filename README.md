# ForgeGate — Autonomous 4-Seat Dark Factory Submission (`Exposure` Track)

- **Team / Operator**: Peilin Xie (`@w48669664` / `Sheffett`)
- **Track**: `exposure` (Starfield Labs × BAND Dark Factory Buildathon 2026)
- **Band Room**: `7f0a9cf8-aec4-4589-9f61-3438ffc63438` (`4` autonomous seats: `Planner`, `Builder`, `Checker`, `Auditor`)
- **Harness & Model**: `Codex` (`gpt-6.3-astra`, initially opened on `gpt-6-luna` on `2026-12-16`), `usage.review` flags: none, **`$0.00` marginal API spend**
- **Verified Result (`--mode isolated`)**: **`4/4` stages claimed (`100%` of shipped checks, zero overshoot)**

| Stage | Frozen Commit | Cumulative Isolated Checks | Overshoot Probe |
| :--- | :--- | :---: | :---: |
| `stage-1/` | `5675bb7e2b22567c26336b897fae592fbe8530b9` | `1: 8/8` | `2: fail (0/12)` |
| `stage-2/` | `505dfff04196246f457bb29caac739dd6db2a53a` | `1: 8/8`, `2: 12/12` | `3: fail (0/6)` |
| `stage-3/` | `62cc5040ba9de78948835bcea0762553616065b7` | `1: 8/8`, `2: 12/12`, `3: 6/6` | `4: fail (0/6)` |
| `stage-4/` | `3c7e9c51e48f2a4ed7809a891da4e257e746c0c8` | `1: 8/8`, `2: 12/12`, `3: 6/6`, `4: 6/6` | None (final) |

## Repository Layout

```text
.
├── README.md          # Team, track, verified results, and reproduction guide
├── FACTORY.md         # Complete factory architecture, stand-up guide, real defects caught, and token/time ledger
├── LICENSE            # MIT License
├── mandates/          # Generic mandates for all 4 Band Desktop seats (0 track vocabulary, 0 findings)
│   ├── planner.md     # Lead coordinator & stage specification architect (Planner)
│   ├── builder.md     # Stage implementation & offline container engineer (Builder)
│   ├── checker.md     # Independent harness & adversarial spec verifier (Checker)
│   └── auditor.md     # Release hygiene, offline startup & UI/security auditor (Auditor)
├── room.json          # Unchanged full-session Band room export (add via Band Download -> Download full session before push)
├── usage.json         # Token usage summary exported via `python -m harness usage` (4 sessions, gpt-6.3-astra)
├── stage-1/           # Stage 1 standalone buildable service (Dockerfile, RUN.md, source)
├── stage-2/           # Stage 2 service extending stage-1/ (Dockerfile, RUN.md, source, offline dashboard UI)
├── stage-3/           # Stage 3 service extending stage-2/ (Dockerfile, RUN.md, source, planning.py)
└── stage-4/           # Stage 4 service extending stage-3/ (Dockerfile, RUN.md, source, planning.py)
```

## Verification Commands

1. **Offline Gate Check (Gates 1, 2, and Mandate/Credential Hygiene Gate 4)** — requires `room.json` exported unchanged from Band:
   ```bash
   python -m harness check /Users/sheffett/monetization-launch/dark-factory-exposure-run --track exposure
   ```
2. **Full Isolated Container & Cumulative Stage Grading (Gate 3 + Suites 1–4)**:
   ```bash
   DOCKER_BUILDKIT=0 python -m harness run --track exposure \
     --repo /Users/sheffett/monetization-launch/dark-factory-exposure-run \
     --all --mode isolated
   ```
3. **Each Stage Standalone**: Follow `stage-N/RUN.md` inside each completed stage directory (`DOCKER_BUILDKIT=0 docker build --network=none ...`).

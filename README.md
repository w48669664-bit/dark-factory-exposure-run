# ForgeGate — Autonomous 4-Seat Dark Factory Submission (`Exposure` Track)

- **Team / Operator**: Peilin Xie (`@w48669664` / `Sheffett`)
- **Track**: `exposure` (Starfield Labs × BAND Dark Factory Buildathon 2026)
- **Factory Architecture**: 4 distinct autonomous Band Desktop coding-agent seats (`Planner`, `Builder`, `Checker`, `Auditor`) running `Codex` (`gpt-6-luna`) in a single shared Band room with strictly generic mandates and zero human steering after stage dispatch.

## Repository Layout

```text
.
├── README.md          # Team, track, and repository guide
├── FACTORY.md         # Complete factory architecture, seat contracts, hardware/cost ledger, and failure recovery
├── LICENSE            # MIT License
├── mandates/          # Generic mandates for all 4 Band Desktop seats (Harness + Model headers)
│   ├── planner.md     # Lead coordinator & stage specification architect (Planner)
│   ├── builder.md     # Stage implementation & offline container engineer (Builder)
│   ├── checker.md     # Independent harness & spec-compliance verifier (Checker)
│   └── auditor.md     # Release hygiene, offline startup & UI/security auditor (Auditor)
├── room.json          # Unchanged full-session Band room export (`scope: "full"`)
├── usage.json         # Token usage summary exported via `python -m harness usage`
├── stage-1/           # Stage 1 standalone buildable service (Dockerfile, RUN.md, source)
├── stage-2/           # Stage 2 service extending stage-1/ (Dockerfile, RUN.md, source, UI)
├── stage-3/           # Stage 3 service extending stage-2/ (Dockerfile, RUN.md, source)
└── stage-4/           # Stage 4 service extending stage-3/ (Dockerfile, RUN.md, source)
```

## Verification

1. **Offline Gate Check (Gates 1, 2, and Mandate/Credential Hygiene Gate 4)**:
   ```bash
   python -m harness check /Users/sheffett/monetization-launch/dark-factory-exposure-run --track exposure
   ```
2. **Isolated Container & Stage Suite Grading (Gate 3 + Cumulative Suites)**:
   ```bash
   DOCKER_BUILDKIT=0 python -m harness run --track exposure \
     --repo /Users/sheffett/monetization-launch/dark-factory-exposure-run \
     --all --mode isolated
   ```
3. **Each Stage Standalone**: See `stage-N/RUN.md` inside each completed stage directory.

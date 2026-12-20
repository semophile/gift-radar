# Skills for Gift Radar

Selection reviewed on 13 October 2026 with find-skills, the skills.sh directory,
CLI searches and source repositories. Install counts are approximate snapshots,
not a guarantee of quality. No additional skills were installed by this selection.

1. [supabase-postgres-best-practices](https://skills.sh/supabase/agent-skills/supabase-postgres-best-practices)
   — official Supabase guidance; approximately 442K installs. Already available
   through the installed plugin. Use for PostgreSQL query plans, indexes and
   growing append-only history. This does not require moving to Supabase.
2. [python-testing-patterns](https://skills.sh/wshobson/agents/python-testing-patterns)
   — community source wshobson/agents; approximately 35.3K installs. Use for pytest,
   asynchronous workers, failure recovery and meaningful integration tests.
3. [data-quality-frameworks](https://skills.sh/wshobson/agents/data-quality-frameworks)
   — same source; approximately 10.9K installs. Use for explicit source contracts,
   rejection diagnostics and freshness checks. Apply relevant patterns with the
   existing stack; do not automatically introduce dbt or Great Expectations.
4. [backtesting-frameworks](https://skills.sh/wshobson/agents/backtesting-frameworks)
   — same source; approximately 16.1K installs. Use for point-in-time evidence,
   chronological validation, leakage prevention and hypothetical fee assumptions.
   Keep marketplace execution disabled.

Optional SQL alternative:
[postgresql-optimization](https://skills.sh/github/awesome-copilot/postgresql-optimization),
approximately 16.1K installs, community-contributed GitHub awesome-copilot source.
Avoid installing overlapping SQL skills without a specific need.

Source repositories reviewed:
[Supabase](https://github.com/supabase/agent-skills),
[wshobson/agents](https://github.com/wshobson/agents),
[GitHub awesome-copilot](https://github.com/github/awesome-copilot).

Installation commands, if subsequently requested:

```powershell
npx skills add wshobson/agents --skill python-testing-patterns --agent codex --global --yes
npx skills add wshobson/agents --skill data-quality-frameworks --agent codex --global --yes
npx skills add wshobson/agents --skill backtesting-frameworks --agent codex --global --yes
```

Skills guide the coding assistant. They do not train the running Radar model,
provide missing sales evidence or guarantee trading returns.

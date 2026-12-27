# platform-ci

The klima-kar projects call these workflows and guards at `@main`: a merge is live in all of them at once, so only the owner merges. `bin/verify` is the proof, but it cannot run Actions: try a changed workflow from one project that points at the branch (`@<branch>`) and link that run in the PR.

Before every PR, have two subagents (Claude and Gemini, or Codex when Gemini does not answer) review the whole diff in parallel; without both, hold the PR. Fix what holds up and give both models and results in the PR.

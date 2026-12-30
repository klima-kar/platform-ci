# platform-ci

The klima-kar projects call these workflows and guards at `@main`: a merge is live in all of them at once, so only the owner merges. `bin/verify` is the proof, but it cannot run Actions: try a changed workflow from one project that points at the branch (`@<branch>`) and link that run in the PR.

Before every PR, have two subagents review the whole diff in parallel, by default from the two providers (Claude, Gemini, Codex) that did not write the code; from Codex use Sol, never Astra. When a provider is out of quota or does not answer, a new subagent of the author's provider may step in. A missing review does not hold the PR, but tell the owner. Fix what holds up and give the models and results in the PR.

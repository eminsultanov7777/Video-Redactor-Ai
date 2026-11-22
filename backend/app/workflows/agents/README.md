# AgentSpecs

Versioned, code-resident AgentSpecs for the M3.1 workflow (`docs/roadmap/M3_1_IMPLEMENTATION_SPEC.md` §6).

Layout: `<role>/v<N>/` with exactly `spec.json`, `system.md`, `user.md.j2` and `schema.py`, loaded by
`app.workflows.agentspec.AgentSpecRegistry`. Files must be UTF-8 without a BOM, LF only, with exactly one trailing
newline (pinned by `.gitattributes`). A prompt change is a new `v<N>` directory, never an edit of an existing one.

`research/v1` (M3.1-C) is the Research Agent, output schema `research.v1`. The Strategy, Script and Fact Check specs
arrive with their stage handlers (M3.1-D).

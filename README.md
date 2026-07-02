# holiday

Minimal repo-to-runtime execution platform with a single session-centric pipeline:

`Repo -> RepoIR -> ExecutionPlan -> Session -> Runtime -> Trace -> URL`

## Implemented core

- `RepoClassifier` produces a `RepoIR` for CRA, Next.js, Node, Python, Rust, and PGLite repositories.
- `ExecutionPlanCompiler` produces deterministic install/dev/build commands.
- `SessionRuntime` runs install + dev commands locally, captures logs, manages session lifecycle (list/stop/restart), and emits in-memory trace events.
- `RuntimeRouter` maps framework runtimes (CRA/Next/Node/PGLite).
- `PortAllocator` isolates concurrent sessions by assigning unique ports.
- `CloudExecutionLayer` provides a minimal job API and cloud-style session URL output.
- `GitHubRunIntegration` provides a one-click button URL and webhook handler that triggers cloud execution.

## Tests

```bash
python -m unittest discover -s tests -v
```

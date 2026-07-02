import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from holiday.platform import (
    CloudExecutionLayer,
    ExecutionPlanCompiler,
    GitHubRunIntegration,
    ProjectType,
    RepoClassifier,
    RuntimeRouter,
    SessionRuntime,
)


class FakeProcess:
    def __init__(self) -> None:
        self.terminated = False

    def terminate(self) -> None:
        self.terminated = True


class PlatformTests(unittest.TestCase):
    def test_repo_classifier_nextjs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "package.json"
            pkg.write_text(json.dumps({"dependencies": {"next": "14.0.0"}}), encoding="utf-8")
            ir = RepoClassifier.classify(tmp)
            self.assertEqual(ir.project_type, ProjectType.NEXT_JS)
            self.assertEqual(ir.entrypoints, ["package.json"])
            self.assertEqual(ir.package_manager, "npm")

    def test_repo_classifier_malformed_package_json_defaults_to_node(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "package.json").write_text("{bad-json", encoding="utf-8")
            ir = RepoClassifier.classify(tmp)
            self.assertEqual(ir.project_type, ProjectType.NODE)
            self.assertEqual(ir.entrypoints, ["package.json"])

    def test_execution_plan_for_nextjs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "package.json").write_text(
                json.dumps({"dependencies": {"next": "14.0.0"}}), encoding="utf-8"
            )
            plan = ExecutionPlanCompiler.compile(RepoClassifier.classify(tmp))
            self.assertEqual(plan.install, "npm install")
            self.assertEqual(plan.dev, "npm run dev")

    def test_runtime_router(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "package.json").write_text(
                json.dumps({"dependencies": {"react-scripts": "5.0.1"}}), encoding="utf-8"
            )
            plan = ExecutionPlanCompiler.compile(RepoClassifier.classify(tmp))
            self.assertEqual(RuntimeRouter.dev_command(ProjectType.CRA, plan), "react-scripts start")
            self.assertEqual(RuntimeRouter.dev_command(ProjectType.NEXT_JS, plan), "next dev")
            self.assertEqual(RuntimeRouter.dev_command(ProjectType.NODE, plan), "node index.js")

    def test_session_lifecycle_and_traces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "package.json").write_text(json.dumps({"dependencies": {"next": "14"}}), encoding="utf-8")
            runtime = SessionRuntime(
                command_executor=lambda _cmd, _cwd: SimpleNamespace(returncode=0, stdout="ok", stderr=""),
                process_launcher=lambda _cmd, _cwd: FakeProcess(),
            )
            session = runtime.run_repo(tmp)
            self.assertEqual(session.status, "Running")
            self.assertEqual(session.url, "http://localhost:3000")
            self.assertIn("install started", session.trace)
            self.assertIn("install complete", session.trace)
            self.assertIn("dev server started", session.trace)

            stopped = runtime.stop_session(session.id)
            self.assertEqual(stopped.status, "Stopped")
            restarted = runtime.restart_session(session.id)
            self.assertEqual(restarted.status, "Running")
            self.assertNotEqual(restarted.id, session.id)
            self.assertEqual(len(runtime.list_sessions()), 2)

    def test_install_failure_marks_session_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "package.json").write_text(json.dumps({"dependencies": {"next": "14"}}), encoding="utf-8")
            runtime = SessionRuntime(
                command_executor=lambda _cmd, _cwd: SimpleNamespace(returncode=1, stdout="", stderr="fail"),
                process_launcher=lambda _cmd, _cwd: FakeProcess(),
            )
            session = runtime.run_repo(tmp)
            self.assertEqual(session.status, "Failed")
            self.assertIn("install failed", session.trace)

    def test_pglite_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "pglite.toml").write_text("", encoding="utf-8")
            runtime = SessionRuntime(
                command_executor=lambda _cmd, _cwd: SimpleNamespace(returncode=0, stdout="", stderr=""),
                process_launcher=lambda _cmd, _cwd: FakeProcess(),
            )
            session = runtime.run_repo(tmp)
            self.assertTrue(session.url.startswith("pglite://"))
            self.assertIn("pglite initialized", session.trace)

    def test_cloud_and_github_run_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "package.json").write_text(json.dumps({"dependencies": {"next": "14"}}), encoding="utf-8")
            runtime = SessionRuntime(
                command_executor=lambda _cmd, _cwd: SimpleNamespace(returncode=0, stdout="", stderr=""),
                process_launcher=lambda _cmd, _cwd: FakeProcess(),
            )
            cloud = CloudExecutionLayer(runtime)
            github = GitHubRunIntegration(cloud)
            button = github.run_button("owner/repo")
            self.assertIn("Run in TryThisSoftware", button)
            url = github.handle_webhook({"repo_path": tmp})
            self.assertTrue(url.startswith("https://runs.trythis.com/session/"))

    def test_github_webhook_missing_repo_path(self) -> None:
        runtime = SessionRuntime(
            command_executor=lambda _cmd, _cwd: SimpleNamespace(returncode=0, stdout="", stderr=""),
            process_launcher=lambda _cmd, _cwd: FakeProcess(),
        )
        github = GitHubRunIntegration(CloudExecutionLayer(runtime))
        with self.assertRaises(ValueError):
            github.handle_webhook({})

if __name__ == "__main__":
    unittest.main()

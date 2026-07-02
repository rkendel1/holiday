from __future__ import annotations

import json
import shlex
import subprocess
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional


class ProjectType:
    CRA = "CRA"
    NEXT_JS = "NextJs"
    NODE = "Node"
    PYTHON = "Python"
    RUST = "Rust"
    PGLITE = "PGLite"


@dataclass
class RepoIR:
    project_type: str
    entrypoints: list[str]
    package_manager: Optional[str]


@dataclass
class ExecutionPlan:
    install: str
    dev: str
    build: Optional[str] = None


@dataclass
class Session:
    id: str
    status: str
    logs: list[str] = field(default_factory=list)
    trace: list[str] = field(default_factory=list)
    repo_path: str = ""
    project_type: str = ""
    plan: Optional[ExecutionPlan] = None
    port: Optional[int] = None
    url: Optional[str] = None
    process: Optional[object] = None
    cloud: bool = False


class RepoClassifier:
    @staticmethod
    def classify(repo_path: str) -> RepoIR:
        root = Path(repo_path)
        if (root / "pglite.toml").exists() or (root / "pglite.json").exists():
            return RepoIR(ProjectType.PGLITE, ["pglite.toml"], None)

        package_json = root / "package.json"
        if package_json.exists():
            try:
                data = json.loads(package_json.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                return RepoIR(ProjectType.NODE, ["package.json"], RepoClassifier._node_pm(root))
            deps = {
                **(data.get("dependencies") or {}),
                **(data.get("devDependencies") or {}),
            }
            if "next" in deps:
                return RepoIR(ProjectType.NEXT_JS, ["package.json"], RepoClassifier._node_pm(root))
            if "react-scripts" in deps:
                return RepoIR(ProjectType.CRA, ["package.json"], RepoClassifier._node_pm(root))
            return RepoIR(ProjectType.NODE, ["package.json"], RepoClassifier._node_pm(root))

        if (root / "pyproject.toml").exists() or (root / "requirements.txt").exists():
            entrypoint = "pyproject.toml" if (root / "pyproject.toml").exists() else "requirements.txt"
            return RepoIR(ProjectType.PYTHON, [entrypoint], "pip")

        if (root / "Cargo.toml").exists():
            return RepoIR(ProjectType.RUST, ["Cargo.toml"], "cargo")

        return RepoIR(ProjectType.NODE, [], "npm")

    @staticmethod
    def _node_pm(root: Path) -> str:
        if (root / "pnpm-lock.yaml").exists():
            return "pnpm"
        if (root / "yarn.lock").exists():
            return "yarn"
        return "npm"


class ExecutionPlanCompiler:
    @staticmethod
    def compile(repo_ir: RepoIR) -> ExecutionPlan:
        if repo_ir.project_type == ProjectType.PGLITE:
            return ExecutionPlan(install="", dev="pglite start", build=None)
        if repo_ir.project_type == ProjectType.PYTHON:
            return ExecutionPlan(install="pip install -r requirements.txt", dev="python main.py", build=None)
        if repo_ir.project_type == ProjectType.RUST:
            return ExecutionPlan(install="cargo fetch", dev="cargo run", build="cargo build")

        pm = repo_ir.package_manager or "npm"
        return ExecutionPlan(install=f"{pm} install", dev=f"{pm} run dev", build=f"{pm} run build")


class RuntimeRouter:
    @staticmethod
    def dev_command(project_type: str, plan: ExecutionPlan) -> str:
        if project_type == ProjectType.CRA:
            return "react-scripts start"
        if project_type == ProjectType.NEXT_JS:
            return "next dev"
        if project_type == ProjectType.NODE:
            return "node index.js"
        if project_type == ProjectType.PGLITE:
            return "pglite start"
        return plan.dev


class PortAllocator:
    def __init__(self, start: int = 3000) -> None:
        self._next = start
        self._reserved: dict[str, int] = {}
        self._lock = threading.Lock()

    def allocate(self, session_id: str) -> int:
        with self._lock:
            if session_id in self._reserved:
                return self._reserved[session_id]
            port = self._next
            self._next += 1
            self._reserved[session_id] = port
            return port


class SessionRuntime:
    def __init__(
        self,
        command_executor: Optional[Callable[[str, str], object]] = None,
        process_launcher: Optional[Callable[[str, str], object]] = None,
        port_allocator: Optional[PortAllocator] = None,
    ) -> None:
        self.sessions: dict[str, Session] = {}
        self._command_executor = command_executor or self._default_exec
        self._process_launcher = process_launcher or self._default_launch
        self._ports = port_allocator or PortAllocator()

    def run_repo(self, repo_path: str, cloud: bool = False) -> Session:
        repo_ir = RepoClassifier.classify(repo_path)
        plan = ExecutionPlanCompiler.compile(repo_ir)
        session = Session(
            id=uuid.uuid4().hex[:16],
            status="Running",
            repo_path=repo_path,
            project_type=repo_ir.project_type,
            plan=plan,
            cloud=cloud,
        )
        self.sessions[session.id] = session
        self._emit(session, "install started")

        if plan.install:
            install_result = self._command_executor(plan.install, repo_path)
            self._collect(session, install_result)
            if not hasattr(install_result, "returncode"):
                raise TypeError("command_executor must return an object with returncode attribute")
            if install_result.returncode != 0:
                session.status = "Failed"
                self._emit(session, "install failed")
                return session

        self._emit(session, "install complete")

        if repo_ir.project_type == ProjectType.PGLITE:
            session.url = f"pglite://{session.id}"
            self._emit(session, "pglite initialized")
            return session

        dev_command = RuntimeRouter.dev_command(repo_ir.project_type, plan)
        session.port = self._ports.allocate(session.id)
        session.process = self._process_launcher(dev_command, repo_path)
        session.url = (
            f"https://runs.trythis.com/session/{session.id}"
            if cloud
            else f"http://localhost:{session.port}"
        )
        self._emit(session, "dev server started")
        return session

    def list_sessions(self) -> list[Session]:
        return list(self.sessions.values())

    def stop_session(self, session_id: str) -> Optional[Session]:
        session = self.sessions.get(session_id)
        if not session:
            return None
        process = session.process
        if process and hasattr(process, "terminate"):
            process.terminate()
        session.status = "Stopped"
        self._emit(session, "session stopped")
        return session

    def restart_session(self, session_id: str) -> Optional[Session]:
        session = self.sessions.get(session_id)
        if not session:
            return None
        self.stop_session(session_id)
        restarted = self.run_repo(session.repo_path, cloud=session.cloud)
        return restarted

    @staticmethod
    def _default_exec(command: str, cwd: str) -> object:
        return subprocess.run(
            shlex.split(command),
            cwd=cwd,
            text=True,
            capture_output=True,
            check=False,
        )

    @staticmethod
    def _default_launch(command: str, cwd: str) -> object:
        return subprocess.Popen(
            shlex.split(command),
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    @staticmethod
    def _collect(session: Session, result: object) -> None:
        for stream in (getattr(result, "stdout", ""), getattr(result, "stderr", "")):
            if stream:
                for line in str(stream).splitlines():
                    session.logs.append(line)
                    session.trace.append(line)

    @staticmethod
    def _emit(session: Session, message: str) -> None:
        session.trace.append(message)


class CloudExecutionLayer:
    def __init__(self, runtime: SessionRuntime) -> None:
        self.runtime = runtime
        self.jobs: dict[str, dict[str, str]] = {}

    def submit(self, repo_path: str) -> str:
        job_id = uuid.uuid4().hex[:16]
        self.jobs[job_id] = {"repo_path": repo_path, "status": "queued", "session_url": ""}
        return job_id

    def run_job(self, job_id: str) -> str:
        job = self.jobs[job_id]
        job["status"] = "running"
        session = self.runtime.run_repo(job["repo_path"], cloud=True)
        job["status"] = "completed"
        job["session_url"] = session.url or ""
        return job["session_url"]


class GitHubRunIntegration:
    def __init__(self, cloud_layer: CloudExecutionLayer) -> None:
        self.cloud = cloud_layer

    @staticmethod
    def run_button(repo_full_name: str) -> str:
        return f"[▶ Run in TryThisSoftware](https://runs.trythis.com/run?repo={repo_full_name})"

    def handle_webhook(self, payload: dict) -> str:
        repo_path = payload.get("repo_path")
        if not repo_path:
            raise ValueError("Missing repo_path in webhook payload")
        job_id = self.cloud.submit(repo_path)
        return self.cloud.run_job(job_id)

"""Commit model faults in isolated dbt repositories, with a snapshot per revision."""

import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from uuid import uuid4

from datapulse_core.errors import ConfigurationError, ConflictError
from datapulse_simulator.faults.engine import (
    Activation,
    MutationContext,
    MutationOutcome,
    TickBatch,
)
from datapulse_simulator.faults.schema import AlterModel

_IGNORED = shutil.ignore_patterns(".git", ".env", ".env.*", "target", "logs", "dbt_packages")


def _root(state_path: Path) -> Path:
    return state_path.with_name(f"{state_path.name}.models")


def fault_project(state_path: Path, tick: int | None) -> Path | None:
    """Return the immutable dbt project used at the tick, or the currently active one."""
    revision = fault_revision(state_path, tick)
    return revision.project_dir if revision is not None else None


@dataclass(frozen=True, slots=True)
class ModelFaultRevision:
    project_dir: Path
    repository: Path
    commit: str


def fault_revision(state_path: Path, tick: int | None) -> ModelFaultRevision | None:
    """Resolve a deployed snapshot and its immutable Git ref from the same marker."""
    root = _root(state_path)
    marker = root / "active.json" if tick is None else root / "ticks" / f"{tick}.json"
    state = _read(marker)
    if state is None:
        return None
    revision = root / "revisions" / state["commit"]
    if not (revision / "dbt_project.yml").is_file():
        raise ConfigurationError(f"dbt snapshot for {state['commit']} is missing")
    return ModelFaultRevision(revision.resolve(), _repository(root, state), state["commit"])


class ModelFaultWorkspace:
    """Keep the user's checkout intact while applying and reverting model faults."""

    def __init__(self, state_path: Path, project_dir: Path, scenarios_dir: Path) -> None:
        self.root = _root(state_path)
        self._project_dir = project_dir
        self._scenarios_dir = scenarios_dir.resolve()
        self._active = self.root / "active.json"

    def apply(self, batch: TickBatch, context: MutationContext) -> MutationOutcome:
        spec = context.scenario.mutation
        if not isinstance(spec, AlterModel):
            raise ConfigurationError("the dbt fault workspace requires an alter_model scenario")
        scenario = context.scenario.id
        state = _read(self._active)
        if state is None:
            layer = context.scenario.target.split(".")[0]
            state = self._commit(scenario, f"models/{layer}/{spec.model}.sql", spec.patch)
            _write(self._active, state)
        elif state["scenario"] != scenario:
            raise ConflictError(f"dbt model fault {state['scenario']} is already active")
        _write(self.root / "ticks" / f"{batch.tick}.json", state)
        return MutationOutcome(batch, details={**state, "model": spec.model})

    def reconcile(self, activations: Iterable[Activation], tick: int) -> None:
        """Revert a patch when its scenario no longer covers the next simulator tick."""
        state = _read(self._active)
        if state is not None and not any(
            item.scenario.id == state["scenario"] and item.covers(tick) for item in activations
        ):
            self._revert(state)

    def reset(self) -> None:
        self.reconcile((), 0)
        history = self.root / "ticks"
        if history.exists():
            shutil.rmtree(history)

    def _commit(self, scenario: str, model_path: str, patch_name: str) -> dict[str, str]:
        patch = (self._scenarios_dir / patch_name).resolve()
        if not patch.is_relative_to(self._scenarios_dir) or not patch.is_file():
            raise ConfigurationError(f"invalid dbt fault patch {patch_name!r} for {scenario}")
        if not (self._project_dir / model_path).is_file():
            raise ConfigurationError(f"dbt fault target {model_path} does not exist")

        self.root.mkdir(parents=True, exist_ok=True)
        branch = f"fault/{scenario}"
        repo = self.root / "repos" / uuid4().hex
        with TemporaryDirectory(dir=self.root) as directory:
            project = Path(directory) / "project"
            shutil.copytree(self._project_dir, project, ignore=_IGNORED)
            _git(project, "init", "--initial-branch=baseline")
            _git(project, "add", "--", ".")
            _git(project, "commit", "-m", "Snapshot the ShopFlow dbt project")
            _git(project, "switch", "-c", branch)
            _git(project, "apply", "--index", f"--include={model_path}", str(patch))
            _git(project, "commit", "-m", f"Apply ShopFlow fault {scenario}")
            commit = _git(project, "rev-parse", "HEAD")
            snapshot = Path(directory) / "snapshot"
            shutil.copytree(project, snapshot, ignore=_IGNORED)
            revision = self.root / "revisions" / commit
            revision.parent.mkdir(exist_ok=True)
            if not revision.exists():
                snapshot.rename(revision)
            repo.parent.mkdir(exist_ok=True)
            project.rename(repo)
        return {
            "scenario": scenario,
            "branch": branch,
            "commit": commit,
            "repository": str(repo.resolve()),
        }

    def _revert(self, state: dict[str, str]) -> None:
        repo = _repository(self.root, state)
        commit = state["commit"]
        if _git(repo, "rev-parse", "HEAD") == commit:
            _git(repo, "revert", "--no-edit", commit)
        else:
            # Retry safely when the Git revert finished before the marker was cleared.
            _git(repo, "diff", "--exit-code", f"{commit}^", "HEAD")
        self._active.unlink()


def _repository(root: Path, state: dict[str, str]) -> Path:
    repo = Path(state["repository"]).resolve()
    if not repo.is_relative_to((root / "repos").resolve()):
        raise ConfigurationError("the dbt fault repository is outside the simulator workspace")
    return repo


def _read(marker: Path) -> dict[str, str] | None:
    try:
        state: dict[str, str] = json.loads(marker.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not re.fullmatch(r"[0-9a-f]{40,64}", state["commit"]):
        raise ConfigurationError(f"invalid dbt revision in {marker}")
    return state


def _write(marker: Path, state: dict[str, str]) -> None:
    marker.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=marker.parent, encoding="utf-8", delete=False) as handle:
        json.dump(state, handle)
    Path(handle.name).replace(marker)


def _git(repo: Path, *args: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    try:
        result = subprocess.run(
            [
                "git",
                "-c",
                "user.name=ShopFlow Simulator",
                "-c",
                "user.email=simulator@shopflow.local",
                "-c",
                f"core.hooksPath={os.devnull}",
                *args,
            ],
            cwd=repo,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise ConfigurationError(
            "Git and the isolated dbt repository are required for model faults"
        ) from exc
    except subprocess.CalledProcessError as exc:
        raise ConfigurationError(
            f"dbt model fault: git {args[0]} failed: {exc.stderr.strip()}"
        ) from exc
    return result.stdout.strip()

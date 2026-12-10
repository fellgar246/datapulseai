"""Identify the model source and the Git patch used by a dbt build."""

import hashlib
import os
import subprocess
from datetime import datetime
from pathlib import Path

from datapulse_core.db.dbt import DbtCommit, DbtModelRevision
from datapulse_simulator.faults.models import ModelFaultRevision

_PATCH_ARGS = (
    "--format=%H%x00%cI%x00%s%x00",
    "--patch",
    "--first-parent",
    "-m",
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--no-notes",
    "--no-show-signature",
)


def model_revision(
    project_dir: Path, model_path: str, snapshot: ModelFaultRevision | None
) -> DbtModelRevision | None:
    relative_path = Path(model_path)
    source = (project_dir / relative_path).resolve()
    if (
        relative_path.is_absolute()
        or not source.is_relative_to(project_dir)
        or not source.is_file()
    ):
        return None

    if snapshot is not None:
        # The isolated repository may have advanced to a revert by the time dbt finishes.
        patch = _git(snapshot.repository, "show", *_PATCH_ARGS, snapshot.commit, "--", model_path)
    elif _git(project_dir, "diff", "--quiet", "--no-ext-diff", "HEAD", "--", model_path) == "":
        patch = _git(project_dir, "log", "-1", *_PATCH_ARGS, "HEAD", "--", model_path)
    else:
        patch = None
    commit = None
    if patch:
        sha, committed_at, subject, diff = patch.split("\x00", maxsplit=3)
        if diff.strip():
            commit = DbtCommit(
                sha=sha,
                committed_at=datetime.fromisoformat(committed_at),
                subject=subject,
                model_path=model_path,
                diff=diff.lstrip("\n"),
            )
    return DbtModelRevision(
        model_path=model_path, digest=hashlib.sha256(source.read_bytes()).hexdigest(), commit=commit
    )


def _git(directory: Path, *arguments: str) -> str | None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0")
    try:
        result = subprocess.run(
            ["git", "--literal-pathspecs", *arguments],
            cwd=directory,
            env=env,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        return None
    return result.stdout.decode("utf-8", errors="replace") if result.returncode == 0 else None

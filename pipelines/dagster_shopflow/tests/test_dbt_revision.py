"""Verify how model files are attributed to Git."""

import hashlib
import os
import subprocess
from pathlib import Path

import pytest

from datapulse_dagster_shopflow.dbt_revision import model_revision


@pytest.mark.unit
def test_revision_attributes_only_the_deployed_git_file(tmp_path: Path) -> None:
    project = tmp_path / "dbt"
    project.mkdir()
    model = project / "revenue.sql"
    model.write_text("select 1\n")
    sibling = project / "other.sql"
    sibling.write_text("select 2\n")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    git = ["git", "-C", str(project), "-c", f"core.hooksPath={os.devnull}"]
    subprocess.run([*git, "init"], env=env, check=True, capture_output=True)
    subprocess.run([*git, "add", "."], env=env, check=True, capture_output=True)
    subprocess.run(
        [
            *git,
            "-c",
            "user.name=Build Test",
            "-c",
            "user.email=build-test@example.test",
            "commit",
            "-m",
            "Add revenue model",
        ],
        env=env,
        check=True,
        capture_output=True,
    )

    committed = model_revision(project, model.name, None)
    assert committed is not None
    assert committed.commit is not None
    assert committed.commit.subject == "Add revenue model"
    assert "+select 1" in committed.commit.diff
    assert sibling.name not in committed.commit.diff

    model.write_text("select 3\n")
    dirty = model_revision(project, model.name, None)
    assert dirty is not None
    assert dirty.commit is None
    assert dirty.digest == hashlib.sha256(model.read_bytes()).hexdigest()
    assert dirty.digest != committed.digest
    assert model_revision(project, str(model), None) is None
    assert model_revision(project, "../revenue.sql", None) is None

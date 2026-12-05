import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent / "signoff.sh"
# A developer's own signing, hooks and aliases must not reach the fixtures.
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}


def _git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=Ada", "-c", "user.email=ada@example.org", *args],
        check=True,
        capture_output=True,
        text=True,
        env=ENV,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "commit", "-q", "-s", "--allow-empty", "-m", "base")
    _git(tmp_path, "switch", "-q", "-c", "change")
    return tmp_path


def _signoff(repo, range_):
    return subprocess.run([str(SCRIPT), range_], cwd=repo, capture_output=True, text=True, env=ENV)


def test_a_range_of_signed_commits_passes(repo):
    _git(repo, "commit", "-q", "-s", "--allow-empty", "-m", "one")
    _git(repo, "commit", "-q", "-s", "--allow-empty", "-m", "two")
    result = _signoff(repo, "main..HEAD")
    assert result.returncode == 0
    assert "2 commits, all signed off" in result.stdout


def test_one_unsigned_commit_fails_and_is_named(repo):
    _git(repo, "commit", "-q", "-s", "--allow-empty", "-m", "signed")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "forgot the flag")
    _git(repo, "commit", "-q", "-s", "--allow-empty", "-m", "signed again")
    result = _signoff(repo, "main..HEAD")
    assert result.returncode == 1
    assert "forgot the flag" in result.stderr
    assert "signed again" not in result.stderr


def test_a_sign_off_written_in_the_body_but_not_as_a_trailer_does_not_count(repo):
    _git(repo, "commit", "-q", "--allow-empty", "-m", "subject", "-m", "Signed-off-by: Ada <ada@example.org>\n\nmore text after it")
    assert _signoff(repo, "main..HEAD").returncode == 1


def test_an_empty_range_passes(repo):
    result = _signoff(repo, "main..HEAD")
    assert result.returncode == 0
    assert "0 commits" in result.stdout


def test_a_merge_commit_needs_no_sign_off(repo):
    _git(repo, "commit", "-q", "-s", "--allow-empty", "-m", "on the branch")
    _git(repo, "switch", "-q", "main")
    _git(repo, "commit", "-q", "-s", "--allow-empty", "-m", "on main")
    _git(repo, "switch", "-q", "change")
    _git(repo, "merge", "-q", "--no-ff", "--no-edit", "main")
    assert _signoff(repo, "main..HEAD").returncode == 0


def test_no_range_is_a_usage_error(repo):
    result = subprocess.run([str(SCRIPT)], cwd=repo, capture_output=True, text=True, env=ENV)
    assert result.returncode != 0
    assert "usage" in result.stderr


def test_a_sign_off_wrapped_onto_two_lines_counts(repo):
    _git(repo, "commit", "-q", "--allow-empty", "-m", "subject", "-m", "Signed-off-by: Ada\n <ada@example.org>")
    assert _signoff(repo, "main..HEAD").returncode == 0


def test_a_range_without_two_dots_is_a_usage_error(repo):
    result = _signoff(repo, "main")
    assert result.returncode == 2
    assert "usage" in result.stderr


@pytest.mark.parametrize("range_", ["main..", "..change"])
def test_a_range_with_a_side_missing_is_a_usage_error(repo, range_):
    result = _signoff(repo, range_)
    assert result.returncode == 2
    assert "usage" in result.stderr


def test_a_side_that_names_no_commit_is_named(repo):
    result = _signoff(repo, "main..nowhere")
    assert result.returncode == 2
    assert "unknown revision: nowhere" in result.stderr


def test_two_ends_with_no_common_commit_get_the_message_for_a_stale_base(repo):
    _git(repo, "switch", "-q", "--orphan", "other")
    _git(repo, "commit", "-q", "-s", "--allow-empty", "-m", "unrelated")
    result = _signoff(repo, "main..other")
    assert result.returncode == 1
    assert result.stderr.splitlines() == [
        "The two ends of main..other share no commit in the history that was fetched.",
        "The pull request has more commits than CI fetches, or its branch point is too far behind the target branch. "
        "Rebase onto the target branch, or split the pull request.",
    ]


def _shallow_pr(tmp_path, commits, depth):
    """A clone of depth `depth` of a pull request of `commits` commits, whose target is 60 commits deep."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    for i in range(60):
        _git(origin, "commit", "-q", "-s", "--allow-empty", "-m", f"history {i}")
    _git(origin, "switch", "-q", "-c", "pr")
    _git(origin, "commit", "-q", "--allow-empty", "-m", "unsigned first")
    for i in range(commits - 1):
        _git(origin, "commit", "-q", "-s", "--allow-empty", "-m", f"signed {i}")
    _git(origin, "switch", "-q", "main")
    _git(origin, "commit", "-q", "-s", "--allow-empty", "-m", "on main")
    clone = tmp_path / "clone"
    url = f"file://{origin}"
    subprocess.run(["git", "clone", "-q", f"--depth={depth}", "--branch", "pr", url, str(clone)], check=True, env=ENV)
    _git(clone, "fetch", "-q", f"--depth={depth}", url, "main")
    assert _git(clone, "rev-parse", "--is-shallow-repository") == "true"
    return clone


def test_a_range_the_clone_cannot_see_the_start_of_fails(tmp_path):
    clone = _shallow_pr(tmp_path, commits=55, depth=50)
    result = _signoff(clone, "FETCH_HEAD..HEAD")
    assert result.returncode == 1
    assert "share no commit in the history that was fetched" in result.stderr


def test_a_short_pull_request_in_a_shallow_clone_is_checked(tmp_path):
    clone = _shallow_pr(tmp_path, commits=3, depth=50)
    result = _signoff(clone, "FETCH_HEAD..HEAD")
    assert result.returncode == 1
    assert "unsigned first" in result.stderr

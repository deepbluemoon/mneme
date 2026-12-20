from mneme.project import project_metadata, project_name


def test_project_name_from_worktree_repo_child_and_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    for name in ("simple-word", "kms"):
        root = tmp_path / "cca" / name
        root.mkdir(parents=True)
        (root / ".git").mkdir()

    worktree = "~/cca/simple-word/.worktrees/preview"
    assert project_metadata(worktree) == {"cwd": worktree, "project": "simple-word"}
    assert project_name("~/cca/kms/app/web") == "kms"
    assert project_metadata(str(tmp_path)) == {"cwd": str(tmp_path)}
    assert project_name("~/.worktrees/preview") is None
    assert project_name("~/.claude/worktrees/preview") is None
    assert project_name("~/standalone/scratch") == "scratch"


def test_home_dotfiles_repo_does_not_supply_project(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / ".git").mkdir()
    (tmp_path / "notes").mkdir()

    assert project_name("~/notes") == "notes"

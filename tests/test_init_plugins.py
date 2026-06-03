"""Tests for project detection, plugins, init, and hands-free run."""
import json
import os

import pytest
from clawdmon.config import Config
from clawdmon.detect import best_detection, detect_all
from clawdmon.plugins import get_plugin
from clawdmon.plugins.base import ProjectProfile
from clawdmon.profile import profile_project
from clawdmon.project_config import RUN_COMMAND_UNSET, SDK, WATCH, ProjectConfig
from clawdmon.project_init import init_project, resolve_backend
from clawdmon.project_run import run_project


# --- fixtures: synthetic projects ---

def _python_repo(tmp_path):
    (tmp_path / "manage.py").write_text("# django")
    (tmp_path / "requirements.txt").write_text("django\n")
    return str(tmp_path)


def _node_repo(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps(
        {"name": "demo", "scripts": {"start": "node index.js"},
         "dependencies": {"express": "^4"}}))
    return str(tmp_path)


def _ios_repo(tmp_path):
    (tmp_path / "project.yml").write_text("name: Demo\n")
    (tmp_path / "App.swift").write_text("// app")
    return str(tmp_path)


def _go_repo(tmp_path):
    (tmp_path / "go.mod").write_text("module demo\n")
    return str(tmp_path)


# --- detection ---

def test_detect_python(tmp_path):
    d = best_detection(_python_repo(tmp_path))
    assert d.plugin == "python"
    assert d.hints["run_command"] == "python manage.py runserver"
    assert d.hints["framework"] == "django"


def test_detect_node(tmp_path):
    d = best_detection(_node_repo(tmp_path))
    assert d.plugin == "node"
    assert d.hints["run_command"] == "npm start"
    assert d.hints["framework"] == "express"


def test_detect_ios_highest_confidence(tmp_path):
    repo = _ios_repo(tmp_path)
    d = best_detection(repo)
    assert d.plugin == "ios"
    assert d.confidence >= 0.9


def test_detect_generic_go(tmp_path):
    d = best_detection(_go_repo(tmp_path))
    assert d.plugin == "generic-process"
    assert d.hints["run_command"] == "go run ."


def test_detect_nothing(tmp_path):
    (tmp_path / "README.md").write_text("hi")
    assert best_detection(str(tmp_path)) is None


def test_dedicated_plugin_beats_generic(tmp_path):
    # A repo with both go.mod and package.json -> node (0.9) wins over generic (0.4).
    _node_repo(tmp_path)
    (tmp_path / "go.mod").write_text("module x\n")
    dets = detect_all(str(tmp_path))
    assert dets[0].plugin == "node"


# --- plugin configure ---

def test_python_configure_watch(tmp_path):
    repo = _python_repo(tmp_path)
    d = best_detection(repo)
    res = get_plugin("python").configure(repo, ProjectProfile(), "mock")
    res.config.validate()
    assert res.config.capture_mode == WATCH
    assert res.config.run_command


def test_ios_configure_sdk_with_steps(tmp_path):
    repo = _ios_repo(tmp_path)
    res = get_plugin("ios").configure(repo, ProjectProfile(), "claude_code")
    assert res.config.capture_mode == SDK
    assert res.config.run_command is None
    assert any("ClawdmonKit" in s for s in res.manual_steps)
    assert any("NSAllowsLocalNetworking" in s for s in res.manual_steps)


# --- profile (deterministic / no AI) ---

def test_profile_no_ai_uses_hints(tmp_path):
    repo = _node_repo(tmp_path)
    d = best_detection(repo)
    prof = profile_project(repo, d, Config(llm_backend="mock"), use_ai=False)
    assert prof.language == "javascript"
    assert prof.run_command == "npm start"
    assert prof.capture_mode == WATCH


# --- project config ---

def test_project_config_roundtrip(tmp_path):
    pc = ProjectConfig(name="x", language="python", plugin="python",
                       capture_mode=WATCH, run_command="python app.py")
    path = pc.save(str(tmp_path))
    loaded = ProjectConfig.load(str(tmp_path))
    assert loaded.run_command == "python app.py"
    assert loaded.capture_mode == WATCH


def test_project_config_watch_requires_command():
    with pytest.raises(ValueError):
        ProjectConfig(capture_mode=WATCH, run_command=None).validate()


def test_project_config_load_missing(tmp_path):
    with pytest.raises(FileNotFoundError):
        ProjectConfig.load(str(tmp_path))


# --- init ---

def test_init_writes_config(tmp_path):
    repo = _python_repo(tmp_path)
    res = init_project(repo, Config(llm_backend="mock"), use_ai=False)
    assert res.wrote_path and os.path.isfile(res.wrote_path)
    pc = ProjectConfig.load(repo)
    assert pc.plugin == "python"


def test_init_skips_existing_without_force(tmp_path):
    repo = _python_repo(tmp_path)
    init_project(repo, Config(llm_backend="mock"), use_ai=False)
    res2 = init_project(repo, Config(llm_backend="mock"), use_ai=False)
    assert res2.skipped_existing
    res3 = init_project(repo, Config(llm_backend="mock"), use_ai=False, force=True)
    assert res3.wrote_path


def test_init_no_project(tmp_path):
    (tmp_path / "notes.txt").write_text("x")
    res = init_project(str(tmp_path), Config(llm_backend="mock"), use_ai=False)
    assert res.detection is None


def test_resolve_backend_honors_explicit_choice():
    assert resolve_backend(Config(llm_backend="openai")) == "openai"
    assert resolve_backend(Config(llm_backend="codex")) == "codex"


def test_resolve_backend_explicit_mock_honored():
    # Explicit "mock" must not be auto-upgraded to a live CLI backend.
    assert resolve_backend(Config(llm_backend="mock"), explicit="mock") == "mock"


# --- review-fix regressions ---

def test_node_prefers_dev_for_local(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps(
        {"name": "d", "scripts": {"start": "node .", "dev": "vite"}}))
    d = best_detection(str(tmp_path))
    assert d.hints["run_command"] == "npm run dev"


def test_bare_package_json_lower_confidence(tmp_path):
    # Frontend-tooling package.json (no scripts/main/deps) shouldn't dominate.
    (tmp_path / "package.json").write_text(json.dumps({"name": "tooling"}))
    for i in range(4):
        (tmp_path / f"mod{i}.py").write_text("x = 1\n")
    dets = {d.plugin: d.confidence for d in detect_all(str(tmp_path))}
    assert dets["python"] >= dets["node"]  # python (0.7) >= bare node (0.6)


def test_python_no_entry_file_uses_sentinel(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    res = get_plugin("python").configure(str(tmp_path), ProjectProfile(), "mock")
    assert res.config.run_command == RUN_COMMAND_UNSET


def test_generic_unset_run_command_is_sentinel(tmp_path):
    (tmp_path / "Makefile").write_text("run:\n\techo hi\n")
    res = get_plugin("generic-process").configure(
        str(tmp_path), ProjectProfile(), "mock")
    assert res.config.run_command == RUN_COMMAND_UNSET
    assert res.manual_steps


def test_run_refuses_unset_run_command(tmp_path):
    pc = ProjectConfig(name="x", language="x", plugin="generic-process",
                       capture_mode=WATCH, run_command=RUN_COMMAND_UNSET)
    pc.save(str(tmp_path))
    rc = run_project(str(tmp_path))
    assert rc == 2  # refused, not executed


# --- run (hands-free watch) ---

def test_run_watch_captures_crash(tmp_path):
    import sys

    repo = str(tmp_path)
    pc = ProjectConfig(
        name="demo", language="python", plugin="python", capture_mode=WATCH,
        run_command=f'{sys.executable} -c "raise KeyError(\'port\')"',
        llm_backend="mock", repo_path=".")
    pc.save(repo)
    rc = run_project(repo)
    assert rc != 0  # the child crashed
    reports = tmp_path / ".clawdmon" / "reports"
    assert reports.is_dir()
    assert any(p.suffix == ".md" for p in reports.iterdir())

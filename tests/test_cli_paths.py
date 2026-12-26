"""CLI path contracts: write lineage back to the --series file, and let init
accept an already-created empty target directory (dramaser v0.3.0 fixes).

Before the fix, ``generate --series my_series.yaml`` saved lineage into a fresh
``series.yaml`` next to it, and ``init`` on an empty directory crashed with
FileExistsError.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from typer.testing import CliRunner

REPO_ROOT = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(REPO_ROOT / "src"))

from dramaser.cli import app  # noqa: E402
from dramaser.series import Series  # noqa: E402


def test_generate_saves_lineage_to_series_option_path(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("DRAMASER_ASSETS", str(REPO_ROOT / "assets"))
    project = tmp_path / "project"
    result = CliRunner().invoke(app, ["init", "--preset", "ayao", str(project)])
    assert result.exit_code == 0, result.output

    series_path = project / "my_series.yaml"
    (project / "series.yaml").rename(series_path)
    result = CliRunner().invoke(
        app,
        ["generate", "ep01", "--provider", "replay", "--series", str(series_path)],
    )
    assert result.exit_code == 0, result.output
    assert result.exception is None

    # the loaded file is the one that receives lineage; no second series.yaml
    assert not (project / "series.yaml").exists()
    updated = Series.load(series_path)
    shot = updated.shot("ep01_s01")
    assert shot.lineage.run_id
    assert shot.lineage.status == "locked"
    assert shot.lineage.asset


def test_init_accepts_existing_empty_directory(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DRAMASER_ASSETS", str(REPO_ROOT / "assets"))
    target = tmp_path / "my-series"
    target.mkdir()

    result = CliRunner().invoke(app, ["init", "--preset", "ayao", str(target)])

    assert result.exit_code == 0, result.output
    assert result.exception is None
    assert (target / "series.yaml").is_file()
    assert (target / "reference" / "ayao.png").is_file()


def _generated_ep01_project(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    monkeypatch.setenv("DRAMASER_ASSETS", str(REPO_ROOT / "assets"))
    project = tmp_path / "project"
    runner = CliRunner()
    result = runner.invoke(app, ["init", "--preset", "ayao", str(project)])
    assert result.exit_code == 0, result.output
    series_path = project / "series.yaml"
    result = runner.invoke(
        app,
        ["generate", "ep01", "--provider", "replay", "--series", str(series_path)],
    )
    assert result.exit_code == 0, result.output
    return project, series_path


def _export_ep01_draft(tmp_path: Path, series_path: Path) -> Path:
    out = tmp_path / "drafts"
    result = CliRunner().invoke(
        app,
        ["export", "ep01", "--series", str(series_path), "--out", str(out)],
    )
    assert result.exit_code == 0, result.output
    return out / "dramaser_ep01"


def _delete_first_subtitle(draft_dir: Path) -> None:
    content_path = draft_dir / "draft_content.json"
    content = json.loads(content_path.read_text(encoding="utf-8"))
    text_track = next(t for t in content["tracks"] if t["type"] == "text")
    text_track["segments"].pop(0)
    content_path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")


def test_check_draft_missing_series_path_fails(tmp_path: Path, monkeypatch) -> None:
    _project, series_path = _generated_ep01_project(tmp_path, monkeypatch)
    draft_dir = _export_ep01_draft(tmp_path, series_path)
    _delete_first_subtitle(draft_dir)

    runner = CliRunner()
    missing = tmp_path / "does-not-exist.yaml"
    result = runner.invoke(
        app,
        ["check", "draft", str(draft_dir), "--series", str(missing)],
    )
    assert result.exit_code != 0
    assert "找不到系列工程文件" in result.output
    # must not silently fall back to the bare seven-check result
    assert "素材文件全部存在" not in result.output
    assert "每条台词都有字幕" not in result.output

    result = runner.invoke(
        app,
        ["check", "draft", str(draft_dir), "--series", str(series_path)],
    )
    assert result.exit_code == 1
    assert "每条台词都有字幕" in result.output
    assert "缺失：" in result.output


def test_check_draft_series_option_defaults(tmp_path: Path, monkeypatch) -> None:
    project, series_path = _generated_ep01_project(tmp_path, monkeypatch)
    draft_dir = _export_ep01_draft(tmp_path, series_path)
    _delete_first_subtitle(draft_dir)

    runner = CliRunner()
    monkeypatch.chdir(project)
    result = runner.invoke(app, ["check", "draft", str(draft_dir)])
    assert result.exit_code == 1
    assert "每条台词都有字幕" in result.output

    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.chdir(empty)
    result = runner.invoke(app, ["check", "draft", str(draft_dir)])
    assert result.exit_code == 0, result.output
    assert "每条台词都有字幕" not in result.output


def test_generate_reports_actual_series_path(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DRAMASER_ASSETS", str(REPO_ROOT / "assets"))
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    result = runner.invoke(app, ["init", "--preset", "ayao", "proj"])
    assert result.exit_code == 0, result.output
    (tmp_path / "proj" / "series.yaml").rename(tmp_path / "proj" / "my_series.yaml")

    result = runner.invoke(
        app,
        ["generate", "ep01", "--provider", "replay", "--series", "proj/my_series.yaml"],
    )

    assert result.exit_code == 0, result.output
    assert "血缘已写入 proj/my_series.yaml" in result.output
    assert "血缘已写入 proj/series.yaml" not in result.output
    assert Series.load(tmp_path / "proj" / "my_series.yaml").shot("ep01_s01").lineage.run_id

    result = runner.invoke(app, ["init", "--preset", "ayao", "default-proj"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(
        app,
        ["generate", "ep01", "--provider", "replay", "--series", "default-proj/series.yaml"],
    )
    assert result.exit_code == 0, result.output
    assert "血缘已写入 default-proj/series.yaml" in result.output

"""generate renders a single-lane consistency report.

``generate`` only scores the locked lane of the generated episode; the report
must omit the unlocked columns and the cross-episode drift conclusion instead
of printing a fabricated ``0/3`` unlocked verdict.
"""

from __future__ import annotations

import sys
from pathlib import Path

from typer.testing import CliRunner

REPO_ROOT = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(REPO_ROOT / "src"))

from dramaser.cli import app  # noqa: E402
from dramaser.report import render_report  # noqa: E402
from dramaser.series import Episode, Series  # noqa: E402
from dramaser.storyboard import Lineage, Shot, ShotStatus  # noqa: E402


def _three_shot_series() -> Series:
    shots = []
    for index in range(1, 4):
        shots.append(
            Shot(
                id=f"ep01_s0{index}",
                characters=["ayao"],
                line=f"第{index}句台词",
                action="测试动作",
                camera="中景",
                duration_s=5.0,
                lineage=Lineage(
                    run_id="run-1",
                    provider="replay",
                    params_hash="hash",
                    judge_score=0.9,
                    status=ShotStatus.locked,
                ),
            )
        )
    return Series(
        title="单泳道测试",
        characters=[{"id": "ayao", "name": "阿瑶"}],
        episodes=[{"id": "ep01", "title": "第一集", "shots": shots}],
    )


def test_render_report_single_lane_omits_unscored_lane(tmp_path: Path) -> None:
    series = _three_shot_series()
    # only ep01 was generated; ep02 is present in the series but not scored
    series.episodes.append(
        Episode(id="ep02", title="第二集", shots=[Shot(id="ep02_s01", line="未生成")])
    )
    locked = {shot.id: shot for shot in series.episodes[0].shots}
    path = render_report(
        series,
        None,
        locked,
        tmp_path / "report.md",
        0.85,
        mode="live/replay",
    )
    text = path.read_text(encoding="utf-8")

    assert "无主体参考" not in text
    assert "跨集漂移" not in text
    assert "- | -" not in text
    assert "| 镜头 | 台词 | 锁定评分 | 状态 |" in text
    assert "dramaser 锁定：3/3 镜头通过一致性门。" in text
    assert "ep01_s01" in text
    assert "ep02_s01" not in text


def test_render_report_multi_lane_keeps_scored_drift_conclusion(tmp_path: Path) -> None:
    series = _three_shot_series()
    locked = {shot.id: shot for shot in series.episodes[0].shots}
    drift = {shot.id: shot.model_copy(deep=True) for shot in series.episodes[0].shots}
    for index, shot in enumerate(drift.values()):
        shot.lineage.judge_score = 0.9 if index == 0 else 0.5
        shot.lineage.status = ShotStatus.locked if index == 0 else ShotStatus.drifted

    path = render_report(
        series,
        drift,
        locked,
        tmp_path / "report.md",
        0.85,
        mode="replay",
    )
    text = path.read_text(encoding="utf-8")

    assert "无主体参考：2/3 镜头未过一致性门，跨集漂移。" in text


def test_generate_writes_single_lane_report(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DRAMASER_ASSETS", str(REPO_ROOT / "assets"))
    project = tmp_path / "proj"
    runner = CliRunner()
    result = runner.invoke(app, ["init", "--preset", "ayao", str(project)])
    assert result.exit_code == 0, result.output

    result = runner.invoke(
        app,
        [
            "generate",
            "ep01",
            "--provider",
            "replay",
            "--series",
            str(project / "series.yaml"),
        ],
    )
    assert result.exit_code == 0, result.output
    report = (project / "reports" / "consistency-ep01.md").read_text(encoding="utf-8")

    assert "无主体参考" not in report
    assert "跨集漂移" not in report
    assert "- | -" not in report
    assert "dramaser 锁定：3/3 镜头通过一致性门。" in report
    assert "ep01_s03" in report
    assert "ep02_s01" not in report


def test_generate_all_drifted_still_has_no_fake_unlocked_verdict(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("DRAMASER_ASSETS", str(REPO_ROOT / "assets"))
    project = tmp_path / "proj"
    runner = CliRunner()
    result = runner.invoke(app, ["init", "--preset", "ayao", str(project)])
    assert result.exit_code == 0, result.output
    series_path = project / "series.yaml"
    series_path.write_text(
        series_path.read_text(encoding="utf-8").replace(
            "consistency_threshold: 0.85", "consistency_threshold: 1.1"
        ),
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        ["generate", "ep01", "--provider", "replay", "--series", str(series_path)],
    )
    assert result.exit_code == 0, result.output
    report = (project / "reports" / "consistency-ep01.md").read_text(encoding="utf-8")

    assert "无主体参考" not in report
    assert "跨集漂移" not in report
    assert "0/3 镜头未过一致性门" not in report
    assert "dramaser 锁定：0/3 镜头通过一致性门。" in report

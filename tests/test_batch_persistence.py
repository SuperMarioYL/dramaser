"""Per-shot lineage persistence during batch runs.

A failure on shot k of generate/regen/check consistency must keep the lineage
of the shots completed before it: the paid assets are already on disk and the
project file must point at them instead of reverting to pending.
"""

from __future__ import annotations

import sys
from pathlib import Path

from typer.testing import CliRunner

REPO_ROOT = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(REPO_ROOT / "src"))

from dramaser.cli import app  # noqa: E402
from dramaser.providers.base import GenerationRequest, ReplayProvider  # noqa: E402
from dramaser.series import Series  # noqa: E402
from dramaser.storyboard import Lineage, Shot, ShotStatus  # noqa: E402


def _two_shot_series(*, drifted: bool = False) -> Series:
    shots = []
    for index, line in enumerate(("第一句台词", "第二句台词"), start=1):
        lineage = (
            Lineage(
                run_id="old-run",
                provider="replay",
                params_hash="old-hash",
                judge_score=0.2,
                status=ShotStatus.drifted,
            )
            if drifted
            else Lineage()
        )
        shots.append(
            Shot(
                id=f"ep01_s0{index}",
                characters=["ayao"],
                line=line,
                action="测试动作",
                camera="中景",
                duration_s=5.0,
                lineage=lineage,
            )
        )
    return Series(
        title="批次落盘测试",
        characters=[
            {
                "id": "ayao",
                "name": "阿瑶",
                "appearance_lock": {"脸型": "鹅蛋脸"},
                "reference_images": ["reference/ayao.png"],
            }
        ],
        episodes=[{"id": "ep01", "title": "第一集", "shots": shots}],
    )


def _failing_second_shot_factory(fail_shot_id: str):
    real = ReplayProvider()

    def factory(name: str):
        class StubProvider:
            name = "replay"

            def generate(self, request: GenerationRequest):
                if request.shot.id == fail_shot_id:
                    raise SystemExit(f"模拟生成失败：{fail_shot_id}")
                return real.generate(request)

        return StubProvider()

    return factory


def _save_project(tmp_path: Path, series: Series) -> Path:
    series_path = tmp_path / "project" / "series.yaml"
    series_path.parent.mkdir(parents=True, exist_ok=True)
    series.save(series_path)
    return series_path


def test_generate_persists_completed_shots_when_later_shot_fails(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("DRAMASER_ASSETS", str(REPO_ROOT / "assets"))
    series_path = _save_project(tmp_path, _two_shot_series())
    monkeypatch.setattr(
        "dramaser.cli.make_provider", _failing_second_shot_factory("ep01_s02")
    )

    result = CliRunner().invoke(
        app,
        ["generate", "ep01", "--provider", "replay", "--series", str(series_path)],
    )

    assert result.exit_code != 0
    loaded = Series.load(series_path)
    first = loaded.shot("ep01_s01")
    assert first.lineage.run_id
    assert first.lineage.provider == "replay"
    assert first.lineage.params_hash
    assert first.lineage.status == ShotStatus.locked
    assert (series_path.parent / first.lineage.asset).is_file()
    second = loaded.shot("ep01_s02")
    assert second.lineage.status == ShotStatus.pending
    assert second.lineage.run_id == ""


def test_generate_saves_both_shots_without_failure(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DRAMASER_ASSETS", str(REPO_ROOT / "assets"))
    series_path = _save_project(tmp_path, _two_shot_series())

    result = CliRunner().invoke(
        app,
        ["generate", "ep01", "--provider", "replay", "--series", str(series_path)],
    )

    assert result.exit_code == 0, result.output
    loaded = Series.load(series_path)
    for shot_id in ("ep01_s01", "ep01_s02"):
        shot = loaded.shot(shot_id)
        assert shot.lineage.status == ShotStatus.locked
        assert shot.lineage.run_id
        assert (series_path.parent / shot.lineage.asset).is_file()


def test_regen_persists_first_target_when_later_target_fails(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("DRAMASER_ASSETS", str(REPO_ROOT / "assets"))
    series_path = _save_project(tmp_path, _two_shot_series(drifted=True))
    monkeypatch.setattr(
        "dramaser.cli.make_provider", _failing_second_shot_factory("ep01_s02")
    )

    result = CliRunner().invoke(
        app,
        ["regen", "--provider", "replay", "--series", str(series_path)],
    )

    assert result.exit_code != 0
    loaded = Series.load(series_path)
    first = loaded.shot("ep01_s01")
    assert first.lineage.run_id != "old-run"
    assert first.lineage.status == ShotStatus.locked
    assert (series_path.parent / first.lineage.asset).is_file()
    second = loaded.shot("ep01_s02")
    assert second.lineage.run_id == "old-run"
    assert second.lineage.status == ShotStatus.drifted


def test_check_consistency_persists_judged_prefix_when_later_asset_missing(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("DRAMASER_ASSETS", str(REPO_ROOT / "assets"))
    series = _two_shot_series(drifted=True)
    series_path = _save_project(tmp_path, series)
    series_dir = series_path.parent
    real = ReplayProvider()
    for shot in series.all_shots():
        asset = series_dir / "runs" / "old-run" / f"{shot.id}.png"
        real.generate(
            GenerationRequest(
                shot=shot, series=series, out_path=asset, series_dir=series_dir
            )
        )
        shot.lineage.asset = f"runs/old-run/{shot.id}.png"
    series.save(series_path)
    # the second judged shot's asset disappears between save and check
    (series_dir / "runs" / "old-run" / "ep01_s02.png").unlink()

    result = CliRunner().invoke(
        app, ["check", "consistency", "--series", str(series_path)]
    )

    assert result.exit_code != 0
    loaded = Series.load(series_path)
    first = loaded.shot("ep01_s01")
    assert first.lineage.status == ShotStatus.locked
    assert first.lineage.judge_score is not None
    assert first.lineage.judge_score > 0.2
    second = loaded.shot("ep01_s02")
    assert second.lineage.status == ShotStatus.drifted
    assert second.lineage.judge_score == 0.2

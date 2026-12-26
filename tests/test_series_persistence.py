"""series.yaml persistence: atomic saves and lossless round-trips.

``series.yaml`` is the project's single source of truth (storyboard + character
locks + locked shot lineage). A failed save must never truncate it, and scalars
with backslash-escapes or newlines must survive save -> load.
"""

from __future__ import annotations

import errno
import hashlib
import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(REPO_ROOT / "src"))

from dramaser.series import Series, yaml_dump, yaml_load  # noqa: E402
from dramaser.storyboard import Lineage, Shot, ShotStatus  # noqa: E402


def _sample_series() -> Series:
    return Series(
        title="咖啡与晚风",
        genre="都市情感微短剧",
        characters=[
            {
                "id": "ayao",
                "name": "阿瑶",
                "appearance_lock": {"脸型": "鹅蛋脸"},
                "reference_images": ["reference/ayao.png"],
            }
        ],
        episodes=[
            {
                "id": "ep01",
                "title": "重逢",
                "shots": [
                    Shot(
                        id="ep01_s01",
                        characters=["ayao"],
                        line="三年了，这家店的灯还是没换过。",
                        action="雨夜便利店门口",
                        camera="中景",
                        duration_s=5.0,
                        lineage=Lineage(
                            run_id="run-abc",
                            provider="vidu",
                            params_hash="hash-123",
                            judge_score=0.97,
                            status=ShotStatus.locked,
                            asset="runs/run-abc/ep01_s01.mp4",
                        ),
                    )
                ],
            }
        ],
    )


def _updated_series() -> Series:
    updated = _sample_series()
    updated.title = "更新后的标题"
    updated.episodes[0].shots[0].action = "更新后的动作"
    updated.episodes[0].shots[0].lineage.run_id = "run-def"
    return updated


def _series_files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


def test_save_updates_document_and_leaves_no_temp_files(tmp_path: Path) -> None:
    path = tmp_path / "series.yaml"
    _sample_series().save(path)

    _updated_series().save(path)

    loaded = Series.load(path)
    assert loaded.title == "更新后的标题"
    shot = loaded.shot("ep01_s01")
    assert shot.action == "更新后的动作"
    assert shot.lineage.run_id == "run-def"
    assert shot.lineage.status == ShotStatus.locked
    assert _series_files(tmp_path) == ["series.yaml"]


@pytest.mark.parametrize("failure_point", ["fsync", "replace"])
def test_save_failure_keeps_original_byte_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_point: str
) -> None:
    path = tmp_path / "series.yaml"
    original = _sample_series()
    original.save(path)
    before = path.read_bytes()
    before_sha = hashlib.sha256(before).hexdigest()

    # an updated document larger than the 1 MiB volume the reproduction ran on
    updated = _updated_series()
    updated.episodes[0].shots[0].action = "镜" * (1024 * 1024)

    def fail(*args, **kwargs):
        if failure_point == "fsync":
            raise OSError(errno.ENOSPC, "No space left on device")
        raise OSError(errno.EIO, "injected replace failure")

    if failure_point == "fsync":
        monkeypatch.setattr(os, "fsync", fail)
    else:
        monkeypatch.setattr(os, "replace", fail)

    with pytest.raises(OSError):
        updated.save(path)

    assert path.read_bytes() == before
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before_sha
    reloaded = Series.load(path)
    assert reloaded.title == original.title
    shot = reloaded.shot("ep01_s01")
    assert shot.lineage.status == ShotStatus.locked
    assert shot.lineage.run_id == "run-abc"
    # the temp file is cleaned up on both failure paths
    assert _series_files(tmp_path) == ["series.yaml"]


def test_newline_scalars_survive_series_roundtrip(tmp_path: Path) -> None:
    doc = (
        "title: 换行测试\n"
        "episodes:\n"
        "  - id: ep01\n"
        '    title: "第一行\\n第二行"\n'
        "    shots:\n"
        "      - id: ep01_s01\n"
        "        line: 台词\n"
        '        action: "镜头一\\n镜头二"\n'
        "        duration_s: 5\n"
    )
    path = tmp_path / "series.yaml"
    path.write_text(doc, encoding="utf-8")

    loaded = Series.load(path)
    assert loaded.episodes[0].title == "第一行\n第二行"
    assert loaded.episodes[0].shots[0].action == "镜头一\n镜头二"

    loaded.save(path)
    reloaded = Series.load(path)
    assert reloaded.episodes[0].title == "第一行\n第二行"
    assert reloaded.episodes[0].shots[0].action == "镜头一\n镜头二"
    assert reloaded.model_dump() == loaded.model_dump()


def test_yaml_doc_with_escaped_backslash_path_and_newline(tmp_path: Path) -> None:
    text = yaml_dump({"line": "时间: C:\\new\\片头.png", "action": "镜头一\n镜头二"})
    assert yaml_load(text) == {
        "line": "时间: C:\\new\\片头.png",
        "action": "镜头一\n镜头二",
    }

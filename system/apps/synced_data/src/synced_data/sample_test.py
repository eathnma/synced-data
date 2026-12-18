from pathlib import Path

import pytest

from synced_data.sample import is_active


@pytest.fixture(autouse=True)
def _no_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SYNCED_DATA_SAMPLE", raising=False)


def _store(tmp_path: Path, config: str | None) -> tuple[Path, Path]:
    data_dir = tmp_path / "app"
    root = tmp_path / "store"
    data_dir.mkdir()
    root.mkdir()
    if config is not None:
        (root / "config.toml").write_text(config, encoding="utf-8")
    return data_dir, root


def test_sample_shows_when_there_is_no_store(tmp_path: Path) -> None:
    data_dir, root = _store(tmp_path, None)
    assert is_active(data_dir, root)


def test_sample_shows_while_the_store_names_no_source(tmp_path: Path) -> None:
    data_dir, root = _store(tmp_path, '[[applets]]\nid = "x"\n')
    assert is_active(data_dir, root)


def test_sample_goes_once_a_source_of_their_own_is_set_up(tmp_path: Path) -> None:
    data_dir, root = _store(tmp_path, '[[groups]]\nid = "email"\ntype = "email"\n')
    assert not is_active(data_dir, root)


def test_an_unreadable_store_counts_as_theirs(tmp_path: Path) -> None:
    data_dir, root = _store(tmp_path, "[[groups]\n")
    assert not is_active(data_dir, root)


def test_the_flag_file_and_the_override_win(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir, root = _store(tmp_path, '[[groups]]\nid = "email"\ntype = "email"\n')
    (data_dir / "sample-data").touch()
    assert is_active(data_dir, root)
    monkeypatch.setenv("SYNCED_DATA_SAMPLE", "0")
    assert not is_active(data_dir, root)

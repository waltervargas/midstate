from pathlib import Path

import pytest

from midstate.config import ConfigError, load_dir


def _write(d: Path, name: str, text: str) -> None:
    (d / name).write_text(text)


def test_joins_lists_from_two_files(tmp_path: Path) -> None:
    _write(tmp_path, "a.yaml", "datasets:\n  - name: tank/a\n")
    _write(tmp_path, "b.yaml", "datasets:\n  - name: tank/b\nusers:\n  - username: tm\n")
    desired = load_dir(tmp_path)
    assert [d.name for d in desired.datasets] == ["tank/a", "tank/b"]
    assert [u.username for u in desired.users] == ["tm"]


def test_unknown_top_level_key_names_file(tmp_path: Path) -> None:
    _write(tmp_path, "shares.yaml", "smb_sharez: []\n")
    with pytest.raises(ConfigError, match=r"shares\.yaml.*smb_sharez"):
        load_dir(tmp_path)


def test_validation_error_names_file(tmp_path: Path) -> None:
    _write(tmp_path, "datasets.yaml", "datasets:\n  - name: tank/a\n    recordsise: 1M\n")
    with pytest.raises(ConfigError, match=r"datasets\.yaml.*recordsise"):
        load_dir(tmp_path)


def test_cross_check_error_is_a_config_error(tmp_path: Path) -> None:
    _write(tmp_path, "s.yaml", "smb_shares:\n  - {name: tm, path: tank/none}\n")
    with pytest.raises(ConfigError, match="tank/none"):
        load_dir(tmp_path)


def test_empty_dir_is_empty_desired(tmp_path: Path) -> None:
    assert load_dir(tmp_path).datasets == []


def test_non_yaml_files_ignored(tmp_path: Path) -> None:
    _write(tmp_path, "README.md", "datasets: [nonsense\n")
    _write(tmp_path, "a.yml", "datasets:\n  - name: tank/a\n")
    assert [d.name for d in load_dir(tmp_path).datasets] == ["tank/a"]


def test_yaml_anchor_and_merge_work(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.yaml",
        "datasets:\n  - &b {name: tank/a, compression: lz4}\n  - {<<: *b, name: tank/b}\n",
    )
    names = [(d.name, d.compression) for d in load_dir(tmp_path).datasets]
    assert names == [("tank/a", "lz4"), ("tank/b", "lz4")]


def test_bad_yaml_names_file(tmp_path: Path) -> None:
    _write(tmp_path, "x.yaml", "datasets: [\n")
    with pytest.raises(ConfigError, match=r"x\.yaml"):
        load_dir(tmp_path)


def test_missing_dir_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="nope"):
        load_dir(tmp_path / "nope")

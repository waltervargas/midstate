import io
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import pytest

from midstate.cli import Connection, main
from midstate.ports import Middleware
from tests.fake_nas import FakeNas

YAML = """
datasets:
  - name: tank/backups
    encryption: {passphrase: {env: MIDSTATE_TEST_PW}}
  - name: tank/backups/timemachine
    recordsize: 1M
    quota: 2T
  - name: tank/backups/timemachine/macmini
    share_type: SMB
    owner: {user: tm-macmini, group: tm-macmini}
users:
  - username: tm-macmini
smb_shares:
  - name: timemachine-macmini
    path: tank/backups/timemachine/macmini
    purpose: TIMEMACHINE_SHARE
"""
KEY = "1-the-api-key-value"


@pytest.fixture
def conf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "nas.yaml").write_text(YAML)
    monkeypatch.setenv("MIDSTATE_TEST_PW", "a-long-passphrase")
    monkeypatch.setenv("MIDSTATE_HOST", "nas.example")
    monkeypatch.setenv("MIDSTATE_API_KEY", KEY)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    return tmp_path


def connector(
    fake: FakeNas, seen: list[Connection] | None = None
) -> Callable[[Connection], AbstractContextManager[Middleware]]:
    @contextmanager
    def connect(conn: Connection) -> Iterator[Middleware]:
        if seen is not None:
            seen.append(conn)
        yield fake

    return connect


def test_plan_exit_codes_0_2_1(conf: Path) -> None:
    fake = FakeNas(pools=["tank"], users=["tm-macmini"])
    assert main(["plan", str(conf)], connect=connector(fake)) == 2
    assert main(["apply", "--yes", str(conf)], connect=connector(fake)) == 0
    assert main(["plan", str(conf)], connect=connector(fake)) == 0
    assert main(["plan", str(conf)], connect=connector(FakeNas(pools=["tank"]))) == 1


def test_plan_output_lines(conf: Path, capsys: pytest.CaptureFixture[str]) -> None:
    main(["plan", str(conf)], connect=connector(FakeNas(pools=["tank"], users=["tm-macmini"])))
    out = capsys.readouterr().out.splitlines()
    assert (
        out[0] == "+ dataset tank/backups  encryption=true "
        "encryption_options={passphrase=<secret: env MIDSTATE_TEST_PW>} inherit_encryption=false"
    )
    assert out[1] == "+ dataset tank/backups/timemachine  quota=2T recordsize=1M"
    assert "+ setperm tank/backups/timemachine/macmini  group=tm-macmini user=tm-macmini" in out
    assert out[-1] == "5 to create, 0 to update, 0 problems, 0 not managed"


def test_plan_update_line(conf: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeNas(pools=["tank"], users=["tm-macmini"])
    main(["apply", "--yes", str(conf)], connect=connector(fake))
    fake.call("pool.dataset.update", "tank/backups/timemachine", {"quota": 2**40})
    capsys.readouterr()
    assert main(["plan", str(conf)], connect=connector(fake)) == 2
    assert "~ dataset tank/backups/timemachine  quota: 1T -> 2T" in capsys.readouterr().out


def test_apply_without_tty_and_yes_refuses(conf: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeNas(pools=["tank"], users=["tm-macmini"])
    assert main(["apply", str(conf)], connect=connector(fake)) == 1
    assert "no terminal" in capsys.readouterr().err
    assert fake.write_calls() == []


def test_apply_with_problems_refuses(conf: Path) -> None:
    fake = FakeNas(pools=["tank"])
    assert main(["apply", "--yes", str(conf)], connect=connector(fake)) == 1
    assert fake.write_calls() == []


def test_apply_yes_applies_and_second_plan_exits_0(
    conf: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeNas(pools=["tank"], users=["tm-macmini"])
    assert main(["apply", "--yes", str(conf)], connect=connector(fake)) == 0
    assert "applied 5 changes" in capsys.readouterr().out
    assert main(["apply", "--yes", str(conf)], connect=connector(fake)) == 0
    assert "no changes" in capsys.readouterr().out


def test_unlock_prints_unlocked(conf: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeNas(pools=["tank"], users=["tm-macmini"])
    main(["apply", "--yes", str(conf)], connect=connector(fake))
    fake.lock("tank/backups")
    capsys.readouterr()
    assert main(["unlock", str(conf), "tank/backups"], connect=connector(fake)) == 0
    assert "unlocked: tank/backups" in capsys.readouterr().out


def test_api_key_never_printed(conf: Path, capsys: pytest.CaptureFixture[str]) -> None:
    seen: list[Connection] = []
    fake = FakeNas(pools=["tank"], users=["tm-macmini"])
    main(["apply", "--yes", str(conf)], connect=connector(fake, seen))
    main(["plan", str(conf)], connect=connector(fake, seen))
    captured = capsys.readouterr()
    assert seen[0].api_key == KEY and seen[0].host == "nas.example"
    assert KEY not in captured.out + captured.err
    assert "a-long-passphrase" not in captured.out + captured.err
    assert KEY not in repr(seen[0])


def test_api_key_command(conf: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MIDSTATE_API_KEY")
    seen: list[Connection] = []
    main(
        ["--api-key-command", "printf 1-from-command", "plan", str(conf)],
        connect=connector(FakeNas(pools=["tank"], users=["tm-macmini"]), seen),
    )
    assert seen[0].api_key == "1-from-command"


def test_no_api_key_exits_1(
    conf: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("MIDSTATE_API_KEY")
    assert main(["plan", str(conf)], connect=connector(FakeNas(pools=["tank"]))) == 1
    assert "API key" in capsys.readouterr().err


def test_config_error_exits_1_with_file_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "bad.yaml").write_text("datasetz: []\n")
    assert (
        main(["--host", "h", "plan", str(tmp_path)], connect=connector(FakeNas(pools=["tank"])))
        == 1
    )
    assert "bad.yaml" in capsys.readouterr().err

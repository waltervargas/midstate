import pytest

from midstate.adapters.secrets import ProcessSecretSource
from midstate.model import CommandSecret, EnvSecret
from midstate.ports import SecretError


def test_command_secret_first_line() -> None:
    src = ProcessSecretSource()
    assert src.get(CommandSecret(command=["printf", "s3cret\\nsecond\\n"])) == "s3cret"


def test_command_secret_failure_names_argv_not_output() -> None:
    with pytest.raises(SecretError) as err:
        ProcessSecretSource().get(
            CommandSecret(command=["sh", "-c", "printf 's3%s' cret; printf 'oo%s' ps >&2; exit 1"])
        )
    assert "sh" in str(err.value)
    assert "exit 1" in str(err.value)
    assert "s3cret" not in str(err.value)
    assert "oops" not in str(err.value)


def test_command_secret_empty_output_fails() -> None:
    with pytest.raises(SecretError, match="nothing"):
        ProcessSecretSource().get(CommandSecret(command=["true"]))


def test_command_secret_missing_program_fails() -> None:
    with pytest.raises(SecretError, match="no-such-program"):
        ProcessSecretSource().get(CommandSecret(command=["no-such-program-xyz"]))


def test_command_runs_without_a_shell() -> None:
    assert ProcessSecretSource().get(CommandSecret(command=["echo", "$HOME"])) == "$HOME"


def test_env_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MIDSTATE_TEST_SECRET", "v")
    assert ProcessSecretSource().get(EnvSecret(env="MIDSTATE_TEST_SECRET")) == "v"


def test_env_secret_missing_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MIDSTATE_TEST_SECRET", raising=False)
    with pytest.raises(SecretError, match="MIDSTATE_TEST_SECRET"):
        ProcessSecretSource().get(EnvSecret(env="MIDSTATE_TEST_SECRET"))

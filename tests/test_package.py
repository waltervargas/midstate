from importlib.metadata import version

import midstate


def test_version_matches_distribution_metadata() -> None:
    assert midstate.__version__ == version("midstate")

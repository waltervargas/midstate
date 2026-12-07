from pathlib import Path

from midstate.config import load_dir
from midstate.plan import Problem, make_plan
from tests.fake_nas import FakeNas

EXAMPLE = Path(__file__).parent.parent / "examples" / "timemachine"


def test_examples_load_and_plan_on_empty_nas() -> None:
    plan = make_plan(load_dir(EXAMPLE), FakeNas(pools=["tank", "fast"]))
    problems = [(c.kind, c.name) for c in plan.changes if isinstance(c, Problem)]
    assert problems == [("user", "tm-macmini")]


def test_examples_plan_clean_with_the_user() -> None:
    plan = make_plan(load_dir(EXAMPLE), FakeNas(pools=["tank", "fast"], users=["tm-macmini"]))
    assert plan.exit_code() == 2

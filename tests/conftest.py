import pytest
from hypothesis import settings

from tests.helpers import Repo, greenhouse_files

settings.register_profile("deterministic", derandomize=True, deadline=None, max_examples=150)
settings.load_profile("deterministic")


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path / "repo")


@pytest.fixture
def greenhouse(repo):
    repo.files = greenhouse_files()
    return repo


@pytest.fixture
def polyglot(repo):
    from tests.helpers import polyglot_files

    repo.files = polyglot_files()
    return repo


@pytest.fixture
def seen():
    from tests.observe import capture

    with capture() as c:
        yield c

from pathlib import Path


def test_release_files_present():
    assert Path("Dockerfile").read_text().startswith("FROM")

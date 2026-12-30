from pathlib import Path

from dashboard.public import Limit
from deploy.huggingface.package import package


def test_public_package_excludes_local_services_and_credentials(tmp_path):
    folder = tmp_path / "space"
    package(folder)
    names = {str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()}
    assert {
        "Dockerfile",
        "README.md",
        "dashboard/public.py",
        "dashboard/app.js",
        "dashboard/trace.py",
    } <= names
    assert "dashboard/__main__.py" not in names
    assert all(
        Path(name).suffix not in (".db", ".key", ".pem", ".onnx", ".npy")
        for name in names
    )
    assert all(
        not name.startswith((".", "data/", "tests/", "LESSON_")) for name in names
    )


def test_quota_opens_after_window(monkeypatch):
    clock = iter([1, 1, 4, 11])
    monkeypatch.setattr("dashboard.public.monotonic", lambda: next(clock))
    quota = Limit(2, 10)
    assert [quota.allow() for _ in range(4)] == [True, True, False, True]

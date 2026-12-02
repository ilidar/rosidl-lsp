import pytest


@pytest.fixture(autouse=True)
def isolate_ros_environment(monkeypatch):
    monkeypatch.delenv("AMENT_PREFIX_PATH", raising=False)

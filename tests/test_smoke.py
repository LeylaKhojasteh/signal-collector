"""Basic smoke tests for the Signal Collector environment."""
import sys


def test_python_version():
    assert sys.version_info >= (3, 12)


def test_core_dependencies_importable():
    import dotenv  # noqa: F401
    import httpx  # noqa: F401
    import pytest  # noqa: F401
    import telethon  # noqa: F401


def test_package_dirs_importable():
    import src
    import src.collectors
    import src.database

"""Run the tests. Home Assistant 2026.12 must be imported before pytest's plugins."""
import sys
import homeassistant  # noqa: F401
import pytest
sys.exit(pytest.main(["tests", "-q", "-p", "no:cacheprovider", "--tb=short", *sys.argv[1:]]))

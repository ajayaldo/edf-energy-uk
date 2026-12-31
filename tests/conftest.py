import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent)); sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
import pytest
@pytest.fixture(autouse=True)
def _custom(enable_custom_integrations): yield
@pytest.fixture(scope="session")
def mock_bluetooth_adapters(): yield  # unused here; the stock one needs an older Bluetooth library

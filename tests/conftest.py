import pytest


@pytest.fixture(autouse=True)
def _custom(request, socket_enabled):
    request.getfixturevalue("enable_custom_integrations")
    yield


@pytest.fixture(name="mock_bluetooth_adapters", autouse=True)
def _no_bluetooth():
    """Фикстура пакета не подходит к версии habluetooth, здесь она не нужна."""
    yield

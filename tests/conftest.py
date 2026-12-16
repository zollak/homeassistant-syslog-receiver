"""Fixtures: custom integrations on, real sockets on loopback."""
import random, socket, pytest

@pytest.fixture(autouse=True)
def _custom(enable_custom_integrations): ...

@pytest.fixture(autouse=True)
def _sock(socket_enabled): ...

def _free(kind):
    rng = random.SystemRandom()
    for _ in range(200):
        port = rng.randint(20000, 32000)
        with socket.socket(socket.AF_INET, kind) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port

@pytest.fixture
def port():
    return _free(socket.SOCK_DGRAM)

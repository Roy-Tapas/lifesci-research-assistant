"""Fixtures for the PowerShell deployment-script tests (see ps_harness.py)."""

import pytest
from fakes.fake_google import FakeGoogle
from ps_harness import Sandbox


@pytest.fixture(scope="module")
def google():
    g = FakeGoogle()
    yield g
    g.close()


@pytest.fixture
def sb(tmp_path, google):
    google.reset()
    return Sandbox(tmp_path, google)

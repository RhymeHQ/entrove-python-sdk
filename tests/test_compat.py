"""The deprecated `rhyme` import name and `RHYME_*` environment variables keep working after the rename."""

from __future__ import annotations

import importlib
import sys
import tomllib
import warnings
from pathlib import Path

import pytest
from conftest import API_KEY, BASE_URL

import entrove
from entrove.testing import AsyncFakeEntrove, FakeEntrove


def _import_rhyme():
    for name in [m for m in sys.modules if m == "rhyme" or m.startswith("rhyme.")]:
        del sys.modules[name]
    return importlib.import_module("rhyme")


def test_importing_rhyme_warns_and_aliases_entrove():
    with pytest.warns(DeprecationWarning, match="now `entrove`"):
        rhyme = _import_rhyme()
    assert rhyme.Rhyme is entrove.Entrove
    assert rhyme.AsyncRhyme is entrove.AsyncEntrove
    assert rhyme.RhymeClient is entrove.EntroveClient
    assert rhyme.AsyncRhymeClient is entrove.AsyncEntroveClient
    assert rhyme.RhymeError is entrove.EntroveError
    assert set(entrove.__all__) <= set(rhyme.__all__)
    assert all(getattr(rhyme, name) is getattr(entrove, name) for name in entrove.__all__)


def test_rhyme_submodules_alias_entrove():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        _import_rhyme()
        testing = importlib.import_module("rhyme.testing")
        types = importlib.import_module("rhyme.types")
    assert testing.FakeRhyme is FakeEntrove
    assert testing.AsyncFakeRhyme is AsyncFakeEntrove
    assert types.Activity is entrove.Activity


def test_rhyme_error_catches_entrove_errors():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        rhyme = _import_rhyme()
    with pytest.raises(rhyme.RhymeError):
        raise entrove.APIConnectionError("down")


def test_rhyme_sdk_last_release_accepts_this_entrove_sdk():
    root = Path(__file__).parent.parent
    entrove_version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    rhyme_sdk = tomllib.loads((root / "packages/rhyme-sdk/pyproject.toml").read_text())["project"]
    assert rhyme_sdk["version"] == "0.2.0"  # its last release; it is archived after
    assert rhyme_sdk["dependencies"] == ["entrove-sdk>=0.2.0,<1"]
    assert (0, 2, 0) <= tuple(int(n) for n in entrove_version.split(".")) < (1,)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in ("ENTROVE_API_KEY", "ENTROVE_BASE_URL", "RHYME_API_KEY", "RHYME_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_legacy_env_vars_work_with_a_warning(clean_env):
    clean_env.setenv("RHYME_API_KEY", API_KEY)
    clean_env.setenv("RHYME_BASE_URL", BASE_URL)
    with pytest.warns(DeprecationWarning, match="is deprecated; set ENTROVE_") as record:
        client = entrove.Entrove()
    assert client.base_url == BASE_URL
    assert {str(w.message).split()[0] for w in record} == {"RHYME_API_KEY", "RHYME_BASE_URL"}
    assert all(w.filename == __file__ for w in record)  # points at the caller, not the SDK


def test_entrove_env_vars_win_without_a_warning(clean_env):
    clean_env.setenv("ENTROVE_API_KEY", API_KEY)
    clean_env.setenv("ENTROVE_BASE_URL", BASE_URL)
    clean_env.setenv("RHYME_API_KEY", "rhyme_ak1_ffffffff_old")
    clean_env.setenv("RHYME_BASE_URL", "https://old.example/api/agent/v1")
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        client = entrove.Entrove()
    assert client.base_url == BASE_URL

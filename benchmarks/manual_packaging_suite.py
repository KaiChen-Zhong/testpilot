"""Realistic engineer-written baseline test suite for PyPA packaging.utils."""

import pytest
from packaging.tags import Tag
from packaging.utils import (
    InvalidName,
    InvalidSdistFilename,
    InvalidWheelFilename,
    canonicalize_name,
    canonicalize_version,
    is_normalized_name,
    parse_sdist_filename,
    parse_wheel_filename,
)
from packaging.version import Version


def test_canonicalize_and_is_normalized():
    assert canonicalize_name("Django") == "django"
    assert canonicalize_name("oslo.concurrency") == "oslo-concurrency"
    assert canonicalize_name("a___b..c") == "a-b-c"
    assert is_normalized_name("requests") is True
    assert is_normalized_name("Django") is False
    with pytest.raises(InvalidName):
        canonicalize_name("bad name!", validate=True)


def test_canonicalize_version_basic():
    assert canonicalize_version("1.0.0") == "1"
    assert canonicalize_version("1.0.0", strip_trailing_zero=False) == "1.0.0"
    assert canonicalize_version(Version("2.1.0")) == "2.1"
    assert canonicalize_version("not-a-version") == "not-a-version"


def test_parse_wheel_filename_basic():
    name, ver, build, tags = parse_wheel_filename("foo-1.0-py3-none-any.whl")
    assert name == "foo"
    assert ver == Version("1.0")
    assert build == ()
    assert tags == frozenset({Tag("py3", "none", "any")})
    with pytest.raises(InvalidWheelFilename):
        parse_wheel_filename("foo-1.0.tar.gz")
    with pytest.raises(InvalidWheelFilename):
        parse_wheel_filename("foo-1.0.whl")


def test_parse_sdist_filename_basic():
    name, ver = parse_sdist_filename("foo-1.0.tar.gz")
    assert name == "foo"
    assert ver == Version("1.0")
    assert parse_sdist_filename("bar-2.3.zip") == ("bar", Version("2.3"))
    with pytest.raises(InvalidSdistFilename):
        parse_sdist_filename("bar-2.3.whl")
    with pytest.raises(InvalidSdistFilename):
        parse_sdist_filename("bar.tar.gz")

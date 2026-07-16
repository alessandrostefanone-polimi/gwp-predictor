import pytest

from epd_benchmark.http import PublicHttpClient


def test_public_client_rejects_non_https_and_unapproved_hosts():
    client = PublicHttpClient({"official.example"})

    with pytest.raises(ValueError, match="Only HTTPS"):
        client._validate_url("http://official.example/document.pdf")
    with pytest.raises(ValueError, match="not allowed"):
        client._validate_url("https://unofficial.example/document.pdf")


def test_public_client_accepts_allowlisted_official_host():
    client = PublicHttpClient({"official.example"})
    client._validate_url("https://official.example/document.pdf")

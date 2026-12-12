import pytest

from imga_audit_runner.urlcheck import is_public_url


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com",
        "HTTP://example.com.:80/x?q=a",
        "https://example.org:443",
        "https://1.1.1.1",
        "https://[2606:4700:4700::1111]/",
        "https://örnek.example",
    ],
)
def test_public(url):
    assert is_public_url(url)


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "ftp://example.com",
        "https:///x",
        "https://localhost.",
        "http://sub.LOCALHOST",
        "https://host.LOCAL",
        "http://a.internal.",
        "http://127.0.0.1",
        "http://169.254.169.254",
        "https://10.0.0.1",
        "https://100.64.0.1",
        "https://224.0.0.1",
        "http://[::]",
        "http://[::ffff:127.0.0.1]",
        "https://[fe80::1]",
        "http://2130706433",
        "https://127.1",
        "http://0x7f000001",
        "http://0177.0.0.1",
        "http://[::1]suffix:80",
        "http://a.example:0",
        "http://a.example:65536",
        "http://a.example:",
        "http://a.example:8080",
        "https://@example.com",
        "http://user:pass@example.com",
        "http://x\\example.com",
        "http://example.com\n",
        "https://bad..example",
        "https://example.org/" + "x" * 500,
    ],
)
def test_rejected(url):
    assert not is_public_url(url)

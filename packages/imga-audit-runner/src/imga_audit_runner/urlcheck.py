import ipaddress
import re
from urllib.parse import urlsplit

_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)


def is_public_url(value: object) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= 500:
        return False
    if "\\" in value or any(c.isspace() or not c.isprintable() for c in value):
        return False
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or parsed.username is not None:
            return False
        if not parsed.hostname or parsed.port not in {None, 80, 443}:
            return False
        host = parsed.hostname.removesuffix(".").encode("idna").decode("ascii").lower()
    except (ValueError, UnicodeError):
        return False
    if not re.fullmatch(r"(?:\[[^]]+]|[^:\[\]]+)(?::[0-9]+)?", parsed.netloc):
        return False
    if "%" in host or host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        # Browsers interpret numeric final labels as IPv4, including octal and hex forms.
        return (
            len(host) <= 253
            and all(_DNS_LABEL.fullmatch(label) for label in labels)
            and not re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]*)", labels[-1])
            and not parsed.netloc.startswith("[")
        )
    return address.is_global and not address.is_multicast and not address.is_reserved

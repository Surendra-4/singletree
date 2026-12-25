"""fetcher: download a URL and print how many bytes came back.

usage: python3 cli.py URL
"""

import socket
import sys
import urllib.parse
import urllib.request

import config
import defaults


def check_host(url):
    """Open and close a connection to the host, to fail early when it is down."""
    parts = urllib.parse.urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    with socket.create_connection((parts.hostname, port), timeout=config.connect_timeout()):
        pass


def fetch(url):
    """Return the body of the URL, trying again after a failed request."""
    request = urllib.request.Request(url, headers={"User-Agent": defaults.USER_AGENT})
    last_error = None
    for _ in range(config.max_retries()):
        try:
            with urllib.request.urlopen(request, timeout=config.request_timeout()) as response:
                return response.read()
        except OSError as error:
            last_error = error
    raise last_error


def main():
    url = sys.argv[1]
    check_host(url)
    print(len(fetch(url)))


if __name__ == "__main__":
    main()

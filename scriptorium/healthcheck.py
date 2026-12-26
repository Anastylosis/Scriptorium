"""What the image's HEALTHCHECK runs: is the status page answering?"""

import sys
import urllib.request

from . import config


def url(server):
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(server.host, server.host)
    return f"http://{f'[{host}]' if ':' in host else host}:{server.port}/healthz"


def main():
    # No proxy: HTTP_PROXY is for the outside, and would be asked for us.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url(config.from_env().server), timeout=5):
            return 0
    except (OSError, config.ConfigError) as e:
        print(e)
        return 1


if __name__ == "__main__":
    sys.exit(main())

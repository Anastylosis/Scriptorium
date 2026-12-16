"""The opener for requests that carry credentials.

urllib replays a redirected request with its headers, so a Stash or LLM
URL that answers 301 to another host would hand that host the API key.
Redirects that stay on the same host and port are still followed.
"""

import urllib.parse
import urllib.request

_PORTS = {"http": 80, "https": 443}


def _endpoint(url):
    u = urllib.parse.urlsplit(url)
    return u.hostname, u.port or _PORTS.get(u.scheme)


class _SameEndpointRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _endpoint(newurl) != _endpoint(req.full_url):
            # None leaves the 3xx to the caller as an HTTPError, which every
            # caller already reports as the failure it is.
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


OPENER = urllib.request.build_opener(_SameEndpointRedirects)

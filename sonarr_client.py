import http.client
import json
import urllib.parse
from typing import Any

from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential


class SonarrError(Exception):
    def __init__(self, status: int, content: bytes):
        super().__init__(f"API call failed with status: {status}, content: {content}")
        self.status = status


def _is_retryable(error: BaseException) -> bool:
    # Network errors (including timeouts) and server errors are usually temporary, e.g. while Sonarr restarts
    if isinstance(error, SonarrError):
        return error.status >= 500
    return isinstance(error, (OSError, http.client.HTTPException))


class SonarrClient:
    BASE_PATH = "/api/v3"
    TIMEOUT_SECONDS = 30

    def __init__(self, base_url, api_key):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    @retry(
        retry=retry_if_exception(_is_retryable),
        wait=wait_exponential(multiplier=1, min=5, max=120),
        stop=stop_after_attempt(5),
        reraise=True,
    )
    def call_endpoint(self, http_method: str, endpoint: str, params=None, json_data=None) -> Any:
        """Calls the Sonarr API and returns the parsed JSON response, or None if the response is empty"""
        parsed_url = urllib.parse.urlparse(f"{self.base_url}{self.BASE_PATH}{endpoint}")
        path = parsed_url.path
        if params:
            path += "?" + urllib.parse.urlencode(params)

        connection_class = http.client.HTTPSConnection if parsed_url.scheme == "https" else http.client.HTTPConnection
        conn = connection_class(parsed_url.netloc, timeout=self.TIMEOUT_SECONDS)

        # Send the key as a header rather than a query parameter so it doesn't end up in Sonarr or proxy logs
        headers = {"X-Api-Key": self.api_key, "Content-Type": "application/json"}
        body = json.dumps(json_data) if json_data is not None else None

        try:
            conn.request(http_method.upper(), path, body=body, headers=headers)
            response = conn.getresponse()
            content = response.read()
        finally:
            conn.close()

        if not 200 <= response.status < 300:
            raise SonarrError(response.status, content)

        return json.loads(content) if content else None

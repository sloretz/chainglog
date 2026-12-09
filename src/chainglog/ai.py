import os
import time
from typing import Optional

import keyring
from google import genai
from google.genai import errors

DEFAULT_MODEL = "gemini-4-hydrogen"


_PROMPT = """\
You are an experienced tech writer.
Summarize one commit message as a single line of reStructuredText suitable for a CHANGELOG.rst entry.

* Use active voice
* Be concise
* Preserve existing links
* Output a single line
* Always use two backticks for inline code formatting: ``foo.bar()``

Correct examples:

```
Add bool return to ``_base_logger`` function (`#24 <https://github.com/hazel/watership/issues/24>`_)
```

```
Workaround race condition when closing the socket (`#1337 <https://github.com/ros2/rclpy/issues/1337>`_)
```

```
Fix "TypeError: not enough arguments for format string" (`#632 <https://github.com/sloretz/lidar_viewer/issues/632>`_)
```

Summarize this commit message:
"""


def indent(text: str) -> str:
    """Return text with an indent on all lines."""
    four_spaces = "    "
    return four_spaces + text.replace("\n", f"\n{four_spaces}").strip()


class RetryTracker:
    """Tracks retry attempts and sleeps according to Gemini API errors."""

    def __init__(self, max_attempts: int = 5):
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self.max_attempts = max_attempts
        self.attempts = 0

    def __bool__(self) -> bool:
        return self.attempts < self.max_attempts

    def sleep_from_error(self, exc: errors.APIError) -> None:
        """Sleep based on error details if recoverable, otherwise re-raise."""
        self.attempts += 1
        if self.attempts >= self.max_attempts:
            raise exc

        if exc.code == 503:
            # Unavailable error
            sleep_seconds = self._get_retry_delay(exc)
            print(f"Model temporarily unavailable, sleeping for {sleep_seconds}")
            time.sleep(sleep_seconds)
            return

        if exc.code == 429:
            # Resource Exhausted error
            sleep_seconds = self._get_retry_delay(exc)
            if sleep_seconds == 0.0:
                # Probably out of quota for the day
                raise exc
            print(f"Quota exceeded. Retrying in {sleep_seconds} seconds...")
            time.sleep(sleep_seconds)
            return

        # Non-recoverable APIError
        raise exc

    @staticmethod
    def _get_retry_delay(exc: errors.APIError, default_delay: float = 30.0) -> float:
        """Parses retryDelay from Google RPC RetryInfo in APIError details."""
        try:
            for detail in exc.details["error"]["details"]:
                if detail.get("@type") == "type.googleapis.com/google.rpc.RetryInfo":
                    return float(str(detail["retryDelay"]).rstrip("s"))
        except (AttributeError, KeyError, TypeError, ValueError):
            pass
        return default_delay


class AI:
    """Handles interactions with the Gemini API."""

    def __init__(self, model: str = DEFAULT_MODEL, max_attempts: int = 5):
        api_key = self._get_gemini_api_key()
        # If api_key is None, genai will look for a GEMINI_API_KEY env var
        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.max_attempts = max_attempts

    @staticmethod
    def _get_gemini_api_key() -> Optional[str]:
        if "GEMINI_API_KEY" in os.environ:
            return os.environ["GEMINI_API_KEY"]
        return keyring.get_password("chainglogs", "gemini-api-key")

    def summarize_commit(self, message: str) -> str:
        prompt = _PROMPT + message
        print(f"Summarizing commit")
        print(indent(message))

        retry = RetryTracker(self.max_attempts)
        while retry:
            try:
                response = self.client.models.generate_content(
                    model=self.model, contents=prompt
                )
                summary = response.text.strip()
                print(f"Summary")
                print(indent(summary))
                return summary
            except errors.APIError as e:
                retry.sleep_from_error(e)

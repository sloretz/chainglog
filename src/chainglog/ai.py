from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from typing import TypeVar

import httpx
import keyring
from google import genai
from google.genai import errors, types
from keyring.errors import KeyringError

from .models import ChainglogError, MissingApiKeyError

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gemini-4-hydrogen"
DECISION_MODEL = "gemini-decision-1"
DECISIONS_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/decisions"
SUMMARY_MAX_ATTEMPTS = 3

_T = TypeVar("_T")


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


_DECISION_RUBRIC = """\
Formatting requirements for a single CHANGELOG.rst bullet body:
- Active voice and concise single line
- Inline code MUST use double backticks like ``foo.bar()`` (NEVER single backticks like `foo.bar()` or triple backticks like ```foo```)
- Links MUST use reStructuredText like `` `#24 <https://...>`_ `` (NEVER Markdown links like `[#24](https://...)`)
- NO leading bullet (`* ` or `- `) and NO conversational preamble (like `Here is the summary:`)
"""


def indent(text: str) -> str:
    """Return text with an indent on all lines."""
    four_spaces = "    "
    return four_spaces + text.replace("\n", f"\n{four_spaces}").strip()


def _validate_summary_deterministically(summary: str) -> str | None:
    """Run fast deterministic formatting checks before consulting the decision model."""
    if not summary:
        return "The output is empty. Provide one concise line of reStructuredText."
    if "\n" in summary or "\r" in summary:
        return "The output contains newlines. Combine it into a single line of reStructuredText."
    if summary.startswith(("*", "-")):
        return "The output starts with '*' or '-'. Omit the bullet prefix."
    return None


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
            logger.warning(
                "Model temporarily unavailable, sleeping for %s", sleep_seconds
            )
            time.sleep(sleep_seconds)
            return

        if exc.code == 429:
            # Resource Exhausted error
            sleep_seconds = self._get_retry_delay(exc)
            if sleep_seconds == 0.0:
                # Probably out of quota for the day
                raise exc
            logger.warning("Quota exceeded. Retrying in %s seconds...", sleep_seconds)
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

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        api_key: str | None = None,
        max_attempts: int = 5,
        max_format_attempts: int = SUMMARY_MAX_ATTEMPTS,
    ):
        if max_format_attempts < 1:
            raise ValueError("max_format_attempts must be at least 1")
        resolved_key = api_key or self._get_gemini_api_key()
        if not resolved_key:
            raise MissingApiKeyError(
                "Gemini API key not found. Pass api_key, set GEMINI_API_KEY, "
                "or store it in keyring ('chainglogs' / 'gemini-api-key')."
            )
        self._api_key = resolved_key
        self.client = genai.Client(api_key=resolved_key)
        self.model = model or DEFAULT_MODEL
        self.max_attempts = max_attempts
        self.max_format_attempts = max_format_attempts

    @staticmethod
    def _get_gemini_api_key() -> str | None:
        env_key = os.environ.get("GEMINI_API_KEY")
        if env_key:
            return env_key.strip()
        for service in ("chainglogs", "chainglog"):
            try:
                key = keyring.get_password(service, "gemini-api-key")
            except KeyringError:
                key = None
            if key:
                return key.strip()
        return None

    def _call_with_retry(self, fn: Callable[[], _T]) -> _T:
        retry = RetryTracker(self.max_attempts)
        while retry:
            try:
                return fn()
            except errors.APIError as e:
                retry.sleep_from_error(e)

    def _check_format_with_decision_model(self, summary: str) -> str | None:
        payload = {
            "model": DECISION_MODEL,
            "input": [
                {
                    "type": "text",
                    "text": f"{_DECISION_RUBRIC}\nCandidate line:\n{summary}",
                }
            ],
            "questions": {
                "formatted_correctly": {
                    "type": "choice",
                    "instructions": (
                        "Is the Candidate line properly formatted according to all "
                        "CHANGELOG.rst reStructuredText rules?"
                    ),
                    "criteria": {
                        "yes": (
                            "Concise active-voice single line; uses double backticks "
                            "(``code``) for inline code and reST links (`label <url>`_); "
                            "no Markdown single backticks (`code`), Markdown links "
                            "([text](url)), ``` code fences, leading bullets, or "
                            "conversational preamble."
                        ),
                        "no": (
                            "Uses Markdown single backticks (`code`), Markdown links "
                            "([text](url)), ``` code fences, leading bullets, "
                            "conversational preamble, or violates the formatting rules."
                        ),
                    },
                }
            },
        }

        def _post() -> dict:
            resp = httpx.post(
                DECISIONS_ENDPOINT,
                headers={"x-goog-api-key": self._api_key},
                json=payload,
                timeout=30.0,
            )
            errors.APIError.raise_for_response(resp)
            return resp.json()

        data = self._call_with_retry(_post)
        ans = (data.get("answers") or {}).get("formatted_correctly") or {}
        if ans.get("choice") == "yes":
            return None
        return (
            "The formatting check failed. Use concise active voice, double backticks "
            "(``code``) instead of single backticks or code fences, reST links "
            "(`label <url>`_) instead of Markdown links, and no preamble."
        )

    def _validate_summary_format(self, summary: str) -> str | None:
        issue = _validate_summary_deterministically(summary)
        if issue is not None:
            return issue
        return self._check_format_with_decision_model(summary)

    def summarize_commit(self, message: str) -> str:
        prompt = _PROMPT + message
        logger.info("Summarizing commit\n%s", indent(message))

        contents: list[types.Content] = [
            types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
        ]
        issue: str | None = None
        for attempt in range(1, self.max_format_attempts + 1):
            response = self._call_with_retry(
                lambda c=contents: self.client.models.generate_content(
                    model=self.model, contents=c
                )
            )
            summary = (response.text or "").strip()
            issue = self._validate_summary_format(summary)
            if issue is None:
                logger.info("Summary\n%s", indent(summary))
                return summary

            if attempt < self.max_format_attempts:
                logger.warning(
                    "Summary failed formatting check (%d/%d): %s",
                    attempt,
                    self.max_format_attempts,
                    issue,
                )
                contents.append(
                    types.Content(
                        role="model",
                        parts=[types.Part.from_text(text=summary or "(empty)")],
                    )
                )
                contents.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_text(
                                text=(
                                    f"Your previous response is not formatted correctly: "
                                    f"{issue}\n"
                                    "Output ONLY the corrected single line of reStructuredText."
                                )
                            )
                        ],
                    )
                )

        raise ChainglogError(
            f"Failed to produce a valid summary after "
            f"{self.max_format_attempts} attempts: {issue}"
        )

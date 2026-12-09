"""Gemini AI commit summarization for chainglog."""

from __future__ import annotations

import os
import random
import time
from collections.abc import Callable, Sequence

import keyring
from catkin_pkg.changelog_generator_vcs import LogEntry
from google import genai
from google.genai import errors
from keyring.errors import KeyringError

from .models import MissingApiKeyError, SummarizedEntry
from .vcs import VCS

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


def _clean_summary_line(raw_text: str | None, fallback_msg: str) -> str:
    """Normalize model output into a single CHANGELOG bullet body."""
    text = (raw_text or "").strip()
    if text:
        # Collapse accidental multi-line responses to a single bullet line
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        text = " ".join(lines)
        if text.startswith(("* ", "- ")):
            text = text[2:].strip()
    if not text:
        first_line = (
            fallback_msg.strip().splitlines()[0] if fallback_msg.strip() else ""
        )
        return first_line or "Update package"
    return text


class AI:
    """Handles interactions with the Gemini API."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str = DEFAULT_MODEL,
        models: Sequence[str] | None = None,
        verbose: bool = True,
        max_retries: int = 5,
    ):
        resolved_key = api_key or self._get_gemini_api_key()
        if not resolved_key:
            raise MissingApiKeyError(
                "Gemini API key not found. Pass api_key, set GEMINI_API_KEY, "
                "or store it in keyring ('chainglogs' / 'gemini-api-key')."
            )
        self.client = genai.Client(api_key=resolved_key)
        if models is not None:
            model_list = [m for m in models if m]
            if not model_list:
                raise ValueError("models sequence must not be empty")
            self._acceptable_models = model_list
        else:
            self._acceptable_models = [model or DEFAULT_MODEL]
        self.model = self._acceptable_models[0]
        self.verbose = verbose
        self.max_retries = max_retries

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

    def summarize_commit(self, message: str) -> str:
        prompt = _PROMPT + message
        if self.verbose:
            print("Summarizing commit")
            print(indent(message))

        attempts = 0
        while True:
            chosen_model = (
                self._acceptable_models[0]
                if len(self._acceptable_models) == 1
                else random.choice(self._acceptable_models)
            )
            try:
                response = self.client.models.generate_content(
                    model=chosen_model,
                    contents=prompt,
                )
                summary = _clean_summary_line(response.text, message)
                if self.verbose:
                    print("Summary")
                    print(indent(summary))
                return summary
            except errors.APIError as e:
                attempts += 1
                if e.code == 503 and attempts <= self.max_retries:
                    sleep_seconds = self._get_retry_delay(e)
                    if self.verbose:
                        print(
                            f"Model temporarily unavailable, sleeping for {sleep_seconds}"
                        )
                    time.sleep(sleep_seconds)
                    continue
                if e.code == 429 and attempts <= self.max_retries:
                    sleep_seconds = self._get_retry_delay(e)
                    if sleep_seconds == 0.0:
                        raise
                    if self.verbose:
                        print(f"Quota exceeded. Retrying in {sleep_seconds} seconds...")
                    time.sleep(sleep_seconds)
                    continue
                raise

    def summarize_commits(
        self,
        entries: Sequence[LogEntry],
        vcs: VCS,
        on_progress: Callable[[int, int, LogEntry, str], None] | None = None,
    ) -> list[SummarizedEntry]:
        """Summarize multiple commit log entries in order."""
        total = len(entries)
        summaries: list[SummarizedEntry] = []
        for idx, entry in enumerate(entries, start=1):
            linked_msg = vcs.format_log_message(entry.msg)
            summary = self.summarize_commit(linked_msg)
            summaries.append(SummarizedEntry(entry=entry, summary=summary))
            if on_progress is not None:
                on_progress(idx, total, entry, summary)
        return summaries

    @staticmethod
    def _get_retry_delay(exc: errors.APIError) -> float:
        """Parse retryDelay from the APIError response details."""
        default_delay = 30.0
        details = getattr(exc, "details", None)
        if not isinstance(details, dict):
            return default_delay
        error_details = (details.get("error") or {}).get("details") or []
        for detail in error_details:
            if (
                isinstance(detail, dict)
                and detail.get("@type") == "type.googleapis.com/google.rpc.RetryInfo"
            ):
                delay_str = str(detail.get("retryDelay", "30s"))
                try:
                    return float(delay_str.rstrip("s"))
                except ValueError:
                    return default_delay
        return default_delay

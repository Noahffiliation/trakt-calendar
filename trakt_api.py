"""
Trakt API Client for fetching watchlist, watched progress, hidden shows, and show episode release data.
Includes automatic rate-limiting retry handling, request pacing, and local caching for show data.
"""

import contextlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import requests

logger = logging.getLogger(__name__)


def _match_env_key(stripped: str, updates: dict[str, str]) -> tuple[str, str] | None:
    for key, val in updates.items():
        if stripped.startswith((f"{key}=", f"{key} =")):
            return key, val
    return None


def _replace_env_lines(lines: list[str], updates: dict[str, str]) -> tuple[list[str], set[str]]:
    updated_keys: set[str] = set()
    new_lines: list[str] = []

    for line in lines:
        match = _match_env_key(line.strip(), updates)
        if match is not None:
            key, val = match
            new_lines.append(f"{key}={val}\n")
            updated_keys.add(key)
        else:
            new_lines.append(line)

    return new_lines, updated_keys


def _append_missing_keys(
    lines: list[str], updates: dict[str, str], updated_keys: set[str]
) -> list[str]:
    result = list(lines)
    missing_items = [f"{k}={v}\n" for k, v in updates.items() if k not in updated_keys]
    if not missing_items:
        return result

    if result and not result[-1].endswith("\n"):
        result[-1] += "\n"
    result.extend(missing_items)
    return result


def _write_env_atomic(path: Path, lines: list[str]) -> None:
    tmp_path = Path(f"{path}.tmp")
    mode = 0o600
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        # File does not exist or stat failed; default to secure 0o600
        mode = 0o600
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(tmp_path, flags, mode)
    try:
        content = "".join(lines).encode("utf-8")
        os.write(fd, content)
    finally:
        os.close(fd)
    with contextlib.suppress(OSError):
        # Ignore chmod errors on systems or filesystems that do not support it (e.g. Windows)
        os.chmod(tmp_path, mode)
    os.replace(tmp_path, path)


def update_env_file(
    env_file_path: str | Path,
    updates: dict[str, str],
    create_if_missing: bool = False,
) -> bool:
    """Updates key-value pairs in an environment (.env) file while preserving existing comments and ordering."""
    path = Path(env_file_path)
    if not path.exists():
        if not create_if_missing:
            return False
        _write_env_atomic(path, [f"{k}={v}\n" for k, v in updates.items()])
        return True

    with open(path, encoding="utf-8") as f:
        lines = f.readlines()

    new_lines, updated_keys = _replace_env_lines(lines, updates)
    final_lines = _append_missing_keys(new_lines, updates, updated_keys)
    _write_env_atomic(path, final_lines)
    return True


TRAKT_API_URL = "https://api.trakt.tv"
TRAKT_AUTH_URL = "https://auth.trakt.tv"
TRAKT_DEFAULT_REDIRECT_URI = "urn:ietf:wg:oauth:2.0:oob"
CONTENT_TYPE_JSON = "application/json"
CACHE_FILE = ".show_cache.json"
CACHE_TTL_HOURS = 24  # Cache ended/known show season data for 24 hours


REFRESHED_TOKENS_FILE = ".trakt_refreshed_tokens.json"


def build_oauth_headers(client_id: str) -> dict[str, str]:
    """Build standard Trakt headers for OAuth requests."""
    return {
        "Content-Type": CONTENT_TYPE_JSON,
        "Accept": CONTENT_TYPE_JSON,
        "trakt-api-version": "2",
        "trakt-api-key": client_id,
    }


def build_refresh_token_payload(
    client_id: str,
    refresh_token: str,
    client_secret: str | None = None,
    redirect_uri: str | None = None,
) -> dict[str, str]:
    """Build JSON payload for Trakt OAuth refresh token exchange."""
    resolved_redirect = (
        redirect_uri or os.getenv("TRAKT_REDIRECT_URI") or TRAKT_DEFAULT_REDIRECT_URI
    )
    payload: dict[str, str] = {
        "refresh_token": refresh_token,
        "client_id": client_id,
        "redirect_uri": resolved_redirect,
        "grant_type": "refresh_token",
    }
    if client_secret:
        payload["client_secret"] = client_secret
    return payload


class TraktAPIError(Exception):
    """Custom exception for Trakt API errors."""

    pass


def _is_last_page(headers, page: int, item_count: int, limit: int) -> bool:
    total_pages_header = headers.get("X-Pagination-Page-Count")
    if total_pages_header and total_pages_header.isdigit():
        return page >= int(total_pages_header)
    return item_count < limit


def _is_rate_limited(response: requests.Response) -> bool:
    if response.status_code == 429:
        return True
    if response.status_code != 200:
        text_lower = response.text.lower()
        return "rate limited" in text_lower or "cloudflare" in text_lower
    return False


def _get_retry_wait_sec(response: requests.Response, attempt: int) -> int:
    retry_after = response.headers.get("Retry-After")
    if retry_after and retry_after.isdigit():
        return int(retry_after) + 1
    return attempt * 2


def _make_http_request(
    method: str,
    url: str,
    headers: dict,
    params: dict | None,
    session: requests.Session | None = None,
) -> requests.Response:
    requester = session if session is not None else requests
    if method.upper() == "GET":
        return requester.get(url, headers=headers, params=params, timeout=30)
    return requester.request(method, url, headers=headers, params=params, timeout=30)


def _handle_page_error(response, endpoint: str, raise_on_error: bool):
    if raise_on_error:
        raise TraktAPIError(f"Trakt API error {response.status_code}: {response.text}")
    logger.warning(f"Could not fetch {endpoint} ({response.status_code}): {response.text}")


def _extract_hidden_show_ids(items: Any) -> set[int]:
    if not isinstance(items, list):
        return set()
    ids: set[int] = set()
    for item in items:
        trakt_id = item.get("show", {}).get("ids", {}).get("trakt")
        if trakt_id:
            ids.add(trakt_id)
    return ids


class TraktClient:
    def __init__(
        self,
        client_id: str,
        access_token: str | None = None,
        username: str | None = None,
        client_secret: str | None = None,
        refresh_token: str | None = None,
        base_url: str = TRAKT_API_URL,
        cache_file: str = CACHE_FILE,
        refreshed_tokens_file: str = REFRESHED_TOKENS_FILE,
        env_file: str | None = None,
        session: requests.Session | None = None,
    ):
        if not client_id:
            raise ValueError("Trakt Client ID is required.")

        self.client_id = client_id
        self.access_token = access_token
        self.username = username
        self.client_secret = client_secret or os.getenv("TRAKT_CLIENT_SECRET")
        self.refresh_token = refresh_token or os.getenv("TRAKT_REFRESH_TOKEN")
        self.base_url = base_url.rstrip("/")
        self.auth_url = os.getenv("TRAKT_AUTH_URL", TRAKT_AUTH_URL).rstrip("/")
        self.redirect_uri = os.getenv("TRAKT_REDIRECT_URI", TRAKT_DEFAULT_REDIRECT_URI)
        self.cache_file = cache_file
        self.refreshed_tokens_file = refreshed_tokens_file
        self.env_file: str | None
        if env_file is not None:
            self.env_file = env_file
        elif os.getenv("ENV_FILE"):
            self.env_file = os.getenv("ENV_FILE")
        elif not os.getenv("PYTEST_CURRENT_TEST") and os.path.exists(".env"):
            self.env_file = ".env"
        else:
            self.env_file = None
        self.session = session or requests.Session()
        self._show_cache = self._load_cache()
        self._refresh_failed = False

    def _get_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": CONTENT_TYPE_JSON,
            "trakt-api-version": "2",
            "trakt-api-key": self.client_id,
        }
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        return headers

    def _save_refreshed_tokens(self):
        """Saves refreshed tokens to a temporary JSON file, updates .env if present, and GitHub Actions output if present."""
        if not self.access_token or not self.refresh_token:
            return

        token_data = {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
        }

        try:
            with open(self.refreshed_tokens_file, "w", encoding="utf-8") as f:
                json.dump(token_data, f)
            with contextlib.suppress(OSError):
                os.chmod(self.refreshed_tokens_file, 0o600)
        except Exception as e:
            logger.warning(
                f"Could not save refreshed tokens to '{self.refreshed_tokens_file}': {e}"
            )

        if self.env_file and os.path.exists(self.env_file):
            try:
                update_env_file(
                    self.env_file,
                    {
                        "TRAKT_ACCESS_TOKEN": self.access_token,
                        "TRAKT_REFRESH_TOKEN": self.refresh_token,
                    },
                )
                logger.info(f"Updated refreshed tokens in '{self.env_file}'.")
            except Exception as e:
                logger.warning(f"Could not update tokens in '{self.env_file}': {e}")

        github_output = os.getenv("GITHUB_OUTPUT")
        if github_output and os.path.exists(github_output):
            try:
                with open(github_output, "a", encoding="utf-8") as f:
                    f.write(f"refreshed_access_token={self.access_token}\n")
                    f.write(f"refreshed_refresh_token={self.refresh_token}\n")
                    f.write("tokens_refreshed=true\n")
            except Exception as e:
                logger.warning(f"Could not write to GITHUB_OUTPUT: {e}")

    def _apply_refreshed_tokens(self, data: dict[str, Any]) -> bool:
        new_access_token = data.get("access_token")
        new_refresh_token = data.get("refresh_token")
        if not new_access_token or not new_refresh_token:
            self._refresh_failed = True
            logger.warning(
                "Automatic token refresh returned an incomplete token response; keeping existing credentials."
            )
            return False
        self.access_token = new_access_token
        self.refresh_token = new_refresh_token
        self._refresh_failed = False
        logger.info("✅ Successfully refreshed Trakt OAuth access token!")
        self._save_refreshed_tokens()
        return True

    def _handle_refresh_error(self, response: requests.Response) -> None:
        self._refresh_failed = True
        logger.warning(f"Automatic token refresh failed ({response.status_code}): {response.text}")
        if response.status_code in (400, 401):
            logger.warning(
                "Trakt OAuth refresh token is invalid or expired. "
                "Re-authenticate by running: uv run auth.py"
            )

    def _try_refresh_token(self) -> bool:
        """Attempt to automatically refresh access token if refresh_token is present."""
        if self._refresh_failed or not self.refresh_token:
            return False

        logger.info(
            "Encountered 401 Unauthorized. Attempting automatic Trakt OAuth token refresh..."
        )
        try:
            requester = self.session if self.session is not None else requests
            response = requester.post(
                f"{self.auth_url}/oauth/token",
                json=build_refresh_token_payload(
                    client_id=self.client_id,
                    refresh_token=self.refresh_token,
                    client_secret=self.client_secret,
                    redirect_uri=self.redirect_uri,
                ),
                headers=build_oauth_headers(self.client_id),
                timeout=30,
            )
            if response.status_code == 200:
                return self._apply_refreshed_tokens(response.json())
            self._handle_refresh_error(response)
            return False
        except Exception as e:
            self._refresh_failed = True
            logger.warning(f"Error during automatic token refresh: {e}")
            return False

    def _load_cache(self) -> dict[str, Any]:
        if os.path.exists(self.cache_file):
            try:
                with open(self.cache_file, encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.warning(f"Could not load cache file '{self.cache_file}': {e}")
        return {}

    def _save_cache(self):
        try:
            tmp_file = f"{self.cache_file}.tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(self._show_cache, f)
            os.replace(tmp_file, self.cache_file)
        except Exception as e:
            logger.warning(f"Could not save cache file '{self.cache_file}': {e}")

    def _request_with_retry(
        self, method: str, url: str, params: dict[str, Any] | None = None, max_retries: int = 5
    ) -> requests.Response:
        """Execute HTTP request with automatic retry logic for 401 auth refresh, rate limits (429) & Cloudflare pacing."""
        refreshed_attempted = False
        retries = max(1, max_retries)
        response: requests.Response | None = None

        for attempt in range(1, retries + 1):
            headers = self._get_headers()
            response = _make_http_request(method, url, headers, params, session=self.session)

            if response.status_code == 401 and not refreshed_attempted and not self._refresh_failed:
                refreshed_attempted = True
                if self._try_refresh_token():
                    continue

            if _is_rate_limited(response):
                wait_sec = _get_retry_wait_sec(response, attempt)
                logger.warning(
                    f"Rate limited by Trakt API (Status {response.status_code}). Waiting {wait_sec}s before retry {attempt}/{retries}..."
                )
                time.sleep(wait_sec)
                continue

            return response

        if response is None:
            headers = self._get_headers()
            response = _make_http_request(method, url, headers, params, session=self.session)

        return response

    def _get_user_endpoint(self, sync_path: str, user_path: str) -> str:
        if self.access_token:
            return f"{self.base_url}/{sync_path}"
        if self.username:
            return f"{self.base_url}/users/{self.username}/{user_path}"
        raise ValueError("Either access_token or username must be provided.")

    def _fetch_paginated_list(
        self,
        endpoint: str,
        raise_on_error: bool = True,
        extra_params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page = 1
        limit = 100

        while True:
            logger.info(f"Fetching page {page} from {endpoint}")
            params: dict[str, Any] = {"extended": "full", "page": page, "limit": limit}
            if extra_params:
                params.update(extra_params)
            response = self._request_with_retry("GET", endpoint, params=params)

            if response.status_code != 200:
                _handle_page_error(response, endpoint, raise_on_error)
                break

            data = response.json()
            if not isinstance(data, list):
                break

            items.extend(data)

            if _is_last_page(response.headers, page, len(data), limit):
                break

            page += 1

        return items

    def get_watchlist(self, item_type: str | None = None) -> list[dict[str, Any]]:
        """Fetch all watchlist items for the user with pagination."""
        sync_path = f"sync/watchlist/{item_type}" if item_type else "sync/watchlist"
        user_path = f"watchlist/{item_type}" if item_type else "watchlist"
        endpoint = self._get_user_endpoint(sync_path, user_path)
        return self._fetch_paginated_list(endpoint, raise_on_error=True)

    def get_watched_shows(self) -> list[dict[str, Any]]:
        """Fetch watched shows (including per-season/episode progress and specials) for the user with pagination."""
        endpoint = self._get_user_endpoint("sync/watched/shows", "watched/shows")
        return self._fetch_paginated_list(
            endpoint,
            raise_on_error=False,
            extra_params={"extended": "full,progress", "specials": "true"},
        )

    def get_watched_movies(self) -> list[dict[str, Any]]:
        """Fetch watched movies for the user with pagination."""
        endpoint = self._get_user_endpoint("sync/watched/movies", "watched/movies")
        return self._fetch_paginated_list(endpoint, raise_on_error=False)

    def get_hidden_show_ids(self) -> set[int]:
        """Fetch set of show Trakt IDs that have been dropped or hidden by the user."""
        if not self.access_token:
            logger.warning(
                "Trakt OAuth access token (TRAKT_ACCESS_TOKEN) not provided. "
                "Filtering dropped/hidden shows requires OAuth token authentication. "
                "Skipping hidden shows lookup."
            )
            return set()

        sections = [
            "progress_watched",
            "progress_watched_reset",
            "calendar",
            "dropped",
            "recommendations",
        ]
        hidden_ids: set[int] = set()

        for section in sections:
            endpoint = f"{self.base_url}/users/hidden/{section}"
            params = {"type": "show", "limit": 100}
            try:
                response = self._request_with_retry("GET", endpoint, params=params)
                if response.status_code == 401 and self._refresh_failed:
                    break
                if response.status_code == 200:
                    hidden_ids.update(_extract_hidden_show_ids(response.json()))
            except Exception as e:
                logger.debug(f"Could not fetch hidden section '{section}': {e}")

        logger.info(f"Retrieved {len(hidden_ids)} hidden/dropped show ID(s).")
        return hidden_ids

    def get_show_seasons_with_episodes(
        self, show_id: str | int, show_status: str | None = None
    ) -> list[dict[str, Any]]:
        """
        Fetch all seasons and episode air dates for a show with local caching and request pacing.
        GET /shows/{id}/seasons?extended=episodes,full
        """
        str_id = str(show_id)
        now_ts = time.time()

        # Check local cache
        if str_id in self._show_cache:
            cache_entry = self._show_cache[str_id]
            cached_ts = cache_entry.get("timestamp", 0)

            # If show is ended/canceled and we cached it, or cached within CACHE_TTL_HOURS
            if (show_status in ("ended", "canceled")) or (
                now_ts - cached_ts < CACHE_TTL_HOURS * 3600
            ):
                return cache_entry.get("seasons", [])

        # Pacing request: 0.1s delay to prevent Cloudflare rate-limiting on large libraries
        time.sleep(0.1)

        endpoint = f"{self.base_url}/shows/{show_id}/seasons"
        params = {"extended": "episodes,full"}

        response = self._request_with_retry("GET", endpoint, params=params)

        if response.status_code == 404:
            logger.warning(f"Show {show_id} seasons not found (404).")
            return []
        elif response.status_code != 200:
            raise TraktAPIError(
                f"Trakt API error fetching show {show_id} seasons: {response.status_code} - {response.text}"
            )

        seasons_data = response.json()

        # Save to local cache
        self._show_cache[str_id] = {"timestamp": now_ts, "seasons": seasons_data}
        self._save_cache()

        return seasons_data

    def get_movie_releases(self, movie_id: str | int, country: str = "us") -> list[dict[str, Any]]:
        """
        Fetch release dates and types (e.g., digital, physical, theatrical) for a movie
        with local caching and request pacing.
        GET /movies/{id}/releases/{country}
        """
        cache_key = (
            f"movie_releases_{movie_id}_{country}" if country else f"movie_releases_{movie_id}"
        )
        now_ts = time.time()

        # Check local cache
        if cache_key in self._show_cache:
            cache_entry = self._show_cache[cache_key]
            cached_ts = cache_entry.get("timestamp", 0)
            if now_ts - cached_ts < CACHE_TTL_HOURS * 3600:
                return cache_entry.get("releases", [])

        # Pacing request: 0.1s delay to prevent Cloudflare rate-limiting on large libraries
        time.sleep(0.1)

        endpoint = (
            f"{self.base_url}/movies/{movie_id}/releases/{country}"
            if country
            else f"{self.base_url}/movies/{movie_id}/releases"
        )
        response = self._request_with_retry("GET", endpoint)

        if response.status_code == 404:
            logger.warning(f"Movie {movie_id} releases not found (404).")
            return []
        elif response.status_code != 200:
            raise TraktAPIError(
                f"Trakt API error fetching movie {movie_id} releases: {response.status_code} - {response.text}"
            )

        releases_data = response.json()
        if not isinstance(releases_data, list):
            releases_data = []

        # Save to local cache
        self._show_cache[cache_key] = {"timestamp": now_ts, "releases": releases_data}
        self._save_cache()

        return releases_data

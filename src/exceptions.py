"""Custom exceptions for LinkedIn networking CLI.

This module defines a hierarchy of custom exceptions for better error handling
and debugging throughout the application. All custom exceptions inherit from
LinkedInAutomationError for easy catching of all automation-related errors.

Exception Hierarchy:
    Exception (built-in)
    └── LinkedInAutomationError (base for all automation errors)
        ├── LinkedInAuthenticationError (base for authentication errors)
        │   ├── NotAuthenticatedException (session expired/not logged in)
        │   └── LoginFailedException (login attempt failed)
        ├── SelectorNotFoundException (element not found on page)
        ├── RateLimitExceededException (connection limits reached)
        ├── CaptchaDetectedException (captcha challenge detected)
        ├── UnexpectedLandingException (navigation landed somewhere unexpected)
        └── BrowserProfileBusyError (persistent Chrome profile held by another process)
"""


class LinkedInAutomationError(Exception):
    """Base exception for all LinkedIn automation errors.

    All custom exceptions in this module inherit from this class,
    allowing for easy catching of any automation-related error.

    Attributes:
        evidence: Optional diagnostics bundle (the dict returned by
            ``capture_error_context``) attached at the raise site when the
            lower layers captured a screenshot/DOM snapshot before raising.
            It carries the on-disk artifact paths (``screenshot``/``dom``) so
            the CLI can point the user at the saved evidence. ``None`` when no
            bundle was captured (the CLI falls back to the artifacts directory).
        compromises_session: Class-level flag (default ``False``) marking
            whether this exception type represents a mid-run session
            compromise (CAPTCHA/checkpoint/login-wall) that should clear
            ``LinkedInAutomation.is_authenticated`` before ``session.json`` is
            persisted. Set ``True`` on ``CaptchaDetectedException`` and
            ``NotAuthenticatedException`` only. Existing catch sites still
            call ``_mark_session_compromised()`` directly (kept for the
            call-and-return-a-partial-result flows, which never let the
            exception propagate); ``LinkedInAutomation.__aexit__`` also
            honors this flag as a backstop, so an exception that propagates
            out of the ``async with`` block is marked even if the call site
            that caught and re-raised it forgot to (issue #58).
    """

    compromises_session: bool = False

    def __init__(self, *args, evidence=None):
        """Initialize the error, optionally carrying an evidence bundle.

        Args:
            *args: Standard exception positional arguments (typically the
                message). Forwarded to ``Exception.__init__``.
            evidence: Optional diagnostics bundle dict (artifact paths).
        """
        super().__init__(*args)
        self.evidence = evidence


class LinkedInAuthenticationError(LinkedInAutomationError):
    """Base exception for authentication-related errors.

    Raised when there are issues with LinkedIn authentication,
    including login failures, session expiration, or credential problems.
    """

    pass


class NotAuthenticatedException(LinkedInAuthenticationError):
    """Exception raised when user is not authenticated.

    This exception is raised when:
    - Session has expired and user needs to login again
    - User is not logged in but trying to perform authenticated actions
    - Session cookies are invalid or missing

    Example:
        raise NotAuthenticatedException("Session expired. Please login again.")
    """

    compromises_session = True


class LoginFailedException(LinkedInAuthenticationError):
    """Exception raised when login attempt fails.

    This exception is raised when:
    - Login credentials are incorrect
    - Login page fails to load
    - Login verification process fails
    - Two-factor authentication fails

    Example:
        raise LoginFailedException("Failed to login: Invalid credentials")
    """

    pass


class SelectorNotFoundException(LinkedInAutomationError):
    """Exception raised when a DOM selector cannot be found.

    This exception is raised when:
    - A required page element is not found within the timeout period
    - LinkedIn's page structure has changed
    - Network issues prevent page elements from loading

    Attributes:
        selector: The CSS selector that was not found
        timeout: The timeout period that was used (optional)

    Example:
        raise SelectorNotFoundException(
            "Profile element not found",
            selector="div.profile-card",
            timeout=30000
        )
    """

    def __init__(self, message: str, selector: str | None = None, timeout: int | None = None):
        """Initialize the exception with selector details.

        Args:
            message: Error message
            selector: The CSS selector that was not found
            timeout: The timeout period in milliseconds
        """
        super().__init__(message)
        self.selector = selector
        self.timeout = timeout

    def __str__(self):
        """Return a formatted error message with selector details."""
        base_msg = super().__str__()
        if self.selector:
            base_msg += f" (selector: '{self.selector}'"
            if self.timeout:
                base_msg += f", timeout: {self.timeout}ms"
            base_msg += ")"
        return base_msg


class RateLimitExceededException(LinkedInAutomationError):
    """Exception raised when LinkedIn rate limits are exceeded.

    This exception is raised when:
    - Daily connection request limit is reached
    - Weekly invitation limit is exceeded
    - LinkedIn displays rate limit warning modals
    - Too many actions performed in a short time period

    Attributes:
        limit_type: Type of limit exceeded (e.g., 'daily', 'weekly')
        retry_after: When the action can be retried (optional)

    Example:
        raise RateLimitExceededException(
            "Weekly invitation limit reached",
            limit_type="weekly"
        )
    """

    def __init__(
        self,
        message: str,
        limit_type: str | None = None,
        retry_after: str | None = None,
    ):
        """Initialize the exception with rate limit details.

        Args:
            message: Error message
            limit_type: Type of limit that was exceeded
            retry_after: When the action can be retried
        """
        super().__init__(message)
        self.limit_type = limit_type
        self.retry_after = retry_after

    def __str__(self):
        """Return a formatted error message with rate limit details."""
        base_msg = super().__str__()
        if self.limit_type:
            base_msg += f" (limit_type: '{self.limit_type}'"
            if self.retry_after:
                base_msg += f", retry_after: {self.retry_after}"
            base_msg += ")"
        return base_msg


class CaptchaDetectedException(LinkedInAutomationError):
    """Exception raised when a CAPTCHA challenge is detected.

    This exception is raised when:
    - LinkedIn presents a CAPTCHA challenge
    - reCAPTCHA is detected on the page
    - Human verification is required
    - Bot detection mechanisms are triggered

    Example:
        raise CaptchaDetectedException("CAPTCHA detected - manual verification required")
    """

    compromises_session = True


class UnexpectedLandingException(LinkedInAutomationError):
    """Exception raised when a navigation lands somewhere unexpected.

    Raised by the navigation landing guard when, after a ``page.goto``, the
    browser is not where it was meant to be. Reserved for the *non-challenge*
    mismatch (a challenge/login bounce raises ``CaptchaDetectedException`` /
    ``NotAuthenticatedException`` instead): a requested path the page diverged
    from, an explicitly-requested query param that LinkedIn reset, or an
    unexpected blocking overlay the workflow did not open.

    Attributes:
        requested_url: The URL the navigation asked for.
        landed_url: The URL the browser actually ended up on.
        reason: A short machine-readable reason (e.g. ``"path_changed"``,
            ``"param_reset"``, ``"unexpected_overlay"``).

    Example:
        raise UnexpectedLandingException(
            "Requested /search but landed on /feed",
            requested_url="https://www.linkedin.com/search/...",
            landed_url="https://www.linkedin.com/feed/",
            reason="path_changed",
        )
    """

    def __init__(
        self,
        message: str,
        requested_url: str | None = None,
        landed_url: str | None = None,
        reason: str | None = None,
    ):
        """Initialize the exception with landing details.

        Args:
            message: Error message
            requested_url: The URL the navigation asked for
            landed_url: The URL the browser actually ended up on
            reason: Short machine-readable reason for the mismatch
        """
        super().__init__(message)
        self.requested_url = requested_url
        self.landed_url = landed_url
        self.reason = reason

    def __str__(self):
        """Return a formatted error message with landing details."""
        base_msg = super().__str__()
        details = []
        if self.reason:
            details.append(f"reason: '{self.reason}'")
        if self.requested_url:
            details.append(f"requested: '{self.requested_url}'")
        if self.landed_url:
            details.append(f"landed: '{self.landed_url}'")
        if details:
            base_msg += f" ({', '.join(details)})"
        return base_msg


class BrowserProfileBusyError(LinkedInAutomationError):
    """Exception raised when another live process already holds the
    persistent Chrome profile lock.

    Raised when ``start_browser`` finds ``browser_profile.lock`` naming a
    live foreign holder — a live PID belonging to another process, or our own
    PID with a token some live sibling ``LinkedInAutomation`` instance in
    this process holds: killing that holder's Chrome (as the ordinary
    stale-lock cleanup would) could corrupt a legitimate concurrent run —
    e.g. the TUI and a cron-scheduled ``linkedin-run`` both targeting the
    same profile. A stale lock — dead PID, or our own PID with a token no
    live instance here holds (a dead predecessor under our recycled PID
    number) — is cleaned up silently instead; this is only raised for a live
    holder (or when the atomic claim keeps losing its bounded retry race).

    Example:
        raise BrowserProfileBusyError(
            "Browser profile in use by process 12345; wait or stop it first"
        )
    """

    pass

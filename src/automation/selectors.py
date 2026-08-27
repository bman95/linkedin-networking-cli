"""Central selector registry with ordered fallback candidates.

LinkedIn ships a Server-Driven UI (SDUI) whose obfuscated CSS classes and
component keys churn between releases. A single inline selector that stops
matching is silently read as "no results", so the automation misreads a layout
change as an empty page instead of failing loudly. This module makes every
load-bearing element an **ordered list of fallback candidates** so the run can:

- prefer a *stable anchor* (``data-test*``, ``data-testid``, ``componentkey``)
  over hashed CSS classes (candidate #0 is the anchor),
- keep going when the primary candidate drifts, while logging a WARNING so the
  drift is visible and the registry can be updated,
- **fail loud** when a *required* selector matches nothing: it raises
  ``SelectorNotFoundException`` and captures a diagnostics evidence bundle
  (screenshot + DOM + structured log line) recording the selector name, the
  full candidate list tried, and the URL.

Modeled on the LinkedIn Worker project's ``agent/src/browser/selectors.py``
``Selector`` class.

All ``Selector`` methods that touch a page are async and operate on an async
Playwright ``Page``.
"""

from collections.abc import Sequence

from automation.diagnostics import capture_error_context
from exceptions import SelectorNotFoundException
from utils.logging import get_logger

logger = get_logger(__name__)


class Selector:
    """An ordered list of fallback CSS candidates for one load-bearing element.

    Candidate #0 should be a stable anchor (a ``data-test*`` / ``data-testid`` /
    ``componentkey`` attribute) so it survives LinkedIn's SDUI class-name churn;
    later candidates are ES/EN text or legacy-class fallbacks.

    Candidates may use Playwright's selector syntax (``:has-text(...)``,
    ``:text-is(...)``) in addition to plain CSS, so they must only be consumed
    by Playwright APIs (``query_selector`` / ``locator`` / ``wait_for_selector``)
    — never handed to a non-Playwright CSS engine.

    **Primary peers vs. drift fallbacks.** Not every later candidate signals DOM
    drift. Locale variants ("Next" / "Siguiente") and equally-stable anchors are
    *co-equal primaries*: matching any of them is the normal happy path, not a
    "go update the selector" event. ``primary_count`` marks how many leading
    candidates are such peers; :meth:`locate` only warns when it has to reach
    *past* that primary group into a true fallback.

    The class never *waits*: ``.locate`` and ``.count`` reflect the page's
    current state. Callers that need to wait for an element to appear pass
    :attr:`css` to Playwright's ``wait_for_selector`` (a presence-only race
    across all candidates at once).
    """

    def __init__(self, name: str, candidates: Sequence[str], *, primary_count: int = 1):
        """Build a selector.

        Args:
            name: Stable identifier used in evidence bundles and warnings.
            candidates: Ordered CSS candidates, most-stable first. Must be
                non-empty; each entry must be a single (non-comma) CSS selector
                so a fallback to candidate #N can be detected per-candidate.
            primary_count: How many leading candidates are co-equal primaries
                (e.g. EN/ES locale variants). Matching any of these is the
                happy path; :meth:`locate` only warns when it falls back *past*
                them. Defaults to 1 (only candidate #0 is primary).
        """
        cleaned = [c.strip() for c in candidates if c and c.strip()]
        if not cleaned:
            raise ValueError(f"Selector {name!r} needs at least one candidate")
        if primary_count < 1:
            raise ValueError(f"Selector {name!r}: primary_count must be >= 1, got {primary_count}")
        self.name = name
        self.candidates: list[str] = cleaned
        # Cap at the candidate count so an over-specified primary_count cannot
        # silence a genuine fallback that simply doesn't exist yet.
        self.primary_count = min(primary_count, len(cleaned))

    @property
    def anchor(self) -> str:
        """The most-stable candidate (#0).

        Callers that need the bare anchor for a presence-only enumeration (e.g.
        ``query_selector_all`` over the legacy structured cards) use this so the
        "stable anchor" stays a named concept rather than a positional index
        reached for at the call site.
        """
        return self.candidates[0]

    @property
    def css(self) -> str:
        """Comma-joined candidate list for presence-only ``wait_for_selector``.

        This races all candidates at once, so it does not report *which*
        candidate matched (use :meth:`locate` for fallback detection). It is the
        right tool for "is any variant of this element present yet?" waits.
        """
        return ", ".join(self.candidates)

    async def count(self, page) -> int:
        """Return how many elements match across all candidates right now.

        Presence-only and non-raising: a zero count is a valid answer, not a
        failure. Use this for "is the modal up yet?" style polling.
        """
        return await page.locator(self.css).count()

    async def locate(self, page, *, required: bool = False, context=None):
        """Return the first matching element handle, trying candidates in order.

        Walks the candidates most-stable-first and returns the first
        ``query_selector`` hit. Falling back *past the primary group* (to a
        candidate at or beyond ``primary_count``) logs a WARNING so DOM drift is
        visible while the run continues; matching a co-equal primary (e.g. the
        ES locale variant of an EN/ES pair) is the happy path and stays quiet.

        Args:
            page: An async Playwright ``Page``.
            required: When True, a no-match outcome is fatal — it captures a
                diagnostics evidence bundle and raises
                ``SelectorNotFoundException``. When False (default), returns
                ``None`` on no match.
            context: Optional dict merged into the evidence bundle (e.g.
                ``{"campaign": name}``). Only used on the required-missing path.

        Returns:
            The first matching element handle, or ``None`` when nothing matched
            and ``required`` is False.

        Raises:
            SelectorNotFoundException: when ``required`` is True and no
                candidate matched.
        """
        for index, candidate in enumerate(self.candidates):
            handle = await page.query_selector(candidate)
            if handle is not None:
                if index >= self.primary_count:
                    primaries = ", ".join(self.candidates[: self.primary_count])
                    logger.warning(
                        "Selector %r matched fallback candidate #%d (%s); no "
                        "primary candidate (%s) matched — update the primary.",
                        self.name,
                        index,
                        candidate,
                        primaries,
                    )
                return handle

        if required:
            await self.fail_loud(page, context=context)
        return None

    async def fail_loud(self, page, *, context=None, timeout: int | None = None):
        """Capture an evidence bundle and raise. Never returns normally.

        Callers that detect a missing element on a path other than
        :meth:`locate` (e.g. a ``wait_for_selector`` timeout) call this to get
        the same fail-loud behavior: a best-effort evidence bundle followed by a
        ``SelectorNotFoundException``. The capture never masks the
        ``SelectorNotFoundException``, so a layout change always surfaces as a
        selector-missing failure (and, when capture succeeds, also leaves a
        screenshot + DOM snapshot plus a structured log line naming the
        selector, the full candidate list, and the URL).

        Args:
            page: An async Playwright ``Page``.
            context: Optional dict merged into the evidence bundle.
            timeout: Optional wait timeout (ms) to record on the exception when
                the caller failed loud after a timed wait.
        """
        not_found = SelectorNotFoundException(
            f"Required selector {self.name!r} matched none of its candidates - "
            "LinkedIn page structure may have changed",
            selector=self.css,
            timeout=timeout,
        )
        bundle_context = {"selector": self.name, "candidates": self.candidates}
        if context:
            bundle_context.update(context)
        # The diagnostics module is best-effort and is documented never to
        # raise, but guard the call here so the fail-loud contract is
        # self-enforcing: a regression inside diagnostics must never replace the
        # selector-missing failure with an unrelated error.
        try:
            not_found.evidence = await capture_error_context(
                page,
                f"selector_not_found_{self.name}",
                exc=not_found,
                context=bundle_context,
            )
        except Exception as capture_exc:  # pragma: no cover - defensive backstop
            logger.error(
                "Evidence capture failed for selector %r: %s",
                self.name,
                capture_exc,
            )
        raise not_found


# ---------------------------------------------------------------------------
# Registry of load-bearing navigation selectors.
#
# Ordering rule: candidate #0 is the most stable anchor available
# (``data-test*`` / ``data-testid`` / ``componentkey`` / a structural
# attribute), with hashed-class and ES/EN text variants after it. The ES/EN
# text variants are kept as additional candidates so a language switch never
# breaks a primary.
# ---------------------------------------------------------------------------

# --- Login form ---
# LinkedIn's SDUI now uses obfuscated IDs (e.g. ``«Refvukejj35655j6»``) for
# login inputs, so the old ``input#username`` / ``input#password`` selectors
# no longer match.  ``input[type='email']`` / ``input[type='password']`` are
# type-based and survive ID churn.  The legacy ID candidates are kept as
# fallbacks in case a future LinkedIn build restores stable IDs.
# The submit button is ``type='button'`` (not ``submit``) and identified by
# its visible text, which varies by locale; all known variants are listed as
# co-equal primaries.
LOGIN_USERNAME = Selector(
    "login_username",
    ["input[type='email']", "input#username"],
)
LOGIN_PASSWORD = Selector(
    "login_password",
    ["input[type='password']", "input#password"],
)
LOGIN_SUBMIT = Selector(
    "login_submit",
    [
        "button[type='submit']",
        "button[type='button']:has-text('Sign in')",
        "button[type='button']:has-text('Iniciar sesión')",
    ],
    primary_count=3,
)

# --- Logged-in navigation landmark ---
# The "Me" control in the global nav only renders for an authenticated session,
# so it is the DOM proof that a login actually succeeded (vs. landing on a soft
# block served from a non-login URL, which a URL-only check would misread as
# logged in).
#
# LinkedIn's SDUI has removed the legacy ``data-test-global-nav-item='me'``
# and ``global-nav__me-photo`` / ``global-nav__me`` class hooks entirely.
# The primary anchor is now ``[data-testid='primary-nav']`` (a stable test-id
# that survives class churn) combined with a text-variant button inside it.
# The button text is locale-dependent ("Yo" in ES, "Me" in EN); both are
# listed as co-equal primaries.  Legacy candidates are kept as fallbacks for
# older LinkedIn builds or future rollbacks.
GLOBAL_NAV_ME = Selector(
    "global_nav_me",
    [
        "[data-testid='primary-nav'] button:has-text('Yo')",
        "[data-testid='primary-nav'] button:has-text('Me')",
        "[data-test-global-nav-item='me']",
        "img.global-nav__me-photo",
        "div.global-nav__me",
    ],
    primary_count=2,
)

# --- Unexpected blocking overlay ---
# Swept *before* the workflow interacts: a visible blocking modal the workflow
# did not itself open is an anomaly (an interstitial, a forced upsell, a survey)
# that would otherwise eat the next click. ``artdeco-modal`` is LinkedIn's modal
# class; ``role='alertdialog'`` is the ARIA blocking-dialog role. ``:visible``
# restricts to a rendered overlay so a hidden, pre-staged modal node is ignored.
# Both candidates are co-equal primaries (either is a real overlay, neither
# signals drift); consumed via ``.css`` for a presence-only ``count`` sweep.
BLOCKING_OVERLAY = Selector(
    "blocking_overlay",
    [".artdeco-modal:visible", "[role='alertdialog']:visible"],
    primary_count=2,
)

# --- Benign dismissible interstitials (issue #17) ---
# Surfed *automatically* before/after a navigation because they are safe to
# click away: unlike a CAPTCHA or a security checkpoint (which hard-stop via the
# landing guard), these are decoy overlays that merely eat the next click.
#
# The guest cookie-consent banner. LinkedIn serves it from a guest/SDUI surface
# on a fresh profile; ``action-type='ACCEPT'`` carries the accept control.
# ``OneTrust`` is the legacy consent widget. The EN/ES "Accept"/"Aceptar"
# aria-label variants are co-equal locale primaries — dismissing via accept
# clears the banner without changing the session's logged-in state.
COOKIE_BANNER_DISMISS = Selector(
    "cookie_banner_dismiss",
    [
        "button[action-type='ACCEPT']",
        "#onetrust-accept-btn-handler",
        "button[aria-label='Accept cookies']",
        "button[aria-label='Aceptar cookies']",
    ],
    primary_count=2,
)
# The "email required to connect" modal's dismiss control. When LinkedIn demands
# an email to send an invitation, the modal is closed (the invitation is skipped
# upstream); the EN/ES ``aria-label`` variants are co-equal locale primaries.
EMAIL_REQUIRED_DISMISS = Selector(
    "email_required_dismiss",
    [
        "button[aria-label='Dismiss']",
        "button[aria-label='Descartar']",
    ],
    primary_count=2,
)

# --- Search readiness / result cards ---
# Legacy UI exposes ``.search-results-container``; the SDUI rollout (2026) only
# renders profile links inside <main>.
SEARCH_RESULTS_READY = Selector(
    "search_results_ready",
    [".search-results-container", "main a[href*='/in/']"],
)
# Per-page "profiles loaded" readiness + structured legacy result cards. The
# ``data-chameleon-result-urn`` attribute is the stable anchor for legacy cards.
SEARCH_RESULT_CARDS = Selector(
    "search_result_cards",
    ["[data-chameleon-result-urn]", "main a[href*='/in/']"],
)
# A single profile result card, used as the per-card enumeration root for the
# in-card connect flow (issue #25). Verified against a real SDUI DOM dump
# (2026-06): the results render as ``<div role="list">`` whose direct ``> div``
# children are the per-person cards (each holds one ``/in/`` link and, when
# connectable, an ``<a aria-label="Invita a … a conectar">``). That SDUI item
# leads; the legacy ``data-chameleon-result-urn`` anchor and a broad
# ``main [componentkey]`` are kept as drift fallbacks. Callers filter the matches
# to those that actually carry a profile link, so an over-broad fallback still
# yields the right cards after dedup.
SEARCH_RESULT_CARD = Selector(
    "search_result_card",
    [
        'main div[role="list"] > div',
        "[data-chameleon-result-urn]",
        "main [componentkey]",
    ],
)
# Explicit "no results" empty state. Raced against the readiness selector so a
# genuinely empty search (filters that match nobody) is distinguished from a
# listing that simply has not rendered yet — the empty marker present means the
# page DID render, it just has zero results. The ``search-no-results`` data-test
# is the stable anchor; the ES/EN copy variants are the SDUI fallback. The ES/EN
# texts are co-equal primaries (a locale difference, not drift), hence
# ``primary_count=2`` over the two text candidates after the anchor.
SEARCH_NO_RESULTS = Selector(
    "search_no_results",
    [
        "[data-test-search-no-results]",
        "main:has-text('No se han encontrado resultados')",
        "main:has-text('No results found')",
    ],
    primary_count=3,
)

# --- Pagination ---
# The "Next" control dropped its ``aria-label`` in a 2026 SDUI release (the label
# now lives only on a chevron SVG), so the old EN/ES ``aria-label`` primaries went
# dead and every page-turn fell through to the text fallback. It does carry a
# stable, locale-independent ``data-testid`` anchor, so that leads as candidate #0;
# the ES/EN visible-text candidates are locale fallbacks — only reaching them
# signals the anchor drifted.
PAGINATION_NEXT = Selector(
    "pagination_next",
    [
        "button[data-testid='pagination-controls-next-button-visible']",
        "main button:has-text('Siguiente')",
        "main button:has-text('Next')",
    ],
)

# --- Connect control ---
# The Connect/Pending control is disambiguated at the call site by matching the
# profile's name inside the ``aria-label`` (the SDUI renders a name+keyword
# label, e.g. "Invita a {Name} a conectar"). This selector only narrows the
# candidate pool to elements that carry an ``aria-label``: the profile's own
# primary action is an <a>, while the "People also viewed" sidebar uses
# <button>; ``role=button`` covers SDUI custom controls.
CONNECT_CONTROL = Selector(
    "connect_control",
    ["a[aria-label]", "button[aria-label]", "[role='button'][aria-label]"],
)

# --- Profile overflow ("More") menu ---
# On a follow-primary profile (creator mode) the top card offers
# [Seguir] [Enviar mensaje] [Más v] and the Connect action exists ONLY inside the
# "Más" dropdown. Verified live (2026-08): neither the trigger nor the menu item
# carries an ``aria-label`` — the item is a bare ``<a role="menuitem">Conectar</a>``
# — so CONNECT_CONTROL (which requires an aria-label, and is disambiguated by the
# profile name inside it) can never reach either one.
#
# Like CONNECT_CONTROL, these two only narrow the *candidate pool*; the call site
# (``_find_connect_in_more_menu``) picks the right element by comparing normalized
# visible text. Doing the text match in Python rather than in the selector is not
# a preference — both Playwright text engines are unusable here:
#   - ``:text-is('Más')`` matches an element's own IMMEDIATE text, and the label
#     lives in a nested ``<span>``, so ``button:text-is('Más')`` matches nothing.
#   - ``:has-text('Más')`` is substring + case-insensitive and also sees hidden
#     text, so it matched 14 buttons on a page that has exactly 2.
# Getting this wrong is not merely a miss: "Denunciar/bloquear" sits directly
# below "Conectar" in the same menu, so a loose match is a dangerous one.
PROFILE_MORE_ACTIONS = Selector("profile_more_actions", ["main button"])
PROFILE_MENU_ITEM = Selector("profile_menu_item", ["[role='menuitem']"])

# --- Invitation modal buttons ---
# The invitation modal is not a standard <dialog>, so its buttons are located by
# text. ``:text-is`` matches the exact "Enviar"/"Send" label so it never
# collides with "Enviar sin nota" / "Enviar mensaje".
INVITE_ADD_NOTE = Selector(
    "invite_add_note",
    ["button:has-text('Añadir una nota')", "button:has-text('Add a note')"],
)
INVITE_SEND_NO_NOTE = Selector(
    "invite_send_no_note",
    [
        "button:has-text('Enviar sin nota')",
        "button:has-text('Send without a note')",
    ],
)
INVITE_SEND = Selector(
    "invite_send",
    ["button:text-is('Enviar')", "button:text-is('Send')"],
)

# --- Limit modal ---
# The weekly-invitation-limit modal. The returned handle is used as the search
# *root* for the locked-icon/header check and the close-button queries, so it
# must resolve to the OUTER modal wrapper. The ``ip-fuse-limit-alert``
# component-class is that outer wrapper and leads; ``data-test-modal-id`` is a
# co-equal primary that LinkedIn may attach to an inner node, so it must not be
# preferred over the wrapper. ES/EN dialog-text variants are the last resort.
# The detection site resolves this via ``.css`` (DOM-order first match) rather
# than ``.locate`` precisely so an inner ``data-test`` node can never win over
# the outer wrapper.
LIMIT_MODAL = Selector(
    "limit_modal",
    [
        "div.artdeco-modal.ip-fuse-limit-alert",
        "[data-test-modal-id='ip-fuse-limit-alert']",
        "dialog:has-text('límite semanal')",
        "dialog:has-text('weekly invitation limit')",
    ],
    primary_count=2,
)
# The locked-padlock icon inside the limit modal marks a *true* weekly limit
# (vs. a dismissable "near limit" warning). The header-text variants are the
# fallback for when LinkedIn swaps the icon.
LIMIT_TRUE_MARKER = Selector(
    "limit_true_marker",
    [
        "svg[data-test-icon='locked']",
        "#ip-fuse-limit-alert__header",
        "h2.ip-fuse-limit-alert__header",
    ],
)

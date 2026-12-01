"""Tests for the central selector registry with fallback candidates.

These verify the three behaviors that let the automation survive LinkedIn's
SDUI churn instead of misreading a DOM change as "no results":

1. **Ordered fallback** — candidates are tried most-stable-first and the first
   hit wins.
2. **Self-degrade** — falling back to a non-primary candidate logs a WARNING so
   DOM drift is visible while the run continues.
3. **Fail loud** — a *required* selector matching nothing raises
   ``SelectorNotFoundException`` AND captures a diagnostics evidence bundle
   recording the selector name, the full candidate list, and the URL.
"""

import logging
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import automation.selectors as selectors
from automation.selectors import Selector
from exceptions import SelectorNotFoundException


def _page(matches=None, url="https://www.linkedin.com/search"):
    """A mock async Playwright page.

    ``matches`` maps a candidate CSS string to the handle ``query_selector``
    should return for it; any candidate not in the map resolves to ``None``.
    A ``locator(css).count()`` chain is also stubbed for ``.count`` tests.
    """
    matches = matches or {}
    page = AsyncMock()
    page.url = url
    page.title = AsyncMock(return_value="Search")
    page.content = AsyncMock(return_value="<html></html>")
    page.screenshot = AsyncMock()

    async def query_selector(css):
        return matches.get(css)

    page.query_selector = AsyncMock(side_effect=query_selector)
    return page


@pytest.mark.unit
class TestSelectorConstruction:
    def test_strips_blank_candidates(self):
        s = Selector("x", ["  a ", "", "  ", "b"])
        assert s.candidates == ["a", "b"]

    def test_rejects_empty_candidate_list(self):
        with pytest.raises(ValueError):
            Selector("x", ["", "   "])

    def test_css_is_comma_joined(self):
        s = Selector("x", ["a", "b", "c"])
        assert s.css == "a, b, c"

    def test_anchor_is_first_candidate(self):
        s = Selector("x", ["anchor", "b", "c"])
        assert s.anchor == "anchor"

    def test_primary_count_defaults_to_one(self):
        assert Selector("x", ["a", "b"]).primary_count == 1

    def test_primary_count_capped_at_candidate_count(self):
        # An over-specified primary_count cannot silence a fallback that exists.
        s = Selector("x", ["a", "b"], primary_count=5)
        assert s.primary_count == 2

    def test_rejects_zero_primary_count(self):
        with pytest.raises(ValueError):
            Selector("x", ["a", "b"], primary_count=0)


@pytest.mark.unit
class TestCount:
    @pytest.mark.asyncio
    async def test_count_uses_combined_css(self):
        s = Selector("x", ["a", "b"])
        page = AsyncMock()
        locator = AsyncMock()
        locator.count = AsyncMock(return_value=3)
        page.locator = lambda css: locator if css == "a, b" else AsyncMock()
        assert await s.count(page) == 3


@pytest.mark.unit
class TestLocateOrdering:
    @pytest.mark.asyncio
    async def test_primary_match_returns_without_warning(self, caplog):
        handle = object()
        s = Selector("x", ["primary", "fallback"])
        page = _page({"primary": handle})
        with caplog.at_level(logging.WARNING):
            result = await s.locate(page)
        assert result is handle
        assert not caplog.records

    @pytest.mark.asyncio
    async def test_falls_back_to_next_candidate_and_warns(self, caplog):
        # Primary no longer matches; the second candidate does. This is the
        # self-degrade path: the run continues but logs a drift WARNING.
        handle = object()
        s = Selector("connect_control", ["a[data-test-x]", "button.legacy"])
        page = _page({"button.legacy": handle})
        with caplog.at_level(logging.WARNING):
            result = await s.locate(page)
        assert result is handle
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        msg = warnings[0].getMessage()
        assert "connect_control" in msg
        assert "fallback candidate #1" in msg
        assert "button.legacy" in msg

    @pytest.mark.asyncio
    async def test_no_match_not_required_returns_none(self, caplog):
        s = Selector("x", ["a", "b"])
        page = _page({})
        with caplog.at_level(logging.WARNING):
            result = await s.locate(page)
        assert result is None
        # No match at all is not a fallback, so no drift warning is emitted.
        assert not [r for r in caplog.records if r.levelno == logging.WARNING]

    @pytest.mark.asyncio
    async def test_co_equal_primary_match_is_quiet(self, caplog):
        # The second of two co-equal primaries (e.g. the ES locale variant)
        # matching is the happy path — it must NOT emit a drift warning.
        handle = object()
        s = Selector(
            "pagination_next",
            ["button[aria-label='Next']", "button[aria-label='Siguiente']", "text"],
            primary_count=2,
        )
        page = _page({"button[aria-label='Siguiente']": handle})
        with caplog.at_level(logging.WARNING):
            result = await s.locate(page)
        assert result is handle
        assert not [r for r in caplog.records if r.levelno == logging.WARNING]

    @pytest.mark.asyncio
    async def test_warns_only_when_falling_past_primary_group(self, caplog):
        # Falling through BOTH primaries to the text fallback IS drift.
        handle = object()
        s = Selector("pagination_next", ["aria-next", "aria-sig", "text"], primary_count=2)
        page = _page({"text": handle})
        with caplog.at_level(logging.WARNING):
            result = await s.locate(page)
        assert result is handle
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        msg = warnings[0].getMessage()
        assert "fallback candidate #2" in msg
        # The message names the primary group that failed to match.
        assert "aria-next" in msg and "aria-sig" in msg


@pytest.mark.unit
class TestFailLoud:
    @pytest.mark.asyncio
    async def test_required_missing_raises_and_captures_bundle(self):
        s = Selector("limit_modal", ["[data-test-x]", "div.legacy"])
        page = _page({})
        with patch("automation.selectors.capture_error_context", new=AsyncMock()) as mock_capture:
            with pytest.raises(SelectorNotFoundException) as excinfo:
                await s.locate(page, required=True, context={"campaign": "C"})

        # The exception carries the combined candidate list as its selector.
        assert excinfo.value.selector == "[data-test-x], div.legacy"

        # An evidence bundle was captured before the raise, naming the selector,
        # the full candidate list tried, and merging caller context.
        mock_capture.assert_awaited_once()
        call = mock_capture.await_args
        assert call.args[1] == "selector_not_found_limit_modal"
        ctx = call.kwargs["context"]
        assert ctx["selector"] == "limit_modal"
        assert ctx["candidates"] == ["[data-test-x]", "div.legacy"]
        assert ctx["campaign"] == "C"
        assert type(call.kwargs["exc"]).__name__ == "SelectorNotFoundException"

    @pytest.mark.asyncio
    async def test_captured_bundle_is_attached_to_the_exception(self):
        # The evidence dict capture_error_context returns must land on the
        # raised exception, not just be captured and discarded — the CLI/TUI
        # error mapping reads exc.evidence to point the user at the artifacts.
        s = Selector("x", ["a"])
        page = _page({})
        bundle = {"screenshot": "/art/x.png", "dom": "/art/x.html"}
        with patch(
            "automation.selectors.capture_error_context",
            new=AsyncMock(return_value=bundle),
        ):
            with pytest.raises(SelectorNotFoundException) as excinfo:
                await s.locate(page, required=True)

        assert excinfo.value.evidence == bundle

    @pytest.mark.asyncio
    async def test_fail_loud_helper_records_timeout(self):
        # The wait_for_selector-timeout path calls fail_loud directly so the
        # capture+raise behavior is identical to a required locate.
        s = Selector("search_results_ready", ["a", "b"])
        page = _page({})
        with patch("automation.selectors.capture_error_context", new=AsyncMock()) as mock_capture:
            with pytest.raises(SelectorNotFoundException) as excinfo:
                await s.fail_loud(page, context={"campaign": "C"}, timeout=15000)
        assert excinfo.value.timeout == 15000
        mock_capture.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_capture_failure_does_not_mask_selector_exception(self):
        # The fail-loud contract is self-enforcing: even if the (best-effort)
        # diagnostics capture regresses and raises, fail-loud must still surface
        # the real SelectorNotFoundException, not the capture's error.
        s = Selector("x", ["a"])
        page = _page({})
        with patch(
            "automation.selectors.capture_error_context",
            new=AsyncMock(side_effect=RuntimeError("capture exploded")),
        ):
            with pytest.raises(SelectorNotFoundException):
                await s.locate(page, required=True)


@pytest.mark.unit
class TestRegistryShape:
    """The registry holds the load-bearing nav selectors with stable-first
    ordering and ES/EN variants."""

    def test_login_selectors_present(self):
        # Login selectors use type-based anchors (input[type=...] ) because
        # LinkedIn's SDUI now uses obfuscated IDs for login form inputs.
        assert "input[type='email']" in selectors.LOGIN_USERNAME.candidates
        assert "input[type='password']" in selectors.LOGIN_PASSWORD.candidates
        assert selectors.LOGIN_SUBMIT.primary_count == 3

    def test_global_nav_me_landmark_anchor_first(self):
        # The DOM proof of an authenticated session (issue #16). The primary
        # anchor is now [data-testid='primary-nav'] + text since LinkedIn
        # removed legacy data-test-global-nav-item='me' attributes.
        assert selectors.GLOBAL_NAV_ME.primary_count == 2
        assert "img.global-nav__me-photo" in selectors.GLOBAL_NAV_ME.candidates

    def test_blocking_overlay_modal_and_alertdialog(self):
        # Swept before interaction; both candidates are co-equal primaries (a
        # real overlay either way), restricted to a visible/rendered node.
        assert selectors.BLOCKING_OVERLAY.candidates == [
            ".artdeco-modal:visible",
            "[role='alertdialog']:visible",
        ]
        assert selectors.BLOCKING_OVERLAY.primary_count == 2

    def test_cookie_banner_dismiss_present(self):
        # Benign dismissible interstitial (issue #17): the accept control leads,
        # OneTrust + EN/ES aria-label variants follow as co-equal primaries.
        assert selectors.COOKIE_BANNER_DISMISS.anchor == "button[action-type='ACCEPT']"
        assert "#onetrust-accept-btn-handler" in (selectors.COOKIE_BANNER_DISMISS.candidates)
        assert selectors.COOKIE_BANNER_DISMISS.primary_count == 2

    def test_email_required_dismiss_present(self):
        # Benign dismissible interstitial (issue #17): the EN/ES aria-label
        # dismiss-button variants are co-equal locale primaries.
        assert selectors.EMAIL_REQUIRED_DISMISS.candidates == [
            "button[aria-label='Dismiss']",
            "button[aria-label='Descartar']",
        ]
        assert selectors.EMAIL_REQUIRED_DISMISS.primary_count == 2

    def test_search_readiness_keeps_legacy_and_sdui_variants(self):
        assert selectors.SEARCH_RESULTS_READY.candidates == [
            ".search-results-container",
            "main a[href*='/in/']",
        ]

    def test_result_cards_anchor_first(self):
        # Candidate #0 is the stable data-* anchor for legacy structured cards.
        assert selectors.SEARCH_RESULT_CARDS.candidates[0] == ("[data-chameleon-result-urn]")

    def test_search_result_card_leads_with_sdui_list_item(self):
        # The per-card enumeration root (issue #25) leads with the SDUI result-list
        # item verified against a real 2026 DOM dump; the legacy data-chameleon
        # anchor and a broad componentkey selector are kept as drift fallbacks.
        assert selectors.SEARCH_RESULT_CARD.anchor == 'main div[role="list"] > div'
        assert selectors.SEARCH_RESULT_CARD.candidates == [
            'main div[role="list"] > div',
            "[data-chameleon-result-urn]",
            "main [componentkey]",
        ]

    def test_search_no_results_anchor_and_locale_variants(self):
        # data-test anchor first; ES/EN copy variants are co-equal primaries
        # (a locale difference, not drift) so an empty page in either language
        # is recognized without a spurious drift warning.
        assert selectors.SEARCH_NO_RESULTS.anchor == "[data-test-search-no-results]"
        assert any("No results found" in c for c in selectors.SEARCH_NO_RESULTS.candidates)
        assert any(
            "No se han encontrado resultados" in c for c in selectors.SEARCH_NO_RESULTS.candidates
        )
        assert selectors.SEARCH_NO_RESULTS.primary_count == 3

    def test_pagination_anchor_is_data_testid_with_text_fallback(self):
        cands = selectors.PAGINATION_NEXT.candidates
        # The "Next" control dropped its aria-label in a 2026 SDUI release; the
        # stable, locale-independent data-testid anchor now leads.
        assert selectors.PAGINATION_NEXT.anchor == (
            "button[data-testid='pagination-controls-next-button-visible']"
        )
        # ES/EN visible-text candidates remain as locale fallbacks.
        assert any("has-text('Siguiente')" in c for c in cands)
        assert any("has-text('Next')" in c for c in cands)
        # The dead aria-label primaries are gone.
        assert not any("aria-label" in c for c in cands)

    def test_invitation_modal_buttons_es_en(self):
        assert selectors.INVITE_SEND_NO_NOTE.candidates == [
            "button:has-text('Enviar sin nota')",
            "button:has-text('Send without a note')",
        ]
        assert selectors.INVITE_SEND.candidates == [
            "button:text-is('Enviar')",
            "button:text-is('Send')",
        ]

    def test_limit_modal_outer_wrapper_first(self):
        # The outer modal wrapper (component-class) leads so the returned handle
        # is the correct search root for _is_true_limit / close-button queries;
        # the data-test id (which LinkedIn may attach to an inner node) is a
        # co-equal primary, not preferred over the wrapper.
        assert selectors.LIMIT_MODAL.candidates[0] == ("div.artdeco-modal.ip-fuse-limit-alert")
        assert "[data-test-modal-id='ip-fuse-limit-alert']" in (selectors.LIMIT_MODAL.candidates)
        assert selectors.LIMIT_MODAL.primary_count == 2

    def test_limit_true_marker_locked_icon_first(self):
        assert selectors.LIMIT_TRUE_MARKER.anchor == "svg[data-test-icon='locked']"
        # _is_true_limit depends on the icon being the anchor and on at least
        # one header candidate following it.
        assert len(selectors.LIMIT_TRUE_MARKER.candidates) >= 2

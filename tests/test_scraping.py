"""Tests for accepted-connection contact information scraping."""

from unittest.mock import AsyncMock

import pytest

from automation.scraping import get_contact_info


def _page(query_result=None):
    page = AsyncMock()
    page.query_selector = AsyncMock(return_value=query_result)
    page.wait_for_timeout = AsyncMock()
    return page


@pytest.mark.unit
class TestContactInfo:
    @pytest.mark.asyncio
    async def test_returns_typed_empty_structure_when_fields_are_absent(self):
        info = await get_contact_info(_page(query_result=None))

        assert info == {
            "email": None,
            "phone": None,
            "address": None,
            "connection_accepted_date": None,
        }

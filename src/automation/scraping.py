"""Contact-information scraping used by accepted-connection enrichment."""

import re
from datetime import datetime
from typing import TypedDict

from utils.logging import get_logger

logger = get_logger(__name__)


class ScrapedContactInfo(TypedDict):
    email: str | None
    phone: str | None
    address: str | None
    connection_accepted_date: datetime | None


async def get_contact_info(page) -> ScrapedContactInfo:
    """Extract the contact fields exposed by a LinkedIn profile."""
    contact_info = ScrapedContactInfo(
        email=None,
        phone=None,
        address=None,
        connection_accepted_date=None,
    )

    try:
        contact_button = await page.query_selector(
            "a[data-test-link-to-profile-contact-info], "
            "button[aria-label*='Contact info'], "
            "a:has-text('Contact info')"
        )

        if contact_button and await contact_button.is_visible():
            await contact_button.click()
            await page.wait_for_timeout(2000)

            contact_section = await page.query_selector(
                "#pv-contact-info, "
                "[data-test-modal-id='contact-info'], "
                ".pv-contact-info__contact-type"
            )

            if contact_section:
                for selector in (
                    "a[href^='mailto:']",
                    ".pv-contact-info__contact-type:has-text('Email') a",
                    ".ci-email a",
                ):
                    email_element = await page.query_selector(selector)
                    if email_element:
                        email_text = (
                            await email_element.get_attribute("href")
                            or await email_element.inner_text()
                        )
                        if email_text:
                            email_match = re.search(r"[\w\.-]+@[\w\.-]+\.\w+", email_text)
                            if email_match:
                                contact_info["email"] = email_match.group()
                                break

                for selector in (
                    "a[href^='tel:']",
                    ".pv-contact-info__contact-type:has-text('Phone') span",
                    ".ci-phone span",
                ):
                    phone_element = await page.query_selector(selector)
                    if phone_element:
                        phone_text = (
                            await phone_element.get_attribute("href")
                            or await phone_element.inner_text()
                        )
                        if phone_text:
                            phone_clean = re.sub(r"[^\d+\-\(\)\s]", "", phone_text)
                            if phone_clean and len(phone_clean) > 5:
                                contact_info["phone"] = phone_clean.strip()
                                break

                for selector in (
                    ".pv-contact-info__contact-type:has-text('Address') span",
                    ".ci-address span",
                    ".pv-contact-info__address",
                ):
                    address_element = await page.query_selector(selector)
                    if address_element:
                        address_text = await address_element.inner_text()
                        if address_text and address_text.strip():
                            contact_info["address"] = address_text.strip()
                            break

            close_button = await page.query_selector(
                "button[aria-label='Dismiss'], "
                ".artdeco-modal__dismiss, "
                "button[data-test-modal-close-btn]"
            )
            if close_button and await close_button.is_visible():
                await close_button.click()
                await page.wait_for_timeout(1000)

        for selector in (
            "span:has-text('Connected')",
            ".pv-top-card__distance-badge:has-text('1st')",
            "time[datetime]",
        ):
            element = await page.query_selector(selector)
            if element and await element.is_visible():
                datetime_attr = await element.get_attribute("datetime")
                if datetime_attr:
                    try:
                        accepted_at = datetime.fromisoformat(datetime_attr)
                    except ValueError:
                        accepted_at = datetime.now()
                else:
                    accepted_at = datetime.now()
                contact_info["connection_accepted_date"] = accepted_at
                break

    except Exception as exc:
        logger.warning("Error extracting contact info: %s", exc)

    return contact_info

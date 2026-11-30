import time
import re
from uuid import uuid4
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from pages.header.inviteClientPage import InviteClientPage
from pages.header.mailinatorPage import MailinatorPage

from tests.ui.settings.test_config_page import (
    config,
    config_write,
    invitation_config
)


pytestmark = pytest.mark.ui


INVITATION_SUBJECT = "Your Temporary Access Invitation"

REMINDER_SUBJECT = "Reminder: Complete Your Verification"

FIRST_REMINDER_CONTENT = (
    "This is a reminder that your verification "
    "process is still incomplete."
)

FINAL_REMINDER_CONTENT = (
    "This is a final reminder that your verification "
    "process has not yet been completed."
)

FIRST_REMINDER_SECONDS = 60
FINAL_REMINDER_SECONDS = 120
EXPIRY_SECONDS = 180

# Allow for background scheduler and email delivery delays.
REMINDER_TOLERANCE_SECONDS = 120

POLL_INTERVAL_SECONDS = 5


def wait_until(page, deadline):

    while time.monotonic() < deadline:

        remaining = deadline - time.monotonic()

        page.wait_for_timeout(
            min(1000, max(1, int(remaining * 1000)))
        )


def validate_invitation_url(href, origin):

    assert href, "Invitation URL is missing."

    target = urlsplit(href)
    allowed = urlsplit(origin)

    assert target.scheme == "https"

    assert target.netloc == allowed.netloc

    assert target.path == "/nolimit/invite"

    assert "token=" in target.fragment

    return href


def assert_mailinator_available(page):

    rate_limited = page.get_by_text(
        "You are being rate limited",
        exact=True
    )

    assert not rate_limited.is_visible(), (
        "Mailinator is rate limiting requests."
    )


def wait_for_reminder_count(
    mail_page,
    count,
    sent_at,
    expected_seconds
):

    deadline = (
        sent_at
        + expected_seconds
        + REMINDER_TOLERANCE_SECONDS
    )

    messages = mail_page.get_by_text(
        REMINDER_SUBJECT,
        exact=True
    ).filter(visible=True)

    while time.monotonic() < deadline:

        assert_mailinator_available(mail_page)

        actual = messages.count()

        elapsed = time.monotonic() - sent_at

        print(
            f"Reminder emails: {actual}/{count}; "
            f"elapsed: {elapsed:.0f}s"
        )

        if actual >= count:

            # Small allowance for invitation request duration
            # and the scheduler's time resolution.
            assert elapsed >= expected_seconds - 10, (
                f"Reminder {count} appeared too early."
            )

            print(
                f"Reminder {count} observed after "
                f"{elapsed:.0f} seconds."
            )

            return elapsed

        mail_page.wait_for_timeout(
            POLL_INTERVAL_SECONDS * 1000
        )

    raise AssertionError(
        f"Expected {count} reminder emails within "
        f"{expected_seconds + REMINDER_TOLERANCE_SECONDS} "
        "seconds of sending the invitation."
    )


def verify_reminder_email(
    mail_page,
    index,
    expected_content,
    client_name,
    origin
):

    messages = mail_page.get_by_text(
        REMINDER_SUBJECT,
        exact=True
    ).filter(visible=True)

    expect(messages.nth(index)).to_be_visible(
        timeout=30000
    )

    messages.nth(index).click()

    deadline = time.monotonic() + 30

    while time.monotonic() < deadline:

        for frame in mail_page.frames:

            content = frame.get_by_text(
                expected_content,
                exact=True
            )

            if not content.is_visible():

                continue

            expect(content).to_be_visible()

            expect(
                frame.get_by_text(
                    client_name,
                    exact=False
                ).first
            ).to_be_visible()

            link = frame.get_by_role(
                "link",
                name="Temporary Login Link",
                exact=True
            )

            expect(link).to_be_visible()

            validate_invitation_url(
                link.get_attribute("href"),
                origin
            )

            expect(
                frame.get_by_text(
                    "Your temporary login link will expire on",
                    exact=False
                ).first
            ).to_be_visible()

            print("Reminder email content verified.")

            return

        mail_page.wait_for_timeout(500)

    raise AssertionError(
        "Expected reminder email content was not found."
    )


def assert_expired_invitation(page):

    expect(page).to_have_url(
        re.compile(
            r".*/nolimit/invite(?:[?#].*)?$"
        ),
        timeout=60000
    )

    expect(
        page.get_by_role(
            "heading",
            name="Secure onboarding link",
            exact=True
        )
    ).to_be_visible(timeout=60000)

    expect(
        page.locator(".auth-form").get_by_text(
            "Invite link is invalid",
            exact=True
        )
    ).to_be_visible(timeout=60000)

    expect(
        page.locator(
            '.auth-card img.logo[alt="SENTINEL"]'
        )
    ).to_be_visible()

    print("Expired invitation link rejected successfully.")


class TestConfigInvitationE2E:

    def test_positive_invitation_reminders_and_expiry(
        self,
        invitation_config,
        browser
    ):

        config = invitation_config

        # -------------------------------------------------
        # 1. Configure three-minute validity
        # -------------------------------------------------

        settings = config.three_minute_settings()

        config.apply_invitation_settings(settings)

        config.save_invitation_settings()

        config.reload()

        config.assert_invitation_settings(settings)

        expect(config.current_validity).to_have_text(
            "Currently: 3 minutes"
        )

        print("Temporary invitation settings verified.")

        # -------------------------------------------------
        # 2. Generate unique synthetic client
        # -------------------------------------------------

        suffix = uuid4().hex[:16]

        first_name = f"Automation{suffix}"

        client_name = f"{first_name} Tester"

        email = f"sentinelqa{suffix}@mailinator.com"

        origin = config.QA_ORIGIN

        invitation = InviteClientPage(
            config.page,
            origin
        )

        mail_context = browser.new_context()
        client_context = browser.new_context()

        try:

            mail_page = mail_context.new_page()
            client_page = client_context.new_page()

            mailinator = MailinatorPage(mail_page)

            # -------------------------------------------------
            # 3. Send invitation
            # -------------------------------------------------

            sent_at = time.monotonic()

            invitation.create_invitation(
                "Individual",
                first_name,
                email
            )

            confirmed_at = time.monotonic()
            # Creation is bounded by the start and confirmation of the request.
            print(f"Invitation preparation and send took {confirmed_at - sent_at:.1f}s")

            print("Invitation sent successfully.")

            # -------------------------------------------------
            # 4. Receive original invitation email
            # -------------------------------------------------

            mailinator.open_inbox(email)

            mailinator.wait_for_invitation(
                timeout=90
            )

            href = mailinator.find_email_link(
                email,
                "Individual"
            )

            href = validate_invitation_url(
                href, origin
            )

            print("Original invitation email verified.")

            # -------------------------------------------------
            # 5. Verify invitation works before expiry
            # -------------------------------------------------

            assert time.monotonic() < (
                confirmed_at + EXPIRY_SECONDS
            ), "Invitation expired before validity check."

            client_page.goto(
                href,
                wait_until="domcontentloaded",
                timeout=60000
            )

            welcome = client_page.get_by_text(
                "Click \"Start\" to begin your secure "
                "onboarding process.",
                exact=False
            )

            onboarding = client_page.get_by_role(
                "heading",
                name="Individual Onboarding",
                exact=True
            )

            consent = client_page.get_by_text(
                "Consent Letter",
                exact=True
            )

            expect(
                welcome.or_(onboarding).or_(consent)
                .filter(visible=True).first
            ).to_be_visible(timeout=30000)

            expect(
                client_page.get_by_text(
                    "Invite link is invalid",
                    exact=True
                )
            ).to_be_hidden()

            assert time.monotonic() < (
                confirmed_at + EXPIRY_SECONDS
            ), "Valid access was not confirmed before expiry."

            print("Invitation is valid before expiry.")

            # Do not accept consent, submit verification,
            # upload documents or perform payment.

            client_context.close()
            client_context = None

            # -------------------------------------------------
            # 6. Wait for first reminder
            # -------------------------------------------------

            mailinator.open_inbox(email)

            wait_for_reminder_count(
                mail_page=mail_page,
                count=1,
                sent_at=confirmed_at,
                expected_seconds=FIRST_REMINDER_SECONDS
            )

            # Mailinator displays newest messages first.
            # The oldest reminder is the first reminder.

            reminder_messages = mail_page.get_by_text(
                REMINDER_SUBJECT,
                exact=True
            ).filter(visible=True)

            first_index = reminder_messages.count() - 1

            verify_reminder_email(
                mail_page=mail_page,
                index=first_index,
                expected_content=FIRST_REMINDER_CONTENT,
                client_name=client_name,
                origin=origin
            )

            print("First reminder verified successfully.")

            # -------------------------------------------------
            # 7. Wait for final reminder
            # -------------------------------------------------

            mailinator.open_inbox(email)

            wait_for_reminder_count(
                mail_page=mail_page,
                count=2,
                sent_at=confirmed_at,
                expected_seconds=FINAL_REMINDER_SECONDS
            )

            expect(
                mail_page.get_by_text(
                    REMINDER_SUBJECT,
                    exact=True
                ).filter(visible=True)
            ).to_have_count(2)

            verify_reminder_email(
                mail_page=mail_page,
                index=0,
                expected_content=FINAL_REMINDER_CONTENT,
                client_name=client_name,
                origin=origin
            )

            print("Final reminder verified successfully.")

            # -------------------------------------------------
            # 8. Wait until invitation expiry
            # -------------------------------------------------

            # Use confirmation time as the conservative
            # upper bound for when the invite was created.

            expiry_deadline = (
                confirmed_at + EXPIRY_SECONDS + 5
            )

            print("Waiting for invitation expiry...")

            wait_until(mail_page, expiry_deadline)

            # -------------------------------------------------
            # 9. Reopen original invitation in fresh context
            # -------------------------------------------------

            client_context = browser.new_context()

            expired_page = client_context.new_page()

            expired_page.goto(
                href,
                wait_until="domcontentloaded",
                timeout=90000
            )

            assert_expired_invitation(expired_page)

            print(
                "Invitation reminder and expiry "
                "E2E workflow passed."
            )

        finally:

            if client_context is not None:

                client_context.close()

            mail_context.close()

        # invitation_config fixture restores the original
        # invitation settings even when the test fails.
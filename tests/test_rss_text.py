"""Summary and byline tidying for RSS cards."""

import pytest

from rss2discord.transports.rss_text import display_author, tidy_description


@pytest.mark.parametrize(
    ("title", "summary"),
    [
        ("rust-v0.177.4", "Release 0.177.4"),
        ("release-1.31.11", "release-1.31.11 tag"),
        ("v5.1.110", "release: v5.1.110"),
        ("26.3", "26.3"),
        ("Alpine 3.25.0 released", "Alpine 3.25.0 released"),
    ],
)
def test_a_summary_that_only_restates_the_title_is_dropped(
    title: str,
    summary: str,
) -> None:
    assert tidy_description(title, summary) == ""


@pytest.mark.parametrize(
    ("title", "summary"),
    [
        ("v3.0.9", "Fixes a crash on startup"),
        ("Self-Host Weekly (11 December 2026)", "Hot takes, no refunds"),
        ("v1.0", "Release 1.0 " + "with many changes " * 10),
    ],
)
def test_a_summary_with_its_own_content_is_kept(title: str, summary: str) -> None:
    assert tidy_description(title, summary) == summary.strip()


def test_the_wordpress_footer_is_removed() -> None:
    summary = (
        "ServerHost has announced their new AI-focused VPS lineup.\n\n"
        "The post ServerHost’s OpenClaw VPS Lineup in Now Live! appeared first "
        "on LowEndBox."
    )

    assert tidy_description("ServerHost’s lineup", summary) == (
        "ServerHost has announced their new AI-focused VPS lineup."
    )


def test_a_hard_wrapped_commit_message_is_unwrapped_without_trailers() -> None:
    summary = (
        "GET /health returns {service,status,commit,database}; 200 when UP, 503\n"
        "otherwise (HealthService does select 1 with a 2 s timeout). The API key\n"
        "filter skips /health like /mcp.\n"
        "\n"
        "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>\n"
        "Signed-off-by: Someone <someone@example.test>"
    )

    assert tidy_description("Task 23: Add public /health endpoint", summary) == (
        "GET /health returns {service,status,commit,database}; 200 when UP, 503 "
        "otherwise (HealthService does select 1 with a 2 s timeout). The API key "
        "filter skips /health like /mcp."
    )


def test_lists_and_short_lines_keep_their_line_breaks() -> None:
    summary = (
        "What's changed in this release, listed one change per line below:\n"
        "- Added a sandbox option for new repositories inside the project\n"
        "- Added a warning when a plugin's saved options may not be deleted\n"
        "\n"
        "Packages: pmg-api\n"
        "Fixed: pmg-api >= 9.1.9"
    )

    assert tidy_description("v2.1.346", summary) == summary


def test_template_indentation_is_dropped_and_times_become_discord_times() -> None:
    summary = (
        "Start: 2026-12-13T08:27:20+00:00\n\n      \n      \n"
        "Object Storage at the NBG site is currently experiencing issues.\n\n"
        "      \n    Monitoring\n    2026-12-13T09:28:49+00:00\n    \n"
        "We identified a hardware fault."
    )

    assert tidy_description("Object storage disrupted", summary) == (
        "Start: <t:1797150440:f>\n\n"
        "Object Storage at the NBG site is currently experiencing issues.\n\n"
        "Monitoring\n<t:1797154129:f>\n\n"
        "We identified a hardware fault."
    )


def test_nested_list_items_keep_their_indentation() -> None:
    summary = "Changes:\n- Parent item\n  - Child item"

    assert tidy_description("v1", summary) == summary


@pytest.mark.parametrize(
    ("author", "expected"),
    [
        ("riste.stojanov (riste.stojanov@finki.ukim.mk)", "riste.stojanov"),
        ("Horizon Maintainer <maintainer@example.test>", "Horizon Maintainer"),
        ("editor@example.test (Jane Doe)", "Jane Doe"),
        ("AI Редакција", "AI Редакција"),
        ("Someone (moderator)", "Someone (moderator)"),
        ("", ""),
    ],
)
def test_display_author_drops_email_addresses(author: str, expected: str) -> None:
    assert display_author(author) == expected


def test_tidy_description_keeps_key_value_lines_apart() -> None:
    text = (
        "Affected package: nginx 1.27.3 on Debian bookworm and trixie\n"
        "Fixed version: nginx 1.27.4 released earlier today for everyone"
    )

    assert tidy_description("Security notice", text) == text

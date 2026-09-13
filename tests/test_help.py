from job_bot.bot import build_help_embed, build_help_page_definitions


def test_help_lists_remaining_browse_and_admin_commands():
    pages = build_help_page_definitions()
    assert [title for title, _ in pages] == ["Browse", "Admin"]
    entries = "\n".join(entry for _, sections in pages for _, commands in sections for entry in commands)
    assert "`!recent`" in entries
    assert "`!runjobs` - trigger a manual discovery run [admin only]" in entries
    assert "!process" not in entries
    assert "!companies" not in entries
    assert "!synccompanies" not in entries
    assert build_help_embed(0).title == "Help • Browse"
    assert build_help_embed(1).title == "Help • Admin"

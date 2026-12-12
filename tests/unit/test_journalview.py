import asyncio

from textual.app import App
from textual.selection import Selection
from textual.geometry import Offset

from app.admin.journalview import JournalView


def _entry(text):
    return {"time": 0.0, "priority": None, "severity": 6, "text": text, "raw": text, "ansi": False}


def test_selected_journal_text_can_be_copied():
    class Host(App):
        def compose(self):
            yield JournalView(id="j")

    async def main():
        app = Host()
        async with app.run_test(size=(60, 10)) as pilot:
            view = app.query_one("#j", JournalView)
            view.add([_entry("first line"), _entry("second line")])
            await pilot.pause()
            text, ending = view.get_selection(Selection(Offset(0, 0), Offset(6, 1)))
            return text, ending

    text, ending = asyncio.run(main())
    assert text == "first line\nsecond" and ending == "\n"

from dataclasses import dataclass
from typing import ClassVar, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import discord
from redbot.core.utils.chat_formatting import bold, italics


@dataclass(frozen=True)
class Action:
    """A message action type and its presentation.

    Presentation attributes live here so new options (indent, etc.) do not
    need to be threaded through every call site.
    """

    name: str
    color: Optional[int] = None
    bold: bool = True
    italic: bool = False

    EDIT: ClassVar["Action"]
    DELETE: ClassVar["Action"]
    _presets: ClassVar[Dict[str, "Action"]]

    @property
    def label(self) -> str:
        text = "[{}]".format(self.name)
        if self.italic:
            text = italics(text)
        if self.bold:
            text = bold(text)
        return text

    @classmethod
    def from_name(cls, name: str) -> "Action":
        return cls._presets.get(name, cls(name))


Action.EDIT = Action("EDIT", color=discord.Color.yellow().value)
Action.DELETE = Action("DELETE", color=discord.Color.brand_red().value)
Action._presets = {"EDIT": Action.EDIT, "DELETE": Action.DELETE}


@dataclass(frozen=True)
class LogComponent:
    text: str
    action: Optional[Action] = None
    is_container: bool = True

    @property
    def accent_color(self) -> Optional[int]:
        return self.action.color if self.action else None


class LogOutput:
    # Discord Components V2 limits per message: 4000 total display characters
    # across all text displays and 40 total components.
    MAX_PAGE_LEN: ClassVar[int] = 4000
    MAX_COMPONENTS: ClassVar[int] = 40
    METADATA_COLUMNS: ClassVar[Tuple[str, ...]] = (
        "msg_type",
        "server_id",
        "channel_id",
        "user_id",
        "timestamp",
    )

    def format_entry(
        self, output_values: Mapping[str, str], action: Optional[Action] = None
    ) -> LogComponent:
        first_line = " • ".join(
            output_values[column]
            for column in self.METADATA_COLUMNS
            if column in output_values
        )
        extra_lines = [
            "{}: {}".format(column, value)
            for column, value in output_values.items()
            if column not in self.METADATA_COLUMNS and column != "clean_content"
        ]
        clean_content = output_values.get("clean_content", "")
        text = "\n".join(
            line for line in (first_line, *extra_lines, clean_content) if line
        )
        return LogComponent(text or " ", action)

    def pages_to_text(self, pages: Sequence[Sequence[LogComponent]]) -> str:
        return "\n".join(
            component.text for page in pages for component in page
        )

    def paginate(
        self, entries: Iterable[LogComponent], header: Optional[str] = None
    ) -> List[List[LogComponent]]:
        pages: List[List[LogComponent]] = []
        page: List[LogComponent] = []
        page_length: int = 0
        component_count: int = 0

        def finish_page() -> None:
            nonlocal page, page_length, component_count
            if page:
                pages.append(page)
            page = []
            page_length = 0
            component_count = 0

        if header is not None:
            page.append(LogComponent(header, is_container=False))
            page_length = len(header)
            component_count = 1

        for entry in entries:
            remaining_text = entry.text
            while remaining_text:
                if (
                    page_length == self.MAX_PAGE_LEN
                    or component_count + 2 > self.MAX_COMPONENTS
                ):
                    finish_page()

                available_length = self.MAX_PAGE_LEN - page_length
                chunk = remaining_text[:available_length]
                page.append(LogComponent(chunk, entry.action))
                page_length += len(chunk)
                component_count += 2
                remaining_text = remaining_text[len(chunk):]

                if remaining_text:
                    finish_page()

        finish_page()
        return pages

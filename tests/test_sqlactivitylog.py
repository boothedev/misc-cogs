import asyncio
import importlib.util
import sqlite3
import unittest
from pathlib import Path


DATABASE_PATH = Path(__file__).parents[1] / "sqlactivitylog" / "database.py"
SPEC = importlib.util.spec_from_file_location("sqlactivitylog_database", DATABASE_PATH)
DATABASE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DATABASE)

OUTPUT_PATH = Path(__file__).parents[1] / "sqlactivitylog" / "output.py"
SPEC = importlib.util.spec_from_file_location("sqlactivitylog_output", OUTPUT_PATH)
OUTPUT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(OUTPUT)


class AsyncSQLiteCursor:
    def __init__(self, connection):
        self.cursor = connection.cursor()

    async def execute(self, statement):
        self.cursor.execute(statement)


class SqlActivityLogSchemaTests(unittest.IsolatedAsyncioTestCase):
    async def test_schema_creates_all_indexes(self):
        with sqlite3.connect(":memory:") as connection:
            await DATABASE.initialize_schema(AsyncSQLiteCursor(connection))

            indexes = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                )
            }
            columns = connection.execute(
                "PRAGMA index_info(idx_messages_server_id_channel_id_timestamp)"
            ).fetchall()

        self.assertEqual(
            indexes,
            {
                "idx_messages_server_id_channel_id_user_id_timestamp",
                "idx_messages_server_id_user_id_timestamp",
                "idx_messages_server_id_clean_content",
                "idx_messages_server_id_timestamp",
                "idx_messages_server_id_channel_id_timestamp",
            },
        )
        self.assertEqual(
            [column[2] for column in columns],
            ["server_id", "channel_id", "timestamp"],
        )

    async def test_schema_initialization_is_idempotent(self):
        with sqlite3.connect(":memory:") as connection:
            cursor = AsyncSQLiteCursor(connection)
            await DATABASE.initialize_schema(cursor)
            await DATABASE.initialize_schema(cursor)

            indexes = connection.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type = 'index'"
            ).fetchone()[0]

        self.assertEqual(indexes, 5)


class SqlActivityLogOutputTests(unittest.TestCase):
    def setUp(self):
        self.output = OUTPUT.LogOutput()

    def test_generic_query_columns_are_rendered_without_an_action_color(self):
        entry = self.output.format_entry({"answer": "42"})

        self.assertEqual(entry.text, "answer: 42")
        self.assertIsNone(entry.accent_color)

    def test_pages_can_be_serialized_for_user_data_export(self):
        pages = [
            [OUTPUT.LogComponent("header", is_container=False)],
            [OUTPUT.LogComponent("row one"), OUTPUT.LogComponent("row two")],
        ]

        self.assertEqual(self.output.pages_to_text(pages), "header\nrow one\nrow two")

    def test_pagination_respects_component_and_character_limits(self):
        entries = [
            OUTPUT.LogComponent("entry {}".format(index), OUTPUT.Action.EDIT)
            for index in range(25)
        ]
        pages = self.output.paginate(entries, header="25 results fetched")

        self.assertGreater(len(pages), 1)
        for page in pages:
            component_count = sum(
                1 if not component.is_container else 2 for component in page
            )
            self.assertLessEqual(component_count, OUTPUT.LogOutput.MAX_COMPONENTS)
            self.assertLessEqual(
                sum(len(component.text) for component in page),
                OUTPUT.LogOutput.MAX_PAGE_LEN,
            )

    def test_oversized_entry_is_split_without_losing_text(self):
        text = "x" * (OUTPUT.LogOutput.MAX_PAGE_LEN + 10)
        pages = self.output.paginate([OUTPUT.LogComponent(text)])
        components = [component for page in pages for component in page]

        self.assertEqual("".join(component.text for component in components), text)
        self.assertTrue(
            all(
                len(component.text) <= OUTPUT.LogOutput.MAX_PAGE_LEN
                for component in components
            )
        )


if __name__ == "__main__":
    unittest.main()

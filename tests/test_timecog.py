import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
import pytz

from timecog import time_utils, timecog


# Frozen instant: Monday noon in Pacific Standard Time (PST, UTC-8 in December).
# Local wall-clock time is 2026-12-07 12:00; the equivalent UTC instant is
# 2026-12-07 20:00. Parser results are returned as naive UTC datetimes.
USER_TIMEZONE = pytz.timezone('America/Los_Angeles')
FROZEN_NOW_LOCAL = datetime(2026, 12, 7, 12, 0)
FROZEN_NOW_UTC = datetime(2026, 12, 7, 20, 0)


@asynccontextmanager
async def async_context(value):
    yield value


def local_to_utc(year, month, day, hour, minute, tz=USER_TIMEZONE):
    """Convert a local wall-clock time in tz to the naive UTC parser result."""
    local = datetime(year, month, day, hour, minute)
    if hasattr(tz, 'localize'):
        aware = tz.localize(local)
    else:
        aware = local.replace(tzinfo=tz)
    return aware.astimezone(pytz.UTC).replace(tzinfo=None)


class OneShotTimer:
    """Yields exactly once, then stops, for deterministic reminderloop tests."""

    def __init__(self, *args, **kwargs):
        self._done = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._done:
            raise StopAsyncIteration
        self._done = True
        return True


class FrozenDateTime(datetime):
    """Pin now() to the frozen Monday noon instant used by these tests.

    For timezone.utc it returns 2026-12-07 20:00 UTC. Otherwise it returns
    2026-12-07 12:00 local time, supporting pytz zones via localize() and
    fixed-offset datetime.timezone objects via replace(). With tz=None it
    returns the naive local datetime.
    """

    @classmethod
    def now(cls, tz=None):
        if tz is timezone.utc:
            return FROZEN_NOW_UTC.replace(tzinfo=timezone.utc)
        if hasattr(tz, 'localize'):
            return tz.localize(FROZEN_NOW_LOCAL)
        return FROZEN_NOW_LOCAL.replace(tzinfo=tz)


class RemindMeParseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.timezone = USER_TIMEZONE
        self.cog = object.__new__(timecog.TimeCog)
        self.cog.get_timezone = AsyncMock(return_value=(self.timezone, True))
        self.ctx = SimpleNamespace(author=object(), prefix='!', send=AsyncMock())

    async def parse(self, timestr, tz=None, set_tz=True):
        self.cog.get_timezone.return_value = (self.timezone if tz is None else tz, set_tz)
        with patch.object(timecog, 'datetime', FrozenDateTime), patch.object(
            time_utils, 'datetime', FrozenDateTime
        ):
            return await self.cog.remindme_parse(self.ctx, timestr)

    async def parse_exact(self, timestr, tz=None, set_tz=True):
        self.cog.get_timezone.return_value = (self.timezone if tz is None else tz, set_tz)
        with patch.object(timecog, 'datetime', FrozenDateTime), patch.object(
            time_utils, 'datetime', FrozenDateTime
        ):
            return await self.cog.exact_tartintodt(self.ctx, timestr)

    async def test_weekday_reminder_uses_user_timezone(self):
        reminder_time, text = await self.parse('wednesday 10:30pm Check this!')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 9, 22, 30))
        self.assertEqual(text, 'Check this!')

    async def test_weekday_clock_formats_are_all_supported(self):
        for timestr in (
            'wednesday 10:30pm Check this!',
            'wednesday 10:30PM Check this!',
            'wednesday 10:30 pm Check this!',
            'wednesday 10:30 PM Check this!',
        ):
            reminder_time, text = await self.parse(timestr)
            self.assertEqual(reminder_time, local_to_utc(2026, 12, 9, 22, 30))
            self.assertEqual(text, 'Check this!')

    async def test_same_weekday_rolls_forward_when_time_has_passed(self):
        reminder_time, text = await self.parse('monday 11:00AM Do something!')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 14, 11, 0))
        self.assertEqual(text, 'Do something!')

    async def test_same_weekday_uses_today_when_time_is_still_upcoming(self):
        reminder_time, text = await self.parse('monday 1:00 PM Do something!')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 7, 13, 0))
        self.assertEqual(text, 'Do something!')

    async def test_weekday_without_note_returns_none_for_reply_handling(self):
        reminder_time, text = await self.parse('friday 9:15 am')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 11, 9, 15))
        self.assertIsNone(text)

    async def test_weekday_without_time_parses_text(self):
        reminder_time, text = await self.parse('monday do something')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 14, 12, 0))
        self.assertEqual(text, 'do something')

    async def test_weekday_alone_parses(self):
        reminder_time, text = await self.parse('monday')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 14, 12, 0))
        self.assertIsNone(text)

    async def test_weekday_with_numeric_text_keeps_text(self):
        reminder_time, text = await self.parse('monday 2 dozen eggs')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 14, 12, 0))
        self.assertEqual(text, '2 dozen eggs')

    async def test_weekday_with_am_prefix_word_keeps_text(self):
        reminder_time, text = await self.parse('monday 2 amber creatures')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 14, 12, 0))
        self.assertEqual(text, '2 amber creatures')

    async def test_weekday_time_keeps_trailing_time_as_text(self):
        reminder_time, text = await self.parse('monday 2pm 4pm soccer game')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 7, 14, 0))
        self.assertEqual(text, '4pm soccer game')

    async def test_absolute_date_without_time_parses_text(self):
        reminder_time, text = await self.parse("2027-01-01 Don't forget the event on wednesday")

        self.assertEqual(reminder_time, local_to_utc(2027, 1, 1, 12, 0))
        self.assertEqual(text, "Don't forget the event on wednesday")

    async def test_absolute_date_alone_parses(self):
        reminder_time, text = await self.parse('2027-01-01')

        self.assertEqual(reminder_time, local_to_utc(2027, 1, 1, 12, 0))
        self.assertIsNone(text)

    async def test_tomorrow_keeps_date_in_text(self):
        reminder_time, text = await self.parse('tomorrow 2027-01-01 is the new year!')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 8, 12, 0))
        self.assertEqual(text, '2027-01-01 is the new year!')

    async def test_tomorrow_alone_parses(self):
        reminder_time, text = await self.parse('tomorrow')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 8, 12, 0))
        self.assertIsNone(text)

    async def test_month_name_parses(self):
        reminder_time, text = await self.parse('december 11 do something')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 11, 12, 0))
        self.assertEqual(text, 'do something')

    async def test_month_name_abbreviation_parses(self):
        reminder_time, text = await self.parse('dec 11 do something')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 11, 12, 0))
        self.assertEqual(text, 'do something')

    async def test_all_month_names_parse(self):
        months = (
            ('january', 1), ('february', 2), ('march', 3), ('april', 4),
            ('may', 5), ('june', 6), ('july', 7), ('august', 8),
            ('september', 9), ('sept', 9), ('october', 10), ('november', 11),
            ('december', 12),
        )
        for month, number in months:
            reminder_time, text = await self.parse('{} 15 do something'.format(month))
            # Months before the frozen "now" (Dec 7) roll forward a year.
            year = 2026 if number == 12 else 2027
            self.assertEqual(reminder_time, local_to_utc(year, number, 15, 12, 0))
            self.assertEqual(text, 'do something')

    async def test_relative_duration_days(self):
        reminder_time, text = await self.parse('5 days do something')

        self.assertEqual(reminder_time, FROZEN_NOW_UTC + timedelta(days=5))
        self.assertEqual(text, 'do something')

    async def test_relative_duration_parses_without_configured_timezone(self):
        reminder_time, text = await self.parse('5 days do something', set_tz=False)

        self.assertEqual(reminder_time, FROZEN_NOW_UTC + timedelta(days=5))
        self.assertEqual(text, 'do something')
        self.ctx.send.assert_not_awaited()

    async def test_relative_duration_abbreviated_days(self):
        reminder_time, text = await self.parse('5d do something')

        self.assertEqual(reminder_time, FROZEN_NOW_UTC + timedelta(days=5))
        self.assertEqual(text, 'do something')

    async def test_relative_duration_weeks(self):
        reminder_time, text = await self.parse('5w do something')

        self.assertEqual(reminder_time, FROZEN_NOW_UTC + timedelta(weeks=5))
        self.assertEqual(text, 'do something')

    async def test_noon_and_midnight_are_explicit(self):
        noon, noon_text = await self.parse('tuesday 12:00pm do something')
        self.assertEqual(noon, local_to_utc(2026, 12, 8, 12, 0))
        self.assertEqual(noon_text, 'do something')

        midnight, midnight_text = await self.parse('tuesday 12:00am do something')
        self.assertEqual(midnight, local_to_utc(2026, 12, 8, 0, 0))
        self.assertEqual(midnight_text, 'do something')

    async def test_omitted_year_past_date_rolls_to_next_year(self):
        reminder_time, text = await self.parse('december 1 do something')

        self.assertEqual(reminder_time, local_to_utc(2027, 12, 1, 12, 0))
        self.assertEqual(text, 'do something')

    async def test_exactly_two_years_is_allowed(self):
        reminder_time, text = await self.parse('2 years do something')

        self.assertEqual(reminder_time, local_to_utc(2028, 12, 7, 12, 0))
        self.assertEqual(text, 'do something')

    async def test_fixed_offset_timezone_is_supported(self):
        fixed_timezone = timezone(timedelta(hours=5, minutes=30))

        reminder_time, text = await self.parse('friday 9:15am Note', tz=fixed_timezone)

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 11, 9, 15, tz=fixed_timezone))
        self.assertEqual(text, 'Note')

    async def test_existing_absolute_datetime_format_is_preserved(self):
        reminder_time, text = await self.parse('2026-12-10 06:12 Existing format')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 10, 6, 12))
        self.assertEqual(text, 'Existing format')

    async def test_clock_time_in_past_rolls_to_tomorrow(self):
        reminder_time, text = await self.parse('10:30 AM Existing clock format')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 8, 10, 30))
        self.assertEqual(text, 'Existing clock format')

    async def test_relative_duration_format_is_preserved(self):
        reminder_time, text = await self.parse('5 weeks Relative format')

        self.assertEqual(reminder_time, FROZEN_NOW_UTC + timedelta(weeks=5))
        self.assertEqual(text, 'Relative format')

    async def test_exact_datetime_uses_shared_timezone_parser(self):
        reminder_time = await self.parse_exact('2026-12-10 6:12pm')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 10, 18, 12))

    async def test_exact_time_without_meridiem_is_assumed_pm_when_hour_has_passed(self):
        """At noon, bare '6:12' resolves to 18:12 local today (PM default)."""
        reminder_time = await self.parse_exact('6:12')

        # 18:12 PST on Dec 7 is 02:12 UTC on Dec 8, crossing midnight UTC.
        self.assertEqual(reminder_time, local_to_utc(2026, 12, 7, 18, 12))

    async def test_exact_time_normalizes_hours_over_24(self):
        reminder_time = await self.parse_exact('25:00')

        # 25:00 wraps to 01:00 local the next day (Dec 8 PST -> 09:00 UTC).
        self.assertEqual(reminder_time, local_to_utc(2026, 12, 8, 1, 0))

    async def test_exact_parser_supports_fixed_offset_timezones(self):
        fixed_timezone = timezone(timedelta(hours=5, minutes=30))

        reminder_time = await self.parse_exact('2026-12-10 6:12pm', tz=fixed_timezone)

        self.assertEqual(
            reminder_time, local_to_utc(2026, 12, 10, 18, 12, tz=fixed_timezone)
        )

    async def test_shared_reminder_storage_preserves_channel_and_confirmation(self):
        reminders = []
        user_config = SimpleNamespace(
            reminders=lambda: async_context(reminders),
            show_tz=AsyncMock(return_value=True),
        )
        self.cog.config = SimpleNamespace(user=Mock(return_value=user_config))
        self.cog.remindme_parse = AsyncMock(return_value=(datetime(2026, 12, 10), 'Do it'))
        self.ctx.channel = object()

        with patch.object(timecog, 'format_rm_time', return_value='at the right time'):
            await self.cog._add_reminder(self.ctx, 'tomorrow Do it', 123,
                                         'In this channel, I will tell you ')

        self.assertEqual(reminders, [(datetime(2026, 12, 10).timestamp(), 'Do it', -1, 123)])
        self.ctx.send.assert_awaited_once_with('In this channel, I will tell you at the right time')

    async def test_add_reminder_returns_early_on_none_parse(self):
        reminders = []
        user_config = SimpleNamespace(
            reminders=lambda: async_context(reminders),
            show_tz=AsyncMock(return_value=True),
        )
        self.cog.config = SimpleNamespace(user=Mock(return_value=user_config))
        self.cog.remindme_parse = AsyncMock(return_value=None)
        self.ctx.channel = object()
        self.ctx.message = SimpleNamespace(reference=None)

        result = await self.cog._add_reminder(self.ctx, '2026-02-30 10:00 Invalid date', 0,
                                              'I will tell you ')

        self.assertIsNone(result)
        self.assertEqual(reminders, [])
        self.ctx.send.assert_not_awaited()

    async def test_schedule_updates_share_missing_schedule_feedback(self):
        schedules = {'weekly': {'enabled': False, 'interval': 60}}
        schedule_config = SimpleNamespace(schedules=lambda: async_context(schedules))
        self.cog.config = SimpleNamespace(guild=Mock(return_value=schedule_config))
        self.ctx.guild = object()

        updated = await self.cog._update_schedule(
            self.ctx, 'weekly', {'enabled': True, 'interval': 120}
        )

        self.assertTrue(updated)
        self.assertEqual(schedules['weekly'], {'enabled': True, 'interval': 120})

        self.ctx.send.reset_mock()
        updated = await self.cog._update_schedule(self.ctx, 'missing', {'enabled': True})

        self.assertFalse(updated)
        self.ctx.send.assert_awaited_once_with('There is no schedule with this name.')

    async def test_schedule_delay_branch_uses_delay_as_start_and_duration_as_interval(self):
        schedules = {}
        schedule_config = SimpleNamespace(schedules=lambda: async_context(schedules))
        self.cog.config = SimpleNamespace(guild=Mock(return_value=schedule_config))
        self.ctx.guild = object()
        self.ctx.channel = SimpleNamespace(id=789)
        self.ctx.message = SimpleNamespace(reference=None)
        sent_message = SimpleNamespace(delete=AsyncMock())
        self.ctx.send = AsyncMock(return_value=sent_message)

        with patch.object(timecog, 'utcnow', return_value=FROZEN_NOW_UTC), patch.object(
            timecog.asyncio, 'sleep', new=AsyncMock()
        ):
            await timecog.TimeCog.schedule.callback(
                self.cog, self.ctx, name='weekly', text='1d|3 minutes something'
            )

        self.assertEqual(schedules['weekly']['interval'], 86400)
        self.assertEqual(
            schedules['weekly']['start'],
            (FROZEN_NOW_UTC + timedelta(minutes=3)).timestamp(),
        )
        self.assertEqual(schedules['weekly']['message'], 'something')

    async def test_schedule_delay_forms_use_delay_as_start(self):
        for text in ('1d in 3 minutes something', '1d starting in 3 minutes something'):
            with self.subTest(text=text):
                schedules = {}
                schedule_config = SimpleNamespace(schedules=lambda: async_context(schedules))
                self.cog.config = SimpleNamespace(guild=Mock(return_value=schedule_config))
                self.ctx.guild = object()
                self.ctx.channel = SimpleNamespace(id=789)
                self.ctx.message = SimpleNamespace(reference=None)
                sent_message = SimpleNamespace(delete=AsyncMock())
                self.ctx.send = AsyncMock(return_value=sent_message)

                with patch.object(timecog, 'utcnow', return_value=FROZEN_NOW_UTC), patch.object(
                    timecog.asyncio, 'sleep', new=AsyncMock()
                ):
                    await timecog.TimeCog.schedule.callback(
                        self.cog, self.ctx, name='weekly', text=text
                    )

                self.assertEqual(schedules['weekly']['interval'], 86400)
                self.assertEqual(
                    schedules['weekly']['start'],
                    (FROZEN_NOW_UTC + timedelta(minutes=3)).timestamp(),
                )
                self.assertEqual(schedules['weekly']['message'], 'something')

    async def test_get_timezone_defaults_to_utc_without_preferences_cog(self):
        self.cog.bot = SimpleNamespace(get_cog=Mock(return_value=None))

        user_timezone, configured = await timecog.TimeCog.get_timezone(self.cog, self.ctx.author)

        self.assertIs(user_timezone, pytz.UTC)
        self.assertTrue(configured)

    async def test_get_timezone_returns_utc_when_user_has_no_preference(self):
        preferences = SimpleNamespace(get_user_timezone=AsyncMock(return_value=None))
        self.cog.bot = SimpleNamespace(get_cog=Mock(return_value=preferences))

        user_timezone, configured = await timecog.TimeCog.get_timezone(self.cog, self.ctx.author)

        self.assertIs(user_timezone, pytz.UTC)
        self.assertFalse(configured)

    async def test_get_timezone_returns_user_preference(self):
        preferences = SimpleNamespace(get_user_timezone=AsyncMock(return_value=self.timezone))
        self.cog.bot = SimpleNamespace(get_cog=Mock(return_value=preferences))

        user_timezone, configured = await timecog.TimeCog.get_timezone(self.cog, self.ctx.author)

        self.assertIs(user_timezone, self.timezone)
        self.assertTrue(configured)

    async def test_export_and_delete_user_data(self):
        user_config = SimpleNamespace(
            reminders=AsyncMock(return_value=[(1, 'one'), (2, 'two')]),
            clear=AsyncMock(),
        )
        self.cog.config = SimpleNamespace(user_from_id=Mock(return_value=user_config))

        data = await self.cog.red_get_data_for_user(user_id=42)
        self.assertEqual(data['user_data.txt'].getvalue(), b'You have 2 reminder(s) set.\n')

        await self.cog.red_delete_data_for_user(requester=None, user_id=42)
        user_config.clear.assert_awaited_once()

    async def test_export_empty_user_data(self):
        user_config = SimpleNamespace(reminders=AsyncMock(return_value=[]))
        self.cog.config = SimpleNamespace(user_from_id=Mock(return_value=user_config))

        data = await self.cog.red_get_data_for_user(user_id=42)

        self.assertEqual(
            data['user_data.txt'].getvalue(),
            b'No data is stored for user with ID 42.\n',
        )

    async def test_cog_unload_cancels_reminder_loop(self):
        reminder_loop = SimpleNamespace(cancel=Mock())
        self.cog._reminder_loop = reminder_loop

        self.cog.cog_unload()

        reminder_loop.cancel.assert_called_once_with()

    async def test_huge_months_duration_is_rejected(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await self.parse('999999 months do something')

    async def test_huge_years_duration_is_rejected(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await self.parse('999999 years do something')

    async def test_exact_huge_duration_is_rejected(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await self.parse_exact('999999 months')

    async def test_relative_duration_in_the_past_is_rejected(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await self.parse('-1 day Past reminder')

    async def test_unparseable_input_is_rejected(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await self.parse('not a time')

    async def test_invalid_calendar_date_sends_feedback(self):
        result = await self.parse('2026-02-30 10:00 Invalid date')

        self.assertIsNone(result)
        self.ctx.send.assert_awaited_once()

    async def test_absolute_reminder_requires_configured_timezone(self):
        result = await self.parse('monday 11:00am Reminder', set_tz=False)

        self.assertIsNone(result)
        self.ctx.send.assert_awaited_once()

    async def test_extremely_large_relative_duration_is_rejected(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await self.parse('999999999 days Too far')

    async def test_two_year_max_rejects_relative(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await self.parse('3 years do something')

    async def test_two_year_max_rejects_absolute(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await self.parse('2030-01-01 do something')

    async def test_two_year_max_rejects_relative_plus_one_day(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await self.parse('2 years 1 day do something')

    async def test_two_year_max_rejects_absolute_one_day_over(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await self.parse('2028-12-08 do something')

    async def test_two_year_max_allows_absolute_at_boundary(self):
        reminder_time, text = await self.parse('2028-12-07 12:00pm do something')
        self.assertEqual(reminder_time, local_to_utc(2028, 12, 7, 12, 0))
        self.assertEqual(text, 'do something')

    async def test_partial_clock_time_is_rejected(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await self.parse('10:345 do something')

    async def test_schedule_interval_rejects_uppercase_units_as_before(self):
        interval_command = timecog.TimeCog.schedule.get_command('interval')

        await interval_command.callback(self.cog, self.ctx, name='weekly', interval_time='1D')

        self.ctx.send.assert_awaited_once_with('Invalid interval.')

    async def test_time_command_reports_invalid_timezone(self):
        await timecog.TimeCog.time.callback(self.cog, self.ctx, tz='Not/A_Timezone')

        self.ctx.send.assert_awaited_once_with('Failed to parse tz: Not/A_Timezone')

    async def test_timeto_reports_invalid_timezone(self):
        await timecog.TimeCog.timeto.callback(
            self.cog, self.ctx, tz='Not/A_Timezone', timestr='also invalid'
        )

        self.ctx.send.assert_awaited_once_with('Failed to parse tz: Not/A_Timezone')

    async def test_timeto_reports_invalid_time(self):
        await timecog.TimeCog.timeto.callback(self.cog, self.ctx, tz='PST', timestr='not a time')

        self.ctx.send.assert_awaited_once_with('Failed to parse argument: not a time')

    async def test_time_command_reports_invalid_out_of_range_offset(self):
        await timecog.TimeCog.time.callback(self.cog, self.ctx, tz='UTC+25')

        self.ctx.send.assert_awaited_once_with('Failed to parse tz: UTC+25')

    async def _run_reminderloop(self, reminders, send_side_effect=None):
        live = [list(r) for r in reminders]
        user_id = 12345
        user = SimpleNamespace(send=AsyncMock(side_effect=send_side_effect))
        user_config = SimpleNamespace(reminders=lambda: async_context(live))
        self.cog.config = SimpleNamespace(
            all_users=AsyncMock(return_value={user_id: {'reminders': [list(r) for r in live]}}),
            all_guilds=AsyncMock(return_value={}),
            user_from_id=Mock(return_value=user_config),
        )
        self.cog.bot = SimpleNamespace(
            wait_until_ready=AsyncMock(),
            get_cog=Mock(return_value=self.cog),
            get_user=Mock(return_value=user),
            get_channel=Mock(return_value=None),
        )
        with patch.object(timecog, 'repeating_timer', OneShotTimer), patch.object(
            timecog, 'utcnow', return_value=FROZEN_NOW_UTC
        ):
            await self.cog.reminderloop()
        return live, user

    async def test_reminderloop_mixed_due_reminders_no_crash(self):
        live, user = await self._run_reminderloop(
            [[0.0, 'once', -1, 0], [0.0, 'repeat', 60, 0]]
        )

        self.assertEqual(live, [[60.0, 'repeat', 60, 0]])
        self.assertEqual(user.send.await_count, 2)
        self.assertEqual([c.args[0] for c in user.send.await_args_list], ['once', 'repeat'])

    async def test_reminderloop_send_httpexception_does_not_kill_loop(self):
        live, _ = await self._run_reminderloop(
            [[0.0, 'once', -1, 0]],
            send_side_effect=discord.HTTPException(Mock(), 'boom'),
        )

        self.assertEqual(live, [])

    async def test_every_rejects_month_interval(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await timecog.TimeCog.every.callback(self.cog, self.ctx, text='1 month do something')

    async def test_every_rejects_year_interval(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await timecog.TimeCog.every.callback(self.cog, self.ctx, text='1 year do something')

    async def test_every_rejects_non_positive_interval(self):
        for text in ('0d do something', '-1d do something', 'now do something'):
            with self.subTest(text=text):
                with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
                    await timecog.TimeCog.every.callback(self.cog, self.ctx, text=text)

    async def test_every_rejects_negative_start_delay(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await timecog.TimeCog.every.callback(
                self.cog, self.ctx, text='1d in -3 minutes do something'
            )

    async def test_schedule_rejects_month_interval(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await timecog.TimeCog.schedule.callback(
                self.cog, self.ctx, name='weekly', text='1 month something'
            )

    async def test_schedule_rejects_non_positive_interval(self):
        for text in ('0d something', '-1d something', 'now something'):
            with self.subTest(text=text):
                with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
                    await timecog.TimeCog.schedule.callback(
                        self.cog, self.ctx, name='weekly', text=text
                    )

    async def test_schedule_rejects_negative_start_delay(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await timecog.TimeCog.schedule.callback(
                self.cog, self.ctx, name='weekly', text='1d in -3 minutes something'
            )

    async def test_schedule_interval_rejects_month_year_zero_negative(self):
        interval_command = timecog.TimeCog.schedule.get_command('interval')
        for interval_time in ('1 month', '1 year', '0d', '-1d'):
            with self.subTest(interval_time=interval_time):
                with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
                    await interval_command.callback(
                        self.cog, self.ctx, name='weekly', interval_time=interval_time
                    )

    async def test_every_without_reminder_text_sends_help(self):
        ctx = SimpleNamespace(author=object(), prefix='!', send=AsyncMock(),
                              send_help=AsyncMock(), message=SimpleNamespace(reference=None))
        reminders = []
        user_config = SimpleNamespace(
            reminders=lambda: async_context(reminders),
            show_tz=AsyncMock(return_value=True),
        )
        self.cog.config = SimpleNamespace(user=Mock(return_value=user_config))

        await timecog.TimeCog.every.callback(self.cog, ctx, text='1d')

        ctx.send_help.assert_awaited_once()
        self.assertEqual(reminders, [])

    async def test_every_unresolved_reference_sends_help(self):
        ctx = SimpleNamespace(
            author=object(), prefix='!', send=AsyncMock(), send_help=AsyncMock(),
            message=SimpleNamespace(reference=SimpleNamespace(resolved=None)),
        )

        await timecog.TimeCog.every.callback(self.cog, ctx, text='1d')

        ctx.send_help.assert_awaited_once()

    async def test_add_reminder_unresolved_reference_sends_help(self):
        self.cog.remindme_parse = AsyncMock(return_value=(datetime(2026, 12, 10), None))
        ctx = SimpleNamespace(
            author=object(), prefix='!', send=AsyncMock(), send_help=AsyncMock(),
            channel=object(),
            message=SimpleNamespace(reference=SimpleNamespace(resolved=None)),
        )

        await self.cog._add_reminder(ctx, 'tomorrow', 0, 'I will tell you ')

        ctx.send_help.assert_awaited_once()
        ctx.send.assert_not_awaited()

    async def test_omitted_year_same_day_past_time_is_rejected(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await self.parse('december 7 10:00am Do something')

    async def test_omitted_year_numeric_same_day_past_time_is_rejected(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            await self.parse('12-07 10:00 Do something')

    async def test_exact_omitted_year_past_date_rolls_to_next_year(self):
        reminder_time = await self.parse_exact('01-01')

        self.assertEqual(reminder_time, local_to_utc(2027, 1, 1, 12, 0))

    async def test_exact_date_time_without_meridiem_is_24h(self):
        reminder_time = await self.parse_exact('2026-12-10 06:12')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 10, 6, 12))

    async def test_month_name_with_year(self):
        reminder_time, text = await self.parse('december 11 2027 Note')

        self.assertEqual(reminder_time, local_to_utc(2027, 12, 11, 12, 0))
        self.assertEqual(text, 'Note')

    async def test_month_name_year_like_note_not_parsed_as_year(self):
        reminder_time, text = await self.parse('december 11 2 dozen eggs')

        self.assertEqual(reminder_time, local_to_utc(2026, 12, 11, 12, 0))
        self.assertEqual(text, '2 dozen eggs')

    async def test_remove_rejects_non_positive_index(self):
        reminders = [(1.0, 'one'), (2.0, 'two')]
        user_config = SimpleNamespace(reminders=AsyncMock(return_value=reminders))
        self.cog.config = SimpleNamespace(user=Mock(return_value=user_config))
        for no in (0, -5):
            with self.subTest(no=no):
                self.ctx.send = AsyncMock()
                await timecog.TimeCog.remindme_remove.callback(self.cog, self.ctx, no=no)
                self.ctx.send.assert_awaited_once_with(
                    timecog.inline('There is no reminder #{}'.format(no))
                )
                self.assertEqual(reminders, [(1.0, 'one'), (2.0, 'two')])


class TimeUtilityTests(unittest.TestCase):
    def test_timestr_to_time_accepts_supported_clock_formats(self):
        self.assertEqual(time_utils.timestr_to_time('18:30').tm_hour, 18)
        self.assertEqual(time_utils.timestr_to_time('6:30pm').tm_hour, 18)
        self.assertEqual(time_utils.timestr_to_time('6pm').tm_hour, 18)

    def test_timezone_parser_supports_aliases_and_utc_offsets(self):
        self.assertEqual(time_utils.tzstr_to_tz('PST').zone, 'America/Los_Angeles')
        self.assertEqual(
            time_utils.tzstr_to_tz('UTC+5').utcoffset(None),
            timedelta(hours=5),
        )

    def test_timezone_parser_supports_gmt_bst_cet_aliases(self):
        self.assertEqual(time_utils.tzstr_to_tz('GMT').zone, 'GMT')
        self.assertEqual(time_utils.tzstr_to_tz('BST').zone, 'Europe/London')
        self.assertEqual(time_utils.tzstr_to_tz('CET').zone, 'Europe/Paris')
        self.assertEqual(time_utils.tzstr_to_tz('CEST').zone, 'Europe/Paris')

    def test_duration_parser_combines_units(self):
        self.assertEqual(
            time_utils.tin2tdelta('1 day 2 hours 30 minutes'),
            timedelta(days=1, hours=2, minutes=30),
        )

    def test_utcnow_returns_a_naive_utc_datetime(self):
        with patch.object(time_utils, 'datetime', FrozenDateTime):
            self.assertEqual(time_utils.utcnow(), FROZEN_NOW_UTC)

    def test_duration_formatters_cover_short_and_long_values(self):
        self.assertEqual(time_utils.fmt_hrs_mins(3661), '1hrs 1mins')
        self.assertEqual(time_utils.ydhm(3602), '1 hr')
        self.assertEqual(time_utils.ydhm(0), '<1 minute')

    def test_timezone_name_includes_daylight_saving_name(self):
        timezone_name = time_utils.get_tz_name(
            pytz.timezone('America/Los_Angeles'),
            datetime(2026, 7, 1),
        )

        self.assertEqual(timezone_name, 'PST (PDT)')

    def test_reminder_format_hides_timezone_when_requested(self):
        reminder_time = FROZEN_NOW_UTC + timedelta(hours=1)
        with patch.object(time_utils, 'utcnow', return_value=FROZEN_NOW_UTC):
            result = time_utils.format_rm_time(object(), reminder_time, 'Task', pytz.UTC, False)

        self.assertEqual(result, "'Task' (1 hr from now)")

    def test_reminder_format_includes_local_time_when_visible(self):
        reminder_time = FROZEN_NOW_UTC
        user_timezone = USER_TIMEZONE
        with patch.object(time_utils, 'utcnow', return_value=FROZEN_NOW_UTC):
            result = time_utils.format_rm_time(object(), reminder_time, 'Task', user_timezone, True)

        self.assertIn("'Task' on Monday, Dec 7, 2026 at 12:00 PM PST", result)

    def test_reminder_format_supports_fixed_offset_timezone(self):
        reminder_time = FROZEN_NOW_UTC + timedelta(hours=1)
        fixed_timezone = timezone(timedelta(hours=5, minutes=30))
        with patch.object(time_utils, 'utcnow', return_value=FROZEN_NOW_UTC):
            result = time_utils.format_rm_time(
                object(), reminder_time, 'Task', fixed_timezone, True
            )

        self.assertIn("'Task' on Tuesday, Dec 8, 2026 at 2:30 AM UTC+05:30", result)
        self.assertIn('(1 hr from now)', result)

    def test_timestr_to_time_rejects_invalid_values(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            time_utils.timestr_to_time('25:90')

    def test_duration_parser_rejects_seconds(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            time_utils.tin2tdelta('5 seconds')

    def test_timezone_parser_supports_fractional_offsets(self):
        self.assertEqual(
            time_utils.tzstr_to_tz('UTC+5:30').utcoffset(None),
            timedelta(hours=5, minutes=30),
        )
        self.assertEqual(
            time_utils.tzstr_to_tz('UTC-3:30').utcoffset(None),
            timedelta(hours=-3, minutes=-30),
        )

    def test_timezone_parser_rejects_out_of_range_offsets(self):
        for tzstr in ('UTC+25', 'UTC+24', 'UTC-24', 'UTC+99'):
            with self.subTest(tzstr=tzstr):
                with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
                    time_utils.tzstr_to_tz(tzstr)

    def test_timezone_parser_rejects_invalid_minutes(self):
        with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
            time_utils.tzstr_to_tz('UTC+5:60')

    def test_duration_seconds_rejects_months_and_years(self):
        for tinstr in ('1 month', '1 year', '2 months'):
            with self.subTest(tinstr=tinstr):
                with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
                    time_utils.tin2tdelta_seconds(tinstr)

    def test_duration_seconds_rejects_non_positive(self):
        for tinstr in ('0d', '-1d', 'now'):
            with self.subTest(tinstr=tinstr):
                with self.assertRaises(timecog.commands.UserFeedbackCheckFailure):
                    time_utils.tin2tdelta_seconds(tinstr)

    def test_duration_seconds_accepts_positive(self):
        self.assertEqual(time_utils.tin2tdelta_seconds('1 day'), 86400.0)
        self.assertEqual(time_utils.tin2tdelta_seconds('2 hours'), 7200.0)

    def test_reminder_format_dst_fallback_uses_aware_local_name(self):
        reminder_time = datetime(2026, 11, 1, 7, 30)
        with patch.object(time_utils, 'utcnow', return_value=datetime(2026, 10, 31, 7, 30)):
            result = time_utils.format_rm_time(
                object(), reminder_time, 'Task', pytz.timezone('America/Los_Angeles'), True
            )

        self.assertIn('12:30 AM', result)
        self.assertIn('PDT', result)


if __name__ == '__main__':
    unittest.main()

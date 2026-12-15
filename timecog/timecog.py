import asyncio
import logging
from datetime import datetime, timedelta
from io import BytesIO
from typing import Any, Optional, Tuple

import discord
import pytz
from dateutil.relativedelta import relativedelta
from discord import User
from redbot.core import Config, checks, commands
from redbot.core.bot import Red
from redbot.core.utils.chat_formatting import box, inline, pagify
from tsutils.helper_functions import repeating_timer
from tsutils.user_interaction import send_cancellation_message

from .time_utils import (
    EXACT_DATETIME_PATTERNS,
    EXACT_DURATION_CASE_INSENSITIVE_PATTERN,
    EXACT_DURATION_PATTERN,
    SHORT_DT_FORMAT,
    START_DELAY_PATTERN,
    TIME_AT_PATTERNS,
    TIME_IN_PATTERN,
    datetime_from_match,
    fmt_hrs_mins,
    fmt_time_short,
    format_rm_time,
    localize_datetime,
    tin2tdelta,
    tin2tdelta_seconds,
    timestr_to_time,
    tzstr_to_tz,
    utcnow,
)

logger = logging.getLogger('red.misc-cogs.timecog')


class TimeCog(commands.Cog):
    """Utilities pertaining to time"""

    def __init__(self, bot: Red, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.config = Config.get_conf(self, identifier=7173306)
        self.config.register_user(reminders=[], tz='', show_tz=True)
        self.config.register_guild(schedules={})

        """
        CONFIG: Config
        |   USERS: Config
        |   |   reminders: list
        |   |   |   REMINDER: tuple
        |   |   |   |   TIME: int (timestamp)
        |   |   |   |   TEXT: str
        |   |   |   |   INTERVAL: Optional[int]
        |   |   |   |   CHAN_ID: int
        |   |   tz: str (tzstr)
        |   CHANNELS: Config
        |   |   schedules: dict
        |   |   |   NAME: dict
        |   |   |   |   start: int (timestamp) (unused)
        |   |   |   |   time: int (timestamp)
        |   |   |   |   end: int (timestamp)
        |   |   |   |   interval: int (seconds)
        |   |   |   |   enabled: bool
        |   |   |   |   channels: list (cids)
        |   |   |   |   message: str
        """

        self._reminder_loop = bot.loop.create_task(self.reminderloop())

        self.bot = bot

    async def red_get_data_for_user(self, *, user_id):
        """Get a user's personal data."""
        udata = await self.config.user_from_id(user_id).reminders()

        data = "You have {} reminder(s) set.\n".format(len(udata))

        if not udata:
            data = "No data is stored for user with ID {}.\n".format(user_id)

        return {"user_data.txt": BytesIO(data.encode())}

    async def red_delete_data_for_user(self, *, requester, user_id):
        """Delete a user's personal data."""
        await self.config.user_from_id(user_id).clear()

    def cog_unload(self):
        self._reminder_loop.cancel()

    async def restart_loop(self):
        while True:
            try:
                await asyncio.sleep(60 * 60)
                if self._reminder_loop.done():
                    logger.info("Refreshing TimeCog loop...")
                    error = self._reminder_loop.exception()
                    if error is not None:
                        logger.error("Exception in TimeCog loop: {!r}".format(error))
                    self._reminder_loop = self.bot.loop.create_task(self.reminderloop())
            except Exception:
                pass

    async def remindme_parse(self, ctx, timestr):
        """Reminds you to do something at a specified time

        [p]remindme 2020-04-13 06:12 Do something!
        [p]remindme 5 weeks Do something!
        [p]remindme 4:13 PM Do something!
        [p]remindme 2020-05-03 Do something!
        [p]remindme 04-13 Do something!
        [p]remindme monday 11:00am Do something!
        """

        user_timezone, set_tz = await self.get_timezone(ctx.author)

        for pattern in TIME_AT_PATTERNS:
            match = pattern.match(timestr)
            if not match:
                continue
            match_dict = match.groupdict()
            text = timestr[match.end():].strip()
            if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
                text = text[1:-1]
            text = text or None

            now = datetime.now(tz=user_timezone)
            try:
                parsed_datetime = datetime_from_match(match_dict, now, 'AM')
                if parsed_datetime is None:
                    continue
                reminder_datetime, weekday = parsed_datetime
            except ValueError as e:
                await ctx.send(inline(str(e).capitalize()))
                return

            if not set_tz:
                await ctx.send(
                    "Please configure your personal timezone with `{0.prefix}pref timezone` first.".format(ctx))
                return

            if not weekday and reminder_datetime < now.replace(tzinfo=None):
                has_date = bool(match_dict.get('month') or match_dict.get('month_name'))
                has_year = bool(match_dict.get('year') or match_dict.get('year2'))
                if has_date and not has_year:
                    if reminder_datetime.date() < now.date():
                        reminder_datetime += relativedelta(years=1)
                else:
                    reminder_datetime += timedelta(days=1)
            rmtime = localize_datetime(user_timezone, reminder_datetime)
            rmtime = rmtime.astimezone(pytz.utc).replace(tzinfo=None)
            break
        else:
            match = TIME_IN_PATTERN.search(timestr)
            if not match:  # Only use the first one
                raise commands.UserFeedbackCheckFailure("Invalid time string: " + timestr)
            tinstrs, text = match.groups()
            rmtime = utcnow()
            try:
                rmtime += tin2tdelta(tinstrs)
            except (OverflowError, ValueError):
                raise commands.UserFeedbackCheckFailure(
                    inline("That's way too far in the future!  Please keep it in your lifespan!"))

        if rmtime < (utcnow() - timedelta(seconds=1)):
            raise commands.UserFeedbackCheckFailure(inline("You can't set a reminder in the past!  If only..."))
        if rmtime > (utcnow() + relativedelta(years=2)):
            raise commands.UserFeedbackCheckFailure(
                inline("That's more than 2 years in the future!  Please keep it within 2 years."))

        return rmtime, text

    @commands.group(usage="<time> <reminder>", aliases=['remindmeat', 'remindmein'], invoke_without_command=True)
    async def remindme(self, ctx, *, timestr):
        await self._add_reminder(ctx, timestr, 0, "I will tell you ")

    @commands.command(usage="<time> <reminder>")
    @checks.mod_or_permissions(manage_messages=True)
    async def remindmehere(self, ctx, *, timestr):
        await self._add_reminder(
            ctx,
            timestr,
            ctx.channel.id,
            "In this channel, I will tell you ",
        )

    async def _add_reminder(self, ctx, timestr, channel_id, response_prefix):
        parsed = await self.remindme_parse(ctx, timestr)
        if parsed is None:
            return
        rmtime, text = parsed
        if text is None:
            text = self._resolve_reminder_text(ctx, None)
            if text is None:
                return await ctx.send_help()
        user_timezone, set_tz = await self.get_timezone(ctx.author)
        user_show_tz = await self.config.user(ctx.author).show_tz()

        async with self.config.user(ctx.author).reminders() as rms:
            rms.append((rmtime.timestamp(), text, -1, channel_id))

        response = response_prefix + format_rm_time(ctx.channel, rmtime, text, user_timezone, user_show_tz)
        if not set_tz:
            response += '. Configure your personal timezone with `{0.prefix}pref timezone` for accurate times.'.format(
                ctx)
        await ctx.send(response)

    def _resolve_reminder_text(self, ctx, reminder):
        """Return reminder text, falling back to the replied-to message's content."""
        if reminder is not None:
            return reminder
        reference = ctx.message.reference
        if reference is None or reference.resolved is None:
            return None
        return reference.resolved.content

    @remindme.command(hidden=True)
    async def now(self, ctx, *, reminder):
        await ctx.author.send(reminder)

    @remindme.command(usage="<time> <reminder>")
    async def every(self, ctx, *, text):
        """Reminds you to do something at a specified time at a specified interval

        [p]remindme every 1d Do something!
        [p]remindme every 1d in 3 minutes Do something!
        [p]remindme every 1 week | 3 minutes something!
        """
        match = START_DELAY_PATTERN.search(text)
        if match:
            tinstrs, tinstart, reminder = match.groups()
            if reminder is None:
                reminder = self._resolve_reminder_text(ctx, None)
                if reminder is None:
                    return await ctx.send_help()
        else:
            match = TIME_IN_PATTERN.search(text)
            if not match:
                await ctx.send("Invalid interval")
                return
            tinstart = "now"
            tinstrs, reminder = match.groups()
            if reminder is None:
                reminder = self._resolve_reminder_text(ctx, None)
                if reminder is None:
                    return await ctx.send_help()
        now = utcnow()
        try:
            start_dt = now + tin2tdelta(tinstart)
        except (OverflowError, ValueError):
            raise commands.UserFeedbackCheckFailure(
                inline("That's way too far in the future! Please keep it in your lifespan!"))
        if start_dt < now:
            raise commands.UserFeedbackCheckFailure(inline("Start delay can't be negative."))
        interval = tin2tdelta_seconds(tinstrs)
        async with self.config.user(ctx.author).reminders() as rms:
            rms.append((start_dt.timestamp(), reminder, interval, 0))
        user_show_tz = await self.config.user(ctx.author).show_tz()
        await ctx.send("I will tell you {} and every {} seconds after that."
                       "".format(format_rm_time(
            ctx.channel,
            start_dt,
            reminder,
            (await self.get_timezone(ctx.author))[0],
            user_show_tz),
            interval))

    @remindme.command(aliases=["list"])
    async def get(self, ctx):
        """Get a list of all pending reminders"""
        rlist = sorted((await self.config.user(ctx.author).reminders()), key=lambda x: x[0])
        if not rlist:
            await ctx.send(inline("You have no pending reminders!"))
            return
        tz, _ = await self.get_timezone(ctx.author)
        user_show_tz = await self.config.user(ctx.author).show_tz()
        o = []
        for c, rm in enumerate(rlist):
            timestamp = rm[0]
            reminder = rm[1]
            ftime = format_rm_time(ctx.channel, datetime.fromtimestamp(float(timestamp)), reminder, tz, user_show_tz)
            if len(rm) > 2 and rm[2] != -1:
                ftime += f" (every {rm[2]} seconds)"
            if len(rm) > 3 and rm[3] != 0:
                ftime += f" (in #{self.bot.get_channel(rm[3])})"
            o.append(str(c + 1) + ": " + ftime)
        for page in pagify('\n'.join(o)):
            await ctx.send(box(page))

    @remindme.command(name="remove", aliases=["rm", "delete", "del"])
    async def remindme_remove(self, ctx, no: int):
        """Remove a specific pending reminder"""
        rlist = sorted(await self.config.user(ctx.author).reminders(), key=lambda x: x[0])
        if no < 1 or len(rlist) < no:
            await ctx.send(inline("There is no reminder #{}".format(no)))
            return
        async with self.config.user(ctx.author).reminders() as rms:
            rms.remove(rlist[no - 1])
        await ctx.tick()

    @remindme.command()
    async def purge(self, ctx):
        """Delete all pending reminders."""
        await self.config.user(ctx.author).reminders.set([])
        await ctx.tick()

    @remindme.command()
    async def toggletzprivate(self, ctx, private: bool = True):
        """Hide/show your time zone in reminders"""
        await self.config.user(ctx.author).show_tz.set(not private)
        if private:
            await ctx.send("Ok, your time zone is now set to **private**."
                           " I will **hide** your time zone when I confirm"
                           " or list your reminders in a server.")
        else:
            await ctx.send("Ok, your time zone is now set to **public**."
                           " I will **show** your time zone when I confirm"
                           " or list your reminders in a server.")

    @remindme.command(aliases=['setmytz', 'settimezone', 'setmytimezone'])
    async def settz(self, ctx, *, tz):
        user_preferences_cog: Any = self.bot.get_cog("UserPreferences")
        if user_preferences_cog is None:
            return await send_cancellation_message(ctx, "UserPreferences cog is not loaded."
                                                        " Please alert an administrator.")
        await user_preferences_cog.timezone(ctx, tzstr=tz)

    @commands.group(invoke_without_command=True, usage="<time> <reminder>")
    @checks.mod_or_permissions(administrator=True)
    async def schedule(self, ctx, name, *, text):
        """Sets up a schedule to fire at the specified interval

        [p]schedule name 1d Do something!
        [p]schedule name 5 hours Do something!
        """
        match = START_DELAY_PATTERN.search(text)
        if match:
            tinstrs, tinstart, reminder = match.groups()
            if reminder is None:
                reminder = self._resolve_reminder_text(ctx, None)
                if reminder is None:
                    return await ctx.send_help()
        else:
            match = TIME_IN_PATTERN.search(text)
            if not match:
                if name.isdigit() or TIME_IN_PATTERN.search(name + " ."):
                    await ctx.send("Invalid interval.  Remember to put 'name' as the first argument.")
                else:
                    await ctx.send_help()
                return
            tinstart = "now"
            tinstrs, reminder = match.groups()
            if reminder is None:
                reminder = self._resolve_reminder_text(ctx, None)
                if reminder is None:
                    return await ctx.send_help()
        now = utcnow()
        try:
            start_dt = now + tin2tdelta(tinstart)
        except (OverflowError, ValueError):
            raise commands.UserFeedbackCheckFailure(
                inline("That's way too far in the future! Please keep it in your lifespan!"))
        if start_dt < now:
            raise commands.UserFeedbackCheckFailure(inline("Start delay can't be negative."))
        interval = tin2tdelta_seconds(tinstrs)
        start = start_dt.timestamp()

        async with self.config.guild(ctx.guild).schedules() as schedules:
            if name in schedules:
                await ctx.send("There is already a schedule with this name.")
                return
            schedules[name] = {
                "start": start,
                "time": start,
                "end": 2e11,
                "interval": interval,
                "enabled": True,
                "channels": [ctx.channel.id],
                "message": reminder,
            }
        m = await ctx.send("Schedule created.")
        await asyncio.sleep(5.)
        await m.delete()

    async def _update_schedule(self, ctx, name, updates):
        async with self.config.guild(ctx.guild).schedules() as schedules:
            if name not in schedules:
                await ctx.send("There is no schedule with this name.")
                return False
            schedules[name].update(updates)
        return True

    @schedule.command(aliases=["start"])
    async def begin(self, ctx, name, *, start_time):
        """Sets the start time for a schedule."""
        start_time = await self.exact_tartintodt(ctx, start_time)
        if start_time is None:
            return
        start_timestamp = start_time.timestamp()
        if not await self._update_schedule(
            ctx, name, {'start': start_timestamp, 'time': start_timestamp}
        ):
            return
        await ctx.tick()

    @schedule.command()
    async def end(self, ctx, name, *, end_time):
        """Sets the end time for a schedule."""
        end_time = await self.exact_tartintodt(ctx, end_time)
        if end_time is None:
            return
        if not await self._update_schedule(ctx, name, {'end': end_time.timestamp()}):
            return
        await ctx.tick()

    @schedule.command()
    async def interval(self, ctx, name, *, interval_time):
        """Sets the interval for a schedule."""
        if not EXACT_DURATION_PATTERN.match(interval_time):
            await ctx.send("Invalid interval.")
            return
        interval = tin2tdelta_seconds(interval_time)
        if not await self._update_schedule(ctx, name, {'interval': interval}):
            return
        await ctx.tick()

    @schedule.command()
    async def message(self, ctx, name, *, message):
        """Sets the message for a schedule."""
        if not await self._update_schedule(ctx, name, {'message': message}):
            return
        await ctx.tick()

    @schedule.group()
    async def channel(self, ctx):
        """Set or remove channels for a schedule."""

    @channel.command()
    async def add(self, ctx, name, channel: discord.TextChannel):
        """Add a channel."""
        async with self.config.guild(ctx.guild).schedules() as schedules:
            if name not in schedules:
                await ctx.send("There is no schedule with this name.")
                return
            if channel.id in schedules[name]['channels']:
                await ctx.send("This channel is already registered.")
                return
            schedules[name]['channels'].append(channel.id)
        await ctx.tick()

    @channel.command(name="remove")
    async def channel_remove(self, ctx, name, channel: discord.TextChannel):
        """Remove a channel."""
        async with self.config.guild(ctx.guild).schedules() as schedules:
            if name not in schedules:
                await ctx.send("There is no schedule with this name.")
                return
            if channel.id not in schedules[name]['channels']:
                await ctx.send("This channel is not registered.")
                return
            schedules[name]['channels'].remove(channel.id)
        await ctx.tick()

    @channel.command(name="list")
    async def channel_list(self, ctx, name):
        """List the registered channels."""
        async with self.config.guild(ctx.guild).schedules() as schedules:
            if name not in schedules:
                await ctx.send("There is no schedule with this name.")
                return
            if not schedules[name]['channels']:
                await ctx.send("This schedule has no channels.")
                return
            o = ""
            for c in schedules[name]['channels']:
                ch = self.bot.get_channel(c)
                if ch:
                    o += "{} ({})\n".format(ch.name, c)
                else:
                    o += "deleted-channel ({})\n".format(c)
        for p in pagify(o):
            await ctx.send(box(p))

    @schedule.command()
    async def enable(self, ctx, name):
        """Enable a schedule."""
        if not await self._update_schedule(ctx, name, {'enabled': True}):
            return
        await ctx.tick()

    @schedule.command()
    async def disable(self, ctx, name):
        """Disable a schedule."""
        if not await self._update_schedule(ctx, name, {'enabled': False}):
            return
        await ctx.tick()

    @schedule.command(name="remove")
    async def schedule_remove(self, ctx, name):
        """Remove a schedule."""
        async with self.config.guild(ctx.guild).schedules() as schedules:
            if name not in schedules:
                await ctx.send("There is no schedule with this name.")
                return
            del schedules[name]
        await ctx.send(inline("Deleted schedule {}.".format(name)))

    @schedule.command(name="list")
    async def schedule_list(self, ctx):
        """List the guild's schedules."""
        async with self.config.guild(ctx.guild).schedules() as schedules:
            o = ""
            for n, s in schedules.items():
                o += " - {}{}\n".format(n, " (disabled)" if not s['enabled'] else " (expired)" if s[
                                                                                                      'end'] < utcnow().timestamp() else "")
                o += "   - Start Time: {}\n".format(datetime.fromtimestamp(s['start']).strftime(SHORT_DT_FORMAT))
                o += "   - Next Time: {}\n".format(datetime.fromtimestamp(s['time']).strftime(SHORT_DT_FORMAT))
                o += "   - End Time: {}\n".format(datetime.fromtimestamp(s['end']).strftime(SHORT_DT_FORMAT))
                o += "   - Interval: {}\n".format(timedelta(seconds=s['interval']))
                o += "   - Message: {}\n".format(s['message'])
        if not o:
            await ctx.send(inline("There are no schedules for this guild."))
        for page in pagify(o):
            await ctx.send(box(page))

    async def reminderloop(self):
        try:
            await self.bot.wait_until_ready()
            async for _ in repeating_timer(10, lambda: self == self.bot.get_cog('TimeCog')):
                urs = await self.config.all_users()
                gds = await self.config.all_guilds()
                now = utcnow()
                for u in urs:
                    for rm in urs[u]['reminders']:
                        if datetime.fromtimestamp(float(rm[0])) < now:
                            async with self.config.user_from_id(u).reminders() as rms:
                                if len(rm) > 2 and rm[2] != -1:
                                    for stored in rms:
                                        if list(stored) == list(rm):
                                            stored[0] += stored[2]
                                            break
                                else:
                                    for stored in rms:
                                        if list(stored) == list(rm):
                                            rms.remove(stored)
                                            break
                            try:
                                if len(rm) > 3 and rm[3] != 0:
                                    await self.bot.get_channel(rm[3]).send(rm[1])
                                else:
                                    await self.bot.get_user(u).send(rm[1])
                            except (discord.Forbidden, discord.HTTPException, AttributeError):
                                pass
                for g in gds:
                    for n, sc in gds[g]['schedules'].items():
                        if datetime.fromtimestamp(sc['end']) < now or not sc['enabled']:
                            continue
                        if datetime.fromtimestamp(float(sc['time'])) < now:
                            async with self.config.guild_from_id(g).schedules() as scs:
                                scs[n]['time'] += scs[n]['interval']
                            for ch in sc['channels']:
                                try:
                                    await self.bot.get_channel(ch).send(sc['message'])
                                except (AttributeError, discord.HTTPException):
                                    pass
        except asyncio.CancelledError:
            pass

    @commands.command()
    async def time(self, ctx, *, tz: str):
        """Displays the current time in the supplied timezone"""
        try:
            tz_obj = tzstr_to_tz(tz)
        except commands.UserFeedbackCheckFailure:
            await ctx.send("Failed to parse tz: " + tz)
            return

        now = datetime.now(tz_obj)
        msg = "The time in " + now.strftime('%Z') + " is " + fmt_time_short(now).strip()
        await ctx.send(inline(msg))

    @commands.command()
    async def timeto(self, ctx, tz: str, *, timestr: str):
        """Compute the time remaining until the [timezone] [time].

        The order of arguments does not matter.
        Times should either contain am or pm or will be interpreted in 24-hour time.
        """

        try:
            tz_obj = tzstr_to_tz(tz)
        except commands.UserFeedbackCheckFailure:
            try:
                tz_obj = tzstr_to_tz(timestr)
                timestr, tz = tz, timestr
            except commands.UserFeedbackCheckFailure:
                await ctx.send("Failed to parse tz: " + tz)
                return

        try:
            time_obj = timestr_to_time(timestr)
        except commands.UserFeedbackCheckFailure:
            await ctx.send("Failed to parse argument: " + timestr)
            return

        now = datetime.now(tz_obj)
        req_time = now.replace(hour=time_obj.tm_hour, minute=time_obj.tm_min)

        if req_time < now:
            req_time = req_time + timedelta(days=1)
        delta = req_time - now

        msg = ("There are " + fmt_hrs_mins(delta.total_seconds()).strip() +
               " until " + req_time.strftime('%-I:%M%p').lower() + " in " + now.strftime('%Z'))
        await ctx.send(msg)

    async def exact_tartintodt(self, ctx, timestr, allowtat=True):
        user_timezone, set_tz = await self.get_timezone(ctx.author)

        for pattern in EXACT_DATETIME_PATTERNS:
            if not allowtat:
                continue
            match = pattern.match(timestr)
            if not match:
                continue
            match = match.groupdict()

            if not set_tz:
                await ctx.send(
                    "Please configure your personal timezone with `{0.prefix}pref timezone` first.".format(ctx))
                return

            now = datetime.now(tz=user_timezone)
            try:
                parsed_datetime = datetime_from_match(match, now, 'NONE')
                if parsed_datetime is None:
                    continue
                reminder_datetime, _ = parsed_datetime
                rmtime = localize_datetime(user_timezone, reminder_datetime)
            except ValueError as e:
                await ctx.send(inline(str(e).capitalize()))
                return
            if rmtime < now:
                has_date = bool(match.get('month') and match.get('day'))
                if has_date and not match.get('year') and rmtime.date() < now.date():
                    rmtime += relativedelta(years=1)
                else:
                    rmtime += timedelta(days=1)
            rmtime = rmtime.astimezone(pytz.utc).replace(tzinfo=None)
            break
        else:
            match = EXACT_DURATION_CASE_INSENSITIVE_PATTERN.search(timestr)
            if not match:  # Only use the first one
                raise commands.UserFeedbackCheckFailure("Invalid time string: " + timestr)
            tinstrs, = match.groups()
            rmtime = utcnow()
            try:
                rmtime += tin2tdelta(tinstrs)
            except (OverflowError, ValueError):
                raise commands.UserFeedbackCheckFailure(
                    inline("That's way too far in the future! Please keep it in your lifespan!"))

        return rmtime

    async def get_timezone(self, user: User) -> Tuple[Optional[Any], bool]:
        cog: Any = self.bot.get_cog("UserPreferences")
        if cog is None:
            logger.info("UserPreferences cog not loaded.")
            return pytz.UTC, True
        if (tz := await cog.get_user_timezone(user)) is None:
            return pytz.UTC, False
        return tz, True

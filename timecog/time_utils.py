import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Tuple

import discord
import pytz
from dateutil.relativedelta import relativedelta
from redbot.core import commands
from redbot.core.utils.chat_formatting import inline

TZ_LOOKUP = {
    pytz.timezone(name).localize(datetime.now()).tzname(): pytz.timezone(name)
    for name in pytz.all_timezones
}

WEEKDAYS = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')

MONTHS = {
    'january': 1, 'february': 2, 'march': 3, 'april': 4, 'may': 5, 'june': 6,
    'july': 7, 'august': 8, 'september': 9, 'sept': 9, 'october': 10,
    'november': 11, 'december': 12,
    'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'jun': 6, 'jul': 7, 'aug': 8,
    'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12,
}

TIME_AT_PATTERNS = (
    re.compile(
        r'''
        ^\s*
        (?:
            (?:
                (?:(?P<year>\d{4})[-/])?(?P<month>\d{1,2})[-/](?P<day>\d{1,2})
                |
                (?P<month_name>january|february|march|april|may|june|july|august|september|
                october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)
                \s+(?P<day2>\d{1,2})(?:\s+(?P<year2>\d{4}))?
                |
                (?P<weekday>monday|tuesday|wednesday|thursday|friday|saturday|sunday)
                |
                (?P<tomorrow>tomorrow)
            )
            (?:\s+|$)
        )?
        (?:
            (?P<hour>\d{1,2})(?:
                :(?P<minute>\d{2})(?=\s|$|(?:am|pm)\b)
                |
                (?=\s*(?:am|pm)\b)
            )\s*(?P<merid>(?:am|pm)\b)?
        )?
        ''',
        re.IGNORECASE | re.VERBOSE,
    ),
)

TIME_IN_PATTERN = re.compile(
    r'^\s*((?:-?\d+ ?(?:m|h|d|w|y|s)\w* ?)+|now)\b(?: (.+))?$',
    re.IGNORECASE,
)

START_DELAY_PATTERN = re.compile(
    r'^\s*((?:-?\d+ ?(?:m|h|d|w|y|s)\w* ?)+)\b\s*(?:\||in|start(?:ing)? in)\s*'
    r'((?:-?\d+ ?(?:m|h|d|w|y|s)\w* ?)+|now)\b(?: (.*))?$',
    re.IGNORECASE,
)

EXACT_DATETIME_PATTERNS = (
    re.compile(
        r'^\s*(?P<year>\d{4})[-/](?P<month>\d+)[-/](?P<day>\d+) '
        r'(?P<hour>\d+):(?P<minute>\d\d) ?(?P<merid>pm|am)?\s*$',
        re.IGNORECASE,
    ),
    re.compile(r'^\s*(?P<year>\d{4})[-/](?P<month>\d+)[-/](?P<day>\d+)\s*$', re.IGNORECASE),
    re.compile(r'^\s*(?P<month>\d+)[-/](?P<day>\d+)\s*$', re.IGNORECASE),
    re.compile(
        r'^\s*(?P<hour>\d+):(?P<minute>\d\d) ?(?P<merid>\d?pm|am)?\s*$',
        re.IGNORECASE,
    ),
    re.compile(r'^\s*(?P<hour>\d+) ?(?P<merid>\d?pm|am)\s*$', re.IGNORECASE),
)

_EXACT_DURATION_REGEX = r'^\s*((?:-?\d+ ?(?:m|h|d|w|y|s)\w* ?)+)$'
EXACT_DURATION_PATTERN = re.compile(_EXACT_DURATION_REGEX)
EXACT_DURATION_CASE_INSENSITIVE_PATTERN = re.compile(_EXACT_DURATION_REGEX, re.IGNORECASE)

DT_FORMAT = "%A, %b %-d, %Y at %-I:%M %p"
SHORT_DT_FORMAT = "%b %-d, %Y at %-I:%M %p"


def datetime_from_match(
    match: dict, now: datetime, meridiem_default: str
) -> Optional[Tuple[datetime, bool]]:
    defaults = {
        'year': now.year,
        'month': now.month,
        'day': now.day,
        'hour': now.hour,
        'minute': 0,
        'merid': meridiem_default,
    }
    weekday = match.get('weekday')
    tomorrow = match.get('tomorrow')
    month_name = match.get('month_name')

    if not (weekday or tomorrow or month_name or match.get('year') or match.get('year2')
            or match.get('month') or match.get('day') or match.get('day2')
            or match.get('hour') or match.get('minute') or match.get('merid')):
        return None

    if match.get('year'):
        defaults['year'] = int(match['year'])
    elif match.get('year2'):
        defaults['year'] = int(match['year2'])
    if month_name:
        defaults['month'] = MONTHS[month_name.lower()]
        defaults['day'] = int(match['day2'])
    else:
        if match.get('month'):
            defaults['month'] = int(match['month'])
        if match.get('day'):
            defaults['day'] = int(match['day'])
    if match.get('hour'):
        defaults['hour'] = int(match['hour'])
    if match.get('minute'):
        defaults['minute'] = int(match['minute'])
    if match.get('merid'):
        defaults['merid'] = match['merid']

    if weekday:
        days_until = (WEEKDAYS.index(weekday.lower()) - now.weekday()) % len(WEEKDAYS)
        weekday_date = now.date() + timedelta(days=days_until)
        defaults['year'] = weekday_date.year
        defaults['month'] = weekday_date.month
        defaults['day'] = weekday_date.day
    elif tomorrow:
        tomorrow_date = now.date() + timedelta(days=1)
        defaults['year'] = tomorrow_date.year
        defaults['month'] = tomorrow_date.month
        defaults['day'] = tomorrow_date.day

    for key in defaults:
        if key != 'merid':
            defaults[key] = int(defaults[key])

    has_date = bool(match.get('year') or match.get('year2') or match.get('month')
                    or match.get('day') or match.get('day2') or month_name
                    or weekday or tomorrow)
    explicit_merid = match.get('merid')
    if explicit_merid and explicit_merid.lower() == 'pm':
        if defaults['hour'] < 12:
            defaults['hour'] += 12
    elif explicit_merid and explicit_merid.lower() == 'am':
        if defaults['hour'] == 12:
            defaults['hour'] = 0
    elif (not explicit_merid and meridiem_default == 'NONE' and not has_date
          and defaults['hour'] < now.hour):
        defaults['hour'] += 12

    if defaults['hour'] >= 24:
        defaults['day'] += int(defaults['hour'] // 24)
        defaults['hour'] %= 24
    del defaults['merid']

    reminder_datetime = datetime(**defaults)
    if weekday and reminder_datetime <= now.replace(tzinfo=None):
        reminder_datetime += timedelta(weeks=1)
    return reminder_datetime, bool(weekday or tomorrow)


def localize_datetime(user_timezone: Any, value: datetime) -> datetime:
    localize = getattr(user_timezone, 'localize', None)
    if localize is not None:
        return localize(value)
    return value.replace(tzinfo=user_timezone)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def timestr_to_time(timestr: str) -> time.struct_time:
    timestr = timestr.replace(" ", "")
    try:
        return time.strptime(timestr, "%H:%M")
    except ValueError:
        pass
    try:
        return time.strptime(timestr, "%I:%M%p")
    except ValueError:
        pass
    try:
        return time.strptime(timestr, "%I%p")
    except ValueError:
        pass
    raise commands.UserFeedbackCheckFailure("Invalid Time: " + timestr)


def fmt_hrs_mins(seconds: float) -> str:
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    return '{}hrs {}mins'.format(int(hours), int(minutes))


def fmt_time_short(dt: datetime) -> str:
    return dt.strftime("%I:%M %p")


def tzstr_to_tz(tzstr: str) -> Any:
    tzstr = tzstr.upper().strip()
    if tzstr in ('EST', 'EDT', 'ET'):
        return pytz.timezone('America/New_York')
    if tzstr in ('MST', 'MDT', 'MT'):
        return pytz.timezone('America/North_Dakota/Center')
    if tzstr in ('PST', 'PDT', 'PT'):
        return pytz.timezone('America/Los_Angeles')
    if tzstr in ('CST', 'CDT', 'CT'):
        return pytz.timezone('America/Chicago')
    if tzstr in ('JP', 'JST', 'JT'):
        return pytz.timezone('Japan')
    if tzstr in ('NA', 'US'):
        return timezone(timedelta(hours=-8))
    if tzstr == 'GMT':
        return pytz.timezone('GMT')
    if tzstr == 'BST':
        return pytz.timezone('Europe/London')
    if tzstr in ('CET', 'CEST'):
        return pytz.timezone('Europe/Paris')
    if tzstr in TZ_LOOKUP:
        return TZ_LOOKUP[tzstr]
    if match := re.match(r"^UTC([-+])(\d{1,2})(?::(\d{2}))?$", tzstr):
        sign = 1 if match.group(1) == '+' else -1
        hours = int(match.group(2))
        minutes = int(match.group(3) or 0)
        if minutes >= 60:
            raise commands.UserFeedbackCheckFailure("Invalid timezone: " + tzstr)
        offset = timedelta(hours=hours, minutes=minutes) * sign
        if not -timedelta(hours=24) < offset < timedelta(hours=24):
            raise commands.UserFeedbackCheckFailure("Invalid timezone: " + tzstr)
        return timezone(offset)
    for name in pytz.all_timezones:
        if tzstr in name.upper().split("/"):
            return pytz.timezone(name)
    for name in pytz.all_timezones:
        if tzstr in name.upper():
            return pytz.timezone(name)
    raise commands.UserFeedbackCheckFailure("Invalid timezone: " + tzstr)


def tin2tdelta(tinstr: str) -> Any:
    if tinstr.lower().strip() == "now":
        return timedelta(0)
    tins = re.findall(r'(-?\d+) ?([a-z]+) ?', tinstr.lower())
    result = timedelta()
    for value, unit in tins:
        try:
            amount = int(value)
            if unit[:2] == 'mo':
                result += relativedelta(months=+amount)
            elif unit[0] == 'm':
                result += timedelta(minutes=amount)
            elif unit[0] == 'h':
                result += timedelta(hours=amount)
            elif unit[0] == 'd':
                result += timedelta(days=amount)
            elif unit[0] == 'w':
                result += timedelta(weeks=amount)
            elif unit[0] == 'y':
                result += relativedelta(years=+amount)
            elif unit[0] == 's':
                raise commands.UserFeedbackCheckFailure(
                    "We aren't exact enough to use seconds! If you need that precision, try this: "
                    "https://www.timeanddate.com/timer/"
                )
            else:
                raise commands.UserFeedbackCheckFailure(inline(
                    "Invalid unit: {}\nPlease use minutes, hours, days, weeks, months, or, if you're feeling "
                    "especially zealous, years.".format(unit)
                ))
        except (OverflowError, ValueError):
            raise commands.UserFeedbackCheckFailure(inline("Come on... Be reasonable :/"))
    return result


def tin2tdelta_seconds(tinstr: str) -> float:
    """Parse a duration into seconds, rejecting months/years and non-positive values."""
    delta = tin2tdelta(tinstr)
    if not isinstance(delta, timedelta):
        raise commands.UserFeedbackCheckFailure(
            inline("Months and years aren't supported for intervals. "
                   "Use minutes, hours, days, or weeks.")
        )
    seconds = delta.total_seconds()
    if seconds <= 0:
        raise commands.UserFeedbackCheckFailure(inline("Interval must be a positive duration."))
    return seconds


def ydhm(seconds: float) -> str:
    y, seconds = divmod(seconds, 60 * 60 * 24 * 365)
    d, seconds = divmod(seconds, 60 * 60 * 24)
    h, seconds = divmod(seconds, 60 * 60)
    m, seconds = divmod(seconds, 60)
    y, d, h, m = [int(value) for value in (y, d, h, m)]
    parts = []
    if y:
        parts.append("{} yr".format(y) + ("s" if y > 1 else ''))
    if d:
        parts.append("{} day".format(d) + ("s" if d > 1 else ''))
    if h:
        parts.append("{} hr".format(h) + ("s" if h > 1 else ''))
    if m:
        parts.append("{} min".format(m) + ("s" if m > 1 else ''))
    return " ".join(parts) or "<1 minute"


def format_rm_time(ctx_channel: Any, rmtime: datetime, text: str, D_TZ: Any, show_tz: bool) -> str:
    if not isinstance(ctx_channel, discord.DMChannel) and not show_tz:
        return "'{}' ({} from now)".format(
            text,
            ydhm((rmtime - utcnow()).total_seconds() + 2)
        )
    local_dt = pytz.utc.localize(rmtime).astimezone(D_TZ)
    return "'{}' on {} {} ({} from now)".format(
        text,
        local_dt.strftime(DT_FORMAT),
        get_tz_name(D_TZ, local_dt),
        ydhm((rmtime - utcnow()).total_seconds() + 2)
    )


def get_tz_name(tz: Any, dt: Optional[datetime] = None) -> Optional[str]:
    if dt is None:
        dt = utcnow()
    if dt.tzinfo is None:
        tznowname = tz.tzname(dt)
    else:
        tznowname = dt.tzname()
    tzname = tz.tzname(datetime(year=dt.year, month=1, day=1))
    if tzname != tznowname and tznowname:
        return "{} ({})".format(tzname, tznowname)
    return tzname

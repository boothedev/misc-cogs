"""
A cloned and improved version of paddo's calculator cog.
"""

from __future__ import annotations

import asyncio
import re
import sys
from functools import reduce
from io import BytesIO
from typing import Any, ClassVar, Dict, List, Literal, Pattern, Set, Tuple

import discord
from redbot.core import Config, checks, commands
from redbot.core.bot import Red
from redbot.core.utils.chat_formatting import box, humanize_number, inline
from tsutils.helper_functions import timeout_after


class AnswerSlots:
    """Per-channel answer-history configuration and helpers.

    ``ANS_HISTORY_LIMIT`` is a compile-time constant (not a Red Config value)
    because discord.py registers command names and aliases once, at import/cog
    load time, and the allowlist plus the alias/reference regexes are derived in
    this class body. A runtime Config value could not update those
    registrations, so the stored depth and the recall aliases would silently
    diverge. If runtime configurability is ever needed, aliases would have to be
    registered up to a fixed maximum with only the storage depth read from
    Config.
    """

    ANS_HISTORY_LIMIT: ClassVar[int] = 5

    # ans1..ansN, sorted longest-first so multi-digit slot tokens (e.g. ans10)
    # are matched by the alternation before a shared prefix (e.g. ans1).
    NUMERIC_SLOTS: ClassVar[Tuple[str, ...]] = tuple(
        sorted(
            ("ans{}".format(rank) for rank in range(1, ANS_HISTORY_LIMIT + 1)),
            key=len,
            reverse=True,
        )
    )

    SLOT_TOKENS: ClassVar[str] = "|".join((*NUMERIC_SLOTS, "ans"))

    # Aliases registered on the `ans` command: ans1..ansN, plus `ans` followed
    # by (rank - 1) trailing `s` characters for ranks 2..N.
    COMMAND_ALIASES: ClassVar[Tuple[str, ...]] = tuple(
        ["ans{}".format(rank) for rank in range(1, ANS_HISTORY_LIMIT + 1)]
        + ["ans" + "s" * (rank - 1) for rank in range(2, ANS_HISTORY_LIMIT + 1)]
    )

    # Matches `ans` followed by one or more `s` characters. The TOTAL number of
    # `s` characters is the slot rank (1 = most recent): `ans`/`ans1` = rank 1,
    # `anss` = rank 2, `ansss` = rank 3, `anssss` = rank 4, `ansssss` = rank 5.
    # Over-limit ranks (e.g. `anssssss` = rank 6) must still expand to `ansN` so
    # the caller can report the requested slot, EXCEPT at limit 1 where no
    # s-form exists (the regex never matches; literal `ans` is handled as
    # rank 1). The captured run is the extra `s` characters after the literal
    # `ans`, so the rank is len(run) + 1.
    S_ALIAS_PATTERN: ClassVar[str] = (
        r"\bans(s+)\b" if ANS_HISTORY_LIMIT > 1 else r"(?!)"
    )
    S_ALIAS_RE: ClassVar[Pattern[str]] = re.compile(S_ALIAS_PATTERN)

    # Matches `ans` optionally followed by digits: `ans`, `ans1`, `ans6`, ...
    REFERENCE_RE: ClassVar[Pattern[str]] = re.compile(r"\bans([0-9]+)?\b")

    @classmethod
    def expand_s_aliases(cls, user_input: str) -> str:
        """Expand trailing-s aliases (``anss`` -> ``ans2``) into numeric slots.

        The rank is one more than the length of the captured ``s`` run, so
        ``anss`` becomes ``ans2`` and ``anssssss`` (rank 6) becomes ``ans6``.
        """
        return cls.S_ALIAS_RE.sub(
            lambda match: "ans{}".format(len(match.group(1)) + 1), user_input
        )

    @classmethod
    def references(cls, user_input: str) -> Set[int]:
        """Return the set of answer slot ranks (1 = most recent) referenced in the input."""
        return {
            int(index) if index else 1
            for index in cls.REFERENCE_RE.findall(user_input)
        }

    @classmethod
    def history(cls, stored: Any) -> List[str]:
        """Coerce a stored per-channel config value to a newest-first result list.

        Accepts a legacy single string (wrapping it in a one-element list),
        drops any non-string entries from a stored list, and caps the result at
        ``ANS_HISTORY_LIMIT``. The stored order is preserved; this does not sort
        or otherwise reorder the history.
        """
        if isinstance(stored, list):
            return [
                value for value in stored if isinstance(value, str)
            ][: cls.ANS_HISTORY_LIMIT]
        if isinstance(stored, str):
            return [stored]
        return []

    @classmethod
    def help_text(cls) -> str:
        """Compose the slot/alias portion of the user-facing help text.

        The wording is derived from ``ANS_HISTORY_LIMIT`` so it stays accurate
        for any limit, including limit 1 where no s-form aliases exist.
        """
        if cls.ANS_HISTORY_LIMIT <= 1:
            saved = "Your last answer in a channel is saved as ans or ans1."
        else:
            examples = ", ".join(
                "{} = ans{}".format("ans" + "s" * (rank - 1), rank)
                for rank in range(2, min(cls.ANS_HISTORY_LIMIT, 4) + 1)
            )
            if cls.ANS_HISTORY_LIMIT > 4:
                examples += ", ..."
            if cls.ANS_HISTORY_LIMIT == 2:
                slots = "ans or ans1 is the most recent, then ans2 is older"
            else:
                slots = (
                    "ans or ans1 is the most recent, then ans2 through ans{} are older".format(
                        cls.ANS_HISTORY_LIMIT
                    )
                )
            saved = (
                "Your last {} answers in a channel are saved: {}; extra trailing s "
                "characters also work ({}).".format(cls.ANS_HISTORY_LIMIT, slots, examples)
            )
        body = (
            "This calculator supports a restricted set of symbols and functions.  "
            + saved
        )
        return (
            "\n"
            + body
            + "\nHere are the supported symbols:\n"
        )


class Calculator(commands.Cog):
    """Calculate expressions safely with restricted syntax."""

    ALLOWED_TOKENS: ClassVar[str] = (
        r'[\[\]\-()*+/0-9=.,% |&<>~_^]|>=|<=|==|!=|factorial|randrange|isfinite|copysign'
        r'|radians|isclose|degrees|randint|lgamma|choice|random|round|log1p|log10|ldexp'
        r'|isnan|isinf|hypot|gamma|frexp|floor|expm1|atanh|atan2|asinh|acosh|False|range'
        r'|tanh|sqrt|sinh|modf|log2|fmod|fabs|erfc|cosh|ceil|atan|asin|acos|else|True'
        r'|fsum|tan|sin|pow|nan|log|inf|gcd|sum|exp|erf|cos|for|not|abs|and|'
        + AnswerSlots.SLOT_TOKENS
        + r'|pi|in|is|or|if|e|j|x'
    )

    ALTERED_TOKENS: ClassVar[Dict[str, str]] = {'^': '**', '_': 'ans'}

    # Seconds allowed for the validation eval of a stored answer, so a
    # pathological stored value cannot hang the cog.
    SAVED_VALUE_TIMEOUT_SECONDS: ClassVar[float] = 0.2

    def __init__(self, bot: Red, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.bot = bot
        self.config = Config.get_conf(self, identifier=857907)
        self.config.register_user(ans={})

        """
        CONFIG: Config
        |   USERS: Config
        |   |   ans: channel_id -> list[str]  (newest first, at most ANS_HISTORY_LIMIT)
        """

    async def red_get_data_for_user(self, *, user_id: int) -> Dict[str, BytesIO]:
        """Get a user's personal data."""
        udata = await self.config.user_from_id(user_id).ans()

        data = "You have previous answers stored in {} channels.\n".format(len(udata))

        if not udata:
            data = "No data is stored for user with ID {}.\n".format(user_id)

        return {"user_data.txt": BytesIO(data.encode())}

    async def red_delete_data_for_user(
        self,
        *,
        requester: Literal["discord_deleted_user", "owner", "user", "user_strict"],
        user_id: int,
    ) -> None:
        """Delete a user's personal data."""
        await self.config.user_from_id(user_id).clear()

    @staticmethod
    def _validate_saved_value(value: str) -> bool:
        """Return whether a stored answer is safe to interpolate back into an expression.

        Returns True only when ``value`` consists entirely of allowlisted tokens
        (``ALLOWED_TOKENS``) and evaluates without error within
        ``SAVED_VALUE_TIMEOUT_SECONDS``.
        """
        if re.sub(Calculator.ALLOWED_TOKENS, "", value):
            return False
        # Time-box the validation eval so a pathological stored value cannot hang.
        timed_eval = timeout_after(Calculator.SAVED_VALUE_TIMEOUT_SECONDS)(eval)
        try:
            timed_eval(value)
        except Exception:
            return False
        return True

    @commands.command()
    async def helpcalc(self, ctx: commands.Context) -> None:
        """Whispers info on how to use the calculator."""
        help_msg = AnswerSlots.help_text() + "\n" + self.ALLOWED_TOKENS
        try:
            await ctx.author.send(box(help_msg))
        except discord.Forbidden:
            await ctx.send("Failed to send to user.  I might be blocked.")

    @commands.command(aliases=["calc", "math"])
    @checks.bot_has_permissions(embed_links=True)
    async def calculator(self, ctx: commands.Context, *, user_input: str) -> None:
        """Calculate equations. Use helpcalc for more info."""
        user_input = AnswerSlots.expand_s_aliases(user_input.lower())
        unaccepted = re.sub(self.ALLOWED_TOKENS, "", user_input)
        for token in self.ALTERED_TOKENS:
            user_input = user_input.replace(token, self.ALTERED_TOKENS[token])
        user_input = re.sub(r'(?<=\d),(?=\d)', '', user_input)

        if unaccepted:
            err_msg = 'Found unexpected symbols inside the input: {}'.format(", ".join(unaccepted))
            help_msg = 'Use {0.prefix}helpcalc for info on how to use this command'
            await ctx.send(inline(err_msg + '\n' + help_msg.format(ctx)))
            return

        stored = (await self.config.user(ctx.author).ans()).get(str(ctx.channel.id))
        history = AnswerSlots.history(stored)
        ans_refs = AnswerSlots.references(user_input)

        invalid_refs = sorted(
            rank for rank in ans_refs if rank > AnswerSlots.ANS_HISTORY_LIMIT
        )
        if invalid_refs:
            await ctx.send(
                "You asked for answer {} {}, but this calculator only remembers up to {} "
                "answers (`ans` through `ans{}`).".format(
                    "slot" if len(invalid_refs) == 1 else "slots",
                    ", ".join(str(rank) for rank in invalid_refs),
                    AnswerSlots.ANS_HISTORY_LIMIT,
                    AnswerSlots.ANS_HISTORY_LIMIT))
            return

        if ans_refs and not history:
            await ctx.send(
                "You tried to use `{}`, but no answers are saved in this channel yet. "
                "Use `{}calc <expression>` to create one.".format(
                    "ans{}".format(max(ans_refs)), ctx.clean_prefix))
            return

        if ans_refs and max(ans_refs) > len(history):
            count = len(history)
            rank = max(ans_refs)
            await ctx.send(
                "You only have {} answer{} saved in this channel, so `ans{}` (slot {}) "
                "isn't available yet.".format(count, "" if count == 1 else "s", rank, rank))
            return

        assignments = []
        for index, value in enumerate(history, start=1):
            if not self._validate_saved_value(value):
                if index in ans_refs:
                    await ctx.send("The previous saved result ({}) was invalid.".format(value))
                    return
                value = "None"
            if index == 1:
                assignments.append("ans = ans1 = {}".format(value))
            else:
                assignments.append("ans{} = {}".format(index, value))

        statements = ['from math import *', 'from random import *', *assignments,
                      "print(eval('{}'), end='', flush=True)".format(user_input)]
        cmd = '{} -c "{}"'.format(sys.executable, ';'.join(statements))

        try:
            proc = await asyncio.create_subprocess_shell(
                cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=2)
            if stderr:
                await ctx.send(inline(stderr.decode("utf-8").strip().split('\n')[-1]))
                return
            calc_result = stdout.decode('utf-8').strip()
        except asyncio.TimeoutError:
            await ctx.send(inline('Command took too long to run. Quit trying to break the bot.'))
            return

        if len(calc_result) > 1024:
            await ctx.send(inline("The result is obnoxiously long!  Try a request under 1k characters!"))
        elif len(calc_result) > 0:
            if re.fullmatch(r'0\.\d+', calc_result):
                calc_result = str(round(float(calc_result), 3))

            em = discord.Embed(color=discord.Color.greyple())
            em.add_field(name='Input', value='`{}`'.format(user_input))
            em.add_field(name='Result', value=calc_result)
            if re.fullmatch(r'-?\d{5,}\.?\d*', calc_result):
                em.add_field(name='Result (Fancy)', value=humanize_number(float(calc_result)), inline=False)
            # `ans` delegates here for identical output; recalling must not
            # re-store the value and shift ranks.
            if ctx.command is not self.ans:
                async with self.config.user(ctx.author).ans() as ans:
                    channel_id = str(ctx.channel.id)
                    history = AnswerSlots.history(ans.get(channel_id))
                    history.insert(0, calc_result)
                    ans[channel_id] = history[: AnswerSlots.ANS_HISTORY_LIMIT]
            await ctx.send(embed=em)

    @commands.command(name="ans", aliases=AnswerSlots.COMMAND_ALIASES)
    @checks.bot_has_permissions(embed_links=True)
    async def ans(self, ctx: commands.Context) -> None:
        """Recall a saved answer; ans/ans1 is the most recent. Extra s aliases work (e.g. anss = ans2)."""
        await self.calculator.callback(self, ctx, user_input=ctx.invoked_with)

    @commands.command()
    @checks.bot_has_permissions(embed_links=True)
    async def add(self, ctx, *inp: int):
        """Adds a string of numbers"""
        if not inp:
            await ctx.send_help()
            return
        em = discord.Embed(color=discord.Color.greyple())
        em.add_field(name='Input', value='`{}`'.format('+'.join(map(str, inp))))
        em.add_field(name='Result', value=str(sum(inp)))
        if abs(sum(inp)) >= 1e5:
            em.add_field(name='Result (Fancy)', value=humanize_number(sum(inp)))
        await ctx.send(embed=em)

    @commands.command()
    @checks.bot_has_permissions(embed_links=True)
    async def multiply(self, ctx, *inp: int):
        """Multiplies a string of numbers"""
        if not inp:
            await ctx.send_help()
            return
        em = discord.Embed(color=discord.Color.greyple())
        result = reduce(lambda x, y: x * y, inp, 1)
        em.add_field(name='Input', value='`{}`'.format('*'.join(map(str, inp))))
        em.add_field(name='Result', value=str(result))
        if abs(result) >= 1e5:
            em.add_field(name='Result (Fancy)', value=humanize_number(result))
        await ctx.send(embed=em)

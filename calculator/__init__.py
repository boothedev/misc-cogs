from __future__ import annotations

from redbot.core.bot import Red

from .calculator import Calculator

__red_end_user_data_statement__ = "The most recent calculator answers in each channel are stored."


async def setup(bot: Red) -> None:
    await bot.add_cog(Calculator(bot))

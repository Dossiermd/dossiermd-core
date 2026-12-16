from typing import Any


async def sample_extension_job(ctx: dict[str, Any]) -> str:
    return "ran"


async def sample_extension_cron(ctx: dict[str, Any]) -> None:
    return None

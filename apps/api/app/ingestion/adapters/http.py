import asyncio

import httpx


async def fetch_bytes(
    client: httpx.AsyncClient, url: str, *, params: dict[str, str] | None = None
) -> bytes:
    async def get() -> httpx.Response:
        async with asyncio.timeout(60):
            return await client.get(url, params=params)

    try:
        response = await get()
    except (httpx.ReadTimeout, TimeoutError):
        # Retry this page once without restarting the feed.
        await asyncio.sleep(1)
        response = await get()
    response.raise_for_status()
    return response.content


async def fetch_pages(client: httpx.AsyncClient, urls: list[str]) -> list[bytes | BaseException]:
    semaphore = asyncio.Semaphore(2)

    async def fetch(url: str) -> bytes:
        async with semaphore:
            await asyncio.sleep(0.5)
            return await fetch_bytes(client, url)

    return await asyncio.gather(*(fetch(url) for url in urls), return_exceptions=True)

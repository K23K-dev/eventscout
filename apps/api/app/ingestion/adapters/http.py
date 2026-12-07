import asyncio

import httpx


async def fetch_bytes(
    client: httpx.AsyncClient, url: str, *, params: dict[str, str] | None = None
) -> bytes:
    async with asyncio.timeout(60):
        response = await client.get(url, params=params)
    response.raise_for_status()
    return response.content


async def fetch_pages(client: httpx.AsyncClient, urls: list[str]) -> list[bytes | BaseException]:
    semaphore = asyncio.Semaphore(2)

    async def fetch(url: str) -> bytes:
        async with semaphore:
            await asyncio.sleep(0.5)
            return await fetch_bytes(client, url)

    return await asyncio.gather(*(fetch(url) for url in urls), return_exceptions=True)

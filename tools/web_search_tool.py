import json

# keep type import localized to avoid circular deps
from typing import TYPE_CHECKING

from pydantic_ai import RunContext

if TYPE_CHECKING:
    from pydantic_ai import AgentDeps


async def web_search(ctx: RunContext, query: str) -> str:
    """
    Search the web with a specific query and return a summary of the top results.
    """
    print("-- TOOL USED -- Performing web search for query:", query)
    try:
        searxng_url = ctx.deps.searxng_base_url
        params = {"q": query, "format": "json"}

        response = await ctx.deps.http_client.get(
            f"{searxng_url}/search", params=params
        )
        response.raise_for_status()
        data = response.json()

        results = []
        for result in data.get("results", [])[:3]:
            try:
                page_response = await ctx.deps.http_client.get(
                    result.get("url", ""), timeout=5.0, follow_redirects=True
                )
                if page_response.status_code == 200:
                    content = result.get("content", "")[:500]
                else:
                    content = result.get("content", "")[:500]
            except Exception:
                content = result.get("content", "")[:500]

            results.append(
                {
                    "title": result.get("title", ""),
                    "url": result.get("url", ""),
                    "content": content,
                }
            )

        return json.dumps(results, indent=2) if results else "No search results found."
    except Exception as e:
        return f"Error performing web search: {e}"

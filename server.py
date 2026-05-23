#!/usr/bin/env python3
"""
unity-docs MCP server
─────────────────────
Gives Claude Code two tools for exploring Unity's Scripting API:

  search_unity_docs(query)  – search the script reference index
  get_api_page(class_name)  – fetch and clean a specific API page

Transport : stdio  (the default for Claude Code MCP servers)
Protocol  : MCP 1.x over JSON-RPC 2.0  (handled entirely by the `mcp` SDK)

Run standalone to test: python server.py
Register with Claude Code: claude mcp add unity-docs python /path/to/server.py
"""

import json
import re
import textwrap
from typing import Optional

import requests
from bs4 import BeautifulSoup
from mcp.server.fastmcp import FastMCP

# ── Constants ──────────────────────────────────────────────────────────────────

SCRIPT_REF_BASE = "https://docs.unity3d.com/ScriptReference"

# Unity ships a static JS search index at this URL.
# It contains every public API symbol as [url_slug, display_name] pairs.
INDEX_URL = f"{SCRIPT_REF_BASE}/docdata/index.js"

# Polite user-agent so Unity's CDN knows who is calling.
HEADERS = {"User-Agent": "unity-docs-mcp/1.0"}

# How long to wait for a response before giving up.
TIMEOUT = 10  # seconds

# Cap tool responses to keep them readable in Claude's context window.
MAX_RESPONSE_CHARS = 8_000

# ── MCP server bootstrap ───────────────────────────────────────────────────────
#
# FastMCP is the high-level entry point from the `mcp` package.
# Calling FastMCP("unity-docs") does three things:
#   1. Creates an MCP server named "unity-docs".
#   2. Registers an "initialize" handler that advertises our tools to the client.
#   3. Wires up a stdio transport so Claude Code can launch this process and
#      communicate with it over stdin/stdout using JSON-RPC 2.0 messages.
#
# Every function we decorate with @mcp.tool() is automatically:
#   • Registered as a callable tool with its name and docstring.
#   • Type-checked via the function's type annotations.
#   • Dispatched when Claude sends a "tools/call" request for that name.

mcp = FastMCP("unity-docs")

# ── Search index cache ─────────────────────────────────────────────────────────
#
# Downloading and parsing the index on every search call would be slow (~500 KB).
# We cache it in this module-level list after the first fetch.
# The list contains (url_slug, display_name) tuples for every Unity API symbol.

_index_cache: Optional[list[tuple[str, str]]] = None


def _load_index() -> list[tuple[str, str]]:
    """
    Download and parse Unity's static search index (index.js).

    The file contains several JS variable assignments.  The first one is:
        var pages = \n[["slug", "DisplayName"], ...];\r\nvar info = ...

    We locate the pages array by finding the text between the first "[" after
    "var pages =" and the matching "];", then parse it as JSON.
    The result is cached in _index_cache so subsequent calls are instant.
    """
    global _index_cache
    if _index_cache is not None:
        return _index_cache

    resp = requests.get(INDEX_URL, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()

    raw = resp.text

    # Find the start of the array (the '[' on the line after "var pages =")
    pages_start = raw.find("var pages =")
    if pages_start == -1:
        raise ValueError("Unexpected format in Unity search index — 'var pages' not found")

    array_start = raw.index("[", pages_start)

    # The array ends at '];' which is followed by a newline and the next 'var'
    # declaration.  We look for the pattern '];\r\n' or '];\n'.
    array_end_match = re.search(r"\];\r?\n", raw[array_start:])
    if not array_end_match:
        raise ValueError("Unexpected format in Unity search index — could not find end of pages array")

    array_text = raw[array_start : array_start + array_end_match.start() + 1]  # up to and including ']'
    entries = json.loads(array_text)  # list of [slug, display_name]
    _index_cache = [(slug, name) for slug, name in entries]
    return _index_cache


# ── Internal helpers ───────────────────────────────────────────────────────────

def _get(url: str, **params) -> requests.Response:
    """GET a URL with shared headers/timeout; raises on HTTP errors."""
    resp = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
    resp.raise_for_status()  # turns 4xx / 5xx into exceptions
    return resp


def _clean_text(element) -> str:
    """
    Convert a BeautifulSoup element to normalised plain text.

    get_text(separator="\\n") inserts newlines at block-level tags so the
    result stays readable.  We then collapse runs of 3+ blank lines to one.
    """
    text = element.get_text(separator="\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# ── Tool 1 : search ────────────────────────────────────────────────────────────

@mcp.tool()
def search_unity_docs(query: str) -> str:
    """
    Search Unity's scripting reference for classes, methods, or properties.

    Downloads Unity's static search index (cached after first call) and
    returns all symbols whose display name contains the query string.

    Args:
        query: Keywords to search for, e.g. "AddForce", "transform position",
               "Raycast".  The search is case-insensitive.

    Returns:
        A numbered list of matching symbols with their page URLs, or an error.
    """
    try:
        index = _load_index()
    except Exception as exc:
        return f"Error loading Unity search index: {exc}"

    q = query.lower()

    # Score each entry: exact match > starts with > contains
    def _score(entry: tuple[str, str]) -> int:
        name = entry[1].lower()
        if name == q:
            return 0
        if name.startswith(q):
            return 1
        if q in name:
            return 2
        return 99

    matches = [(_score(entry), entry[0], entry[1]) for entry in index
               if q in entry[1].lower()]
    matches.sort(key=lambda x: (x[0], x[2]))  # sort by score then alphabetically

    if not matches:
        return (
            f'No results found for "{query}".\n'
            f"Try a shorter or different term, or browse: {SCRIPT_REF_BASE}/index.html"
        )

    # Format results: include the direct URL so Claude (or the user) can
    # call get_api_page() with the right name or just open the link.
    lines: list[str] = [f'Unity Scripting API — results for "{query}":\n']
    for i, (_, slug, name) in enumerate(matches[:40], start=1):
        url = f"{SCRIPT_REF_BASE}/{slug}.html"
        lines.append(f"{i:2}. {name}\n    {url}")

    if len(matches) > 40:
        lines.append(f"\n… and {len(matches) - 40} more. Narrow your search term.")

    return "\n".join(lines)


def _resolve_slug(class_name: str) -> str:
    """
    Return the URL slug (path without .html) for a given display name.

    Unity's index maps display names to slugs — methods use dots
    ("Physics.Raycast") while properties use hyphens ("Rigidbody-angularDamping").
    We look up the exact display name first; if not found we fall back to the
    display name itself (covers top-level class pages like "Rigidbody").
    """
    try:
        index = _load_index()
        # Build a display-name → slug lookup on first call.
        # display names are always dot-separated, slugs may use hyphens.
        name_lower = class_name.lower()
        for slug, name in index:
            if name.lower() == name_lower:
                return slug
    except Exception:
        pass  # if index load fails, fall through to the bare class name
    # For top-level class pages (e.g. "Rigidbody", "GameObject") the slug
    # equals the class name exactly — no transformation needed.
    return class_name


# ── Tool 2 : fetch a specific API page ────────────────────────────────────────

@mcp.tool()
def get_api_page(class_name: str) -> str:
    """
    Fetch the documentation page for a specific Unity API symbol.

    Constructs the canonical Unity ScriptReference URL, downloads the HTML,
    and extracts the description, member tables (Properties, Methods, etc.),
    and one code example if present.

    Args:
        class_name: The exact symbol name as used in Unity docs, e.g.:
                    "Rigidbody", "GameObject", "Transform.position",
                    "MonoBehaviour.Update", "Physics.Raycast".
                    Dots are automatically converted to hyphens to match
                    Unity's URL convention.

    Returns:
        Cleaned plain-text documentation, or an error/hint message.
    """
    # Resolve the correct URL slug by looking up the display name in the index.
    # Unity's URL convention is inconsistent: methods use dots in the slug
    # (e.g. "Physics.Raycast.html") while properties use hyphens
    # (e.g. "Rigidbody-angularDamping.html").  The index has the ground truth.
    slug = _resolve_slug(class_name)
    url = f"{SCRIPT_REF_BASE}/{slug}.html"

    try:
        resp = _get(url)
    except requests.HTTPError as exc:
        if exc.response.status_code == 404:
            return (
                f'No Unity API page found for "{class_name}".\n'
                f"Tried: {url}\n"
                "Tip: run search_unity_docs() to find the exact symbol name."
            )
        return f"HTTP error fetching {url}: {exc}"
    except requests.RequestException as exc:
        return f"Network error fetching {url}: {exc}"

    soup = BeautifulSoup(resp.text, "html.parser")

    # ── Locate the main content area ──────────────────────────────────────────
    # Unity's page layout:
    #   body
    #     div.content        ← site header / nav (NOT what we want)
    #     div.master-wrapper
    #       div.sidebar      ← left nav tree
    #       div.content-wrap
    #         div.section    ← the actual API docs  ← we want this
    content_wrap = soup.find("div", class_="content-wrap")
    section = content_wrap.find("div", class_="section") if content_wrap else None

    if not section:
        # Unexpected page layout — fall back to full body text
        return _clean_text(soup.body or soup)

    sections: list[str] = [f"# {class_name}", f"Source: {url}", ""]

    # ── Extract each subsection ────────────────────────────────────────────────
    # The section div contains multiple <div class="subsection"> elements.
    # Each may have an h2 or h3 heading.
    # Subsections we care about:
    #   - Description  (h3)           → prose paragraphs
    #   - Properties   (h2)           → <table> with [name, description] rows
    #   - Public Methods (h2)         → <table> with [name, description] rows
    #   - Messages / Events / etc.    → <table> with [name, description] rows
    #
    # We skip "Inherited Members" and UI boilerplate subsections.

    SKIP_HEADINGS = {"Inherited Members", "Success!", "Submission failed"}

    for sub in section.find_all("div", class_="subsection"):
        heading_tag = sub.find(["h2", "h3"])
        heading = heading_tag.get_text(strip=True) if heading_tag else ""

        if heading in SKIP_HEADINGS:
            continue

        table = sub.find("table")

        if table:
            # Member table: extract [name, description] rows, skip empty header rows.
            rows: list[str] = []
            for tr in table.find_all("tr"):
                cells = [td.get_text(strip=True) for td in tr.find_all("td")]
                if len(cells) >= 2 and cells[0]:  # skip blank header rows
                    rows.append(f"  {cells[0]:<35} {cells[1]}")

            if rows:
                sections.append(f"## {heading}" if heading else "## Members")
                sections.append("\n".join(rows))
                sections.append("")

        elif heading == "Description":
            # Prose description: grab all paragraph text.
            desc = _clean_text(sub)
            if desc:
                sections.append(desc)
                sections.append("")

    # ── Code example ──────────────────────────────────────────────────────────
    # Examples live in <pre> blocks anywhere in the section.
    # We include only the first one so the response stays manageable.
    for pre in section.find_all("pre"):
        code = pre.get_text().strip()
        if code:
            sections.append("## Example")
            # textwrap.indent adds leading spaces so the block is visually distinct.
            sections.append(textwrap.indent(code, "    "))
            sections.append("")
            break

    result = "\n".join(sections).strip()

    # Truncate very long pages and point to the full URL.
    if len(result) > MAX_RESPONSE_CHARS:
        result = result[:MAX_RESPONSE_CHARS] + f"\n\n[… truncated — full page: {url}]"

    return result


# ── Entry point ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    # mcp.run() starts the JSON-RPC event loop on stdio.
    # Claude Code spawns this process and sends requests through stdin;
    # responses come back through stdout.  stderr is safe for debug logging.
    mcp.run()

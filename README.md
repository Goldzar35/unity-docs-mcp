# unity-docs MCP Server

A Python MCP server that gives Claude Code on-demand access to Unity's Scripting API documentation.

## What it does

Two tools are exposed:

| Tool | Description |
|------|-------------|
| `search_unity_docs(query)` | Searches Unity's script reference index and returns a list of matching symbols with short descriptions |
| `get_api_page(class_name)` | Fetches and returns the cleaned documentation for a specific Unity API type or member |

**Example prompts once registered:**
- *"Search Unity docs for AddForce"*
- *"Get the Unity API page for Rigidbody"*
- *"What parameters does Physics.Raycast take?"* → Claude will call `get_api_page("Physics.Raycast")` automatically

---

## Setup

### 1. Install Python dependencies

It is recommended to use a virtual environment:

```bash
cd "Unity Docs Lookup"
python3 -m venv .venv
source .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Register the server with Claude Code

Use `claude mcp add` with the **full path** to your Python interpreter and server script:

```bash
claude mcp add unity-docs \
  /path/to/Unity\ Docs\ Lookup/.venv/bin/python \
  /path/to/Unity\ Docs\ Lookup/server.py
```

Replace `/path/to/` with the actual location.  If you can see the directory in your terminal, `pwd` will give you the path.

**macOS/Linux one-liner from inside the project directory:**

```bash
claude mcp add unity-docs "$(pwd)/.venv/bin/python" "$(pwd)/server.py"
```

### 3. Verify the server is registered

```bash
claude mcp list
```

You should see `unity-docs` in the output.

### 4. Start a Claude Code session

Open Claude Code (the CLI or desktop app).  The `unity-docs` server starts automatically in the background.  Ask Claude about Unity and it will use the tools when relevant.

---

## How it works

```
Claude Code  ──JSON-RPC over stdio──►  server.py (this process)
                                            │
                                   requests + BeautifulSoup
                                            │
                                   docs.unity3d.com/ScriptReference/
```

### MCP boilerplate explained

```python
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("unity-docs")   # 1. Create server, set its advertised name

@mcp.tool()                    # 2. Register a callable tool
def my_tool(arg: str) -> str:
    ...

mcp.run()                      # 3. Start the stdio JSON-RPC event loop
```

1. **`FastMCP("unity-docs")`** — creates a server object.  The name is what Claude Code shows in `claude mcp list`.
2. **`@mcp.tool()`** — the decorator inspects the function's name, docstring, and type annotations to generate the tool's JSON schema automatically.  Claude sees the docstring as the tool description, which is how it decides when to call the tool.
3. **`mcp.run()`** — blocks forever, reading JSON-RPC requests from stdin and writing responses to stdout.  Claude Code manages the process lifetime.

### Scraping strategy

- **Search** hits `30_search.html?q={query}` — a server-rendered HTML results page that doesn't require JavaScript.  Results are in a `<table class="list">` with a fallback for older page layouts.
- **Page fetch** constructs `{ClassName}.html` (or `{Class}-{member}.html` for dotted names like `Transform.position`).  BeautifulSoup extracts the description, member tables, and the first code example, then returns plain text.

---

## Troubleshooting

**`ModuleNotFoundError: No module named 'mcp'`**  
Make sure you registered the server using the Python binary *inside* the virtual environment, not the system Python.

**`No results found`**  
Unity's search is exact-ish.  Try shorter or more specific terms: `"Rigidbody"` rather than `"physics rigid body component"`.

**`No Unity API page found for "…"`**  
The symbol name must match Unity's URL scheme exactly.  Use `search_unity_docs` first to confirm the correct name.

**To remove the server:**
```bash
claude mcp remove unity-docs
```

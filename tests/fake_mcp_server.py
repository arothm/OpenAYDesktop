"""A tiny MCP server over stdio for the tests: two tools (echo, which is read-only, and add_note), one image tool."""
import json
import sys

TOOLS = [
    {"name": "echo", "description": "Echo the text back.", "annotations": {"readOnlyHint": True},
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
    {"name": "add_note", "description": "Store a note.", "inputSchema": {"type": "object", "properties": {"note": {"type": "string"}}}},
    {"name": "picture", "description": "A tiny picture.", "annotations": {"readOnlyHint": True}, "inputSchema": {"type": "object", "properties": {}}},
]
notes = []
for raw in sys.stdin:
    msg = json.loads(raw)
    if "id" not in msg:
        continue
    method, params = msg.get("method"), msg.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion"), "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if name == "echo":
            result = {"content": [{"type": "text", "text": "echo: " + str(args.get("text"))}]}
        elif name == "add_note":
            notes.append(args.get("note")); result = {"content": [{"type": "text", "text": "saved %d notes" % len(notes)}]}
        elif name == "picture":
            result = {"content": [{"type": "image", "data": "aGk=", "mimeType": "image/png"}]}
        else:
            result = {"content": [{"type": "text", "text": "unknown tool"}], "isError": True}
    else:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "nope"}}) + "\n"); sys.stdout.flush(); continue
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\n"); sys.stdout.flush()

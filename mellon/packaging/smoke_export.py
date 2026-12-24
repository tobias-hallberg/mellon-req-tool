"""Check that a frozen MCP server exports a PDF: the typesetter, the template
and the fonts are in the bundle. Run by build.ps1, not directly.

    python smoke_export.py <mellon-mcp executable> <req-test.bundle>
"""

import asyncio
import subprocess
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def export(exe: str, root: Path, doc_id: str, out: Path) -> dict:
    params = StdioServerParameters(command=exe, args=["--repo-root", str(root)])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "export_document", {"doc_id": doc_id, "out_path": str(out)}
            )
            return result.structuredContent or {"text": str(result.content)}


def main() -> None:
    exe, bundle = sys.argv[1:]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "req-test"
        subprocess.run(["git", "clone", "--quiet", bundle, str(root)], check=True)
        out = Path(tmp) / "out.pdf"
        result = asyncio.run(export(str(Path(exe).resolve()), root, "VCU3-SRS", out))
        if not out.is_file() or not out.read_bytes().startswith(b"%PDF-"):
            sys.exit(f"the export failed: {result}")
        if b"IBMPlexSans" not in out.read_bytes():
            sys.exit("the export didn't use the bundled font")
        print(f"    exported {out.stat().st_size} bytes")


if __name__ == "__main__":
    main()

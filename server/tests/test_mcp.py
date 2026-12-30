"""Start both servers the way the plugin does and talk MCP to them."""
import asyncio
import json
import os
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]


@pytest.mark.skipif(not shutil.which("uv"), reason="needs uv")
def test_servers_start_and_answer(tmp_path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    conf = json.loads((ROOT / ".mcp.json").read_text())["mcpServers"]
    subst = {"${CLAUDE_PLUGIN_ROOT}": str(ROOT), "${CLAUDE_PLUGIN_DATA}": os.environ.get("PROBEWISE_TEST_DATA", str(tmp_path / "data")),
             "${CLAUDE_PROJECT_DIR}": str(tmp_path), "${user_config.read_only}": "false"}

    def fill(x):
        for k, v in subst.items():
            x = x.replace(k, v)
        return x

    async def talk(name, calls):
        c = conf[name]
        params = StdioServerParameters(command=c["command"], args=[fill(a) for a in c["args"]], env={**os.environ, **{k: fill(v) for k, v in c["env"].items()}})
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            tools = (await s.list_tools()).tools
            return tools, [await s.call_tool(n, a) for n, a in calls]

    async def both():
        return await asyncio.gather(talk("docs", [("docs_list", {}), ("board_profile", {"changes": {"chip": "STM32F407VG"}})]),
                                    talk("probe", [("target_status", {}), ("probe_list", {}),
                                                   ("debug_map", {"title": "x", "steps": [{"id": "s", "kind": "symptom", "text": "It hangs"}]})]))
    (dt, dr), (pt, pr) = asyncio.run(both())
    assert len(dt) == 12 and len(pt) == 29, (len(dt), len(pt))
    assert all(t.description and t.annotations for t in dt + pt)
    assert "Nothing is indexed" in dr[0].content[0].text and "STM32F407VG" in dr[1].content[0].text
    assert "Not connected" in pr[0].content[0].text and "robe" in pr[1].content[0].text
    assert "CAUSE NOT FOUND YET" in pr[2].content[0].text and (tmp_path / ".probewise/reports/root-cause.html").exists()
    assert "explains" in json.dumps(next(t for t in pt if t.name == "debug_map").input_schema)
    if os.environ.get("SHOW_SIZE"):
        print(sum(len(t.model_dump_json(exclude_none=True)) for t in dt + pt), "characters of tool definitions")

"""Temporary Mock-only stdio smoke. Makes no Feishu, model or database API calls."""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from bridge import Mock
from mock_demo import ACTOR, setup


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        gateway = setup(root)
        env = dict(os.environ, FEISHU_TENANT_ID=ACTOR.tenant, FEISHU_APP_ID=ACTOR.app,
                   MCP_OPEN_ID=ACTOR.open_id, FEISHU_DIRECTORY=str(root / "directory.json"),
                   GATEWAY_DB=str(root / "jobs.sqlite"))
        server = Path(__file__).with_name("mcp_server.py")
        params = StdioServerParameters(command=sys.executable, args=["-B", str(server)], env=env)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                tools = await client.list_tools()
                assert len(tools.tools) == 5
                reply = await client.call_tool("submit_question", {"question": "查看九月", "event_id": "one"})
                assert not reply.isError
                job = json.loads(reply.content[0].text)["job_id"]
                assert gateway.work(Mock())
                reply = await client.call_tool("get_job", {"job_id": job})
                assert json.loads(reply.content[0].text)["phase"] == "finished"
                reply = await client.call_tool("submit_question", {"question": "/pending", "event_id": "pending"})
                pending_job = json.loads(reply.content[0].text)["job_id"]
                assert gateway.work(Mock())
                reply = await client.call_tool("get_job", {"job_id": pending_job})
                pending = json.loads(reply.content[0].text)
                suggestion = next(event for event in pending["events"] if event["type"] == "suggestion")
                assert suggestion["recovered"]
                arguments = {"token": suggestion["tokens"][0], "event_id": "confirm"}
                reply = await client.call_tool("confirm_suggestion", arguments)
                confirmation_job = json.loads(reply.content[0].text)["job_id"]
                arguments["event_id"] = "confirm-click-again"
                reply = await client.call_tool("confirm_suggestion", arguments)
                assert json.loads(reply.content[0].text)["job_id"] == confirmation_job
                assert gateway.work(Mock())
                reply = await client.call_tool("get_job", {"job_id": confirmation_job})
                assert "演示确认回执" in json.loads(reply.content[0].text)["result"]["answer"]
                reply = await client.call_tool("resume_review", {"job_id": job, "event_id": "two"})
                invalid = json.loads(reply.content[0].text)["job_id"]
                reply = await client.call_tool("get_job", {"job_id": invalid})
                assert "没有可继续" in json.loads(reply.content[0].text)["events"][0]["text"]
                assert not gateway.work(Mock())
    print(json.dumps({"mock": True, "mcp_stdio": "passed", "tools": 5}))


if __name__ == "__main__":
    asyncio.run(main())

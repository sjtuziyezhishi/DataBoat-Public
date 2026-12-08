"""Local stdio server, bound by its launcher to one trusted actor."""
import os

from mcp.server.fastmcp import FastMCP

from gateway import Actor, Gateway
from configuration import directory_from_environment
from task_api import Tasks


def create_server(tasks):
    server = FastMCP("Wenshu Feishu Gateway")

    @server.tool()
    def submit_question(question: str, event_id: str, conversation: str = "default") -> dict:
        """Queue the original question. Reuse event_id on network retries."""
        return {"job_id": tasks.submit(question, event_id, conversation)}

    @server.tool()
    def get_job(job_id: str, after: int = 0) -> dict:
        """Read owned task status and up to 100 business events after a cursor."""
        return tasks.get(job_id, after)

    @server.tool()
    def new_session(event_id: str, conversation: str = "default") -> dict:
        """Start a new conversation without changing the user's authorization."""
        return {"job_id": tasks.submit("/new", event_id, conversation)}

    @server.tool()
    def confirm_suggestion(token: str, event_id: str, conversation: str = "default") -> dict:
        """Submit a server-issued suggestion token in its original conversation."""
        return {"job_id": tasks.submit("", event_id, conversation, token)}

    @server.tool()
    def resume_review(job_id: str, event_id: str, conversation: str = "default") -> dict:
        """Explicitly continue verification of an owned pending request in the same conversation."""
        return {"job_id": tasks.submit("/resume " + job_id, event_id, conversation)}

    return server


def main():
    os.umask(0o077)
    actor = Actor(os.environ["FEISHU_TENANT_ID"], os.environ["FEISHU_APP_ID"],
                  os.environ["MCP_OPEN_ID"])
    gateway = Gateway(os.environ["GATEWAY_DB"], directory_from_environment())
    gateway.directory.resolve(actor)
    create_server(Tasks(gateway, actor)).run(transport="stdio")


if __name__ == "__main__":
    main()

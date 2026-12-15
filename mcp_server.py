"""Stdio bridge for trusted local MCP clients."""

from mcp.server.mcpserver import MCPServer

from app import tools

server = MCPServer("WorldJobHR")
for operation in (
    tools.get_vacancy,
    tools.filter_vacancies,
    tools.search_vacancies,
    tools.list_applications,
    tools.search_notes,
):
    server.tool()(operation)

if __name__ == "__main__":
    server.run()

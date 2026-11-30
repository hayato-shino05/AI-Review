import asyncio
from starlette_context import request_cycle_context

async def run_inner():
    from pr_agent.cli import PRAgent
    from pr_agent.algo.run_details import init_run_details
    from pr_agent.algo.artifacts import inject_artifact_context
    
    inject_artifact_context()
    init_run_details()
    
    result = await PRAgent().handle_request(
        "https://github.com/hayato-shino05/library-management/pull/266", 
        ["review"]
    )
    return result

async def main():
    with request_cycle_context({"installation_id": 178546449}):
        return await run_inner()

asyncio.run(main())

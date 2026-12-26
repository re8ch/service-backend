"""One bounded Antigravity SDK turn, with no repository or workspace tools."""
import asyncio
import sys

from google.antigravity import Agent, LocalAgentConfig, types


async def run():
    config = LocalAgentConfig(
        model="gemini-3.5-flash",
        capabilities=types.CapabilitiesConfig(
            enabled_tools=[types.BuiltinTools.FINISH], enable_subagents=False),
        budget_config=types.BudgetConfig(max_model_calls=3, max_output_tokens=5000),
        system_instructions=(
            "You are a specialist assisting a project Coordinator. Do not invoke any external tools. "
            "Give a complete response within 650 Chinese characters to the delegated subtask in Chinese, with assumptions, "
            "checks and limitations. Never claim to have executed tests. No links or mentions."))
    async with Agent(config) as agent:
        result = await agent.chat(sys.stdin.read(1200))
        print(await result.text())


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(run(), timeout=145))

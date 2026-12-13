from managed_deepagents import define_deep_agent

from tools.prices import get_price_history

agent = define_deep_agent(
    name="research-assistant",
    model="openai:gpt-6-luna",
    tools=[get_price_history],
)

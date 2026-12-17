from managed_deepagents import define_deep_agent

from tools.market_regime import get_market_regime
from tools.prices import get_price_history
from tools.turning_points import get_current_fib

agent = define_deep_agent(
    name="research-assistant",
    model="openai:gpt-6-luna",
    tools=[get_price_history, get_current_fib, get_market_regime],
)

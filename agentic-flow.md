# Agentic workflow

A user question reaches `instructions.md`, the system prompt. That prompt tells the model which tools to call. `agent.py` registers those tools. A tool left off that list does not run.

```mermaid
flowchart TD
  question[User question]
  instructions[instructions.md]
  priceTool[get_price_history]
  fibTool[get_current_fib]
  regimeTool[get_market_regime]
  agentPy["agent.py<br/><small>Register tools</small>"]

  question --> instructions
  instructions --> priceTool
  instructions --> fibTool
  instructions --> regimeTool
  agentPy --> priceTool
  agentPy --> fibTool
  agentPy --> regimeTool
```

Saving prices also rebuilds `turning-points.csv` and `current-fib.csv`. A later price call appends from the last saved date. A split or dividend replaces the saved file. The latest close is the previous New York session.

`get_current_fib` reads the saved comparison. Each row is the latest turn against one earlier turn of the opposite kind.

## Bull classification

`get_market_regime` walks completed weeks of the S&P 500. Swings are the three-month turning points. A close equal to the 50-week average does not change the state.

```mermaid
stateDiagram-v2
  [*] --> NotBull
  NotBull --> Bull: weekly close above the 50-week SMA and higher high and higher low
  Bull --> Search: first weekly close below the 50-week SMA
  Search --> Bull: a later week closes above the first week back above the average
  Search --> NotBull: a later lower high and lower low both print below the average
```

`Search` is still reported as a bull market. Lower highs and lower lows above the 50-week average are a pullback and do not open the search. Swings on or before the clue week do not end the bull. If the confirming swing and the higher reclaim close land on the same week, the higher close wins and the bull remains.

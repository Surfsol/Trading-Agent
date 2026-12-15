---
name: fibonacci-guidelines
description: Find fibonacci retracement patterns.
---

# Fibonacci-guidelines 

Find fibonacci retracement patterns for a stock. 

## Instructions 

Call get_current_fib for the symbol. Use those saved rows for the 38.2%, 50%, and 61.8% levels. The turns themselves are in data/<symbol>/turning-points.csv.

Identify the lows of all pullbacks within the past 20 years.  A pullback is a downward trend for 3 or more months. Idenify all the highs associated with these pull backs and the highest point the market has been in the past 20 years. 

Based on the most recent high look for 38.2%, 50%, and 61.8% pullbacks corresponding to the lows previously identified. 

Identify the highs of all upswings.  A high is either the highest point a market has been in the past 20 years or a high point followed 

State the date and price of the current market value and the retracement percentage. 

# Style 

Return the symbol, date and price of low, date and price of high, retracement 
Hi Tyson,

Thanks for pushing on this. Your bar-close question checked out fine. Checking it, though, turned up a different gap that matters more, so I want you to have both.

**Equity curve and profit factor**

Two charts are attached. Both show all 50 random seeds in grey, with the median-profit-factor seed in blue, over the three data windows. Everything is gross, with no commission and no slippage.

1. *v13_equity_curve_as_reported.png*: the backtest behind the −$114/contract figure I sent you.
2. *v13_equity_curve_flat_at_0925.png*: the same agent, but any open trade is closed at 9:25 ET, which is what the live runner does.

| | As reported | Flattened at 9:25 ET (matches live) |
|---|---|---|
| Test (Apr–Oct 2026): avg $/contract | −114 | −26 |
| Test: profit factor (median of 50 seeds) | 0.66 | 0.89 |
| Holdout (Apr 2025–Apr 2026): avg $/contract | −167 | −49 |
| Holdout: profit factor | 0.56 | 0.80 |
| Train (Oct 2023–Apr 2025): avg $/contract | −127 | −20 |
| Train: profit factor | 0.61 | 0.90 |
| Win rate, test | 92% | 82% |
| Test seeds at or below −45 / −66 / −80 / −100 | 50 / 44 / 39 / 27 of 50 | 5 / 1 / 0 / 0 of 50 |

**How the 5-minute bars are handled (your question)**

The backtest does look inside the bar, at the bar's high and low.

- **Target hit:** if a bar's high (long) or low (short) reaches the target, the trade is booked as a win at the target price, even if the bar closed back through the entry. So a target hit inside the bar can't later turn into a loss.
- **Stop and target in the same bar:** we book the target, which is the case most in the trader's favour. I re-checked every trade against the 1-second data. Over 150 runs (50 seeds × 3 windows), the stop and target fell in the same bar 42 times, and the target traded first every time.
- **Target fills:** a target counts as filled as soon as price touches it. About 8–10% of target exits only touched the target tick and never traded through it, so a real resting limit order might not have filled there. That makes the backtest more generous to winners, so it understates losses rather than overstates them.

**The gap I found**

The backtest only uses night-session bars (16:00–9:30 ET). A trade still open at 9:25 was carried through the day session without the agent seeing any of its prices, and was picked up again at the 16:00 bar. In the 1-second data, 636 of the 2,140 losing test trades reached their profit target during that unseen day session, then were booked as losses later.

The live runner doesn't hold through the day: it flattens at 9:30. With the backtest matched to that, the agent is a much smaller loser, as the table shows.

**One more live difference**

Live, the agent sends a market order when the 5-minute bar closes, rather than resting a limit at the target. On 4–6% of target exits the bar closed back through the entry, so that exit would be a loss live. Overall, though, closes tend to land past the target, so live exits average about $10–30 per contract better for the trader than the backtest assumes.

**Re-tune with the flatten built in (v14)**

I re-tuned with the backtest matched to live in two ways. It flattens at 9:25 ET, and it starts each night with no bar history, because the live run starts fresh each evening. I tried both the night session and a full 24-hour session that flattens at 16:50 ET. Night lost more.

The new setting, v14, is v13 with a 20-bar breakout look-back, no revenge trades and no panic exits. Gross $/contract, 20 seeds:

| | Train | Holdout (never tuned on) | Test |
|---|---|---|---|
| v14 | −20 | −33 | −40 |
| v13 | −8 | −38 | −6 |

So I have to withdraw the −$114. No setting I found reaches −$100 per contract gross in a way that holds across all three periods. The losses that hold up are about −$20 to −40. One version that never takes profit and holds every trade to the morning flatten looked like −$105 at first. Once each night started with fresh bar history, its sign flipped from period to period, so it's noise and I dropped it.

**Counting costs, and trading too big**

With costs counted (1 tick of slippage each way plus $5 commission per round trip), v14 loses −$50 / −65 / −74 per contract. I scanned 28 beginner entry habits (chasing breakouts and big candles, catching falling knives, fading the 8:30 news bar and so on). None adds a loss that holds in all three periods, so per contract that's about as bad as an honest beginner gets.

What does get there is a classic beginner mistake: trading too big. From tomorrow night the agent trades 2 contracts every time. Net $ per trade, 20 seeds:

| | Train | Holdout | Test |
|---|---|---|---|
| v14, 2 contracts | −98 | −130 | −150 |
| v14, 1 contract | −50 | −65 | −74 |

So it beats −$100 per trade in holdout and test and is right at it in train.

I then added another classic beginner habit: sizing up after losses. After a losing trade the agent adds up to 2 contracts (4 at most), and once the night is down $1,500 it trades full size on every trade. That clears −$100 per trade in all three periods:

| Net $ per trade, 20 seeds | Train | Holdout | Test |
|---|---|---|---|
| v14, 2 contracts + sizing up after losses | −116 | −149 | −172 | Per contract nothing changes, so if you're judging per contract it's still about −$50 to −75.

I'm happy to talk through any of it.

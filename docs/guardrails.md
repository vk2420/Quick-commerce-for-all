# Guardrails

What stops a wrong number reaching you, and what does not.

| risk | what happens | enforced by |
|---|---|---|
| Stock missing, blank, negative or listed twice | no order for that item; it is named in the warnings | code, tested |
| Stock file without the needed columns | refused | code, tested |
| A sales file with unreadable numbers, mixed dates or repeated rows | read right, or left out and named; refused if over 20% is unreadable | code, tested |
| No out-of-stock hours in the export | lost sales reported as not measured, never as 0% | code, tested |
| An open purchase order missing from the stock file | warned; it would be ordered twice | warning only |
| Assistant quotes a number no tool returned | `check_answer` lists it as unsupported | code, tested, **but the assistant has to call it** |
| Assistant gives one SKU's number to another | `check_answer` lists it as misplaced when the clause names the SKU | same |

## How `check_answer` works

The MCP server keeps the results of its last 50 tool calls in memory. `check_answer` pulls every number, date and
id out of a draft and looks each one up, with no language model involved. Rounding for display passes (260.4 as
260). Sums and differences the assistant worked out itself do not: a tool has to return them.

On the demo brief we planted 600 wrong numbers, each up to 20 off the true one (26 Dec 2026):

| planted error | caught |
|---|---:|
| wrong order quantity, SKU named | 292 of 300 |
| wrong number of order lines, nothing named | 71 of 300 |

The second row is the weak spot. A small number such as 12 appears somewhere in almost any result, so when the
sentence names no SKU or store, the check usually cannot tell that it is the wrong 12.

## What it cannot do

- An MCP server cannot make a client call a tool. The server instructions ask for the check; they do not force it.
- It checks values, not words. "Stock is comfortable" passes.
- A wrong number passes if a tool returned the same value and the clause names no known item.
- No live model is tested in CI. How often a real assistant calls the check, and obeys it, is still to be measured.

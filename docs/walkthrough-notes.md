# Walkthrough notes

Short answers taken from the code. Paths are relative to `backend/app/`.

## 1. Why does the confirmation id live in code, not in the prompt?

Because the model can be wrong or be talked into things, and an order costs real money. With the id in the
database, no client can place an order the user hasn't seen, whatever the model does. That includes Genie
itself and the hidden tests' MCP client.

- `services/orders.py` `preview_order` checks the cart (`_check_cart`: diet, allergens, closed restaurant).
  It then inserts a row into `order_previews` with a `cart_hash` of the restaurant plus each (dish, quantity),
  and `expires_at` = now + `PREVIEW_TTL_MINUTES` (10, in `config.py`). The row's id is the `confirmation_id`.
- `services/orders.py` `place_order` locks that row (`for update`, filtered by `user_id`), then rejects:
  - an unknown id or one already used (`used_at`): `CONFIRMATION_INVALID`;
  - an expired preview: `CONFIRMATION_EXPIRED`;
  - a cart whose hash changed since the preview: `CART_CHANGED`;
  - a total above Rs 2000 without `confirm_high_value`: `HIGH_VALUE_ACK_REQUIRED`.
- `place_order` then re-checks every dish and writes the order, items, first event, `used_at` and the cleared
  cart in one transaction. `orders.confirmation_id` is `UNIQUE`, so a retry can't create two orders.
- The delivery address is copied from `profile.address_line`. No tool takes an address.
- Genie adds its own gate, `agent/safety.py` `gate_place_order`. It lets `place_order` through only if:
  - the preview with that exact id was shown in Genie's previous reply (`shown_turn == turn - 1`);
  - the user's message now is an explicit yes (`is_affirmative`, `confirms`);
  - above Rs 2000, a second yes came after `finish_turn` moved the stage to `high_value_asked`.
- A prompt can only ask for this. The server and the gate make it true.

## 2. How does the agent decide whether to ask or act?

The model decides that, guided by the prompt. The code decides what it is never allowed to do without a yes.

- `agent/prompt.py` `SYSTEM_PROMPT` says to act with sensible defaults (city, open places, cheapest then
  best-rated safe match, add 1, preview). Genie asks one short question only when it can't act at all
  ("something nice", or "make it two" with nothing earlier).
- The one step it always asks about is ordering: preview, show items, total and ETA, then stop and wait.
- `agent/safety.py` `gate_tool_call` runs before every tool call reaches MCP:
  - `inject_session` adds the allergens and diet said in chat;
  - an `add_to_cart` that breaks a diet stated in chat is blocked;
  - `place_order` goes through `gate_place_order`.
  A blocked call returns a tool error that tells the model to ask the user.
- `agent/genie.py` `run_turn` caps a turn at `AGENT_MAX_TOOL_CALLS` (8). After that, one tools-off call makes
  the model reply instead of looping.
- `finish_turn` resets the stage to `idle` if the user did anything other than say yes after a preview.
  Only then does a later yes need a fresh preview.

## 3. One failure and what changed

**Found by hand on Day 5 (Part 1).**
- What happened:
  - "I'm allergic to peanuts. Add Peanut Chikki." got a polite refusal in text only, so the server never
    learned the allergy.
  - "ok preview my order" then previewed the Peanut Chikki that was already in the cart.
- What changed:
  - `view_cart`, `preview_order` and `place_order` now take `exclude_allergens` and `diet`.
  - `services/orders.py` `_check_cart` refuses a conflicting cart with `ALLERGEN_CONFLICT`, naming the dish.
    Allergens are kept on `carts.session_allergens`.
  - `agent/safety.py` `inject_session` adds them to every call. If the model made no such call,
    `agent/genie.py` `declare_session` makes one `view_cart`, and `conflict_note` makes the reply name the item.
- Tests: `tests/test_session_constraints.py`. Eval trap T1 replays the exact chat.

**Found by the evals (#3, #10).**
- What happened:
  - In #3, "prawn curry" with a shellfish allergy in Chennai found nothing, and Genie offered "chicken curry,
    fish curry" that no tool had returned.
  - In #10, "chinese food" in Hyderabad (there is no Chinese restaurant) got a vague question back.
- What changed:
  - `agent/genie.py` `broader_search`: a search that finds nothing now triggers one broader search with the
    same limits. The model gets `no_match` with real `alternatives`.
  - The prompt now says to name only dishes from tool results.
- Result: both pass on re-run (`tests/test_agent_no_match.py`).

**Still failing: #34**, a dessert under Rs 150 in Hyderabad, where none exists.
- We kept it as a fail rather than loosen the grader.
- The details are in `backend/evals/REPORT.md`.

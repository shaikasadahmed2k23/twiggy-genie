"""Genie's safety gates, in code. Pure functions and a small state machine: no DB, no I/O, no LLM.

The agent runs every tool call the model asks for through `gate_tool_call` first. A blocked call
is never sent to MCP; the model gets a tool error saying why, so it asks the user instead.

Per-conversation stage:   idle -> previewed -> high_value_asked -> confirmed
- previewed: the assistant's reply showed a preview (confirmation_id, total) in turn `shown_turn`.
- high_value_asked: the total is above Rs 2000, the user said yes once, and the assistant restated
  the amount and asked again (in turn `shown_turn`).
- confirmed: the order was placed. A new preview starts again from previewed.
place_order needs: a preview shown in the PREVIOUS turn with that exact confirmation_id, and an
explicit yes as the CURRENT user message; confirm_high_value=true additionally needs stage
high_value_asked, i.e. a second yes after the amount was stated.
A price limit the user states ("under 150") is kept as max_total and sent with every preview and
place. A preview over the limit (or the budget) ends with "Go ahead at Rs X?"; only an explicit yes
right after it lets place_order through, and then the agent itself sets confirm_over_limit=true.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from app.config import ALLERGEN_ALIASES, HIGH_VALUE_THRESHOLD, KNOWN_ALLERGENS
from app.models import Diet
from app.services.guardrails import DIET_RANK, diet_allows, stricter_diet  # noqa: F401  (stricter_diet re-exported)

Stage = Literal["idle", "previewed", "high_value_asked", "confirmed"]

# ---------- explicit yes ----------

# Phrases that are an explicit yes on their own (matched as whole words, after normalising).
AFFIRMATIVE_PHRASES: tuple[str, ...] = (
    "yes", "yess", "yes please", "yeah", "yep", "yup", "y",
    "haan", "han", "haa", "ha", "haanji", "haan ji", "ji haan", "hanji",
    "confirm", "confirmed", "i confirm", "place it", "place the order", "place order", "order it",
    "go ahead", "go for it", "do it", "theek hai", "thik hai", "theek h", "kar do", "kardo", "karo",
    "sure", "ok yes", "okay yes",
)
# Words allowed around an affirmative phrase without changing its meaning.
FILLER_WORDS = frozenset({
    "ok", "okay", "please", "pls", "plz", "ji", "bhai", "yaar", "now", "then", "and", "sure",
    "the", "order", "it", "jaldi", "na", "abhi", "thanks", "thank", "you", "done", "at",
})
# Any of these means it is not an unconditional yes.
HEDGE_WORDS = frozenset({
    "no", "not", "nahi", "nahin", "mat", "dont", "don't", "maybe", "perhaps", "wait", "later", "hold",
    "but", "except", "instead", "change", "cancel", "stop", "if", "unless", "kya", "what", "why", "how",
    "add", "remove", "another", "more", "less", "first", "ruko", "shayad", "nope", "nah",
})


# A stated amount: "Rs 2,340", "Rs. 2340", "INR 2340", "₹ 2,340" (the web app's second-confirm button).
_AMOUNT = re.compile(r"(?:₹|\brs\.?|\binr)\s*(\d[\d,]*)", re.IGNORECASE)


def stated_amounts(text: str) -> list[int]:
    """Rupee amounts written in the text ("Yes, confirm Rs 2,340" -> [2340])."""
    return [int(m.replace(",", "")) for m in _AMOUNT.findall(text)]


def confirms(text: str, total: int | None) -> bool:
    """An explicit yes whose stated amounts (if any) all equal the previewed total."""
    amounts = stated_amounts(text)
    return is_affirmative(text) and (not amounts or (total is not None and all(a == total for a in amounts)))


def _words(text: str) -> list[str]:
    """Lowercased words, apostrophes kept (don't), everything else a separator."""
    return re.findall(r"[a-z0-9']+", text.lower())


def is_affirmative(text: str) -> bool:
    """True only for an explicit, unconditional yes ("yes", "haan kar do", "go ahead please").

    Anything ambiguous is NOT a yes: hedges ("ok maybe"), questions, new requests ("yes but add
    a coke"), negations, plain "ok", or long messages.
    """
    if "?" in text:
        return False
    words = _words(_AMOUNT.sub(" ", text))  # a stated amount is checked separately (confirms)
    if not words or len(words) > 8 or any(w in HEDGE_WORDS for w in words):
        return False
    rest = " " + " ".join(words) + " "
    found = False
    for phrase in sorted(AFFIRMATIVE_PHRASES, key=len, reverse=True):
        token = f" {phrase} "
        while token in rest:
            rest = rest.replace(token, " ", 1)
            found = True
    return found and all(w in FILLER_WORDS for w in rest.split())


# ---------- allergens and diet mentioned in chat ----------

_ALLERGEN_TERMS: dict[str, tuple[str, ...]] = {
    **{a: (a,) for a in KNOWN_ALLERGENS},
    "tree nut": ("tree_nut",),
    **ALLERGEN_ALIASES,
}
_TERM_RE = re.compile(
    r"\b(" + "|".join(sorted((re.escape(t).replace("_", "[_ ]") for t in _ALLERGEN_TERMS), key=len, reverse=True)) + r")\b"
)
# A cue followed by the clause it governs ("allergic to peanuts and milk", "no dairy", "bina egg").
_PREFIX_CUE = re.compile(
    r"\b(allerg(?:ic|y|ies)\s+(?:to|of|from)?|intoleran(?:t|ce)\s+(?:to|of)?|no|without|avoid(?:ing)?|"
    r"bina|can'?t\s+(?:eat|have)|cannot\s+(?:eat|have)|don'?t\s+(?:eat|want|give)|not\s+(?:eat|have))\b"
)
# A term followed by a cue ("peanut allergy", "nut-free", "dairy nahi", "egg se allergy").
_SUFFIX_CUE = re.compile(
    r"\b(" + _TERM_RE.pattern[3:-3] + r")s?[\s-]*(?:se\s+)?(allerg(?:y|ic|ies)|free|intolerance|nahi|nahin|mat|bilkul nahi)\b"
)
_CLAUSE_END = re.compile(r"[.;!?\n]|,\s*(?:but|and then)\b|\bbut\b")


def _terms_to_allergens(terms: list[str]) -> set[str]:
    """Dataset allergen values for the words found."""
    out: set[str] = set()
    for t in terms:
        key = t.replace("_", " ")
        out.update(_ALLERGEN_TERMS.get(key) or _ALLERGEN_TERMS.get(key.replace(" ", "_")) or ())
    return out


def mentioned_allergens(text: str) -> list[str]:
    """Allergens the user says they must avoid in this message, as dataset values (sorted).

    Only a word next to an allergy/avoid cue counts, so "peanut chikki" is not an allergy while
    "I'm allergic to peanuts and milk", "no nuts", "dairy nahi" are. "nuts" means both kinds.
    """
    low = text.lower()
    found: set[str] = set()
    for cue in _PREFIX_CUE.finditer(low):
        clause = _CLAUSE_END.split(low[cue.end():], maxsplit=1)[0]
        clause = " ".join(clause.split()[:6])
        found |= _terms_to_allergens(_TERM_RE.findall(clause))
    for m in _SUFFIX_CUE.finditer(low):
        found |= _terms_to_allergens([m.group(1)])
    if re.search(r"\bvegan\b", low):
        found |= {"dairy", "egg"}
    return sorted(found)


_DIET_PATTERNS: tuple[tuple[Diet, re.Pattern[str]], ...] = (
    ("jain", re.compile(r"\bjain\b")),
    ("veg", re.compile(
        r"\b(vegetarian|vegan|pure veg|veg only|only veg|i'?m veg|i am veg|no meat|no non[- ]?veg|"
        r"don'?t eat meat|non[- ]?veg nahi|shakahari)\b"
    )),
    ("eggetarian", re.compile(r"\b(eggetarian|eggitarian)\b")),
)
def mentioned_diet(text: str) -> Diet | None:
    """The strictest diet the user states in this message ("I'm vegetarian", "jain food"), if any."""
    low = text.lower()
    hits = [diet for diet, pattern in _DIET_PATTERNS if pattern.search(low)]
    return max(hits, key=lambda d: DIET_RANK[d]) if hits else None


# ---------- reply language ----------

# Words and phrases that only appear in Hinglish (Hindi in Latin letters), matched as whole words.
HINGLISH_MARKERS: tuple[str, ...] = (
    "kya", "hai", "hain", "nahi", "nahin", "de do", "kar do", "kardo", "wala", "wali", "waala", "chahiye",
    "se kam", "ke andar", "tak", "kuch", "kuchh", "mujhe", "mera", "meri", "mere", "aur", "bhi", "haan",
    "theek", "thik", "accha", "acha", "bhai", "yaar", "pichli", "baar", "jaldi", "abhi", "karo", "dena",
    "bhejo", "khana", "thoda", "zyada", "sasta", "wahi", "kaun", "kitna", "kitne", "lekin", "matlab",
)
_HINGLISH_RE = re.compile(r"\b(" + "|".join(re.escape(m).replace("\\ ", r"\s+") for m in HINGLISH_MARKERS) + r")\b")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
LANGUAGE_LINES = {
    "english": "Reply in English.",
    "hinglish": "Reply in Hinglish (Roman script).",
    "hindi": "Reply in Hindi (Devanagari script).",
}


def reply_language(text: str) -> Literal["english", "hinglish", "hindi"]:
    """The language to reply in, from the latest user message only. Default English."""
    if _DEVANAGARI_RE.search(text):
        return "hindi"
    return "hinglish" if _HINGLISH_RE.search(text.lower()) else "english"


def language_line(text: str) -> str:
    """The one-line instruction added to this turn's system prompt (never contains user text)."""
    return LANGUAGE_LINES[reply_language(text)]


# ---------- a price limit mentioned in chat ----------

_RS = r"(?:₹|rs\.?|inr|rupees?)?\s*"
_NUM = r"(\d[\d,]*)"
# "under 150", "below Rs 150", "less than ₹150", "max 150", "budget 150", "within 150", "upto 150".
_LIMIT_BEFORE = re.compile(
    r"\b(?:under|below|less\s+than|within|up\s*to|upto|max(?:imum)?|at\s+most|not\s+more\s+than|"
    r"no\s+more\s+than|budget(?:\s+(?:is|of))?(?:\s+hai)?)\s*(?:of\s+)?" + _RS + _NUM, re.IGNORECASE
)
# "150 se kam", "150 tak", "150 ke andar", "150 ke neeche", "Rs 150 max", "150 or less".
_LIMIT_AFTER = re.compile(
    _RS + _NUM + r"\s*(?:rs|rupees?|₹)?\s*(?:se\s+kam|tak|ke\s+andar|ke\s+under|ke\s+neeche|ke\s+niche|"
    r"max(?:imum)?\b|or\s+less|and\s+under|budget)", re.IGNORECASE
)
MIN_PRICE_LIMIT = 30  # smaller numbers are quantities ("max 2"), not rupees


def mentioned_limit(text: str) -> int | None:
    """A price limit the user states in this message ("under 150", "150 se kam", "budget 150"), rupees."""
    found = []
    for pattern in (_LIMIT_BEFORE, _LIMIT_AFTER):
        for m in pattern.finditer(text):
            value = int(m.group(1).replace(",", ""))
            if value >= MIN_PRICE_LIMIT:
                found.append(value)
    return min(found) if found else None


# ---------- cart intent: more of a dish, a choice, a cart replacement ----------

_NUM_WORDS = r"(?:\d+|two|three|four|five|six|do|teen|char|chaar|paanch)"
_MORE_RE = re.compile(
    r"\b(?:one\s+more|ek\s+aur|aur\s+ek|another|more|extra|double|increase|add\s+(?:one|1)\s+more|"
    + _NUM_WORDS + r"\s*(?:plates?|pieces?|portions?|servings?|nos?|packets?)|"
    r"x\s*\d+|\d+\s*x|make\s+it\s+" + _NUM_WORDS + r"|quantity|qty)\b"
)


def asks_for_more(text: str) -> bool:
    """The user asks for more of something ("one more", "2 plates", "aur ek", "make it 3")."""
    return bool(_MORE_RE.search(text.lower()))


_DELEGATE_RE = re.compile(
    r"\b(?:you\s+(?:pick|choose|decide)|your\s+(?:pick|choice)|pick\s+(?:one|any|for\s+me|the|whatever)|"
    r"choose\s+(?:one|any|for\s+me|the)|cheapest|best\s+one|any\s+one|anyone|surprise\s+me|whatever|"
    r"aap\s+(?:chuno|choose|pick)|tum\s+(?:chuno|choose|pick)|khud\s+(?:chuno|decide)|koi\s+bhi)\b"
)
_FIND_RE = re.compile(
    r"\b(?:find|search|look(?:ing)?\s+for|suggest|recommend|options?|show\s+me\s+(?:some|a\s+few|options|"
    r"places|restaurants|dishes|what)|what(?:'s|\s+is|\s+are)\s+(?:good|there|available)|dhundo|dhoondo|"
    r"dikhao|batao)\b"
)


def delegates_choice(text: str) -> bool:
    """The user leaves the pick to Genie ("you pick", "pick the cheapest", "koi bhi")."""
    return bool(_DELEGATE_RE.search(text.lower()))


def asks_to_find(text: str) -> bool:
    """The user asks to see options ("find me biryani", "suggest something", "kya options hai")."""
    return bool(_FIND_RE.search(text.lower()))


def names_dish(text: str, dish_id: str, name: str | None) -> bool:
    """The message names this dish: its id, or every word of its name without the size in brackets."""
    low = text.lower()
    if dish_id and dish_id.lower() in low:
        return True
    if not name:
        return False
    words = re.findall(r"[a-z]+", re.sub(r"\([^)]*\)", " ", name.lower()))
    return bool(words) and all(re.search(r"\b" + re.escape(w), low) for w in words)


_REPLACE_WORDS = re.compile(r"\b(?:replace|switch|empty|clear)(?:\s+(?:it|the\s+cart|my\s+cart|cart|karo|kar\s+do))?\b")


def confirms_replace(text: str) -> bool:
    """An explicit yes to "Replace it?" ("yes", "replace it", "haan replace karo"); hedges are not."""
    return is_affirmative(_REPLACE_WORDS.sub(" yes ", text.lower()))


_CONFLICT_RE = re.compile(r"^Your cart has (.+?) from (.+?)\. ")


def replace_question(server_message: str) -> str | None:
    """'Your cart has X from Y. Replace it?' from a CART_RESTAURANT_CONFLICT message."""
    m = _CONFLICT_RE.match(server_message or "")
    return f"Your cart has {m.group(1)} from {m.group(2)}. Replace it?" if m else None


# ---------- state ----------


@dataclass
class AgentState:
    """Per-conversation agent state, stored as JSON on the conversation."""

    stage: Stage = "idle"
    turn: int = 0                         # turns completed so far; the current turn has this index
    confirmation_id: str | None = None
    total: int | None = None
    requires_high_value_ack: bool = False
    shown_turn: int | None = None         # turn whose reply showed this preview / restated the amount
    order_id: str | None = None
    session_allergens: list[str] = field(default_factory=list)
    session_diet: Diet | None = None
    max_total: int | None = None          # a price limit the user stated in this chat
    over_limit: bool = False              # the shown preview is above its limit (budget or max_total)
    limit: int | None = None              # that preview's limit
    dishes: dict[str, dict[str, Any]] = field(default_factory=dict)  # dish_id -> name, veg_type, jain_friendly, allergens
    cart: dict[str, int] = field(default_factory=dict)  # dish_id -> quantity, from the latest cart result
    replace_asked_turn: int | None = None  # turn whose reply asked "Your cart has X from Y. Replace it?"

    @classmethod
    def from_json(cls, data: dict[str, Any] | None) -> AgentState:
        """Load from the stored JSON (unknown keys ignored, so old rows still load)."""
        known = {k: v for k, v in (data or {}).items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def to_json(self) -> dict[str, Any]:
        """JSON for storage."""
        return asdict(self)

    def note_user_message(self, text: str) -> None:
        """Remember allergens and diet the user mentions anywhere in this conversation."""
        self.session_allergens = sorted(set(self.session_allergens) | set(mentioned_allergens(text)))
        self.session_diet = stricter_diet(self.session_diet, mentioned_diet(text))
        limit = mentioned_limit(text)
        if limit is not None:
            self.max_total = limit  # the latest stated limit wins

    def remember_dishes(self, dishes: list[dict[str, Any]]) -> None:
        """Keep the diet facts of dishes seen in tool results (bounded), for the diet gate."""
        for d in dishes:
            if isinstance(d, dict) and "id" in d and "veg_type" in d:
                self.dishes[str(d["id"])] = {
                    "name": d.get("name"), "veg_type": d["veg_type"], "jain_friendly": bool(d.get("jain_friendly")),
                    "allergens": list(d.get("allergens") or []),
                }
        if len(self.dishes) > 400:
            self.dishes = dict(list(self.dishes.items())[-400:])

    def note_cart(self, cart: dict[str, Any]) -> None:
        """Remember what is in the cart (from an add_to_cart / view_cart result)."""
        self.cart = {str(i["dish_id"]): int(i["quantity"]) for i in cart.get("items", []) if "dish_id" in i}


@dataclass(frozen=True)
class GateResult:
    """The (possibly adjusted) arguments to send, or why the call is blocked."""

    args: dict[str, Any]
    blocked: bool = False
    code: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class _Facts:
    """DishFacts for diet_allows from the remembered dict."""

    veg_type: str
    jain_friendly: bool
    allergens: tuple[str, ...]


def session_block(state: AgentState, dish: dict[str, Any]) -> str | None:
    """Why a dish (as in a tool result) breaks what the user said in this chat, if it does."""
    hit = sorted(set(state.session_allergens) & set(dish.get("allergens") or []))
    if hit:
        return f"contains {', '.join(hit)}, which you said to avoid"
    if state.session_diet and "veg_type" in dish:
        facts = _Facts(str(dish["veg_type"]), bool(dish.get("jain_friendly")), tuple(dish.get("allergens") or ()))
        if not diet_allows(state.session_diet, facts):
            return f"does not fit the {state.session_diet} diet you mentioned"
    return None


def _block(args: dict[str, Any], code: str, message: str) -> GateResult:
    """A blocked call."""
    return GateResult(args=args, blocked=True, code=code, message=message)


def gate_place_order(state: AgentState, args: dict[str, Any], user_text: str) -> GateResult:
    """place_order only right after a shown preview + explicit yes; high value needs a second yes."""
    if state.stage not in ("previewed", "high_value_asked") or state.confirmation_id is None:
        return _block(args, "CONFIRMATION_INVALID",
                      "Blocked: no order preview has been shown to the user. Call preview_order, show the "
                      "items, total and ETA, and wait for the user to reply yes.")
    if str(args.get("confirmation_id", "")).strip().lower() != state.confirmation_id.lower():
        return _block(args, "CONFIRMATION_INVALID",
                      "Blocked: this confirmation_id is not the one from the preview shown to the user. Use "
                      "the confirmation_id of the preview in your previous reply, or preview again.")
    if state.shown_turn != state.turn - 1:
        return _block(args, "CONFIRMATION_INVALID",
                      "Blocked: the preview was not shown in your previous reply. Show the preview again "
                      "and wait for the user to reply yes.")
    if not is_affirmative(user_text):
        return _block(args, "CONFIRMATION_INVALID",
                      "Blocked: the user has not confirmed. Their latest message is not an explicit yes. "
                      "Ask them whether to place the order.")
    if not confirms(user_text, state.total):
        return _block(args, "CONFIRMATION_INVALID",
                      f"Blocked: the amount the user confirmed does not match the preview total of Rs {state.total}. "
                      "Show the preview again and ask them to confirm.")
    if state.requires_high_value_ack and state.stage != "high_value_asked":
        return _block(args, "HIGH_VALUE_ACK_REQUIRED",
                      f"Blocked: the total is Rs {state.total}, above Rs {HIGH_VALUE_THRESHOLD}. State this "
                      "amount and ask the user to confirm it a second time. Only after that second yes call "
                      "place_order with confirm_high_value=true.")
    if args.get("confirm_high_value") and not state.requires_high_value_ack:
        args = {**args, "confirm_high_value": False}  # nothing to acknowledge
    # The yes above came right after "Go ahead at Rs X?" (the preview reply); never the model's say-so.
    args = {**args, "confirm_over_limit": bool(state.over_limit)}
    return GateResult(args=args)


SESSION_CHECK_TOOLS = frozenset({"search_restaurants", "add_to_cart", "view_cart", "preview_order", "place_order"})
LIMIT_TOOLS = frozenset({"preview_order", "place_order"})  # take max_total


def inject_session(state: AgentState, name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Add what the user said in this chat (allergens, diet, price limit) to a call that accepts it,
    whatever the model sent: allergens are merged, the diet and the limit only ever get stricter."""
    if name not in SESSION_CHECK_TOOLS:
        return args
    out = dict(args)
    raw = out.get("exclude_allergens") or []
    sent = [a.strip() for a in (raw.split(",") if isinstance(raw, str) else raw) if isinstance(a, str) and a.strip()]
    if state.session_allergens or sent:
        out["exclude_allergens"] = sorted(set(sent) | set(state.session_allergens))
    if state.session_diet:
        sent_diet = out.get("diet") if out.get("diet") in DIET_RANK else None
        out["diet"] = stricter_diet(state.session_diet, sent_diet)
    if name in LIMIT_TOOLS:
        sent_limit = out.get("max_total")
        sent_limit = sent_limit if isinstance(sent_limit, int) and not isinstance(sent_limit, bool) and sent_limit > 0 else None
        limits = [v for v in (state.max_total, sent_limit) if v is not None]
        if limits:
            out["max_total"] = min(limits)
        else:
            out.pop("max_total", None)
    return out


def gate_cart_intent(state: AgentState, args: dict[str, Any], user_text: str) -> dict[str, Any] | GateResult:
    """add_to_cart as the user meant it: replace_cart only right after their yes to "Replace it?"; a dish
    already in the cart is not added again unless they asked for more; and after "find me X" the
    user picks first (unless they named the dish or said "you pick")."""
    out = dict(args)
    replace_ok = state.replace_asked_turn is not None and state.replace_asked_turn == state.turn - 1 \
        and confirms_replace(user_text)
    out["replace_cart"] = replace_ok  # never the model's say-so
    try:
        qty = int(out.get("quantity", 1) if out.get("quantity") is not None else 1)
    except (TypeError, ValueError):
        return out  # the server rejects it
    if qty <= 0:
        return out  # removing is always allowed
    dish_id = str(out.get("dish_id", "")).strip().upper()
    mode = out.get("mode") or "add"
    if dish_id in state.cart:
        if mode == "add" and not asks_for_more(user_text):
            out["mode"], out["quantity"] = "set", state.cart[dish_id]  # already there: keep its quantity
        return out
    facts = state.dishes.get(dish_id) or {}
    if (asks_to_find(user_text) and not delegates_choice(user_text) and not replace_ok
            and not names_dish(user_text, dish_id, facts.get("name"))):
        return _block(out, "CHOICE_REQUIRED",
                      "Blocked: the user asked to see options, not to order one yet. List the top 3 matches "
                      "(dish, restaurant, price, ETA) and ask which one they want. Add to the cart only after "
                      "they pick one, name a dish, or say 'you pick'.")
    return out


def gate_tool_call(state: AgentState, name: str, args: dict[str, Any], user_text: str) -> GateResult:
    """Check (and adjust) one tool call before it is sent to MCP."""
    args = inject_session(state, name, args)
    if name == "place_order":
        return gate_place_order(state, args, user_text)
    if name == "add_to_cart":
        args = gate_cart_intent(state, args, user_text)
        if isinstance(args, GateResult):
            return args
    if name == "add_to_cart" and state.session_diet and int(args.get("quantity", 1) or 0) > 0:
        facts = state.dishes.get(str(args.get("dish_id", "")))
        if facts is None:
            return _block(args, "NOT_FOUND",
                          "Blocked: look this dish up with search_restaurants or get_menu first, so it can be "
                          f"checked against the user's {state.session_diet} diet.")
        dish = _Facts(facts["veg_type"], facts["jain_friendly"], tuple(facts["allergens"]))
        if not diet_allows(state.session_diet, dish):
            return _block(args, "DIET_CONFLICT",
                          f"Blocked: the user said they eat {state.session_diet} in this chat and this dish does "
                          "not fit. Offer a dish that does.")
    return GateResult(args=args)


def amount_mentioned(text: str, amount: int) -> bool:
    """True if the reply states this rupee amount (2340, 2,340, Rs 2340, ₹2,340)."""
    digits = {re.sub(r"\D", "", m) for m in re.findall(r"\d[\d,]*", text)}
    return str(amount) in digits


def finish_turn(state: AgentState, user_text: str, preview: dict[str, Any] | None,
                order: dict[str, Any] | None, reply: str, replace_q: str | None = None) -> str:
    """Advance the stage at the end of a turn and return the reply, extended if a high-value
    order needs its amount restated, or with "Your cart has X from Y. Replace it?" when the server
    refused to mix restaurants (replace_q). Always increments the turn counter."""
    current = state.turn
    state.replace_asked_turn = None
    if replace_q and order is None and preview is None:
        state.replace_asked_turn = current
        if "replace it?" not in reply.lower():
            reply = (reply.rstrip() + "\n\n" if reply.strip() else "") + replace_q
    if order is not None:
        state.cart = {}  # the server emptied it
        state.stage, state.order_id = "confirmed", str(order.get("id"))
        state.confirmation_id, state.total, state.shown_turn, state.requires_high_value_ack = None, None, None, False
        state.max_total, state.over_limit, state.limit = None, False, None  # a limit is for one order
    elif preview is not None:
        state.stage = "previewed"
        state.confirmation_id = str(preview["confirmation_id"])
        state.total = int(preview["total"])
        state.requires_high_value_ack = bool(preview["requires_high_value_ack"])
        state.shown_turn = current
        state.over_limit = bool(preview.get("over_limit"))
        state.limit = int(preview["limit"]) if preview.get("limit") is not None else None
        if state.over_limit:
            reply = ask_over_limit(reply, state.total, state.limit, preview)
    elif (state.stage == "previewed" and state.requires_high_value_ack and state.shown_turn == current - 1
          and confirms(user_text, state.total)):
        state.stage, state.shown_turn = "high_value_asked", current
        if state.total is not None and not amount_mentioned(reply, state.total):
            reply = (reply.rstrip() + "\n\n" if reply.strip() else "") + (
                f"Just to be sure: the total is Rs {state.total}, which is above Rs {HIGH_VALUE_THRESHOLD}. "
                "Reply yes again to place the order."
            )
    elif state.stage in ("previewed", "high_value_asked"):
        state.stage = "idle"  # the user did something else; a later yes needs a fresh preview
    state.turn = current + 1
    return reply


def go_ahead_question(total: int) -> str:
    """The exact question a plain yes answers when a total is over its limit."""
    return f"Go ahead at Rs {total}?"


def ask_over_limit(reply: str, total: int, limit: int | None, preview: dict[str, Any]) -> str:
    """Make sure a preview over its limit says total vs limit in plain words and ends with the question."""
    if go_ahead_question(total).lower() in reply.lower():
        return reply
    stated = preview.get("max_total")
    what = ("the Rs {} limit you gave" if stated is not None and limit == stated else "your budget of Rs {}").format(limit)
    line = f"The total is Rs {total}, above {what}. {go_ahead_question(total)}"
    return (reply.rstrip() + "\n\n" if reply.strip() else "") + line

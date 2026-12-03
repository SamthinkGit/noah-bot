"""Blackjack del gachapon: reglas y estado de una mano, sin Discord.

- Seis barajas, se barajan en cada mano.
- El crupier pide hasta 17 y se planta en cualquier 17.
- Blackjack de salida (as y figura o 10) paga 3:2; ganar paga 1:1; empatar devuelve la apuesta.
- Doblar: solo con las dos primeras cartas; dobla la apuesta, recibes una carta y te plantas.
- Sin dividir ni seguro, para que sea rápido.

La mano se guarda en el usuario (`user["bj"]`) para que un reinicio no se trague la apuesta.
"""

import random
from typing import Any

RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
SUITS = ("s", "h", "d", "c")  # picas, corazones, diamantes, tréboles
DECKS = 6
DEALER_STANDS = 17


def new_shoe(rng: random.Random) -> list[str]:
    shoe = [f"{rank}{suit}" for _ in range(DECKS) for suit in SUITS for rank in RANKS]
    rng.shuffle(shoe)
    return shoe


def rank(card: str) -> str:
    return card[:-1]


def suit(card: str) -> str:
    return card[-1]


def total(cards: list[str]) -> tuple[int, bool]:
    """(total, blando): el as vale 11 mientras no te pases."""
    value, aces = 0, 0
    for card in cards:
        r = rank(card)
        if r == "A":
            value += 11
            aces += 1
        elif r in ("J", "Q", "K"):
            value += 10
        else:
            value += int(r)
    while value > 21 and aces:
        value -= 10
        aces -= 1
    return value, aces > 0


def is_natural(cards: list[str]) -> bool:
    return len(cards) == 2 and total(cards)[0] == 21


def new_hand(bet: int, rng: random.Random | None = None) -> dict[str, Any]:
    rng = rng or random.Random()
    shoe = new_shoe(rng)
    hand = {"bet": bet, "player": [shoe.pop(), shoe.pop()], "dealer": [shoe.pop(), shoe.pop()],
            "shoe": shoe[:40], "doubled": False, "done": False, "result": None, "payout": 0}
    # Blackjack de salida (tuyo o del crupier): se resuelve al momento.
    if is_natural(hand["player"]) or is_natural(hand["dealer"]):
        _finish(hand)
    return hand


def can_double(hand: dict[str, Any]) -> bool:
    return not hand["done"] and len(hand["player"]) == 2 and not hand["doubled"]


def hit(hand: dict[str, Any]) -> None:
    hand["player"].append(hand["shoe"].pop())
    value, _ = total(hand["player"])
    if value > 21:
        _finish(hand)
    elif value == 21:
        stand(hand)


def double(hand: dict[str, Any]) -> None:
    hand["bet"] *= 2
    hand["doubled"] = True
    hand["player"].append(hand["shoe"].pop())
    if total(hand["player"])[0] > 21:
        _finish(hand)
    else:
        stand(hand)


def stand(hand: dict[str, Any]) -> None:
    while total(hand["dealer"])[0] < DEALER_STANDS:
        hand["dealer"].append(hand["shoe"].pop())
    _finish(hand)


def _finish(hand: dict[str, Any]) -> None:
    """Decide el resultado y lo que se cobra (apuesta incluida)."""
    me, _ = total(hand["player"])
    dealer, _ = total(hand["dealer"])
    bet = hand["bet"]
    natural, dealer_natural = is_natural(hand["player"]), is_natural(hand["dealer"])
    if natural and dealer_natural:
        result, payout = "push", bet
    elif natural:
        result, payout = "blackjack", bet + bet * 3 // 2
    elif dealer_natural:
        result, payout = "lose", 0
    elif me > 21:
        result, payout = "bust", 0
    elif dealer > 21:
        result, payout = "dealer_bust", bet * 2
    elif me > dealer:
        result, payout = "win", bet * 2
    elif me == dealer:
        result, payout = "push", bet
    else:
        result, payout = "lose", 0
    hand.update(done=True, result=result, payout=payout)


def won(hand: dict[str, Any]) -> bool:
    return hand["result"] in ("win", "dealer_bust", "blackjack")


RESULT_TEXT = {
    "blackjack": "¡Blackjack!",
    "win": "Ganas",
    "dealer_bust": "El crupier se pasa",
    "push": "Empate",
    "lose": "Gana el crupier",
    "bust": "Te pasas",
}


def describe(hand: dict[str, Any]) -> str:
    me, _ = total(hand["player"])
    dealer, _ = total(hand["dealer"])
    text = RESULT_TEXT.get(hand["result"] or "", "")
    if hand["result"] == "bust":
        return f"{text} con {me}"
    if hand["result"] == "dealer_bust":
        return f"{text} con {dealer}"
    if hand["result"] == "blackjack":
        return text
    return f"{text} · {me} contra {dealer}"

"""Blackjack del gachapon: reglas y estado de una mano, sin Discord.

- Seis barajas, se barajan en cada mano.
- El crupier pide hasta 17 y se planta en cualquier 17.
- Ganar paga ×1,9 (la apuesta y un 90 % más), también con blackjack de salida (as y figura o 10);
  empatar devuelve la apuesta. Así la banca se queda de media un 7-10 % de lo apostado.
- Doblar: solo con las dos primeras cartas; dobla la apuesta, recibes una carta y te plantas.
- Si el crupier tiene blackjack de salida no se dice al repartir: juegas tu mano igual y se
  descubre al final (gana a todo salvo a otro blackjack de salida).
- Sin dividir ni seguro, para que sea rápido.

La mano se guarda en el usuario (`user["bj"]`) para que un reinicio no se trague la apuesta.
"""

import random
from typing import Any

RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
SUITS = ("s", "h", "d", "c")  # picas, corazones, diamantes, tréboles
DECKS = 6
DEALER_STANDS = 17
WIN_PROFIT = 0.9  # ganar: te llevas la apuesta y esto por cada ec apostado
NATURAL_PROFIT = WIN_PROFIT  # blackjack de salida: también ×1,9


def _profit(bet: int, k: float) -> int:
    return max(1, int(bet * k))  # redondeo a favor de la banca, como en un casino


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
    # Tu blackjack de salida se resuelve al momento (no hay nada que decidir). El del crupier
    # no: juegas igual y se descubre cuando él juega.
    if is_natural(hand["player"]):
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
        result, payout = "blackjack", bet + _profit(bet, NATURAL_PROFIT)
    elif me > 21:
        result, payout = "bust", 0
    elif dealer_natural:
        result, payout = "lose", 0
    elif dealer > 21:
        result, payout = "dealer_bust", bet + _profit(bet, WIN_PROFIT)
    elif me > dealer:
        result, payout = "win", bet + _profit(bet, WIN_PROFIT)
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


def instant(hand: dict[str, Any]) -> bool:
    """La mano se resolvió al repartir (tu blackjack de salida), sin jugar."""
    return hand["done"] and is_natural(hand["player"])


def _dealer_natural_wins(hand: dict[str, Any]) -> bool:
    """Gana el crupier por su blackjack de salida (y no porque te hayas pasado tú)."""
    return is_natural(hand["dealer"]) and not is_natural(hand["player"]) and total(hand["player"])[0] <= 21


def headline(hand: dict[str, Any]) -> str:
    """Resultado en pocas palabras (para la animación)."""
    if instant(hand) and is_natural(hand["dealer"]):
        return "Blackjack los dos"
    if _dealer_natural_wins(hand):
        return "El crupier tiene blackjack"
    return RESULT_TEXT.get(hand["result"] or "", "")


def describe(hand: dict[str, Any]) -> str:
    me, _ = total(hand["player"])
    dealer, _ = total(hand["dealer"])
    if instant(hand) and is_natural(hand["dealer"]):
        return "Empate: blackjack los dos"
    if _dealer_natural_wins(hand):
        return f"El crupier tenía blackjack de salida · tú {me}"
    text = RESULT_TEXT.get(hand["result"] or "", "")
    if hand["result"] == "bust":
        return f"{text} con {me}"
    if hand["result"] == "dealer_bust":
        return f"{text} con {dealer}"
    if hand["result"] == "blackjack":
        return text
    return f"{text} · {me} contra {dealer}"

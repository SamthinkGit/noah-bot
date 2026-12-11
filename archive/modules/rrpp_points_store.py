"""Parte de puntos de `RrppStore` (claims, niveles y extra por pedir ayuda). Archivada.

Para reactivarla: vuelve a poner estas constantes y métodos en
`src/noah_bot/modules/rrpp.py` (o haz que `RrppStore` herede de `RrppClaimsMixin`) y
añade `"claims"` y `"announced_levels"` a las claves que inicializa `_guild_data`.
Los datos siguen en `rrpp.json`: el store los conserva aunque no los use.
"""

import time
from contextlib import suppress
from typing import Any


POINTS_PER_LEVEL = 5
CLAIM_POINTS = {"greeting": 1, "presentation": 1, "vc": 3}
# Punto extra por claim si el usuario había pedido ayuda reaccionando a una cita RRPP.
HELP_BONUS_POINTS = 1
CLAIM_ACCEPTED = "accepted"
CLAIM_REJECTED = "rejected"


def level_for_points(points: int) -> int:
    return max(0, points) // POINTS_PER_LEVEL


class RrppClaimsMixin:
    """Se mezcla con `RrppStore`: usa su `_guilds`, `_guild_data`, `_save` y `list_messages`."""

    def has_requested_help(self, guild_id: int, user_id: int) -> bool:
        user_key = str(user_id)
        guild_data = self._guilds.get(str(guild_id))
        help_users = guild_data.get("help_users") if isinstance(guild_data, dict) else None
        if isinstance(help_users, dict) and user_key in help_users:
            return True

        return any(
            isinstance(payload.get("notified_users"), list)
            and user_key in payload["notified_users"]
            for _, payload in self.list_messages(guild_id)
        )

    def help_requested_at(self, guild_id: int, user_id: int) -> float | None:
        """Cuándo reaccionó el usuario a una cita RRPP por primera vez, si lo hizo."""
        guild_data = self._guilds.get(str(guild_id))
        help_users = guild_data.get("help_users") if isinstance(guild_data, dict) else None
        if isinstance(help_users, dict):
            with suppress(KeyError, TypeError, ValueError):
                return float(help_users[str(user_id)])
        return None

    def list_claims_about(self, guild_id: int, target_id: int) -> list[dict[str, Any]]:
        """Claims de cualquier RRPP sobre el usuario, del más reciente al más antiguo."""
        return [
            claim
            for claim in self.list_claims(guild_id)
            if claim.get("target_id") == str(target_id)
        ]

    def _claims(self, guild_id: int) -> dict[str, Any]:
        guild_data = self._guilds.get(str(guild_id))
        claims = guild_data.get("claims") if isinstance(guild_data, dict) else None
        return claims if isinstance(claims, dict) else {}

    def add_claim(
        self,
        guild_id: int,
        rrpp_id: int,
        target_id: int,
        claim_type: str,
        help_bonus: bool = False,
        **details: Any,
    ) -> dict[str, Any]:
        guild_data = self._guild_data(guild_id)
        claim_id = int(guild_data.get("next_claim_id", 1))
        guild_data["next_claim_id"] = claim_id + 1

        claim = {
            "id": claim_id,
            "rrpp_id": str(rrpp_id),
            "target_id": str(target_id),
            "type": claim_type,
            "points": CLAIM_POINTS.get(claim_type, 0) + (HELP_BONUS_POINTS if help_bonus else 0),
            "help_bonus": help_bonus,
            "status": CLAIM_ACCEPTED,
            "created_at": time.time(),
            **details,
        }
        guild_data["claims"][str(claim_id)] = claim
        self._save()
        return claim

    def get_claim(self, guild_id: int, claim_id: int) -> dict[str, Any] | None:
        claim = self._claims(guild_id).get(str(claim_id))
        return claim if isinstance(claim, dict) else None

    def update_claim(self, guild_id: int, claim_id: int, **fields: Any) -> None:
        claim = self.get_claim(guild_id, claim_id)
        if claim is None:
            return
        claim.update(fields)
        self._save()

    def list_claims(self, guild_id: int, rrpp_id: int | None = None) -> list[dict[str, Any]]:
        """Devuelve los claims, del más reciente al más antiguo."""
        claims = [
            claim
            for claim in self._claims(guild_id).values()
            if isinstance(claim, dict)
            and (rrpp_id is None or claim.get("rrpp_id") == str(rrpp_id))
        ]
        claims.sort(key=lambda claim: claim.get("created_at", 0), reverse=True)
        return claims

    def find_claim(
        self, guild_id: int, rrpp_id: int, target_id: int, claim_type: str
    ) -> dict[str, Any] | None:
        """Busca el claim de ese tipo del RRPP sobre el usuario, rechazado o no."""
        for claim in self.list_claims(guild_id, rrpp_id):
            if claim.get("target_id") == str(target_id) and claim.get("type") == claim_type:
                return claim
        return None

    def can_get_help_bonus(self, guild_id: int, rrpp_id: int, target_id: int) -> bool:
        """El extra por pedir ayuda se da una sola vez por RRPP y usuario."""
        if not self.has_requested_help(guild_id, target_id):
            return False
        return not any(
            claim.get("target_id") == str(target_id)
            and claim.get("help_bonus")
            and claim.get("status") == CLAIM_ACCEPTED
            for claim in self.list_claims(guild_id, rrpp_id)
        )

    def is_source_used(self, guild_id: int, message_id: int) -> bool:
        return any(
            claim.get("source_message_id") == str(message_id)
            for claim in self.list_claims(guild_id)
        )

    def get_points(self, guild_id: int, rrpp_id: int) -> int:
        return sum(
            int(claim.get("points", 0))
            for claim in self.list_claims(guild_id, rrpp_id)
            if claim.get("status") == CLAIM_ACCEPTED
        )

    def get_points_by_rrpp(self, guild_id: int) -> dict[int, int]:
        points: dict[int, int] = {}
        for claim in self.list_claims(guild_id):
            try:
                rrpp_id = int(claim.get("rrpp_id", 0))
            except (TypeError, ValueError):
                continue
            gained = int(claim.get("points", 0)) if claim.get("status") == CLAIM_ACCEPTED else 0
            points[rrpp_id] = points.get(rrpp_id, 0) + gained
        return points

    def raise_announced_level(self, guild_id: int, rrpp_id: int, level: int) -> bool:
        """Guarda el nivel máximo anunciado. Devuelve True si `level` es nuevo."""
        announced = self._guild_data(guild_id)["announced_levels"]
        if level <= int(announced.get(str(rrpp_id), 0)):
            return False
        announced[str(rrpp_id)] = level
        self._save()
        return True

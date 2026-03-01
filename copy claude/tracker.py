"""
tracker.py — Monitorización de posiciones de los traders seguidos.
"""

import logging
import time
from dataclasses import dataclass

import requests

from config import Config

logger = logging.getLogger(__name__)


@dataclass
class Position:
    proxy_wallet: str
    condition_id: str
    token_id: str
    outcome: str
    outcome_index: int
    size: float
    avg_price: float
    current_price: float
    title: str

    @property
    def key(self) -> str:
        return f"{self.proxy_wallet}:{self.condition_id}:{self.outcome_index}"

    def __str__(self) -> str:
        return (
            f"'{self.title}' → {self.outcome} "
            f"@ ${self.current_price:.3f} "
            f"(tamaño={self.size:.1f}, avg={self.avg_price:.3f})"
        )


class PositionTracker:
    def __init__(self, config: Config):
        self.config = config
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json"})
        self._known: dict[str, Position] = {}

    def fetch_positions(self, proxy_wallet: str) -> list[Position]:
        url = f"{self.config.data_api}/positions"
        positions: list[Position] = []
        offset = 0

        while True:
            params = {"user": proxy_wallet, "sizeThreshold": 1.0, "limit": 100, "offset": offset}
            try:
                resp = self.session.get(url, params=params, timeout=15)
                resp.raise_for_status()
                data = resp.json()
                if not data:
                    break

                for p in data:
                    pos = Position(
                        proxy_wallet=proxy_wallet,
                        condition_id=p.get("conditionId", ""),
                        token_id=p.get("asset", ""),
                        outcome=p.get("outcome", ""),
                        outcome_index=int(p.get("outcomeIndex") or 0),
                        size=float(p.get("size") or 0),
                        avg_price=float(p.get("avgPrice") or 0),
                        current_price=float(p.get("curPrice") or 0),
                        title=p.get("title", "Sin título"),
                    )
                    positions.append(pos)

                if len(data) < 100:
                    break
                offset += 100
                time.sleep(0.2)

            except requests.exceptions.HTTPError as e:
                logger.warning(f"HTTP error {proxy_wallet[:10]}…: {e}")
                break
            except Exception as e:
                logger.error(f"Error {proxy_wallet[:10]}…: {e}")
                break

        return positions

    def update(self, tracked_wallets: list[str]) -> tuple[list[Position], list[Position]]:
        current_snapshot: dict[str, Position] = {}

        for wallet in tracked_wallets:
            positions = self.fetch_positions(wallet)
            for pos in positions:
                current_snapshot[pos.key] = pos
            time.sleep(0.3)

        new_positions = [pos for key, pos in current_snapshot.items() if key not in self._known]
        closed_positions = [pos for key, pos in self._known.items() if key not in current_snapshot]

        if new_positions:
            logger.info(f"[TRACKER] {len(new_positions)} posición(es) NUEVA(S):")
            for pos in new_positions:
                logger.info(f"  + {pos.proxy_wallet[:10]}… | {pos}")

        if closed_positions:
            logger.info(f"[TRACKER] {len(closed_positions)} posición(es) CERRADA(S):")
            for pos in closed_positions:
                logger.info(f"  - {pos.proxy_wallet[:10]}… | {pos}")

        self._known = current_snapshot
        return new_positions, closed_positions

    @property
    def total_tracked(self) -> int:
        return len(self._known)

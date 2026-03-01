"""
leaderboard.py — Selección y scoring de los mejores traders de Polymarket.

Algoritmo de selección (score compuesto 0-1):

  score = 0.35 * PnL_normalizado
        + 0.35 * ROI_normalizado        (PnL / Volumen)
        + 0.20 * Win_rate               (trades ganadores / trades cerrados)
        + 0.10 * Consistencia           (aparece en múltiples períodos)
"""

import logging
import time
from dataclasses import dataclass, field

import requests

from config import Config

logger = logging.getLogger(__name__)


@dataclass
class TraderScore:
    proxy_wallet: str
    username: str
    pnl: float
    volume: float
    roi: float
    win_rate: float
    wins: int
    total_closed: int
    appears_in_periods: int
    composite_score: float = 0.0

    def summary(self) -> str:
        return (
            f"{self.username} ({self.proxy_wallet[:10]}…) | "
            f"Score={self.composite_score:.3f} | "
            f"PnL=${self.pnl:,.0f} | "
            f"ROI={self.roi:.1%} | "
            f"WR={self.win_rate:.1%} ({self.wins}/{self.total_closed}) | "
            f"Períodos={self.appears_in_periods}"
        )


class LeaderboardAnalyzer:
    def __init__(self, config: Config):
        self.config = config
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json"})

    def _fetch_leaderboard(self, period: str, limit: int = 50) -> list[dict]:
        url = f"{self.config.data_api}/v1/leaderboard"
        params = {"timePeriod": period, "orderBy": "PNL", "limit": limit}
        try:
            resp = self.session.get(url, params=params, timeout=15)
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, list):
                return data
            if isinstance(data, dict) and "data" in data:
                return data["data"]
            return []
        except Exception as e:
            logger.error(f"Error al obtener leaderboard ({period}): {e}")
            return []

    def _fetch_closed_positions(self, proxy_wallet: str) -> list[dict]:
        url = f"{self.config.data_api}/positions"
        all_positions = []
        offset = 0

        while True:
            params = {
                "user": proxy_wallet,
                "sizeThreshold": 0,
                "redeemable": "false",
                "limit": 100,
                "offset": offset,
            }
            try:
                resp = self.session.get(url, params=params, timeout=15)
                resp.raise_for_status()
                data = resp.json()
                if not data:
                    break
                all_positions.extend(data)
                if len(data) < 100:
                    break
                offset += 100
                time.sleep(0.25)
            except Exception as e:
                logger.warning(f"Error posiciones cerradas {proxy_wallet[:10]}…: {e}")
                break

        return all_positions

    def _compute_win_rate(self, proxy_wallet: str) -> tuple[float, int, int]:
        closed = self._fetch_closed_positions(proxy_wallet)
        if not closed:
            return 0.0, 0, 0

        wins = 0
        total = 0
        for pos in closed:
            cash_pnl = float(pos.get("cashPnl") or 0)
            realized = float(pos.get("realizedPnl") or 0)
            pnl = cash_pnl if cash_pnl != 0 else realized
            if pnl != 0:
                total += 1
                if pnl > 0:
                    wins += 1

        if total == 0:
            return 0.0, 0, 0
        return wins / total, wins, total

    def _normalize(self, values: list[float]) -> list[float]:
        if not values:
            return []
        min_v = min(values)
        max_v = max(values)
        if max_v == min_v:
            return [1.0] * len(values)
        return [(v - min_v) / (max_v - min_v) for v in values]

    def _score_traders(
        self,
        candidates: list[tuple[str, dict, int]],
        win_rates: dict[str, tuple[float, int, int]],
    ) -> list[TraderScore]:
        raw_pnls = []
        raw_rois = []

        for wallet, data, _ in candidates:
            pnl = float(data.get("pnl") or 0)
            vol = float(data.get("vol") or 0)
            raw_pnls.append(max(pnl, 0))
            raw_rois.append(pnl / vol if vol > 0 else 0.0)

        norm_pnls = self._normalize(raw_pnls)
        norm_rois = self._normalize(raw_rois)

        scored: list[TraderScore] = []
        for i, (wallet, data, periods) in enumerate(candidates):
            win_rate, wins, total_closed = win_rates.get(wallet, (0.0, 0, 0))
            norm_consistency = periods / 2.0

            composite = (
                self.config.weight_pnl * norm_pnls[i]
                + self.config.weight_roi * norm_rois[i]
                + self.config.weight_winrate * win_rate
                + self.config.weight_consistency * norm_consistency
            )

            trader = TraderScore(
                proxy_wallet=wallet,
                username=data.get("name") or data.get("pseudonym") or data.get("proxyWallet", wallet)[:10],
                pnl=raw_pnls[i],
                volume=float(data.get("vol") or 0),
                roi=raw_rois[i],
                win_rate=win_rate,
                wins=wins,
                total_closed=total_closed,
                appears_in_periods=periods,
                composite_score=composite,
            )
            scored.append(trader)

        scored.sort(key=lambda t: t.composite_score, reverse=True)
        return scored

    def get_top_traders(self) -> list[TraderScore]:
        logger.info("Obteniendo leaderboard (WEEK y MONTH)…")

        week_data = self._fetch_leaderboard("WEEK", self.config.leaderboard_size)
        time.sleep(0.5)
        month_data = self._fetch_leaderboard("MONTH", self.config.leaderboard_size)

        logger.info(f"Leaderboard WEEK: {len(week_data)} | MONTH: {len(month_data)}")

        week_map: dict[str, dict] = {t["proxyWallet"]: t for t in week_data if t.get("proxyWallet")}
        month_map: dict[str, dict] = {t["proxyWallet"]: t for t in month_data if t.get("proxyWallet")}

        all_wallets = set(week_map) | set(month_map)
        candidates: list[tuple[str, dict, int]] = []

        for wallet in all_wallets:
            data = week_map.get(wallet) or month_map.get(wallet)
            pnl = float(data.get("pnl") or 0)
            vol = float(data.get("vol") or 0)
            if pnl < self.config.min_pnl:
                continue
            if vol < self.config.min_volume:
                continue
            periods = int(wallet in week_map) + int(wallet in month_map)
            candidates.append((wallet, data, periods))

        logger.info(f"{len(candidates)} candidatos tras filtros mínimos")
        if not candidates:
            return []

        logger.info("Calculando win rates…")
        win_rates: dict[str, tuple[float, int, int]] = {}
        for wallet, _, _ in candidates:
            wr, wins, total = self._compute_win_rate(wallet)
            win_rates[wallet] = (wr, wins, total)
            time.sleep(0.3)

        candidates = [
            (w, d, p) for w, d, p in candidates
            if win_rates[w][2] >= self.config.min_trades
        ]

        logger.info(f"{len(candidates)} candidatos con ≥{self.config.min_trades} trades cerrados")
        if not candidates:
            logger.warning("Sin candidatos. Considera bajar MIN_TRADES en tu .env")
            return []

        scored = self._score_traders(candidates, win_rates)
        top = scored[: self.config.top_traders_count]

        logger.info(f"\n{'─'*65}")
        logger.info(f"  TOP {len(top)} TRADERS SELECCIONADOS")
        logger.info(f"{'─'*65}")
        for i, t in enumerate(top, 1):
            logger.info(f"  #{i:2d} {t.summary()}")
        logger.info(f"{'─'*65}\n")

        return top

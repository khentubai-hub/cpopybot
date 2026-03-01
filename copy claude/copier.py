"""
copier.py — Ejecución de órdenes copiadas en Polymarket.
"""

import logging
import time
from dataclasses import dataclass

import requests

from config import Config
from tracker import Position

logger = logging.getLogger(__name__)

try:
    from py_clob_client.client import ClobClient
    from py_clob_client.clob_types import ApiCreds, MarketOrderArgs, OrderType
    from py_clob_client.order_builder.constants import BUY, SELL
    _SDK_AVAILABLE = True
except ImportError:
    _SDK_AVAILABLE = False
    logger.warning("py-clob-client no encontrado. Solo funciona en modo DRY_RUN.")


@dataclass
class OurPosition:
    """Registro interno de una posición que abrimos."""
    condition_id: str
    outcome_index: int
    token_id: str
    usdc_spent: float
    entry_price: float
    title: str = ""    # ← nuevo
    outcome: str = ""  # ← nuevo

@dataclass
class CopyResult:
    position: Position
    success: bool
    amount_usdc: float = 0.0
    order_id: str = ""
    skip_reason: str = ""

    def __str__(self) -> str:
        if not self.success:
            return f"SKIP | {self.position.title} ({self.position.outcome}) → {self.skip_reason}"
        tag = "[DRY]" if self.order_id == "DRY_RUN" else "[LIVE]"
        return f"OK {tag} | {self.position.title} ({self.position.outcome}) → ${self.amount_usdc:.2f} USDC | order={self.order_id}"


@dataclass
class CloseResult:
    position: Position
    success: bool
    tokens_sold: float = 0.0
    order_id: str = ""
    skip_reason: str = ""

    def __str__(self) -> str:
        if not self.success:
            return f"SKIP CLOSE | {self.position.title} ({self.position.outcome}) → {self.skip_reason}"
        tag = "[DRY]" if self.order_id == "DRY_RUN" else "[LIVE]"
        return f"CLOSE {tag} | {self.position.title} ({self.position.outcome}) → {self.tokens_sold:.2f} tokens | order={self.order_id}"


class TradeCopier:
    def __init__(self, config: Config):
        self.config = config
        self._client = None
        self._http = requests.Session()
        self._http.headers.update({"Accept": "application/json"})
        self._our_positions: dict[str, OurPosition] = {}
        self._total_exposure: float = 0.0

        if not config.dry_run:
            self._init_client()

    def _init_client(self) -> None:
        if not _SDK_AVAILABLE:
            logger.error("py-clob-client no instalado.")
            return
        try:
            creds = None
            if self.config.api_key:
                creds = ApiCreds(
                    api_key=self.config.api_key,
                    api_secret=self.config.api_secret,
                    api_passphrase=self.config.api_passphrase,
                )
            self._client = ClobClient(
                self.config.clob_api,
                key=self.config.private_key,
                chain_id=self.config.chain_id,
                creds=creds,
                signature_type=2,
                funder=self.config.funder_address,
            )
            if not creds:
                logger.info("Derivando credenciales L2…")
                self._client.set_api_creds(self._client.create_or_derive_api_creds())
            logger.info(f"CLOB client listo. Dirección: {self._client.get_address()}")
        except Exception as e:
            logger.error(f"Error al inicializar CLOB client: {e}")
            self._client = None

    def _get_market_liquidity(self, token_id: str) -> float:
        if not self._client:
            return float("inf")
        try:
            book = self._client.get_order_book(token_id)
            if not book or not book.asks:
                return 0.0
            return sum(float(a.size) * float(a.price) for a in book.asks[:5])
        except Exception:
            return 0.0

    def _get_our_token_balance(self, condition_id: str, outcome_index: int) -> float:
        try:
            resp = self._http.get(
                f"{self.config.data_api}/positions",
                params={"user": self.config.funder_address, "market": condition_id, "sizeThreshold": 0},
                timeout=15,
            )
            resp.raise_for_status()
            for pos in resp.json() or []:
                if int(pos.get("outcomeIndex") or 0) == outcome_index:
                    return float(pos.get("size") or 0)
        except Exception as e:
            logger.warning(f"No se pudo consultar balance: {e}")
        return 0.0

    def _should_copy(self, pos: Position) -> tuple[bool, str]:
        pos_key = f"{pos.condition_id}:{pos.outcome_index}"
        if pos_key in self._our_positions:
            return False, "ya tenemos esta posición"
        if self._total_exposure >= self.config.max_total_exposure:
            return False, f"exposición máxima alcanzada (${self._total_exposure:.0f})"
        if pos.current_price > self.config.max_price:
            return False, f"precio muy alto ({pos.current_price:.3f})"
        if pos.current_price < self.config.min_price:
            return False, f"precio muy bajo ({pos.current_price:.3f})"
        if not pos.token_id:
            return False, "token_id vacío"
        return True, ""

    def _place_buy(self, token_id: str, amount_usdc: float) -> str:
        order_args = MarketOrderArgs(token_id=token_id, amount=amount_usdc, side=BUY, order_type=OrderType.FOK)
        signed = self._client.create_market_order(order_args)
        resp = self._client.post_order(signed, OrderType.FOK)
        return resp.get("orderID") or resp.get("id") or "unknown"

    def _place_sell(self, token_id: str, token_amount: float) -> str:
        order_args = MarketOrderArgs(token_id=token_id, amount=token_amount, side=SELL, order_type=OrderType.FOK)
        signed = self._client.create_market_order(order_args)
        resp = self._client.post_order(signed, OrderType.FOK)
        return resp.get("orderID") or resp.get("id") or "unknown"

    def copy(self, pos: Position) -> CopyResult:
        should, reason = self._should_copy(pos)
        if not should:
            return CopyResult(position=pos, success=False, skip_reason=reason)

        remaining = self.config.max_total_exposure - self._total_exposure
        amount = min(self.config.copy_amount_usdc, self.config.max_position_size, remaining)
        if amount < 1.0:
            return CopyResult(position=pos, success=False, skip_reason="presupuesto insuficiente")

        if self.config.dry_run:
            logger.info(f"[DRY RUN] Abriría: {pos.outcome} en '{pos.title}' | ${amount:.2f} @ {pos.current_price:.3f}")
            self._open(pos, amount)
            return CopyResult(position=pos, success=True, amount_usdc=amount, order_id="DRY_RUN")

        if not self._client:
            return CopyResult(position=pos, success=False, skip_reason="CLOB client no inicializado")

        liquidity = self._get_market_liquidity(pos.token_id)
        if liquidity < self.config.min_market_liquidity:
            return CopyResult(position=pos, success=False, skip_reason=f"liquidez insuficiente (${liquidity:.0f})")

        try:
            order_id = self._place_buy(pos.token_id, amount)
            self._open(pos, amount)
            logger.info(f"[LIVE] Abierto: {pos.outcome} en '{pos.title}' | ${amount:.2f} | order={order_id}")
            return CopyResult(position=pos, success=True, amount_usdc=amount, order_id=order_id)
        except Exception as e:
            logger.error(f"Error al abrir '{pos.title}': {e}")
            return CopyResult(position=pos, success=False, skip_reason=str(e))

    def copy_all(self, positions: list[Position]) -> list[CopyResult]:
        results = []
        for pos in positions:
            results.append(self.copy(pos))
            if not self.config.dry_run and results[-1].success:
                time.sleep(1.0)
        return results

    def close(self, closed_pos: Position) -> CloseResult:
        pos_key = f"{closed_pos.condition_id}:{closed_pos.outcome_index}"
        our_pos = self._our_positions.get(pos_key)

        if not our_pos:
            return CloseResult(position=closed_pos, success=False, skip_reason="no teníamos esta posición abierta")

        if self.config.dry_run:
            est_tokens = our_pos.usdc_spent / our_pos.entry_price if our_pos.entry_price > 0 else 0.0
            logger.info(f"[DRY RUN] Cerraría: {closed_pos.outcome} en '{closed_pos.title}' | ~{est_tokens:.1f} tokens @ {closed_pos.current_price:.3f}")
            self._close(pos_key)
            return CloseResult(position=closed_pos, success=True, tokens_sold=est_tokens, order_id="DRY_RUN")

        if not self._client:
            return CloseResult(position=closed_pos, success=False, skip_reason="CLOB client no inicializado")

        token_balance = self._get_our_token_balance(our_pos.condition_id, our_pos.outcome_index)
        if token_balance <= 0:
            logger.info(f"Sin tokens en '{closed_pos.title}' (¿ya resolvió?). Eliminando del registro.")
            self._close(pos_key)
            return CloseResult(position=closed_pos, success=False, skip_reason="sin balance de tokens (posiblemente ya resuelto)")

        try:
            order_id = self._place_sell(our_pos.token_id, token_balance)
            self._close(pos_key)
            logger.info(f"[LIVE] Cerrado: {closed_pos.outcome} en '{closed_pos.title}' | {token_balance:.2f} tokens | order={order_id}")
            return CloseResult(position=closed_pos, success=True, tokens_sold=token_balance, order_id=order_id)
        except Exception as e:
            logger.error(f"Error al cerrar '{closed_pos.title}': {e}")
            return CloseResult(position=closed_pos, success=False, skip_reason=str(e))

    def close_all(self, positions: list[Position]) -> list[CloseResult]:
        results = []
        for pos in positions:
            results.append(self.close(pos))
            if not self.config.dry_run and results[-1].success:
                time.sleep(1.0)
        return results

  # _open(): ahora guarda title y outcome
def _open(self, pos: Position, usdc_spent: float) -> None:
    pos_key = f"{pos.condition_id}:{pos.outcome_index}"
    self._our_positions[pos_key] = OurPosition(
        condition_id=pos.condition_id,
        outcome_index=pos.outcome_index,
        token_id=pos.token_id,
        usdc_spent=usdc_spent,
        entry_price=pos.current_price,
        title=pos.title,    # ← nuevo
        outcome=pos.outcome, # ← nuevo
    )
    self._total_exposure += usdc_spent

    def _close(self, pos_key: str) -> None:
        our_pos = self._our_positions.pop(pos_key, None)
        if our_pos:
            self._total_exposure = max(0.0, self._total_exposure - our_pos.usdc_spent)

    @property
    def exposure_summary(self) -> str:
        return f"Exposición: ${self._total_exposure:.2f} / ${self.config.max_total_exposure:.2f} USDC ({len(self._our_positions)} posiciones)"

@property
def positions(self) -> dict:
    return dict(self._our_positions)

@property
def total_exposure(self) -> float:
    return self._total_exposure
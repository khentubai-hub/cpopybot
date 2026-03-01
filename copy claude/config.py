import os
from dataclasses import dataclass, field
from dotenv import load_dotenv

load_dotenv()


@dataclass
class Config:
    # ── Endpoints ─────────────────────────────────────────────────────────────
    data_api: str = "https://data-api.polymarket.com"
    clob_api: str = "https://clob.polymarket.com"
    gamma_api: str = "https://gamma-api.polymarket.com"

    # ── Autenticación ─────────────────────────────────────────────────────────
    private_key: str = field(default_factory=lambda: os.getenv("PRIVATE_KEY", ""))
    funder_address: str = field(default_factory=lambda: os.getenv("FUNDER_ADDRESS", ""))
    api_key: str = field(default_factory=lambda: os.getenv("API_KEY", ""))
    api_secret: str = field(default_factory=lambda: os.getenv("API_SECRET", ""))
    api_passphrase: str = field(default_factory=lambda: os.getenv("API_PASSPHRASE", ""))
    chain_id: int = 137  # Polygon mainnet

    # ── Selección de traders ──────────────────────────────────────────────────
    leaderboard_size: int = 50
    top_traders_count: int = int(os.getenv("TOP_TRADERS_COUNT", "10"))
    leaderboard_period: str = os.getenv("LEADERBOARD_PERIOD", "WEEK")

    weight_pnl: float = 0.35
    weight_roi: float = 0.35
    weight_winrate: float = 0.20
    weight_consistency: float = 0.10

    min_pnl: float = float(os.getenv("MIN_PNL", "100.0"))
    min_volume: float = float(os.getenv("MIN_VOLUME", "500.0"))
    min_trades: int = int(os.getenv("MIN_TRADES", "5"))

    # ── Configuración de trading ───────────────────────────────────────────────
    copy_amount_usdc: float = float(os.getenv("COPY_AMOUNT_USDC", "10.0"))
    max_position_size: float = float(os.getenv("MAX_POSITION_SIZE", "50.0"))
    max_total_exposure: float = float(os.getenv("MAX_TOTAL_EXPOSURE", "200.0"))
    min_market_liquidity: float = 1000.0
    max_price: float = 0.95
    min_price: float = 0.02

    # ── Intervalos ────────────────────────────────────────────────────────────
    poll_interval: int = int(os.getenv("POLL_INTERVAL", "300"))
    leaderboard_refresh: int = int(os.getenv("LEADERBOARD_REFRESH", "3600"))

    # ── Modo ──────────────────────────────────────────────────────────────────
    dry_run: bool = os.getenv("DRY_RUN", "true").lower() != "false"
    auto_close: bool = os.getenv("AUTO_CLOSE", "true").lower() != "false"

    def validate(self) -> None:
        if not self.dry_run:
            if not self.private_key:
                raise ValueError("PRIVATE_KEY es obligatorio en modo live.")
            if not self.funder_address:
                raise ValueError("FUNDER_ADDRESS es obligatorio en modo live.")
            if not self.private_key.startswith("0x"):
                raise ValueError("PRIVATE_KEY debe comenzar con '0x'.")
        total_weight = self.weight_pnl + self.weight_roi + self.weight_winrate + self.weight_consistency
        if abs(total_weight - 1.0) > 0.01:
            raise ValueError(f"Los pesos del score deben sumar 1.0 (actual: {total_weight:.2f})")

"""
main.py — Loop principal del bot de copy-trading en Polymarket.
"""

import logging
import signal
import sys
import time

from config import Config
from copier import TradeCopier
from leaderboard import LeaderboardAnalyzer, TraderScore
from tracker import PositionTracker
from dashboard import Dashboard, DashboardState   # ← import nuevo

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("bot.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("main")

_stop = False

def _handle_signal(sig, frame):
    global _stop
    logger.info("Señal de interrupción recibida. Deteniendo el bot…")
    _stop = True

signal.signal(signal.SIGINT, _handle_signal)
signal.signal(signal.SIGTERM, _handle_signal)


def _banner(config: Config) -> None:
    mode = "DRY RUN (simulación)" if config.dry_run else "⚠ LIVE TRADING ⚠"
    logger.info("=" * 65)
    logger.info("  POLYMARKET COPY BOT")
    logger.info(f"  Modo:               {mode}")
    logger.info(f"  Traders seguidos:   {config.top_traders_count}")
    logger.info(f"  USDC por trade:     ${config.copy_amount_usdc:.2f}")
    logger.info(f"  Exposición máxima:  ${config.max_total_exposure:.2f}")
    logger.info(f"  Período leaderboard:{config.leaderboard_period}")
    logger.info(f"  Poll interval:      {config.poll_interval}s")
    logger.info(f"  Leaderboard refresh:{config.leaderboard_refresh}s")
    logger.info(f"  Auto-cierre:        {'sí' if config.auto_close else 'no'}")
    logger.info("=" * 65)


def _sleep_interruptible(seconds: int) -> None:
    deadline = time.time() + seconds
    while not _stop and time.time() < deadline:
        time.sleep(1)


def run() -> None:
    global _stop

    config = Config()
    try:
        config.validate()
    except ValueError as e:
        logger.error(f"Configuración inválida: {e}")
        sys.exit(1)

    _banner(config)

    analyzer = LeaderboardAnalyzer(config)
    tracker = PositionTracker(config)
    copier = TradeCopier(config)
    dash      = DashboardState(config)
    dashboard = Dashboard(dash)
    dashboard.start()

    top_traders: list[TraderScore] = []
    last_leaderboard_refresh: float = 0
    dash.set(top_traders=top_traders, next_leaderboard_at=time.time() + config.leaderboard_refresh)
dash.log(f"Leaderboard: {len(top_traders)} traders seleccionados", "info")

# Tras cada poll:
dash.inc(total_cycles=1)
dash.set(our_positions=copier.positions, total_exposure=copier.total_exposure,
         total_tracked=tracker.total_tracked, next_poll_at=time.time() + config.poll_interval)

# Tras copiar:
dash.inc(total_copied=len(successes), total_skipped=len(skipped))
dash.log(f"Copiado: {r.position.title[:30]} → ${r.amount_usdc:.2f}", "success")

# Tras cerrar:
dash.inc(total_closed=len(closed_ok))
dash.log(f"Cerrado: {r.position.title[:30]}", "close")


    
    while not _stop:
        now = time.time()

        if now - last_leaderboard_refresh >= config.leaderboard_refresh:
            logger.info("Actualizando leaderboard…")
            try:
                top_traders = analyzer.get_top_traders()
                last_leaderboard_refresh = time.time()
            except Exception as e:
                logger.error(f"Error al obtener el leaderboard: {e}")

            if not top_traders:
                logger.warning(f"Sin traders. Reintentando en {config.leaderboard_refresh}s…")
                _sleep_interruptible(config.leaderboard_refresh)
                continue
        
        wallets = [t.proxy_wallet for t in top_traders]

        try:
            new_positions, closed_positions = tracker.update(wallets)
        except Exception as e:
            logger.error(f"Error en monitorización: {e}")
            _sleep_interruptible(config.poll_interval)
            continue

        if new_positions:
            logger.info(f"Copiando {len(new_positions)} posición(es) nueva(s)…")
            results = copier.copy_all(new_positions)
            successes = [r for r in results if r.success]
            skipped = [r for r in results if not r.success]
            for r in successes:
                logger.info(f"  ✓ {r}")
            for r in skipped:
                logger.info(f"  ✗ {r}")
            logger.info(f"Resumen: {len(successes)} copiadas | {len(skipped)} ignoradas | {copier.exposure_summary}")
        else:
            logger.debug("Sin posiciones nuevas este ciclo.")

        if closed_positions:
            if config.auto_close:
                logger.info(f"Cerrando {len(closed_positions)} posición(es) que el trader cerró…")
                close_results = copier.close_all(closed_positions)
                for r in close_results:
                    if r.success:
                        logger.info(f"  ✓ {r}")
                    elif "no teníamos" not in r.skip_reason:
                        logger.warning(f"  ✗ {r}")
            else:
                logger.info(f"{len(closed_positions)} posición(es) cerrada(s) por traders (AUTO_CLOSE=false).")

        logger.info(f"Estado: {tracker.total_tracked} posiciones | {copier.exposure_summary} | próximo poll en {config.poll_interval}s")
        _sleep_interruptible(config.poll_interval)

    logger.info("Bot detenido correctamente.")
# Al salir:
dashboard.stop()

if __name__ == "__main__":
    run()

"""
dashboard.py — TUI en tiempo real para el Polymarket Copy Bot.

Requiere: rich >= 13.0.0  (pip install rich)

Layout en pantalla completa:
  ┌─ Header ──────────────────────────────────────────────────────────┐
  │  POLYMARKET COPY BOT │ DRY RUN │ Uptime │ Poll en Xs │ LB en Ys  │
  ├──────────────────────────────┬────────────────────────────────────┤
  │  TOP TRADERS (tabla)         │  ESTADO (exposición + contadores)  │
  │                              ├────────────────────────────────────┤
  │  POSICIONES ABIERTAS (tabla) │  ACTIVIDAD RECIENTE (log)          │
  └──────────────────────────────┴────────────────────────────────────┘
"""

import logging
import threading
import time
from collections import deque
from datetime import datetime
from typing import Optional

try:
    from rich.console import Console
    from rich.layout import Layout
    from rich.live import Live
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    _RICH = True
except ImportError:
    _RICH = False

RICH_AVAILABLE = _RICH

from config import Config


# ─── Estado compartido ─────────────────────────────────────────────────────────

class DashboardState:
    """
    Estado mutable y thread-safe que alimenta el dashboard.
    El hilo principal lo actualiza; el hilo del dashboard lo lee.
    """

    def __init__(self, config: Config):
        self.config = config
        self._lock = threading.Lock()

        # Datos de trading
        self.top_traders: list = []
        self.our_positions: dict = {}   # key → OurPosition
        self.total_exposure: float = 0.0
        self.total_tracked: int = 0

        # Contadores acumulados
        self.total_copied: int = 0
        self.total_closed: int = 0
        self.total_skipped: int = 0
        self.total_cycles: int = 0

        # Timers
        self.start_time: float = time.time()
        self.next_poll_at: Optional[float] = None
        self.next_leaderboard_at: Optional[float] = None

        # Log de actividad reciente
        self.activity: deque = deque(maxlen=20)

    # ── API pública ─────────────────────────────────────────────────────────────

    def log(self, msg: str, kind: str = "info") -> None:
        """Añade una entrada al log de actividad del dashboard."""
        icons = {
            "success": "[green]✓[/green]",
            "warning": "[yellow]⚠[/yellow]",
            "error":   "[red]✗[/red]",
            "info":    "[cyan]·[/cyan]",
            "close":   "[magenta]↩[/magenta]",
        }
        icon = icons.get(kind, "·")
        ts = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self.activity.appendleft(f"[dim]{ts}[/dim] {icon} {msg}")

    def set(self, **kw) -> None:
        """Actualiza uno o más atributos de forma thread-safe."""
        with self._lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def inc(self, **kw) -> None:
        """Incrementa contadores de forma thread-safe."""
        with self._lock:
            for k, v in kw.items():
                setattr(self, k, getattr(self, k) + v)

    def snap(self) -> dict:
        """Devuelve una copia inmutable del estado actual."""
        with self._lock:
            return dict(
                config=self.config,
                top_traders=list(self.top_traders),
                our_positions=dict(self.our_positions),
                total_exposure=self.total_exposure,
                total_tracked=self.total_tracked,
                total_copied=self.total_copied,
                total_closed=self.total_closed,
                total_skipped=self.total_skipped,
                total_cycles=self.total_cycles,
                start_time=self.start_time,
                next_poll_at=self.next_poll_at,
                next_leaderboard_at=self.next_leaderboard_at,
                activity=list(self.activity),
            )


# ─── Helpers de formato ────────────────────────────────────────────────────────

def _countdown(ts: Optional[float]) -> str:
    if ts is None:
        return "—"
    s = max(0, int(ts - time.time()))
    if s >= 3600:
        return f"{s // 3600}h {(s % 3600) // 60}m"
    return f"{s // 60}m {s % 60}s" if s >= 60 else f"{s}s"


def _uptime(start: float) -> str:
    s = int(time.time() - start)
    h, r = divmod(s, 3600)
    m, s = divmod(r, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


# ─── Paneles ───────────────────────────────────────────────────────────────────

def _render_header(s: dict) -> Panel:
    cfg: Config = s["config"]
    t = Text(justify="center")
    t.append(" POLYMARKET COPY BOT ", style="bold white on navy_blue")
    if cfg.dry_run:
        t.append(" DRY RUN ", style="bold black on yellow3")
    else:
        t.append(" ⚠ LIVE TRADING ⚠ ", style="bold white on dark_red")
    t.append(f"  ·  ⏱ {_uptime(s['start_time'])}", style="bold cyan")
    t.append(f"  ·  Poll en: {_countdown(s['next_poll_at'])}", style="green")
    t.append(f"  ·  LB en: {_countdown(s['next_leaderboard_at'])}", style="magenta")
    t.append(f"  ·  {s['total_cycles']} ciclos", style="white")
    return Panel(t, padding=(0, 0))


def _render_traders(s: dict) -> Panel:
    tbl = Table(
        show_header=True, header_style="bold cyan",
        box=None, padding=(0, 1), expand=True,
    )
    tbl.add_column("#",       width=3,  justify="right",  no_wrap=True)
    tbl.add_column("Trader",  min_width=14, max_width=20)
    tbl.add_column("Score",   width=7,  justify="right")
    tbl.add_column("PnL",     width=9,  justify="right")
    tbl.add_column("ROI",     width=7,  justify="right")
    tbl.add_column("WR",      width=6,  justify="right")
    tbl.add_column("Trades",  width=6,  justify="right")
    tbl.add_column("★",       width=3,  justify="center")

    traders = s["top_traders"]
    if not traders:
        tbl.add_row("[dim]—[/dim]", "[dim]Cargando leaderboard…[/dim]", "", "", "", "", "", "")
    else:
        for i, tr in enumerate(traders, 1):
            sc = tr.composite_score
            sc_sty = "bold green" if sc > 0.65 else "yellow" if sc > 0.35 else "red"
            wr_sty = "green" if tr.win_rate >= 0.55 else "yellow" if tr.win_rate >= 0.40 else "red"
            periods = "●●" if tr.appears_in_periods == 2 else "●○"
            tbl.add_row(
                f"[bold]{i}[/bold]",
                tr.username[:20],
                f"[{sc_sty}]{sc:.3f}[/{sc_sty}]",
                f"${tr.pnl:>8,.0f}",
                f"{tr.roi:>+.1%}",
                f"[{wr_sty}]{tr.win_rate:.0%}[/{wr_sty}]",
                str(tr.total_closed),
                f"[cyan]{periods}[/cyan]",
            )

    return Panel(tbl, title="[bold cyan]Top Traders[/bold cyan]", border_style="cyan")


def _render_positions(s: dict) -> Panel:
    tbl = Table(
        show_header=True, header_style="bold green",
        box=None, padding=(0, 1), expand=True,
    )
    tbl.add_column("Mercado",   min_width=18, max_width=32)
    tbl.add_column("Outcome",   width=8,  no_wrap=True)
    tbl.add_column("Invertido", width=10, justify="right")
    tbl.add_column("Entrada",   width=8,  justify="right")

    positions = s["our_positions"]
    if not positions:
        tbl.add_row("[dim]Sin posiciones abiertas[/dim]", "", "", "")
    else:
        for op in positions.values():
            title   = getattr(op, "title",   "") or f"{op.condition_id[:8]}…"
            outcome = getattr(op, "outcome",  "") or str(op.outcome_index)
            tbl.add_row(
                title[:32],
                outcome[:8],
                f"[green]${op.usdc_spent:.2f}[/green]",
                f"{op.entry_price:.3f}",
            )

    return Panel(
        tbl,
        title="[bold green]Posiciones Abiertas[/bold green]",
        border_style="green",
    )


def _render_stats(s: dict) -> Panel:
    cfg: Config = s["config"]
    exp     = s["total_exposure"]
    max_exp = cfg.max_total_exposure
    pct     = min(exp / max_exp, 1.0) if max_exp > 0 else 0.0
    bar_w   = 24
    filled  = int(bar_w * pct)
    bar_col = "red" if pct > 0.80 else "yellow" if pct > 0.50 else "green"

    t = Text()
    t.append("Exposición USDC\n", style="bold")
    t.append(f"  ${exp:.2f}", style="bold " + bar_col)
    t.append(f" / ${max_exp:.2f}", style="dim")
    t.append(f"  ({pct:.0%})\n", style="cyan")
    t.append("  ")
    t.append("█" * filled, style=bar_col)
    t.append("░" * (bar_w - filled), style="dim")
    t.append("\n\n")
    t.append("✓  Copiadas:        ", style="bold green")
    t.append(f"{s['total_copied']}\n")
    t.append("✗  Ignoradas:       ", style="bold red")
    t.append(f"{s['total_skipped']}\n")
    t.append("↩  Cerradas:        ", style="bold magenta")
    t.append(f"{s['total_closed']}\n")
    t.append("⟳  Ciclos:          ", style="bold white")
    t.append(f"{s['total_cycles']}\n")
    t.append("◉  Monitorizando:   ", style="bold white")
    t.append(f"{s['total_tracked']} posiciones\n")
    t.append("◎  Traders activos: ", style="bold white")
    t.append(f"{len(s['top_traders'])}")

    return Panel(t, title="[bold blue]Estado[/bold blue]", border_style="blue")


def _render_log(s: dict) -> Panel:
    entries = s["activity"][:16]
    if not entries:
        content = Text("Sin actividad aún…", style="dim")
    else:
        content = Text.from_markup("\n".join(entries))
    return Panel(
        content,
        title="[bold yellow]Actividad Reciente[/bold yellow]",
        border_style="yellow",
    )


# ─── Layout ────────────────────────────────────────────────────────────────────

def _build_layout(s: dict) -> Layout:
    layout = Layout()
    layout.split_column(
        Layout(name="header",   size=3),
        Layout(name="body"),
    )
    layout["body"].split_row(
        Layout(name="left",  ratio=3),
        Layout(name="right", ratio=2),
    )
    layout["left"].split_column(
        Layout(name="traders",   ratio=3),
        Layout(name="positions", ratio=2),
    )
    layout["right"].split_column(
        Layout(name="stats", ratio=2),
        Layout(name="log",   ratio=3),
    )
    layout["header"].update(_render_header(s))
    layout["traders"].update(_render_traders(s))
    layout["positions"].update(_render_positions(s))
    layout["stats"].update(_render_stats(s))
    layout["log"].update(_render_log(s))
    return layout


# ─── Dashboard ─────────────────────────────────────────────────────────────────

class Dashboard:
    """
    Lanza un hilo que renderiza el TUI en pantalla completa.
    Si rich no está instalado o el terminal no es interactivo, es un no-op.
    """

    def __init__(self, state: DashboardState):
        self.state = state
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._removed_handlers: list = []

    def start(self) -> None:
        if not _RICH:
            return
        # Quitar StreamHandler de stdout para que no interfiera con el TUI
        root = logging.getLogger()
        remaining, removed = [], []
        for h in root.handlers:
            (remaining if isinstance(h, logging.FileHandler) else removed).append(h)
        root.handlers = remaining
        self._removed_handlers = removed

        self._thread = threading.Thread(target=self._run, daemon=True, name="dashboard")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        # Restaurar handlers de stdout para que el mensaje de cierre se vea
        root = logging.getLogger()
        for h in self._removed_handlers:
            root.addHandler(h)

    def _run(self) -> None:
        console = Console()
        if not console.is_terminal:
            return
        with Live(console=console, screen=True, refresh_per_second=1) as live:
            while not self._stop.is_set():
                try:
                    live.update(_build_layout(self.state.snap()))
                except Exception:
                    pass
                time.sleep(1)

"""Motore di gioco thread-safe per la Tombola Webapp.

Gestisce:
- Vincolo di un solo Tabellone attivo alla volta (con token e heartbeat automatico).
- Generazione autentica di cartelle della Tombola Italiana (3 righe x 9 colonne, 15 numeri).
- Acquisto di massimo `MAX_CARDS_PER_PLAYER` cartelle per giocatore (impostato a 1,
  ma strutturato a lista per estensione futura).
- Estrazione numeri 1-90 con velocità configurabile e auto-estrazione.
- Rilevamento automatico dei premi in sequenza (Ambo, Terno, Quaterna, Cinquina, Tombola)
  e calcolo del montepremi.
- Notifiche in tempo reale via coda eventi (SSE).
"""

from __future__ import annotations

import queue
import random
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from smorfia import SMORFIA

# Configurazione estensibile: per iniziare ogni giocatore compra al massimo 1 cartella.
MAX_CARDS_PER_PLAYER = 1

# Tempo (in secondi) dopo il quale un Tabellone che non invia più heartbeat viene rilasciato.
BOARD_HEARTBEAT_TIMEOUT_SEC = 25.0

PRIZE_ORDER = ("ambo", "terno", "quaterna", "cinquina", "tombola")

PRIZE_META = {
    "ambo": {"label": "Ambo", "description": "2 numeri sulla stessa riga", "weight": 0.08},
    "terno": {"label": "Terno", "description": "3 numeri sulla stessa riga", "weight": 0.12},
    "quaterna": {"label": "Quaterna", "description": "4 numeri sulla stessa riga", "weight": 0.18},
    "cinquina": {"label": "Cinquina", "description": "5 numeri sulla stessa riga", "weight": 0.24},
    "tombola": {"label": "Tombola", "description": "Tutti i 15 numeri della cartella", "weight": 0.38},
}

SPEED_PRESETS = {
    "lenta": {"label": "Lenta", "animation_ms": 2600, "auto_interval_ms": 6500},
    "normale": {"label": "Normale", "animation_ms": 1400, "auto_interval_ms": 4000},
    "veloce": {"label": "Veloce", "animation_ms": 650, "auto_interval_ms": 2200},
    "istantanea": {"label": "Istantanea", "animation_ms": 220, "auto_interval_ms": 1100},
}


def _column_range(col: int) -> range:
    """Restituisce l'intervallo di numeri validi per ciascuna delle 9 colonne della cartella."""
    if col == 0:
        return range(1, 10)  # 1..9 (9 numeri)
    if col == 8:
        return range(80, 91)  # 80..90 (11 numeri)
    return range(col * 10, col * 10 + 10)  # 10..19, ..., 70..79 (10 numeri)


def generate_tombola_card(rng: random.Random | None = None) -> list[list[int | None]]:
    """Genera una cartella valida della Tombola Italiana (3x9, 15 numeri).

    Invarianti garantiti:
    - 3 righe x 9 colonne.
    - Esattamente 5 numeri e 4 celle vuote (None) per ogni riga.
    - Ogni colonna contiene almeno 1 numero e al massimo 3 numeri.
    - I numeri di ogni colonna appartengono alla decina corrispondente
      (0: 1-9, 1: 10-19, ..., 7: 70-79, 8: 80-90) e sono ordinati in senso crescente.
    """
    r = rng or random

    # 1. Scegliamo quanti numeri mettere in ciascuna colonna (somma = 15, ciascuno in 1..3).
    #    Partiamo da 1 numero per colonna (somma = 9) e distribuiamo altri 6 numeri.
    #    Limitiamo il numero di colonne con 3 numeri a <= 3 per cartelle equilibrate.
    for _ in range(100):
        col_counts = [1] * 9
        remaining = 6
        while remaining > 0:
            c = r.randrange(9)
            if col_counts[c] < 3:
                col_counts[c] += 1
                remaining -= 1

        # 2. Assegniamo le righe per ogni colonna rispettando 5 numeri per riga.
        #    Partiamo dalle colonne con 3 (occupano tutte le righe), poi 2, poi 1.
        grid_mask = [[False] * 9 for _ in range(3)]
        row_totals = [0, 0, 0]

        cols_3 = [c for c in range(9) if col_counts[c] == 3]
        cols_2 = [c for c in range(9) if col_counts[c] == 2]
        cols_1 = [c for c in range(9) if col_counts[c] == 1]

        for c in cols_3:
            for row in range(3):
                grid_mask[row][c] = True
                row_totals[row] += 1

        ok = True
        r.shuffle(cols_2)
        for c in cols_2:
            # Scegliamo le 2 righe con meno elementi (con tie-breaking casuale)
            candidate_rows = [0, 1, 2]
            r.shuffle(candidate_rows)
            candidate_rows.sort(key=lambda idx: row_totals[idx])
            chosen = candidate_rows[:2]
            if any(row_totals[idx] >= 5 for idx in chosen):
                ok = False
                break
            for row in chosen:
                grid_mask[row][c] = True
                row_totals[row] += 1

        if not ok:
            continue

        r.shuffle(cols_1)
        for c in cols_1:
            candidate_rows = [idx for idx in range(3) if row_totals[idx] < 5]
            if not candidate_rows:
                ok = False
                break
            min_val = min(row_totals[idx] for idx in candidate_rows)
            best = [idx for idx in candidate_rows if row_totals[idx] == min_val]
            row = r.choice(best)
            grid_mask[row][c] = True
            row_totals[row] += 1

        if ok and row_totals == [5, 5, 5]:
            # 3. Popoliamo i numeri ordinati per colonna.
            grid: list[list[int | None]] = [[None] * 9 for _ in range(3)]
            for c in range(9):
                rows_filled = [row for row in range(3) if grid_mask[row][c]]
                nums = sorted(r.sample(list(_column_range(c)), len(rows_filled)))
                for row, num in zip(rows_filled, nums):
                    grid[row][c] = num
            return grid

    raise RuntimeError("Impossibile generare una cartella valida")


def generate_board_cards() -> list[dict[str, Any]]:
    """Restituisce le 6 cartelle classiche del Tabellone Napoletano (1..90).

    Il tabellone 9x10 è diviso in 6 blocchi 3x5:
    - Cartella 1: righe 0-2, colonne 0-4 (1-5, 11-15, 21-25)
    - Cartella 2: righe 0-2, colonne 5-9 (6-10, 16-20, 26-30)
    - Cartella 3: righe 3-5, colonne 0-4 (31-35, 41-45, 51-55)
    - Cartella 4: righe 3-5, colonne 5-9 (36-40, 46-50, 56-60)
    - Cartella 5: righe 6-8, colonne 0-4 (61-65, 71-75, 81-85)
    - Cartella 6: righe 6-8, colonne 5-9 (66-70, 76-80, 86-90)
    """
    cards: list[dict[str, Any]] = []
    idx = 1
    for block_row in range(3):
        for block_col in range(2):
            rows: list[list[int]] = []
            for r_off in range(3):
                base = (block_row * 3 + r_off) * 10 + block_col * 5 + 1
                rows.append(list(range(base, base + 5)))
            cards.append({
                "id": f"board-{idx}",
                "name": f"Cartella Tabellone #{idx}",
                "rows": rows,
            })
            idx += 1
    return cards


@dataclass
class Card:
    card_id: str
    serial: int
    grid: list[list[int | None]]
    marked: list[int] = field(default_factory=list)
    purchased_at: float = field(default_factory=time.time)

    def all_numbers(self) -> list[int]:
        return [n for row in self.grid for n in row if n is not None]

    def row_numbers(self, row_idx: int) -> list[int]:
        return [n for n in self.grid[row_idx] if n is not None]

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "serial": self.serial,
            "grid": self.grid,
            "marked": list(self.marked),
            "purchased_at": self.purchased_at,
        }


@dataclass
class Player:
    player_id: str
    token: str
    name: str
    joined_at: float = field(default_factory=time.time)
    cards: list[Card] = field(default_factory=list)
    preview_grid: list[list[int | None]] | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "player_id": self.player_id,
            "name": self.name,
            "cards_count": len(self.cards),
            "has_card": len(self.cards) > 0,
            "joined_at": self.joined_at,
        }

    def to_private_dict(self) -> dict[str, Any]:
        return {
            **self.to_public_dict(),
            "cards": [c.to_dict() for c in self.cards],
            "preview_grid": self.preview_grid,
            "max_cards": MAX_CARDS_PER_PLAYER,
        }


class TombolaGame:
    """Stato centralizzato e thread-safe della partita di Tombola."""

    def __init__(self, max_cards_per_player: int = MAX_CARDS_PER_PLAYER) -> None:
        self._lock = threading.RLock()
        self.max_cards_per_player = max_cards_per_player

        # Gestione singolo Tabellone
        self._board_token: str | None = None
        self._board_holder_name: str | None = None
        self._board_claimed_at: float = 0.0
        self._board_last_heartbeat: float = 0.0

        # Stato della partita
        self._game_id: int = 1
        self._card_serial: int = 1
        self._remaining: list[int] = list(range(1, 91))
        self._drawn: list[int] = []
        self._last_draw: dict[str, Any] | None = None
        self._status: str = "waiting"  # waiting | playing | finished

        # Configurazione velocità ed estrazione
        self._speed_preset: str = "normale"
        self._animation_ms: int = SPEED_PRESETS["normale"]["animation_ms"]
        self._auto_interval_ms: int = SPEED_PRESETS["normale"]["auto_interval_ms"]
        self._auto_running: bool = False
        self._next_draw_at: float | None = None
        self._next_draw_total_ms: int | None = None
        self._auto_timer: threading.Timer | None = None

        # Configurazione premi
        self._card_price: float = 2.0
        self._board_participates: bool = False
        self._board_cards = generate_board_cards()
        self._prizes: dict[str, dict[str, Any]] = self._init_prizes()

        # Giocatori (indicizzati per token)
        self._players_by_token: dict[str, Player] = {}

        # Subscriber SSE
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()
        self._event_seq: int = 0

    def _init_prizes(self) -> dict[str, dict[str, Any]]:
        prizes: dict[str, dict[str, Any]] = {}
        for key in PRIZE_ORDER:
            meta = PRIZE_META[key]
            prizes[key] = {
                "key": key,
                "label": meta["label"],
                "description": meta["description"],
                "weight": meta["weight"],
                "won": False,
                "won_at_number": None,
                "won_at_time": None,
                "winners": [],  # lista di {owner_name, owner_type, card_id, card_serial, numbers}
            }
        return prizes

    # ------------------------------------------------------------------
    # Eventi SSE
    # ------------------------------------------------------------------
    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=100)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def _broadcast(self, event_type: str, payload: dict[str, Any]) -> None:
        self._event_seq += 1
        message = {
            "seq": self._event_seq,
            "type": event_type,
            "ts": time.time(),
            "data": payload,
        }
        dead: list[queue.Queue[dict[str, Any]]] = []
        for q in self._subscribers:
            try:
                q.put_nowait(message)
            except queue.Full:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)

    # ------------------------------------------------------------------
    # Lock singolo Tabellone
    # ------------------------------------------------------------------
    def _expire_stale_board_locked(self) -> bool:
        if self._board_token is None:
            return False
        if (time.time() - self._board_last_heartbeat) > BOARD_HEARTBEAT_TIMEOUT_SEC:
            self._board_token = None
            self._board_holder_name = None
            self._board_claimed_at = 0.0
            self._board_last_heartbeat = 0.0
            self._auto_running = False
            self._cancel_auto_timer_locked()
            return True
        return False

    def is_board_active(self) -> bool:
        with self._lock:
            if self._expire_stale_board_locked():
                self._broadcast("board_status", self._board_status_dict())
            return self._board_token is not None

    def _board_status_dict(self) -> dict[str, Any]:
        return {
            "active": self._board_token is not None,
            "holder_name": self._board_holder_name,
            "claimed_at": self._board_claimed_at or None,
        }

    def claim_board(self, holder_name: str = "Banditore", existing_token: str | None = None) -> dict[str, Any]:
        clean_name = (holder_name or "Banditore").strip()[:30] or "Banditore"
        with self._lock:
            self._expire_stale_board_locked()
            now = time.time()

            # Riconnessione dello stesso Tabellone (es. refresh della pagina)
            if self._board_token is not None and existing_token and existing_token == self._board_token:
                self._board_last_heartbeat = now
                if holder_name and holder_name.strip():
                    self._board_holder_name = clean_name
                self._broadcast("board_status", self._board_status_dict())
                return {
                    "ok": True,
                    "board_token": self._board_token,
                    "holder_name": self._board_holder_name,
                    "reconnected": True,
                    "state": self.get_public_state(),
                }

            # Già attivo da un altro utente: blocchiamo!
            if self._board_token is not None:
                return {
                    "ok": False,
                    "error": (
                        f"Esiste già un tabellone attivo (gestito da \"{self._board_holder_name}\"). "
                        "È consentito al massimo un solo tabellone alla volta."
                    ),
                    "code": "BOARD_ALREADY_ACTIVE",
                    "board": self._board_status_dict(),
                }

            self._board_token = secrets.token_urlsafe(24)
            self._board_holder_name = clean_name
            self._board_claimed_at = now
            self._board_last_heartbeat = now
            self._broadcast("board_status", self._board_status_dict())
            return {
                "ok": True,
                "board_token": self._board_token,
                "holder_name": self._board_holder_name,
                "reconnected": False,
                "state": self.get_public_state(),
            }

    def heartbeat_board(self, board_token: str) -> dict[str, Any]:
        with self._lock:
            self._expire_stale_board_locked()
            if not board_token or board_token != self._board_token:
                return {"ok": False, "code": "BOARD_UNAUTHORIZED", "error": "Sessione tabellone non valida o scaduta."}
            self._board_last_heartbeat = time.time()
            return {"ok": True}

    def release_board(self, board_token: str) -> dict[str, Any]:
        with self._lock:
            self._expire_stale_board_locked()
            if not board_token or board_token != self._board_token:
                return {"ok": False, "code": "BOARD_UNAUTHORIZED", "error": "Solo il tabellone attivo può rilasciare il controllo."}
            self._board_token = None
            self._board_holder_name = None
            self._board_claimed_at = 0.0
            self._board_last_heartbeat = 0.0
            self._auto_running = False
            self._cancel_auto_timer_locked()
            self._broadcast("board_status", self._board_status_dict())
            self._broadcast("settings_updated", self._settings_dict())
            return {"ok": True}

    def shutdown(self) -> None:
        with self._lock:
            self._auto_running = False
            self._cancel_auto_timer_locked()

    # ------------------------------------------------------------------
    # Timer sincronizzato lato server per Auto-Estrazione
    # ------------------------------------------------------------------
    def _effective_auto_interval_ms_locked(self) -> int:
        return max(self._auto_interval_ms, self._animation_ms + 500)

    def _cancel_auto_timer_locked(self) -> None:
        if self._auto_timer is not None:
            self._auto_timer.cancel()
            self._auto_timer = None
        self._next_draw_at = None
        self._next_draw_total_ms = None

    def _schedule_auto_draw_locked(self, delay_ms: int) -> None:
        self._cancel_auto_timer_locked()
        if (
            not self._auto_running
            or self._board_token is None
            or self._status == "finished"
            or not self._remaining
        ):
            self._auto_running = False
            return

        clamped_ms = max(250, int(delay_ms))
        self._next_draw_total_ms = clamped_ms
        self._next_draw_at = time.time() + (clamped_ms / 1000.0)
        expected_token = self._board_token
        expected_game_id = self._game_id

        timer = threading.Timer(
            clamped_ms / 1000.0,
            self._on_auto_timer_fire,
            args=(expected_token, expected_game_id),
        )
        timer.daemon = True
        self._auto_timer = timer
        timer.start()

    def _on_auto_timer_fire(self, expected_token: str, expected_game_id: int) -> None:
        with self._lock:
            if self._expire_stale_board_locked():
                self._broadcast("board_status", self._board_status_dict())
                self._broadcast("settings_updated", self._settings_dict())
                return
            if (
                not self._auto_running
                or self._board_token != expected_token
                or self._game_id != expected_game_id
            ):
                return
            self._auto_timer = None
            self._next_draw_at = None
            self._next_draw_total_ms = None
            self._perform_draw_locked()

    def _require_board_locked(self, board_token: str) -> tuple[bool, dict[str, Any] | None]:
        self._expire_stale_board_locked()
        if not board_token or board_token != self._board_token:
            return False, {
                "ok": False,
                "code": "BOARD_UNAUTHORIZED",
                "error": "Accesso negato: questa azione è riservata al tabellone attivo.",
            }
        self._board_last_heartbeat = time.time()
        return True, None

    # ------------------------------------------------------------------
    # Giocatori e Cartelle
    # ------------------------------------------------------------------
    def join_player(self, name: str, existing_token: str | None = None) -> dict[str, Any]:
        clean_name = (name or "").strip()[:28]
        with self._lock:
            if existing_token and existing_token in self._players_by_token:
                player = self._players_by_token[existing_token]
                if clean_name:
                    player.name = clean_name
                if not player.cards and player.preview_grid is None:
                    player.preview_grid = generate_tombola_card()
                self._broadcast("players_updated", self._players_summary_dict())
                return {
                    "ok": True,
                    "player_token": player.token,
                    "player": player.to_private_dict(),
                    "state": self.get_public_state(),
                }

            if not clean_name:
                return {"ok": False, "code": "INVALID_NAME", "error": "Inserisci un nome giocatore valido."}

            token = secrets.token_urlsafe(24)
            player_id = f"p-{secrets.token_hex(4)}"
            player = Player(
                player_id=player_id,
                token=token,
                name=clean_name,
                preview_grid=generate_tombola_card(),
            )
            self._players_by_token[token] = player
            self._broadcast("players_updated", self._players_summary_dict())
            return {
                "ok": True,
                "player_token": token,
                "player": player.to_private_dict(),
                "state": self.get_public_state(),
            }

    def get_player(self, player_token: str) -> dict[str, Any]:
        with self._lock:
            player = self._players_by_token.get(player_token)
            if not player:
                return {"ok": False, "code": "PLAYER_NOT_FOUND", "error": "Sessione giocatore non trovata."}
            return {
                "ok": True,
                "player": player.to_private_dict(),
                "state": self.get_public_state(),
            }

    def reroll_preview_card(self, player_token: str) -> dict[str, Any]:
        with self._lock:
            player = self._players_by_token.get(player_token)
            if not player:
                return {"ok": False, "code": "PLAYER_NOT_FOUND", "error": "Sessione giocatore non trovata."}
            if len(player.cards) >= self.max_cards_per_player:
                return {
                    "ok": False,
                    "code": "MAX_CARDS_REACHED",
                    "error": f"Hai già acquistato il massimo consentito ({self.max_cards_per_player} cartella).",
                }
            player.preview_grid = generate_tombola_card()
            return {"ok": True, "player": player.to_private_dict()}

    def buy_card(self, player_token: str) -> dict[str, Any]:
        with self._lock:
            player = self._players_by_token.get(player_token)
            if not player:
                return {"ok": False, "code": "PLAYER_NOT_FOUND", "error": "Sessione giocatore non trovata."}
            if len(player.cards) >= self.max_cards_per_player:
                return {
                    "ok": False,
                    "code": "MAX_CARDS_REACHED",
                    "error": (
                        f"Puoi acquistare al massimo {self.max_cards_per_player} cartella per partita."
                    ),
                }

            grid = player.preview_grid or generate_tombola_card()
            card = Card(
                card_id=f"c-{secrets.token_hex(4)}",
                serial=self._card_serial,
                grid=grid,
            )
            self._card_serial += 1
            player.cards.append(card)
            player.preview_grid = None

            self._broadcast("players_updated", self._players_summary_dict())
            self._broadcast("prizes_updated", self._prizes_payload())
            return {
                "ok": True,
                "card": card.to_dict(),
                "player": player.to_private_dict(),
                "state": self.get_public_state(),
            }

    def toggle_mark(self, player_token: str, card_id: str, number: int) -> dict[str, Any]:
        with self._lock:
            player = self._players_by_token.get(player_token)
            if not player:
                return {"ok": False, "code": "PLAYER_NOT_FOUND", "error": "Sessione giocatore non trovata."}
            card = next((c for c in player.cards if c.card_id == card_id), None)
            if not card:
                return {"ok": False, "code": "CARD_NOT_FOUND", "error": "Cartella non trovata."}
            if number not in card.all_numbers():
                return {"ok": False, "code": "NUMBER_NOT_IN_CARD", "error": "Numero non presente in questa cartella."}
            if number not in self._drawn:
                return {"ok": False, "code": "NUMBER_NOT_DRAWN", "error": "Questo numero non è ancora stato estratto."}

            if number in card.marked:
                card.marked.remove(number)
            else:
                card.marked.append(number)
            return {"ok": True, "card": card.to_dict()}

    def leave_player(self, player_token: str) -> dict[str, Any]:
        with self._lock:
            if player_token in self._players_by_token:
                del self._players_by_token[player_token]
                self._broadcast("players_updated", self._players_summary_dict())
                self._broadcast("prizes_updated", self._prizes_payload())
            return {"ok": True}

    # ------------------------------------------------------------------
    # Controlli del Tabellone: Velocità, Configurazione, Estrazione, Reset
    # ------------------------------------------------------------------
    def update_settings(
        self,
        board_token: str,
        speed_preset: str | None = None,
        animation_ms: int | None = None,
        auto_interval_ms: int | None = None,
        auto_running: bool | None = None,
        card_price: float | None = None,
        board_participates: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            ok, err = self._require_board_locked(board_token)
            if not ok:
                return err  # type: ignore[return-value]

            was_auto = self._auto_running
            timing_changed = (
                speed_preset is not None
                or animation_ms is not None
                or auto_interval_ms is not None
            )

            if speed_preset is not None:
                if speed_preset not in SPEED_PRESETS:
                    return {"ok": False, "error": "Velocità non valida."}
                self._speed_preset = speed_preset
                self._animation_ms = SPEED_PRESETS[speed_preset]["animation_ms"]
                self._auto_interval_ms = SPEED_PRESETS[speed_preset]["auto_interval_ms"]

            if animation_ms is not None:
                self._animation_ms = max(150, min(5000, int(animation_ms)))
                self._speed_preset = "personalizzata"

            if auto_interval_ms is not None:
                self._auto_interval_ms = max(800, min(15000, int(auto_interval_ms)))

            if auto_running is not None:
                self._auto_running = bool(auto_running) and len(self._remaining) > 0 and self._status != "finished"

            if card_price is not None:
                try:
                    val = round(float(card_price), 2)
                except (TypeError, ValueError):
                    return {"ok": False, "error": "Prezzo cartella non valido."}
                self._card_price = max(0.0, min(1000.0, val))

            if board_participates is not None:
                self._board_participates = bool(board_participates)

            if self._auto_running:
                if not was_auto:
                    first_delay = min(self._effective_auto_interval_ms_locked(), 2000)
                    self._schedule_auto_draw_locked(first_delay)
                elif timing_changed:
                    self._schedule_auto_draw_locked(self._effective_auto_interval_ms_locked())
            else:
                self._cancel_auto_timer_locked()

            settings_payload = self._settings_dict()
            self._broadcast("settings_updated", settings_payload)
            self._broadcast("prizes_updated", self._prizes_payload())
            return {"ok": True, "settings": settings_payload, "prizes": self._prizes_payload()}

    def draw_number(self, board_token: str) -> dict[str, Any]:
        with self._lock:
            ok, err = self._require_board_locked(board_token)
            if not ok:
                return err  # type: ignore[return-value]
            return self._perform_draw_locked()

    def _perform_draw_locked(self) -> dict[str, Any]:
        if self._status == "finished" or not self._remaining:
            self._auto_running = False
            self._cancel_auto_timer_locked()
            return {
                "ok": False,
                "code": "GAME_FINISHED",
                "error": "La partita è terminata! Avvia una nuova partita per continuare.",
            }

        idx = random.randrange(len(self._remaining))
        number = self._remaining.pop(idx)
        self._drawn.append(number)
        self._status = "playing"

        drawn_set = set(self._drawn)
        new_prizes = self._evaluate_prizes_locked(number, drawn_set)

        if self._prizes["tombola"]["won"] or not self._remaining:
            self._status = "finished"
            self._auto_running = False
            self._cancel_auto_timer_locked()
        elif self._auto_running:
            self._schedule_auto_draw_locked(self._effective_auto_interval_ms_locked())
        else:
            self._cancel_auto_timer_locked()

        draw_event = {
            "game_id": self._game_id,
            "number": number,
            "smorfia": SMORFIA[number],
            "draw_index": len(self._drawn),
            "remaining_count": len(self._remaining),
            "animation_ms": self._animation_ms,
            "speed_preset": self._speed_preset,
            "new_prizes": new_prizes,
            "status": self._status,
            "auto_running": self._auto_running,
            "settings": self._settings_dict(),
            "drawn": list(self._drawn),
            "prizes": self._prizes_payload(),
            "ts": time.time(),
        }
        self._last_draw = draw_event
        self._broadcast("number_drawn", draw_event)
        return {"ok": True, "draw": draw_event}

    def _evaluate_prizes_locked(self, latest_number: int, drawn_set: set[int]) -> list[dict[str, Any]]:
        """Verifica i premi non ancora assegnati in ordine classico (Ambo -> Tombola)."""
        newly_won: list[dict[str, Any]] = []

        # Raccogliamo tutte le cartelle partecipanti: giocatori + (opzionale) tabellone
        participants: list[tuple[str, str, str, int | None, list[list[int]]]] = []
        for player in self._players_by_token.values():
            for card in player.cards:
                rows = [card.row_numbers(r) for r in range(3)]
                participants.append(("player", player.name, card.card_id, card.serial, rows))

        if self._board_participates:
            for b_card in self._board_cards:
                participants.append(("board", b_card["name"], b_card["id"], None, b_card["rows"]))

        if not participants:
            return newly_won

        # Controlliamo in sequenza i premi non ancora vinti
        row_target_by_prize = {
            "ambo": 2,
            "terno": 3,
            "quaterna": 4,
            "cinquina": 5,
        }

        for prize_key in PRIZE_ORDER:
            prize = self._prizes[prize_key]
            if prize["won"]:
                continue

            winners: list[dict[str, Any]] = []
            if prize_key == "tombola":
                for owner_type, owner_name, card_id, serial, rows in participants:
                    all_nums = [n for row in rows for n in row]
                    if all(n in drawn_set for n in all_nums):
                        winners.append({
                            "owner_type": owner_type,
                            "owner_name": owner_name,
                            "card_id": card_id,
                            "card_serial": serial,
                            "numbers": sorted(all_nums),
                        })
            else:
                target = row_target_by_prize[prize_key]
                for owner_type, owner_name, card_id, serial, rows in participants:
                    matched_rows = []
                    for row in rows:
                        hits = [n for n in row if n in drawn_set]
                        if len(hits) >= target:
                            matched_rows.append(hits)
                    if matched_rows:
                        # Prendiamo la prima riga vincente per il riepilogo
                        winners.append({
                            "owner_type": owner_type,
                            "owner_name": owner_name,
                            "card_id": card_id,
                            "card_serial": serial,
                            "numbers": sorted(matched_rows[0]),
                        })

            if winners:
                prize["won"] = True
                prize["won_at_number"] = latest_number
                prize["won_at_time"] = time.time()
                prize["winners"] = winners
                newly_won.append({
                    "key": prize_key,
                    "label": prize["label"],
                    "won_at_number": latest_number,
                    "amount": self._prize_amount_locked(prize_key),
                    "winners": winners,
                })
            else:
                # Se il premio corrente della sequenza non è stato ancora vinto,
                # non possiamo saltare ai successivi (tranne Tombola se nessuno ha fatto cinquina,
                # impossibile perché Tombola implica 5 su ogni riga).
                break

        return newly_won

    def reset_game(self, board_token: str, clear_cards: bool = True) -> dict[str, Any]:
        with self._lock:
            ok, err = self._require_board_locked(board_token)
            if not ok:
                return err  # type: ignore[return-value]

            self._game_id += 1
            self._remaining = list(range(1, 91))
            self._drawn = []
            self._last_draw = None
            self._status = "waiting"
            self._auto_running = False
            self._cancel_auto_timer_locked()
            self._prizes = self._init_prizes()

            for player in self._players_by_token.values():
                if clear_cards:
                    player.cards = []
                    player.preview_grid = generate_tombola_card()
                else:
                    for card in player.cards:
                        card.marked = []

            state = self.get_public_state()
            self._broadcast("game_reset", {"clear_cards": clear_cards, "state": state})
            return {"ok": True, "state": state}

    # ------------------------------------------------------------------
    # Serializzazione dello stato pubblico
    # ------------------------------------------------------------------
    def _total_cards_count_locked(self) -> int:
        player_cards = sum(len(p.cards) for p in self._players_by_token.values())
        board_cards = 6 if self._board_participates else 0
        return player_cards + board_cards

    def _prize_pool_locked(self) -> float:
        return round(self._total_cards_count_locked() * self._card_price, 2)

    def _prize_amount_locked(self, prize_key: str) -> float:
        pool = self._prize_pool_locked()
        return round(pool * PRIZE_META[prize_key]["weight"], 2)

    def _prizes_payload(self) -> dict[str, Any]:
        pool = self._prize_pool_locked()
        items = []
        next_prize = None
        for key in PRIZE_ORDER:
            p = self._prizes[key]
            if not p["won"] and next_prize is None:
                next_prize = key
            items.append({
                "key": p["key"],
                "label": p["label"],
                "description": p["description"],
                "weight": p["weight"],
                "amount": round(pool * p["weight"], 2),
                "won": p["won"],
                "won_at_number": p["won_at_number"],
                "won_at_time": p["won_at_time"],
                "winners": p["winners"],
                "is_next": (key == next_prize),
            })
        return {
            "card_price": self._card_price,
            "total_cards": self._total_cards_count_locked(),
            "pool": pool,
            "next_prize": next_prize,
            "items": items,
        }

    def _players_summary_dict(self) -> dict[str, Any]:
        players_list = [p.to_public_dict() for p in self._players_by_token.values()]
        players_list.sort(key=lambda x: x["joined_at"])
        return {
            "count": len(players_list),
            "cards_sold": sum(p["cards_count"] for p in players_list),
            "max_cards_per_player": self.max_cards_per_player,
            "players": players_list,
        }

    def _settings_dict(self) -> dict[str, Any]:
        now = time.time()
        next_in_ms = (
            max(0, int(round((self._next_draw_at - now) * 1000)))
            if self._next_draw_at is not None
            else None
        )
        return {
            "speed_preset": self._speed_preset,
            "animation_ms": self._animation_ms,
            "auto_interval_ms": self._auto_interval_ms,
            "effective_interval_ms": self._effective_auto_interval_ms_locked(),
            "auto_running": self._auto_running,
            "next_draw_at": self._next_draw_at,
            "next_draw_in_ms": next_in_ms,
            "next_draw_total_ms": self._next_draw_total_ms,
            "server_time": now,
            "card_price": self._card_price,
            "board_participates": self._board_participates,
            "speed_presets": SPEED_PRESETS,
        }

    def get_public_state(self) -> dict[str, Any]:
        with self._lock:
            self._expire_stale_board_locked()
            return {
                "game_id": self._game_id,
                "status": self._status,
                "board": self._board_status_dict(),
                "drawn": list(self._drawn),
                "remaining_count": len(self._remaining),
                "last_draw": self._last_draw,
                "settings": self._settings_dict(),
                "prizes": self._prizes_payload(),
                "players": self._players_summary_dict(),
            }

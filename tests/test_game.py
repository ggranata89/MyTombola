"""Test automatici per il motore di gioco Tombola e le API HTTP/SSE."""

from __future__ import annotations

import json
import random
import threading
import time
import unittest
from urllib import error, request

import game as game_module
from game import PRIZE_ORDER, TombolaGame, generate_board_cards, generate_tombola_card
from server import create_server
from smorfia import SMORFIA


class TestCardGenerator(unittest.TestCase):
    def test_smorfia_complete_1_to_90(self) -> None:
        self.assertEqual(set(SMORFIA.keys()), set(range(1, 91)))
        for n, text in SMORFIA.items():
            self.assertTrue(isinstance(text, str) and len(text.strip()) > 0, f"Smorfia vuota per {n}")

    def test_500_generated_cards_satisfy_italian_tombola_invariants(self) -> None:
        rng = random.Random(20261225)
        for _ in range(500):
            grid = generate_tombola_card(rng)
            self.assertEqual(len(grid), 3)
            self.assertTrue(all(len(row) == 9 for row in grid))

            all_nums: list[int] = []
            for row in grid:
                row_nums = [n for n in row if n is not None]
                self.assertEqual(len(row_nums), 5)
                all_nums.extend(row_nums)

            self.assertEqual(len(all_nums), 15)
            self.assertEqual(len(set(all_nums)), 15)

            for col in range(9):
                col_nums = [grid[r][col] for r in range(3) if grid[r][col] is not None]
                self.assertGreaterEqual(len(col_nums), 1)
                self.assertLessEqual(len(col_nums), 3)
                self.assertEqual(col_nums, sorted(col_nums))
                low = 1 if col == 0 else col * 10
                high = 90 if col == 8 else col * 10 + 9
                for num in col_nums:
                    self.assertGreaterEqual(num, low)
                    self.assertLessEqual(num, high)

    def test_board_cards_cover_1_to_90_exactly(self) -> None:
        cards = generate_board_cards()
        self.assertEqual(len(cards), 6)
        nums = [n for c in cards for row in c["rows"] for n in row]
        self.assertEqual(len(nums), 90)
        self.assertEqual(set(nums), set(range(1, 91)))


class TestTombolaGameRules(unittest.TestCase):
    def test_single_board_lock_and_release(self) -> None:
        g = TombolaGame()
        r1 = g.claim_board("Nonno Mario")
        self.assertTrue(r1["ok"])
        token1 = r1["board_token"]

        # Un secondo tabellone viene bloccato
        r2 = g.claim_board("Intruso")
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["code"], "BOARD_ALREADY_ACTIVE")

        # Lo stesso token può riconnettersi (refresh)
        r1_again = g.claim_board("Nonno Mario", existing_token=token1)
        self.assertTrue(r1_again["ok"])
        self.assertTrue(r1_again["reconnected"])

        # Token errato non può estrarre né rilasciare
        self.assertFalse(g.draw_number("fake-token")["ok"])
        self.assertFalse(g.release_board("fake-token")["ok"])

        # Rilascio legittimo sblocca per un nuovo banditore
        self.assertTrue(g.release_board(token1)["ok"])
        r3 = g.claim_board("Zia Lucia")
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["holder_name"], "Zia Lucia")

    def test_stale_board_expires_after_heartbeat_timeout(self) -> None:
        g = TombolaGame()
        r1 = g.claim_board("Banditore 1")
        self.assertTrue(r1["ok"])

        # Simuliamo un tabellone chiuso in modo anomalo oltre il timeout
        g._board_last_heartbeat = time.time() - (game_module.BOARD_HEARTBEAT_TIMEOUT_SEC + 5.0)
        self.assertFalse(g.is_board_active())

        r2 = g.claim_board("Banditore 2")
        self.assertTrue(r2["ok"])

    def test_player_max_one_card_and_marking(self) -> None:
        g = TombolaGame()
        board_token = g.claim_board("Banditore")["board_token"]

        j = g.join_player("Giulia")
        self.assertTrue(j["ok"])
        p_token = j["player_token"]
        self.assertEqual(len(j["player"]["cards"]), 0)
        self.assertIsNotNone(j["player"]["preview_grid"])

        # Cambio anteprima consentito prima dell'acquisto
        reroll = g.reroll_preview_card(p_token)
        self.assertTrue(reroll["ok"])

        # Acquisto prima cartella consentito
        buy1 = g.buy_card(p_token)
        self.assertTrue(buy1["ok"])
        card = buy1["card"]
        self.assertEqual(len(buy1["player"]["cards"]), 1)

        # Acquisto seconda cartella BLOCCATO (limite 1)
        buy2 = g.buy_card(p_token)
        self.assertFalse(buy2["ok"])
        self.assertEqual(buy2["code"], "MAX_CARDS_REACHED")

        # Segnare un numero NON estratto fallisce
        first_num = next(n for row in card["grid"] for n in row if n is not None)
        mark_fail = g.toggle_mark(p_token, card["card_id"], first_num)
        self.assertFalse(mark_fail["ok"])
        self.assertEqual(mark_fail["code"], "NUMBER_NOT_DRAWN")

        # Estraiamo finché esce first_num, poi segnarlo riesce
        while first_num not in g.get_public_state()["drawn"]:
            res = g.draw_number(board_token)
            if not res["ok"]:
                break
        mark_ok = g.toggle_mark(p_token, card["card_id"], first_num)
        self.assertTrue(mark_ok["ok"])
        self.assertIn(first_num, mark_ok["card"]["marked"])

    def test_full_game_awards_all_prizes_and_stops_at_tombola(self) -> None:
        g = TombolaGame()
        b_token = g.claim_board("Banditore")["board_token"]

        for name in ("Anna", "Luca", "Marco"):
            pt = g.join_player(name)["player_token"]
            self.assertTrue(g.buy_card(pt)["ok"])

        won_sequence: list[str] = []
        drawn_numbers: list[int] = []

        for _ in range(90):
            res = g.draw_number(b_token)
            if not res["ok"]:
                break
            draw = res["draw"]
            drawn_numbers.append(draw["number"])
            for p in draw["new_prizes"]:
                won_sequence.append(p["key"])
            if draw["status"] == "finished":
                break

        # Nessun duplicato
        self.assertEqual(len(drawn_numbers), len(set(drawn_numbers)))
        # Tutti e 5 i premi vinti nell'ordine corretto
        self.assertEqual(won_sequence, list(PRIZE_ORDER))

        # Un'ulteriore estrazione dopo la Tombola è bloccata
        after = g.draw_number(b_token)
        self.assertFalse(after["ok"])
        self.assertEqual(after["code"], "GAME_FINISHED")

        # Reset partita
        reset = g.reset_game(b_token, clear_cards=True)
        self.assertTrue(reset["ok"])
        self.assertEqual(reset["state"]["remaining_count"], 90)
        self.assertEqual(reset["state"]["drawn"], [])
        self.assertEqual(reset["state"]["players"]["cards_sold"], 0)

    def test_speed_settings(self) -> None:
        g = TombolaGame()
        b_token = g.claim_board("Banditore")["board_token"]

        res = g.update_settings(b_token, speed_preset="veloce")
        self.assertTrue(res["ok"])
        self.assertEqual(res["settings"]["speed_preset"], "veloce")
        self.assertEqual(res["settings"]["animation_ms"], 650)

        res2 = g.update_settings(b_token, animation_ms=2000, auto_interval_ms=5000, card_price=3.5)
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["settings"]["animation_ms"], 2000)
        self.assertEqual(res2["settings"]["auto_interval_ms"], 5000)
        self.assertEqual(res2["settings"]["card_price"], 3.5)

    def test_server_auto_draw_timer_and_next_draw_countdown(self) -> None:
        g = TombolaGame()
        try:
            b_token = g.claim_board("Banditore")["board_token"]
            # Impostiamo velocità istantanea (animation_ms=220, auto_interval_ms=1100)
            g.update_settings(b_token, speed_preset="istantanea")
            # Avviamo auto-estrazione: il server pianifica subito next_draw_at
            res = g.update_settings(b_token, auto_running=True)
            self.assertTrue(res["ok"])
            self.assertTrue(res["settings"]["auto_running"])
            self.assertIsNotNone(res["settings"]["next_draw_at"])
            self.assertIsNotNone(res["settings"]["next_draw_in_ms"])
            self.assertGreater(res["settings"]["next_draw_in_ms"], 0)

            # Attendiamo l'estrazione automatica lato server
            deadline = time.time() + 2.5
            while len(g.get_public_state()["drawn"]) < 1 and time.time() < deadline:
                time.sleep(0.05)

            state = g.get_public_state()
            self.assertGreaterEqual(len(state["drawn"]), 1)
            self.assertIsNotNone(state["settings"]["next_draw_at"])

            # Fermando auto_running il timer viene azzerato
            stop_res = g.update_settings(b_token, auto_running=False)
            self.assertTrue(stop_res["ok"])
            self.assertFalse(stop_res["settings"]["auto_running"])
            self.assertIsNone(stop_res["settings"]["next_draw_at"])
            self.assertIsNone(stop_res["settings"]["next_draw_in_ms"])
        finally:
            g.shutdown()


class TestHTTPServerAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.srv = create_server("127.0.0.1", 0)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=2)

    def _post(self, path: str, payload: dict) -> tuple[int, dict]:
        data = json.dumps(payload).encode("utf-8")
        req = request.Request(
            f"{self.base}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def _get(self, path: str) -> tuple[int, bytes, str]:
        with request.urlopen(f"{self.base}{path}", timeout=5) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "")

    def test_static_files_and_full_api_flow(self) -> None:
        # Healthcheck per Render (GET e HEAD)
        st_h, body_h, _ = self._get("/healthz")
        self.assertEqual(st_h, 200)
        self.assertEqual(json.loads(body_h.decode("utf-8"))["status"], "healthy")

        head_req = request.Request(f"{self.base}/healthz", method="HEAD")
        with request.urlopen(head_req, timeout=5) as head_resp:
            self.assertEqual(head_resp.status, 200)

        # Homepage HTML servita correttamente
        status, html, ctype = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        self.assertIn(b"Tombola Napoletana", html)

        # Claim Tabellone -> OK; secondo claim -> 409 Conflict
        st1, d1 = self._post("/api/board/claim", {"name": "Host"})
        self.assertEqual(st1, 200)
        self.assertTrue(d1["ok"])
        board_token = d1["board_token"]

        st2, d2 = self._post("/api/board/claim", {"name": "Secondo"})
        self.assertEqual(st2, 409)
        self.assertEqual(d2["code"], "BOARD_ALREADY_ACTIVE")

        # Giocatore entra e compra 1 cartella; la 2a viene rifiutata con 400
        st_j, dj = self._post("/api/player/join", {"name": "Elena"})
        self.assertEqual(st_j, 200)
        p_token = dj["player_token"]

        st_b1, db1 = self._post("/api/player/buy-card", {"player_token": p_token})
        self.assertEqual(st_b1, 200)
        self.assertEqual(len(db1["player"]["cards"]), 1)

        st_b2, db2 = self._post("/api/player/buy-card", {"player_token": p_token})
        self.assertEqual(st_b2, 400)
        self.assertEqual(db2["code"], "MAX_CARDS_REACHED")

        # Cambio velocità ed estrazione numero
        st_s, ds = self._post("/api/board/settings", {"board_token": board_token, "speed_preset": "istantanea"})
        self.assertEqual(st_s, 200)
        self.assertEqual(ds["settings"]["animation_ms"], 220)

        st_d, dd = self._post("/api/board/draw", {"board_token": board_token})
        self.assertEqual(st_d, 200)
        self.assertIn(dd["draw"]["number"], range(1, 91))
        self.assertTrue(dd["draw"]["smorfia"])

        # Verifica stream SSE invia subito evento init
        req = request.Request(f"{self.base}/api/events")
        with request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
            line1 = resp.readline().decode("utf-8")
            line2 = resp.readline().decode("utf-8")
            self.assertEqual(line1.strip(), "event: init")
            self.assertTrue(line2.startswith("data: "))
            init_obj = json.loads(line2[len("data: "):])
            self.assertEqual(len(init_obj["data"]["drawn"]), 1)


if __name__ == "__main__":
    unittest.main()

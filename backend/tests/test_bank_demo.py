import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient


class BankDemoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = cls.enterClassContext(TemporaryDirectory())
        cls.enterClassContext(patch.dict(os.environ, {
            "DATA_DIR": directory,
            "BANK_ENABLE_DEMO_FAILURE": "1",
        }))
        from app.main import app

        cls.client = cls.enterClassContext(TestClient(app))

    def setUp(self):
        self.session = str(uuid4())
        self.other_session = str(uuid4())

    def chat(self, prompt, *, session=None, failure=False):
        response = self.client.get("/api/chat/stream", params={
            "prompt": prompt, "sessionId": session or self.session, "demoFailure": failure,
        })
        self.assertEqual(response.status_code, 200, response.text)
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        self.assertEqual(events[-1], {"end": True})
        return events[0]

    def decide(self, preview_id, accept=True, *, session=None, failure=False):
        return self.client.post(f"/api/chat/payment/{preview_id}/decision", params={"demoFailure": failure},
                                json={"sessionId": session or self.session, "accept": accept})

    def test_history_and_directory(self):
        path = "/api/v1/clients/2000000020"
        headers = {"X-Request-ID": str(uuid4())}
        profile = self.client.get(path, headers=headers).raise_for_status().json()
        self.assertEqual(len(profile["accounts"]), 2)
        self.assertEqual(self.client.get(path).status_code, 400)
        self.assertEqual(self.client.get("/api/v1/clients/2000000021", headers=headers).status_code, 404)
        directory = self.client.get(path + "/counterparties", headers=headers, params={"name": "аЛьФ"})
        self.assertEqual([item["counterparty_id"] for item in directory.raise_for_status().json()], ["CP-001"])

        with patch("app.main.choose_bank_tool", return_value="search_history") as selector:
            answer = self.chat("Когда я в последний раз рассчитывался с ООО Альфа?")
        selector.assert_awaited_once()
        self.assertIn("20095193", answer["text"])
        self.assertIn("840,50 BYN", answer["text"])

    def test_payment_choice_approval_and_retry(self):
        from app.payment_store import recorded_events

        selection = self.chat("Повтори платёж №20095193")
        self.assertNotIn("paymentPreview", selection)
        self.assertIn("Счёт 2", selection["text"])
        first = self.chat("Счёт 1")["paymentPreview"]
        self.assertEqual(recorded_events(first), ["payment.previewed"])
        self.assertEqual(self.decide(first, session=self.other_session).status_code, 409)
        edited = self.chat("Измени сумму на 850 BYN")["paymentPreview"]
        self.assertEqual(self.decide(first).status_code, 409)
        self.assertEqual(self.decide(edited, False).json()["outcome"], "declined")
        self.assertEqual(recorded_events(edited), ["payment.previewed", "payment.declined"])
        self.assertEqual(self.decide(edited).status_code, 409)

        preview = self.chat("Повтори платёж №20095193 со счёта 2")["paymentPreview"]
        self.assertEqual(self.decide(preview, failure=True).status_code, 502)
        self.assertIn("HTTP 500", self.chat("Почему?")["text"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: self.decide(preview).raise_for_status().json(), range(2)))
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertEqual(outcomes[0]["statusId"], 17020)
        self.assertEqual(recorded_events(preview), [
            "payment.previewed", "payment.approved", "bank.documents.created",
            "bank.documents.filled", "bank.documents.sign_failed", "bank.documents.accepted",
        ])
        self.assertIn("записал ваше подтверждение", self.chat("Почему?")["text"])

    def test_forecast_and_four_error_cases(self):
        prediction = self.chat("Хватит ли на повтор последнего платежа ООО Альфа до конца месяца?")
        self.assertIn("18 989,50 BYN", prediction["text"])
        self.assertIn("Допущение", self.chat("Почему?")["text"])
        deficit = self.chat("Хватит ли на списание 21 000 BYN и поступление 100 BYN?")
        self.assertIn("не хватает 1 070,00 BYN", deficit["text"])
        self.assertIn("укажите будущий расход", self.chat("Хватит ли денег до конца месяца?")["text"])
        self.assertIn("не найдены", self.chat("Найди платёж за декабрь 2026")["text"])
        self.assertIn("недоступна", self.chat("Найди платёж ООО Альфа", failure=True)["text"])
        self.assertIn("HTTP 500", self.chat("Почему?")["text"])
        self.assertIn("сумму и получателя", self.chat("Переведи денег")["text"])
        self.assertIn("положительную сумму", self.chat("−125 BYN")["text"])
        self.assertIn("получателя", self.chat("125 BYN")["text"])
        self.assertIn("125,00 BYN", self.chat("ООО Бета")["text"])
        self.assertIn("пока нет", self.chat("Почему?", session=self.other_session)["text"])

    def test_unknown_counterparty_preserves_the_search(self):
        answer = self.chat("Найди последний платёж Ромашке с 01.11.2026 по 12.11.2026")
        self.assertIn("Уточните контрагента", answer["text"])
        self.assertNotIn("Получатель:", answer["text"])
        self.assertIn("Уточните контрагента", self.chat("Ромашка")["text"])
        self.assertIn("20095193", self.chat("ООО Альфа")["text"])

    def test_confirmation_is_explicit_and_explanation_tracks_invalid_input(self):
        from app.payment_store import recorded_events

        self.chat("Повтори платёж №20095193")
        self.assertIn("от 1 до 2", self.chat("Счёт 3")["text"])
        reason = self.chat("Почему?")["text"]
        self.assertIn("Счёта под номером 3 нет", reason)
        preview = self.chat("Счёт 2")["paymentPreview"]
        self.assertIn("кнопки", self.chat("да")["text"])
        self.assertIn("кнопки", self.chat("нет")["text"])
        self.assertEqual(recorded_events(preview), ["payment.previewed"])
        self.assertIn("положительную сумму", self.chat("Измени сумму на −100 BYN")["text"])
        self.assertIn("не прошла проверку", self.chat("Почему?")["text"])
        self.assertEqual(recorded_events(preview), ["payment.previewed"])

    def test_forecast_validates_all_amounts_and_honors_horizon(self):
        from app.bank_payment import MINSK

        invalid = self.chat("Хватит ли на списание 100 BYN и 1,005 BYN?")["text"]
        self.assertIn("1,005 BYN", invalid)
        self.assertNotIn("Текущий остаток из API", invalid)
        self.assertIn("1,005 BYN", self.chat("Почему?")["text"])
        missing_currency = self.chat("Хватит ли на списание 100 BYN и 200?")["text"]
        self.assertIn("рядом с каждой суммой", missing_currency)
        invalid_negative = self.chat("Хватит ли на списание 100 BYN и –200 BYN?")["text"]
        self.assertIn("положительная сумма", invalid_negative)

        today = datetime.now(MINSK).date()
        inside = today + timedelta(days=1)
        end = today + timedelta(days=3)
        outside = today + timedelta(days=6)
        forecast = self.chat(
            f"Прогноз до {end:%d.%m.%Y}: {inside:%d.%m.%Y} списание 200 BYN; "
            f"{outside:%d.%m.%Y} списание 100 BYN"
        )["text"]
        self.assertIn(f"Прогноз до {end:%d.%m.%Y}", forecast)
        self.assertIn("Списания: 200,00 BYN", forecast)
        self.assertIn("19 630,00 BYN", forecast)
        self.assertIn("Операций вне периода не учтено: 1", forecast)
        self.assertIn("19 630,00 BYN", self.chat("Почему?")["text"])

    def test_voice_rejects_invalid_recordings(self):
        url = "/api/voice/transcribe"
        self.assertEqual(self.client.post(url, content=b"not audio").status_code, 415)
        headers = {"Content-Type": "audio/webm;codecs=opus"}
        self.assertEqual(self.client.post(url, headers=headers, content=b"").status_code, 400)
        self.assertEqual(self.client.post(url, headers=headers, content=b"not audio").status_code, 400)

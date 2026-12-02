import json
import os
import unittest
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4


ORIGIN = os.getenv("BANK_TEST_HTTP_ORIGIN", "").rstrip("/")


@unittest.skipUnless(ORIGIN, "requires a running isolated demo with frontend proxy")
class HttpDemoTest(unittest.TestCase):
    def setUp(self):
        self.assertIn(urlsplit(ORIGIN).hostname, {"127.0.0.1", "::1", "localhost"})
        self.session = str(uuid4())

    def call(self, path, body=None):
        request = Request(ORIGIN + path, data=json.dumps(body).encode() if body is not None else None,
                          headers={"Content-Type": "application/json"} if body is not None else {})
        with urlopen(request, timeout=40) as response:
            return response.read().decode()

    def chat(self, prompt):
        response = self.call("/api/chat/stream?" + urlencode({"sessionId": self.session, "prompt": prompt}))
        events = [json.loads(line[6:]) for line in response.splitlines() if line.startswith("data: ")]
        self.assertEqual(events[-1], {"end": True})
        return events[0]

    def decide(self, preview, accept):
        return json.loads(self.call(f"/api/chat/payment/{preview}/decision", {
            "sessionId": self.session, "accept": accept,
        }))

    def test_frontend_proxy_to_payment_decisions(self):
        self.assertIn('id="root"', self.call("/"))
        request = "Найди последний платёж ООО Альфа и повтори его со счёта 2"
        preview = self.chat(request)
        self.assertIn("20095193", preview["text"])
        self.assertEqual(self.decide(preview["paymentPreview"], False)["outcome"], "declined")
        fresh = self.chat(request)["paymentPreview"]
        accepted = self.decide(fresh, True)
        self.assertEqual(accepted["statusId"], 17020)
        self.assertEqual(accepted["documentId"], self.decide(fresh, True)["documentId"])
        self.assertIn("записал ваше подтверждение", self.chat("Почему?")["text"])

    def test_forecast_response_contains_structured_rows(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo

        first = datetime.now(ZoneInfo("Europe/Minsk")).date() + timedelta(days=1)
        second = first + timedelta(days=1)
        result = self.chat(f"Прогноз до {second:%d.%m.%Y}; списание 21000 BYN {first:%d.%m.%Y}; "
                           f"поступление 3000 BYN {second:%d.%m.%Y}")["forecast"]
        self.assertEqual(result["rows"][0]["balance"], "-1170.00")
        self.assertEqual(result["rows"][1]["balance"], "1830.00")
        self.assertTrue(result["rows"][0]["shortfall"])

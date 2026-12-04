"""The WhatsApp inbox: webhook, matching, Claude's drafts and the auto-send rules, sending. No network: Meta is an
httpx2.MockTransport, Claude a fake replier."""
import hashlib
import hmac
import json
from datetime import date, timedelta
from decimal import Decimal

import httpx2
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.billing.services import invoices, receipts
from apps.clients.models import Client
from apps.core.models import StaffProfile
from apps.finance.models import Account

from . import context, phones, services, whatsapp
from .ai.schemas import ReplyDraft
from .models import Conversation, Message

LINES = [{"description": "School website", "unit_price": "1500000"}]
META = dict(WHATSAPP_ACCESS_TOKEN="token", WHATSAPP_PHONE_NUMBER_ID="111", WHATSAPP_BUSINESS_ACCOUNT_ID="222",
            META_APP_SECRET="app-secret", META_WEBHOOK_VERIFY_TOKEN="verify-me", MESSAGING_AUTO_REPLY=True)


def make_user(role, email):
    user = get_user_model().objects.create_user(email, password="x" * 12)
    StaffProfile.objects.create(user=user, role=role)
    return user


def webhook_payload(wa_id="256772123456", body="Hello", wamid="wamid.1", name="Jane", kind="text", extra=None,
                    statuses=None):
    message = {"from": wa_id, "id": wamid, "timestamp": str(int(timezone.now().timestamp())), "type": kind}
    message.update(extra or ({"text": {"body": body}} if kind == "text" else {}))
    value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": "111"},
             "contacts": [{"profile": {"name": name}, "wa_id": wa_id}], "messages": [message]}
    if statuses is not None:
        value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": "111"}, "statuses": statuses}
    return {"object": "whatsapp_business_account", "entry": [{"id": "222", "changes": [{"field": "messages", "value": value}]}]}


class FakeMeta:
    """Records what we send to Meta and answers like the Cloud API."""

    def __init__(self):
        self.sent = []
        self.count = 0

    def __call__(self, request):
        path = request.url.path
        if path.endswith("/messages"):
            self.count += 1
            self.sent.append(json.loads(request.content))
            return httpx2.Response(200, json={"messages": [{"id": f"wamid.out{self.count}"}]})
        if path.endswith("/media"):
            return httpx2.Response(200, json={"id": "media-1"})
        if path.endswith("/message_templates"):
            return httpx2.Response(200, json={"data": [
                {"name": "invoice_ready", "language": "en", "status": "APPROVED",
                 "components": [{"type": "BODY", "text": "Hello {{1}}, your invoice {{2}} is ready."}]},
                {"name": "draft_one", "language": "en", "status": "PENDING", "components": []}]})
        if path.endswith("/m-1"):
            return httpx2.Response(200, json={"url": "https://lookaside.example/m-1", "mime_type": "image/jpeg"})
        if "lookaside" in str(request.url):
            return httpx2.Response(200, content=b"\xff\xd8jpeg")
        return httpx2.Response(404, json={"error": {"message": "unknown"}})


class FakeReplier:
    def __init__(self, **draft):
        self.draft_fields = {"reply": "Hello! How can we help?", "intent": "greeting", "sensitive": False,
                             "reason": "A greeting", "attach": None, "confidence": "high", **draft}
        self.seen = None

    def draft(self, text):
        self.seen = text
        return ReplyDraft(**self.draft_fields)


@override_settings(**META)
class InboxTestCase(TestCase):
    def setUp(self):
        self.meta = FakeMeta()
        whatsapp.transport = httpx2.MockTransport(self.meta)
        self.addCleanup(setattr, whatsapp, "transport", None)
        self.staff = make_user(StaffProfile.Role.STAFF, "staff@dakdot.com")
        self.finance = make_user(StaffProfile.Role.FINANCE, "finance@dakdot.com")
        self.client_ = Client.objects.create(name="Olympus Pre-school", phone="0772 123456 / 0701-234567",
                                             email="head@olympus.ug", tin="1000123456", notes="Pays late, be firm")

    def receive(self, **kwargs):
        return services.receive.sync(webhook_payload(**kwargs))

    def conversation(self):
        return Conversation.objects.get()

    def draft(self, replier, conv=None, later=True):
        conv = conv or self.conversation()
        now = timezone.now() + timedelta(seconds=30) if later else None
        return services.draft_reply(conv.pk, replier=replier, now=now)

    def issued_invoice(self, client=None):
        invoice = invoices.create_invoice.sync(self.staff, client=client or self.client_, lines=LINES)
        return invoices.issue_invoice.sync(invoice, self.finance)


class PhoneTests(TestCase):
    def test_normalize_and_match(self):
        self.assertEqual(phones.normalize("0772 123-456"), "256772123456")
        self.assertEqual(phones.normalize("+256 772 123456"), "256772123456")
        self.assertEqual(phones.normalize("772123456"), "256772123456")
        self.assertEqual(phones.numbers_in("0772 123456 / 0701-234567"), {"256772123456", "256701234567"})
        client = Client.objects.create(name="A", phone="0772123456 or 0701234567")
        Client.objects.create(name="B", phone="0755000111")
        self.assertEqual(phones.find_client("256701234567"), client)
        self.assertIsNone(phones.find_client("256700000000"))
        Client.objects.create(name="C", phone="+256 772 123456")  # two clients share it: don't guess
        self.assertIsNone(phones.find_client("256772123456"))

    def test_amounts_in(self):
        found = context.amounts_in("Your balance is UGX 450,000 (or 450k), due 10/12/2026. Ref INV261000111. 1.2m")
        self.assertEqual(found, {Decimal(450000), Decimal(1200000)})


class WebhookTests(InboxTestCase):
    def post(self, payload, secret="app-secret"):
        body = json.dumps(payload).encode()
        signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return self.client.post(reverse("inbox:webhook-meta"), body, content_type="application/json",
                                headers={"X-Hub-Signature-256": signature})

    def test_verification_handshake(self):
        url = reverse("inbox:webhook-meta")
        ok = self.client.get(url, {"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "42"})
        self.assertEqual((ok.status_code, ok.content), (200, b"42"))
        self.assertEqual(self.client.get(url, {"hub.mode": "subscribe", "hub.verify_token": "no"}).status_code, 403)

    def test_signature_and_storing_once(self):
        self.assertEqual(self.post(webhook_payload(), secret="wrong").status_code, 403)
        self.assertEqual(Message.objects.count(), 0)
        self.assertEqual(self.post(webhook_payload()).status_code, 200)
        self.assertEqual(self.post(webhook_payload()).status_code, 200)  # Meta retries: stored once
        conv = self.conversation()
        self.assertEqual((conv.client, conv.profile_name, conv.status), (self.client_, "Jane", "needs_reply"))
        self.assertEqual(conv.messages.get().body, "Hello")
        self.assertTrue(conv.window_open)

    def test_status_updates_never_go_backwards(self):
        self.receive()
        conv = self.conversation()
        services.reply.sync(conv, self.staff, body="Hi Jane")
        out = conv.messages.get(direction="out")
        for status in ("read", "delivered"):
            services.receive.sync(webhook_payload(statuses=[{"id": out.external_id, "status": status, "timestamp": "1"}]))
        out.refresh_from_db()
        self.assertEqual(out.status, "read")
        services.receive.sync(webhook_payload(statuses=[{"id": out.external_id, "status": "failed", "timestamp": "1",
                                                         "errors": [{"code": 131026, "message": "Undeliverable"}]}]))
        out.refresh_from_db()
        self.assertEqual((out.status, out.error), ("failed", "Undeliverable"))

    def test_media_download(self):
        result = self.receive(kind="image", extra={"image": {"id": "m-1", "mime_type": "image/jpeg", "caption": "Our logo"}})
        message = services.download_media.sync(result["media"][0])
        self.assertTrue(message.media.name.endswith(".jpg"))
        self.assertEqual(message.body, "Our logo")
        message.media.delete()


class DraftTests(InboxTestCase):
    def test_routine_reply_goes_out_on_its_own(self):
        self.receive(body="Hi")
        message = self.draft(FakeReplier())
        message.refresh_from_db()
        self.assertEqual((message.status, message.sent_by), ("sent", None))
        self.assertEqual(self.meta.sent[0]["text"]["body"], "Hello! How can we help?")
        self.assertEqual(self.conversation().status, "answered")

    def test_waits_for_the_client_to_finish_typing(self):
        self.receive(body="Hi")
        self.assertIsNone(self.draft(FakeReplier(), later=False))
        self.assertIsNotNone(self.draft(FakeReplier()))

    def test_balance_from_the_records_is_sent_with_the_invoice(self):
        invoice = self.issued_invoice()
        self.receive(body="What do I owe? Send me the invoice")
        replier = FakeReplier(reply=f"Your balance is UGX 1,500,000 on {invoice.number}. Here it is.",
                              intent="balance", attach=invoice.number)
        message = self.draft(replier)
        message.refresh_from_db()
        self.assertEqual((message.status, message.invoice), ("sent", invoice))
        self.assertEqual(self.meta.sent[0]["type"], "document")
        self.assertEqual(self.meta.sent[0]["document"]["filename"], f"{invoice.number}.pdf")

    def assertWaits(self, replier, reason):
        message = self.draft(replier)
        self.assertEqual(message.status, "draft")
        self.assertIn(reason, message.ai_reason)
        self.assertEqual(self.meta.sent, [])
        self.assertEqual(self.conversation().status, "waiting")
        return message

    def test_switched_off(self):
        self.receive()
        with self.settings(MESSAGING_AUTO_REPLY=False):
            self.assertWaits(FakeReplier(), "Automatic replies are off")

    def test_sensitive_or_unsure_waits(self):
        self.receive(body="Can you do it for less?")
        self.assertWaits(FakeReplier(intent="negotiation", sensitive=True, reason="Discount request"), "Claude: Discount")
        self.receive(body="Hello again", wamid="wamid.2")
        self.assertWaits(FakeReplier(confidence="medium"), "not sure")
        self.receive(body="How much is a banner?", wamid="wamid.3")
        self.assertWaits(FakeReplier(intent="price_question"), "a price question")

    def test_unknown_number_gets_no_balances(self):
        self.receive(wa_id="256700000000", body="What is my balance?")
        self.assertIsNone(self.conversation().client)
        self.assertWaits(FakeReplier(intent="balance", reply="Who are you with?"), "Unknown number")

    def test_amount_not_in_the_records(self):
        self.issued_invoice()
        self.receive(body="Balance?")
        self.assertWaits(FakeReplier(intent="balance", reply="You owe 1,400,000."), "1,400,000")

    def test_other_clients_document(self):
        other = self.issued_invoice(Client.objects.create(name="Other School"))
        self.receive(body="Send my invoice")
        self.assertWaits(FakeReplier(intent="document_request", attach=other.number, reply="Here."), "not one of this client")

    def test_voice_note_waits(self):
        self.receive(kind="audio", extra={"audio": {"id": "m-9", "mime_type": "audio/ogg"}})
        self.assertWaits(FakeReplier(), "a voice note")

    def test_paused_and_closed_window(self):
        self.receive()
        conv = self.conversation()
        services.set_ai_paused.sync(conv, self.staff, True)
        self.assertWaits(FakeReplier(), "A person is handling")
        services.set_ai_paused.sync(conv, self.staff, False)
        Conversation.objects.update(last_inbound_at=timezone.now() - timedelta(hours=25))
        Message.objects.filter(status="draft").delete()
        self.assertWaits(FakeReplier(), "24 hours")

    def test_new_message_replaces_the_waiting_draft(self):
        self.receive(body="Price for banners?")
        self.assertWaits(FakeReplier(intent="price_question"), "price question")
        self.receive(body="Two of them", wamid="wamid.2")
        self.assertFalse(Message.objects.filter(status="draft").exists())

    def test_prompt_has_no_private_details(self):
        self.issued_invoice()
        self.receive()
        replier = FakeReplier()
        self.draft(replier)
        self.assertIn("Olympus Pre-school", replier.seen)
        for private in ("head@olympus.ug", "1000123456", "Pays late", "0772", "256772123456"):
            self.assertNotIn(private, replier.seen)


class SendingTests(InboxTestCase):
    def test_person_edits_and_sends_the_draft(self):
        self.receive(body="Can you give a discount?")
        draft = self.draft(FakeReplier(intent="negotiation", sensitive=True, reason="Discount"))
        services.reply.sync(self.conversation(), self.staff, body="We can do 5% off this time.", draft_id=draft.pk)
        draft.refresh_from_db()
        self.assertEqual((draft.status, draft.sent_by, draft.body), ("sent", self.staff, "We can do 5% off this time."))
        self.assertTrue(self.conversation().ai_paused)  # a person took over

    def test_send_a_receipt_pdf(self):
        invoice = self.issued_invoice()
        account = Account.objects.create(name="MTN", kind=Account.Kind.MOBILE_MONEY, opening_date=date(2026, 1, 1))
        receipt = receipts.record_payment.sync(invoice, self.finance, amount=Decimal(500000),
                                               date=timezone.localdate(), account=account)
        self.receive()
        message = services.reply.sync(self.conversation(), self.staff, body="Your receipt",
                                      document=f"receipt:{receipt.pk}")
        self.assertEqual((message.receipt, message.kind), (receipt, "document"))
        self.assertEqual(self.meta.sent[-1]["document"]["caption"], "Your receipt")
        other = self.issued_invoice(Client.objects.create(name="Other"))
        with self.assertRaises(ValidationError):
            services.reply.sync(self.conversation(), self.staff, body="x", document=f"invoice:{other.pk}")

    def test_template_after_the_window(self):
        self.receive()
        Conversation.objects.update(last_inbound_at=timezone.now() - timedelta(hours=30))
        conv = self.conversation()
        with self.assertRaises(ValidationError):
            services.reply.sync(conv, self.staff, body="Hello?")
        with self.assertRaises(ValidationError):
            services.send_template.sync(conv, self.staff, name="invoice_ready", params=["Jane"])  # needs 2
        message = services.send_template.sync(conv, self.staff, name="invoice_ready", params=["Jane", "INV1"])
        self.assertEqual(message.body, "Hello Jane, your invoice INV1 is ready.")
        self.assertEqual(self.meta.sent[-1]["template"]["components"][0]["parameters"][1]["text"], "INV1")

    def test_failed_send_is_kept_and_can_be_retried(self):
        self.receive()
        whatsapp.transport = httpx2.MockTransport(
            lambda r: httpx2.Response(400, json={"error": {"message": "Bad number"}}))
        with self.assertRaises(ValidationError):
            services.reply.sync(self.conversation(), self.staff, body="Hi")
        failed = Message.objects.get(direction="out")
        self.assertEqual((failed.status, failed.error), ("failed", "WhatsApp refused it: Bad number"))
        whatsapp.transport = httpx2.MockTransport(self.meta)
        services.reply.sync(self.conversation(), self.staff, body="Hi", draft_id=failed.pk)
        failed.refresh_from_db()
        self.assertEqual(failed.status, "sent")

    def test_create_client_from_unknown_number(self):
        self.receive(wa_id="256700000000", name="Kato")
        conv = services.create_client.sync(self.conversation(), self.staff, name="Kato Hardware")
        self.assertEqual((conv.client.name, conv.client.phone), ("Kato Hardware", "+256700000000"))
        self.assertEqual(phones.find_client("256700000000"), conv.client)

    def test_process_pending(self):
        self.receive()
        Message.objects.update(created_at=timezone.now() - timedelta(minutes=1))
        stuck = Message.objects.create(conversation=self.conversation(), direction="out", body="x", status="sending")
        Message.objects.filter(pk=stuck.pk).update(created_at=timezone.now() - timedelta(minutes=10),
                                                   updated_at=timezone.now() - timedelta(minutes=10))
        done = services.process_pending(replier=FakeReplier())
        self.assertEqual((done["drafts"], done["stuck"]), (1, 1))
        self.assertEqual(services.process_pending(replier=FakeReplier())["drafts"], 0)  # answered


class PageTests(InboxTestCase):
    def test_pages(self):
        self.client.force_login(self.staff)
        self.receive(body="Price?")
        self.draft(FakeReplier(intent="price_question"))
        conv = self.conversation()
        self.assertContains(self.client.get(reverse("inbox:inbox")), "Olympus Pre-school")
        page = self.client.get(reverse("inbox:conversation", args=[conv.pk]))
        self.assertContains(page, "Claude&#x27;s draft")
        self.assertContains(page, "Hello! How can we help?")
        draft = Message.objects.get(status="draft")
        poll = self.client.get(reverse("inbox:messages", args=[conv.pk]), {"draft": draft.pk, "seen": page.context["signature"]})
        self.assertEqual(poll.status_code, 204)
        hx = {"HX-Request": "true"}
        response = self.client.post(reverse("inbox:reply", args=[conv.pk]), {"draft": draft.pk, "body": "UGX 245,000 each."},
                                    headers=hx)
        self.assertContains(response, "UGX 245,000 each.")
        self.assertContains(self.client.get(reverse("clients:detail", args=[self.client_.pk])), "WhatsApp")
        response = self.client.post(reverse("inbox:new-client", args=[conv.pk]), {"name": "Olympus Pre-school"}, headers=hx)
        self.assertEqual(response.status_code, 422)  # already linked name exists


class AsyncPathTests(InboxTestCase):
    """The webhook's own follow-up and the Redraft button use the async path (the AI call in its own thread)."""

    def test_follow_up_and_redraft(self):
        from unittest import mock

        from asgiref.sync import async_to_sync

        from .views.webhook import follow_up

        result = self.receive(body="Hi")
        Message.objects.update(created_at=timezone.now() - timedelta(minutes=1))
        with mock.patch.object(services, "get_replier", return_value=FakeReplier()), \
                mock.patch.object(services, "DEBOUNCE", timedelta(0)):
            async_to_sync(follow_up)(result)
        self.assertEqual(self.conversation().messages.get(direction="out").status, "sent")

        self.receive(body="How much for 2 banners?", wamid="wamid.2")
        self.client.force_login(self.staff)
        conv = self.conversation()
        with mock.patch.object(services, "get_replier", return_value=FakeReplier(intent="price_question", reply="245,000 each")):
            response = self.client.post(reverse("inbox:redraft", args=[conv.pk]), headers={"HX-Request": "true"})
        self.assertContains(response, "245,000 each")
        self.assertEqual(Message.objects.get(status="draft").ai_intent, "price_question")


class IntegrationPageTests(InboxTestCase):
    def test_guides_and_tests(self):
        admin = make_user(StaffProfile.Role.ADMIN, "admin@dakdot.com")
        self.client.force_login(admin)
        page = self.client.get(reverse("core:integrations"))
        self.assertContains(page, "WhatsApp")
        self.assertContains(page, "Set up")  # WhatsApp: all its settings are set in this test
        whatsapp_page = self.client.get(reverse("core:integration", args=["whatsapp"]))
        self.assertContains(whatsapp_page, "/app/inbox/webhook/meta/")
        self.assertContains(whatsapp_page, "WHATSAPP_ACCESS_TOKEN")
        self.assertNotContains(whatsapp_page, "app-secret")  # secrets are never shown
        self.assertNotContains(whatsapp_page, ">token<")
        for slug in ("claude", "instagram", "x"):
            self.assertEqual(self.client.get(reverse("core:integration", args=[slug])).status_code, 200, slug)
        self.assertContains(self.client.get(reverse("core:jobs")), "process_inbox")

        def meta(request):
            if request.url.path.endswith("/111"):
                return httpx2.Response(200, json={"display_phone_number": "+256 700 000000", "verified_name": "Dakdot Creations"})
            return self.meta(request)
        whatsapp.transport = httpx2.MockTransport(meta)
        test = self.client.post(reverse("core:integration-test", args=["whatsapp"]))
        self.assertContains(test, "Connected to +256 700 000000 (Dakdot Creations). 1 approved template(s).")
        with self.settings(ANTHROPIC_API_KEY=""):
            self.assertContains(self.client.post(reverse("core:integration-test", args=["claude"])), "ANTHROPIC_API_KEY is empty")

    def test_admins_only(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("core:integrations")).status_code, 403)

    def test_jobs_record_their_runs(self):
        from django.core.management import call_command
        from io import StringIO

        call_command("process_inbox", stdout=StringIO())
        from apps.core.integrations import jobs_status
        self.assertTrue(next(j for j in jobs_status() if j["name"] == "process_inbox")["ok"])


class JobsPageTests(InboxTestCase):
    def test_railway_steps(self):
        self.client.force_login(make_user(StaffProfile.Role.ADMIN, "admin@dakdot.com"))
        page = self.client.get(reverse("core:jobs"))
        self.assertContains(page, "*/5 * * * *")
        self.assertContains(page, "0 3 * * *")
        self.assertContains(page, "${{web.DATABASE_URL}}")


class CatchUpLimitsTests(InboxTestCase):
    def test_budget_leaves_work_for_the_next_run(self):
        self.receive()
        Message.objects.update(created_at=timezone.now() - timedelta(minutes=1))
        done = services.process_pending(replier=FakeReplier(), budget=timedelta(seconds=-1))
        self.assertEqual((done["drafts"], done["left"]), (0, 1))
        self.assertEqual(services.process_pending(replier=FakeReplier())["drafts"], 1)

    def test_media_only_to_shared_storage(self):
        self.receive(kind="image", extra={"image": {"id": "m-1", "mime_type": "image/jpeg"}})
        self.assertEqual(services.process_pending()["media"], 0)  # no Azure: left to the web service
        done = services.process_pending(media=True)
        self.assertEqual(done["media"], 1)
        Message.objects.get(kind="image").media.delete()
        with self.settings(AZURE_MEDIA_CONTAINER="dakdot-media"):
            self.assertTrue(services.shared_media_storage())

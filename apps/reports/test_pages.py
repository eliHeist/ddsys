"""Every page renders for a signed-in admin, with real templates and a little data: catches template errors."""

from datetime import date, timedelta

from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.billing.services import invoices, quotations, receipts
from apps.clients.models import Client
from apps.core.models import StaffProfile
from apps.finance import services as finance
from apps.finance.models import Account, ExpenseCategory
from apps.projects.models import Project

LINES = [{"description": "Pull-up Banners", "quantity": "2", "unit_price": "245000"},
         {"description": "Binding", "unit_price": "50000", "is_lump_sum": True}]


class PageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_user("admin@dakdot.com", password="x" * 12, first_name="Elijah")
        StaffProfile.objects.create(user=cls.admin, role=StaffProfile.Role.ADMIN)
        cls.momo = Account.objects.create(name="MTN Mobile Money", account_number="+256 760 971269",
                                          account_name="ELIJAH ANGENGEUN", opening_date=date(2026, 1, 1))
        cls.bank = Account.objects.create(name="Stanbic Bank", account_number="9030020754582", swift_code="SBICUGKXXXX",
                                          account_name="DAKDOT CREATIONS LIMITED", opening_date=date(2026, 1, 1))
        cls.client_ = Client.objects.create(name="Olympus Pre-school", contact_person="Head teacher")
        cls.project = Project.objects.create(client=cls.client_, title="End of year 2026")
        today = timezone.localdate()
        cls.own_project = Project.objects.create(title="Dakdot website", kind=Project.Kind.INTERNAL)
        cls.product = Project.objects.create(title="School SaaS", kind=Project.Kind.PRODUCT, code="school-saas")
        from apps.billing.services import subscriptions
        cls.subscription = subscriptions.create_subscription.sync(
            cls.admin, client=cls.client_, project=cls.product, title="Standard plan", start_date=today,
            interval_months=1, lines=[{"description": "Standard plan", "unit_price": "150000"}])
        subscriptions.invoice_now.sync(cls.subscription, cls.admin)
        today = timezone.localdate()
        q = quotations.create_quotation.sync(cls.admin, client=cls.client_, project=cls.project, lines=LINES)
        cls.quotation = quotations.issue_quotation.sync(q, cls.admin)
        cls.invoice = invoices.issue_invoice.sync(quotations.convert_to_invoice.sync(cls.quotation, cls.admin), cls.admin)
        cls.draft = invoices.create_invoice.sync(cls.admin, client=cls.client_, lines=LINES, notes="Draft notes")
        cls.receipt = receipts.record_payment.sync(cls.invoice, cls.admin, amount=300000, date=today, account=cls.momo,
                                                   reference="45043495373")
        cls.deposit = receipts.record_deposit.sync(cls.client_, cls.admin, amount=200000, date=today, account=cls.bank)
        from apps.finance import loans
        cls.loan = loans.record_loan.sync(cls.admin, amount=500000, date=today, account=cls.bank, purpose="Start-up",
                                          lender_name="Centenary SACCO")
        loans.repay_loan.sync(cls.loan, cls.admin, amount=100000, date=today, account=cls.bank)
        category = ExpenseCategory.objects.create(name="Printing")
        cls.expense = finance.record_expense.sync(cls.admin, date=today, amount=120000, account=cls.momo,
                                                  category=category, description="Banner printing", project=cls.project)
        finance.record_transfer.sync(cls.admin, date=today, from_account=cls.momo, to_account=cls.bank, amount=100000, fee=1500)

    def setUp(self):
        self.client.force_login(self.admin)

    def test_pages_render(self):
        pages = [
            reverse("reports:dashboard"), reverse("reports:reports"), reverse("reports:search") + "?q=oly",
            reverse("projects:list") + "?service=dev",
            reverse("clients:list"), reverse("clients:list") + "?q=oly", reverse("clients:detail", args=[self.client_.pk]),
            reverse("clients:new"), reverse("clients:edit", args=[self.client_.pk]),
            reverse("clients:statement", args=[self.client_.pk]),
            reverse("projects:list"), reverse("projects:list") + "?status=all", reverse("projects:detail", args=[self.project.pk]),
            reverse("projects:detail", args=[self.own_project.pk]), reverse("projects:edit", args=[self.own_project.pk]),
            reverse("projects:products"), reverse("projects:detail", args=[self.product.pk]),
            reverse("projects:new") + "?kind=product", reverse("projects:new") + "?kind=internal",
            reverse("billing:subscriptions"), reverse("billing:subscriptions") + "?status=all",
            reverse("billing:subscription", args=[self.subscription.pk]), reverse("billing:subscription-new"),
            reverse("billing:subscription-edit", args=[self.subscription.pk]),
            reverse("finance:income-new") + f"?project={self.product.pk}",
            reverse("projects:new"), reverse("projects:edit", args=[self.project.pk]),
            reverse("billing:quotations"), reverse("billing:quotation", args=[self.quotation.pk]),
            reverse("billing:quotation-new") + f"?project={self.project.pk}",
            reverse("billing:invoices"), reverse("billing:invoices") + "?status=overdue",
            reverse("billing:invoice", args=[self.invoice.pk]), reverse("billing:invoice", args=[self.draft.pk]),
            reverse("billing:invoice-new"), reverse("billing:invoice-edit", args=[self.draft.pk]),
            reverse("billing:receipts"), reverse("billing:receipt", args=[self.receipt.pk]),
            reverse("billing:receipt", args=[self.deposit.pk]),
            reverse("finance:accounts"), reverse("finance:account", args=[self.momo.pk]),
            reverse("finance:account-new"), reverse("finance:account-edit", args=[self.momo.pk]),
            reverse("finance:transactions"), reverse("finance:expenses"), reverse("finance:expense", args=[self.expense.pk]),
            reverse("finance:expense-new"), reverse("finance:transfer-new"), reverse("finance:income-new"),
            reverse("finance:adjustment-new"), reverse("finance:loans"), reverse("finance:loans") + "?status=all",
            reverse("finance:loan-new"), reverse("finance:loan", args=[self.loan.pk]),
            reverse("core:company"), reverse("core:staff"), reverse("core:staff-new"), reverse("core:design"),
        ]
        for url in pages:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200, url)

    def test_shell(self):
        """The app shell: rail, breadcrumbs, the palette with role-filtered actions, the alerts bell."""
        page = self.client.get(reverse("billing:invoice", args=[self.invoice.pk])) if hasattr(self, "invoice") \
            else self.client.get(reverse("billing:invoices"))
        self.assertContains(page, 'class="app-rail')
        self.assertContains(page, 'aria-label="Breadcrumb"')
        self.assertContains(page, '"New invoice"')  # palette action
        self.assertContains(page, 'id="palette-actions"')
        search = self.client.get(reverse("reports:search"), {"q": "x"})
        self.assertNotContains(search, "Nothing found")  # under two letters: nothing, so no empty panel
        search = self.client.get(reverse("reports:search"), {"q": "zzzz"})
        self.assertContains(search, "Nothing found")

    def test_services_reports_and_dashboard(self):
        """Services on a project (chips on the form, filter, tags), income split equally between a project's
        services on Reports (MONEY only), and the dashboard's two columns."""
        from decimal import Decimal

        from apps.projects.models import Service
        from apps.reports import selectors

        dev, brand = Service.objects.get(code="dev"), Service.objects.get(code="brand")
        form = self.client.get(reverse("projects:edit", args=[self.project.pk]))
        self.assertContains(form, 'value="motion"')  # a chip per service, valued by code
        response = self.client.post(reverse("projects:edit", args=[self.project.pk]), {
            "title": self.project.title, "client": self.client_.pk, "status": "active", "services": ["dev", "brand"]})
        self.assertEqual(response.status_code, 302 if not response.headers.get("HX-Redirect") else 200)
        self.assertEqual(set(self.project.services.values_list("code", flat=True)), {"dev", "brand"})
        self.assertContains(self.client.get(reverse("projects:list") + "?service=brand"), self.project.title)
        self.assertNotContains(self.client.get(reverse("projects:list") + "?service=motion"), "End of year 2026")

        self.assertEqual(selectors.split_by_service(Decimal(301), ["dev", "brand"]), {"dev": 151, "brand": 150})
        self.assertEqual(selectors.split_by_service(Decimal(5), []), {"none": 5})
        _, series = async_to_sync(selectors.income_by_service)()
        year = {s["key"]: sum(s["values"]) for s in series}
        # the 300,000 receipt on the project's invoice splits in two; the deposit (no project) is not tagged
        self.assertEqual((year["dev"], year["brand"], year["motion"]), (150000, 150000, 0))
        self.assertEqual(year["none"], 200000)
        self.assertEqual([s["key"] for s in series], ["dev", "brand", "motion", "none"])  # fixed colour order
        page = self.client.get(reverse("reports:reports"))
        self.assertContains(page, "Income by service")
        self.assertContains(page, "Show as a table")

        staff = get_user_model().objects.create_user("staff@dakdot.com", password="x" * 12)
        StaffProfile.objects.create(user=staff, role=StaffProfile.Role.STAFF)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse("reports:reports")).status_code, 403)
        dashboard = self.client.get(reverse("reports:dashboard"))
        self.assertContains(dashboard, "Needs attention")
        self.assertContains(dashboard, "Coming up")
        self.assertContains(dashboard, "draft invoices to check and issue")  # the draft and the subscription's
        self.assertNotContains(dashboard, "Owed to Dakdot")  # money figures live on Reports

    def test_partials_for_live_search(self):
        response = self.client.get(reverse("billing:invoices") + "?q=INV", headers={"HX-Request": "true", "HX-Target": "invoice-rows"})
        self.assertContains(response, 'id="invoice-rows"')
        self.assertNotContains(response, "<html")

    def test_pdfs(self):
        for kind, pk in (("invoice", self.invoice.pk), ("quotation", self.quotation.pk), ("receipt", self.receipt.pk), ("receipt", self.deposit.pk),
                         ("statement", self.client_.pk)):
            with self.subTest(kind=kind):
                response = self.client.get(reverse("documents:pdf", args=[kind, pk]))
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.content.startswith(b"%PDF"))
                self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn(f'filename="{self.invoice.number}.pdf"',
                      self.client.get(reverse("documents:pdf", args=["invoice", self.invoice.pk]))["Content-Disposition"])
        self.assertEqual(self.client.get(reverse("documents:pdf", args=["invoice", self.draft.pk])).status_code, 404)

    def test_save_draft_from_the_editor(self):
        response = self.client.post(reverse("billing:invoice-new"), {
            "client": self.client_.pk, "project": "", "date_limit": "", "notes": "", "terms": "One\nTwo",
            "description": ["Bags", "Binding"], "note": ["", ""], "quantity": ["18", "1"],
            "unit_price": ["40,000", "50,000"], "lump_sum": ["0", "1"],
        }, headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 204, response.content)
        from apps.billing.models import Invoice
        invoice = Invoice.objects.latest("created_at")
        self.assertEqual(invoice.total, 770000)

    def test_record_payment_from_the_dialog(self):
        response = self.client.post(reverse("billing:invoice-pay", args=[self.invoice.pk]), {
            "amount": "100,000", "date": timezone.localdate().isoformat(), "account": self.bank.pk, "reference": "",
            "being_payment_for": "Second instalment"}, headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 204, response.content)

    def test_deposit_and_apply_from_the_dialogs(self):
        response = self.client.post(reverse("billing:deposit-new", args=[self.client_.pk]), {
            "amount": "50,000", "date": timezone.localdate().isoformat(), "account": self.bank.pk, "fee": "0",
            "reference": "", "quotation": self.quotation.pk, "project": "", "being_payment_for": ""},
            headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 204, response.content)
        response = self.client.post(reverse("billing:invoice-apply-credit", args=[self.invoice.pk]), {"amount": "10,000"},
                                    headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 204, response.content)
        response = self.client.post(reverse("billing:receipt-apply", args=[self.deposit.pk]),
                                    {"invoice": self.invoice.pk, "amount": ""}, headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 204, response.content)
        self.assertContains(self.client.get(reverse("billing:invoice", args=[self.invoice.pk])), "Credit applied")

    def test_errors_come_back_as_422(self):
        tomorrow = timezone.localdate() + timedelta(days=1)
        response = self.client.post(reverse("billing:invoice-pay", args=[self.invoice.pk]), {
            "amount": "1,000", "date": tomorrow.isoformat(), "account": self.bank.pk},
            headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 422)
        self.assertContains(response, "cannot be in the future", status_code=422)

    def test_staff_cannot_open_money_pages(self):
        user = get_user_model().objects.create_user("staff@dakdot.com", password="x" * 12)
        StaffProfile.objects.create(user=user, role=StaffProfile.Role.STAFF)
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse("finance:accounts")).status_code, 403)
        self.assertEqual(self.client.get(reverse("billing:invoices")).status_code, 200)


class InvoiceSchedulePageTests(PageTests):
    def test_invoice_editor_with_schedule(self):
        from apps.billing.models import Invoice
        hx = {"HX-Request": "true"}
        self.assertContains(self.client.get(reverse("billing:invoice-new")), "Pay in installments")
        response = self.client.post(reverse("billing:invoice-new"), {
            "client": self.client_.pk, "project": "", "date_limit": "", "notes": "", "terms": "",
            "description": ["Banners"], "note": [""], "quantity": ["2"], "unit_price": ["250,000"], "lump_sum": ["0"],
            "use_installments": "1", "inst_label": ["Deposit", "On delivery"],
            "inst_due": [timezone.localdate().isoformat(), (timezone.localdate() + timedelta(days=14)).isoformat()],
            "inst_share": ["60%", "200,000"]}, headers=hx)
        self.assertEqual(response.status_code, 204, response.content)
        invoice = Invoice.objects.latest("pk")
        self.assertEqual([(p.label, p.amount) for p in invoice.installments.all()], [("Deposit", 300000), ("On delivery", 200000)])
        edit = self.client.get(reverse("billing:invoice-edit", args=[invoice.pk]))
        self.assertContains(edit, "60%")
        self.client.post(reverse("billing:invoice-issue", args=[invoice.pk]), headers=hx)
        page = self.client.get(reverse("billing:invoice", args=[invoice.pk]))
        self.assertContains(page, "On delivery")
        self.assertContains(page, "Deposit on invoice")  # the payment dialog suggests the deposit
        self.assertEqual(self.client.get(reverse("documents:pdf", args=["invoice", invoice.pk])).status_code, 200)
        bad = self.client.post(reverse("billing:invoice-edit", args=[invoice.pk]), {}, headers=hx)
        self.assertNotEqual(bad.status_code, 204)


class SubscriptionPageTests(PageTests):
    def test_plans_pages_and_ahead(self):
        from apps.billing.models import Invoice, ProductPlan, Subscription
        hx = {"HX-Request": "true"}
        response = self.client.post(reverse("billing:plan-new", args=[self.product.pk]), {
            "name": "Termly", "code": "termly", "interval_months": "3", "about": "Billed each school term", "is_active": "on",
            "description": ["Termly plan"], "note": [""], "quantity": ["1"], "unit_price": ["450,000"], "lump_sum": ["0"]},
            headers=hx)
        self.assertEqual(response.status_code, 204, response.content)
        plan = ProductPlan.objects.get(code="termly")
        self.assertEqual((plan.amount, plan.product), (450000, self.product))
        for url in (reverse("projects:detail", args=[self.product.pk]), reverse("billing:plan-edit", args=[plan.pk]),
                    reverse("billing:subscription-new") + f"?plan={plan.pk}"):
            self.assertContains(self.client.get(url), "Termly", msg_prefix=url)
        response = self.client.post(reverse("billing:subscription-new"), {
            "client": self.client_.pk, "plan": plan.pk, "title": "", "interval_months": "1", "installments": "3",
            "start_date": "2026-12-01", "end_date": "", "due_days": "7", "external_ref": "olympus", "notes": ""}, headers=hx)
        self.assertEqual(response.status_code, 204, response.content)
        sub = Subscription.objects.get(plan=plan)
        self.assertEqual((sub.interval_months, sub.installments, sub.amount), (3, 3, 450000))
        self.assertContains(self.client.get(reverse("billing:subscription", args=[sub.pk])), "Longer period")
        response = self.client.post(reverse("billing:subscription-invoice-ahead", args=[sub.pk]),
                                    {"periods": "2", "installments": "2"}, headers=hx)
        self.assertEqual(response.status_code, 204, response.content)
        invoice = Invoice.objects.get(subscription=sub)
        self.assertEqual((invoice.total, invoice.installments.count()), (900000, 2))
        self.assertContains(self.client.get(reverse("billing:invoice", args=[invoice.pk])), "Installments")
        self.client.post(reverse("billing:invoice-issue", args=[invoice.pk]), headers=hx)
        pdf = self.client.get(reverse("documents:pdf", args=["invoice", invoice.pk]))
        self.assertEqual(pdf.status_code, 200)

    def test_subscription_form_and_actions(self):
        from apps.billing.models import Subscription
        response = self.client.post(reverse("billing:subscription-new"), {
            "client": self.client_.pk, "project": self.product.pk, "title": "Premium plan", "interval_months": "12",
            "start_date": "2026-12-01", "end_date": "", "due_days": "7", "external_ref": "olympus", "notes": "",
            "description": ["Premium plan"], "note": [""], "quantity": ["1"], "unit_price": ["1,500,000"], "lump_sum": ["0"],
        }, headers={"HX-Request": "true"})
        self.assertEqual(response.status_code, 204, response.content)
        sub = Subscription.objects.get(title="Premium plan")
        self.assertEqual(sub.amount, 1500000)
        self.assertEqual(sub.monthly_value, 125000)
        for name in ("billing:subscription-pause", "billing:subscription-resume", "billing:subscription-invoice-now"):
            self.assertEqual(self.client.post(reverse(name, args=[sub.pk]), headers={"HX-Request": "true"}).status_code, 204, name)

    def test_project_form_kinds(self):
        new, hx = reverse("projects:new"), {"HX-Request": "true"}
        response = self.client.post(new + "?kind=product", {"title": "Gearhouse", "code": "gearhouse", "status": "active",
                                                            "client": self.project.client_id}, headers=hx)
        self.assertEqual(response.status_code, 204, response.content)
        product = Project.objects.get(code="gearhouse")
        self.assertEqual((product.kind, product.client_id), (Project.Kind.PRODUCT, None))  # client field ignored
        self.assertEqual(self.client.post(new + "?kind=product", {"title": "No code", "code": "", "status": "active"},
                                          headers=hx).status_code, 422)
        self.assertEqual(self.client.post(new, {"title": "No client", "client": "", "status": "active"},
                                          headers=hx).status_code, 422)
        response = self.client.post(new + "?kind=internal", {"title": "Website", "code": "x", "client": self.project.client_id,
                                                             "status": "active"}, headers=hx)
        self.assertEqual(response.status_code, 204, response.content)
        internal = Project.objects.get(title="Website")
        self.assertEqual((internal.kind, internal.client_id, internal.code), (Project.Kind.INTERNAL, None, None))
        # Editing keeps the kind: a product stays a product whatever is posted.
        self.client.post(reverse("projects:edit", args=[product.pk]), {"kind": "client", "title": "Gearhouse 2",
                         "code": "gearhouse", "status": "completed", "client": self.project.client_id}, headers=hx)
        product.refresh_from_db()
        self.assertEqual((product.kind, product.title, product.status, product.client_id),
                         (Project.Kind.PRODUCT, "Gearhouse 2", Project.Status.COMPLETED, None))

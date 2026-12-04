"""Pricing: the money rules, approval, the quotation guard, the price list, the AI draft (with a fake drafter)."""
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.billing.services import quotations
from apps.clients.models import Client
from apps.core.models import StaffProfile
from apps.finance.models import Account, Expense, ExpenseCategory
from apps.projects.models import Project

from . import calc, services
from .ai.schemas import DraftCost, DraftEstimate
from .forms import CostItemForm
from .models import CostItem, Estimate

BANNER_COSTS = [
    {"description": "Pull-up banner print", "category": "materials", "quantity": "2", "unit": "piece", "unit_cost": "120000"},
    {"description": "Banner stand", "category": "materials", "quantity": "2", "unit": "piece", "unit_cost": "60000"},
    {"description": "Design", "category": "staff_time", "quantity": "4", "unit": "hour", "unit_cost": "15000"},
]  # direct cost 420,000


def make_user(role, email):
    user = get_user_model().objects.create_user(email, password="x" * 12)
    StaffProfile.objects.create(user=user, role=role)
    return user


class CalcTests(TestCase):
    def test_floor_suggested_and_states(self):
        n = calc.summarize(Decimal(100000), Decimal(150000), overhead_pct=10, contingency_pct=0,
                           target_margin_pct=35, min_margin_pct=20)
        self.assertEqual((n.cost, n.floor, n.suggested), (110000, 137500, 169231))
        self.assertEqual((n.profit, n.margin, n.state, n.room), (40000, Decimal("26.7"), calc.OK, 12500))
        self.assertEqual(calc.state(Decimal(120000), Decimal(110000), 20), calc.BELOW_MINIMUM)
        self.assertEqual(calc.state(Decimal(110000), Decimal(110000), 20), calc.LOSS)


class EstimateTests(TestCase):
    def setUp(self):
        self.admin = make_user(StaffProfile.Role.ADMIN, "admin@dakdot.com")
        self.finance = make_user(StaffProfile.Role.FINANCE, "finance@dakdot.com")
        self.staff = make_user(StaffProfile.Role.STAFF, "staff@dakdot.com")
        self.client_ = Client.objects.create(name="Olympus Pre-school")
        self.project = Project.objects.create(title="Graduation", kind=Project.Kind.CLIENT, client=self.client_)

    def estimate(self, price=None, **extra):
        lines = [{"description": "Pull-up banners, designed and printed", "unit_price": str(price), "is_lump_sum": True}] if price else []
        return services.create_estimate.sync(self.staff, client=self.client_, project=self.project, title="Banners",
                                             costs=BANNER_COSTS, lines=lines, overhead_pct=10, **extra)

    def test_costs_and_recurring_months(self):
        est = services.create_estimate.sync(self.staff, client=self.client_, title="Website", overhead_pct=0, costs=[
            {"description": "Hosting", "category": "recurring", "quantity": "1", "unit": "month", "unit_cost": "25000", "months": "12"}])
        self.assertEqual(services.summary(est).direct, 300000)
        self.assertTrue(est.number.startswith("EST"))

    def test_fill_prices_reaches_the_target_margin(self):
        est = services.fill_prices.sync(self.estimate(), self.staff)
        n = services.summary(est)
        self.assertEqual(n.cost, 462000)
        self.assertGreaterEqual(n.price, n.suggested)  # rounded up line by line
        self.assertEqual(n.state, calc.OK)
        est = services.fill_prices.sync(est, self.staff, mode="single")
        self.assertEqual(est.lines.count(), 1)
        self.assertEqual(services.summary(est).price, n.suggested)

    def test_list_selling_price_is_used_when_filling(self):
        banner = CostItem.objects.create(name="Pull-up banner", unit="piece", unit_cost=180000, sell_price=245000)
        est = services.create_estimate.sync(self.staff, client=self.client_, title="Banners", overhead_pct=0, costs=[
            {"description": "Pull-up banner", "quantity": "2", "unit_cost": "180000", "cost_item_id": banner.pk}])
        services.fill_prices.sync(est, self.staff)
        self.assertEqual(est.lines.get().unit_price, 245000)

    def test_never_approved_at_or_below_cost_even_by_an_admin(self):
        est = self.estimate(price=462000)  # exactly the cost
        with self.assertRaises(ValidationError):
            services.approve_estimate.sync(est, self.admin, override_reason="Strategic client")

    def test_below_minimum_needs_an_admin_and_a_reason(self):
        est = self.estimate(price=500000)  # 7.6% margin, minimum 20%
        with self.assertRaises(ValidationError):
            services.approve_estimate.sync(est, self.finance)
        with self.assertRaises(ValidationError):
            services.approve_estimate.sync(est, self.admin)  # no reason
        est = services.approve_estimate.sync(est, self.admin, override_reason="Long-term client, more work coming")
        self.assertEqual((est.status, est.approved_cost, est.approved_price), (Estimate.Status.APPROVED, 462000, 500000))
        self.assertTrue(est.is_override)

    def test_staff_cannot_approve(self):
        with self.assertRaises(ValidationError):
            services.approve_estimate.sync(self.estimate(price=700000), self.staff)

    def test_set_price(self):
        est = services.fill_prices.sync(self.estimate(), self.staff, mode="single")
        n = services.set_price.sync(est, self.staff, total=Decimal(600000))
        self.assertEqual((n.price, n.state), (600000, calc.OK))
        n = services.set_price.sync(est, self.staff, total=Decimal(480000))
        self.assertEqual(n.state, calc.BELOW_MINIMUM)  # allowed on a draft, needs an admin to approve
        with self.assertRaises(ValidationError):
            services.set_price.sync(est, self.staff, total=Decimal(462000))

    def test_quotation_from_estimate_cannot_go_below(self):
        est = services.approve_estimate.sync(self.estimate(price=700000), self.finance)
        quotation = services.make_quotation.sync(est, self.staff)
        est.refresh_from_db()
        self.assertEqual((quotation.estimate, quotation.total, est.status), (est, 700000, Estimate.Status.QUOTED))
        update = dict(client=self.client_, project=self.project)
        quotations.update_quotation.sync(quotation, self.staff, lines=[{"description": "Banners", "unit_price": "600000"}], **update)
        with self.assertRaises(ValidationError):  # 550,000 < floor 577,500
            quotations.update_quotation.sync(quotation, self.staff, lines=[{"description": "Banners", "unit_price": "550000"}], **update)
        with self.assertRaises(ValidationError):  # no profit
            quotations.update_quotation.sync(quotation, self.staff, lines=[{"description": "Banners", "unit_price": "400000"}], **update)
        quotation.refresh_from_db()
        self.assertEqual(quotation.total, 600000)  # the refused edits rolled back
        self.assertTrue(quotations.issue_quotation.sync(quotation, self.staff).number.startswith("QUO"))
        with self.assertRaises(ValidationError):  # one live quotation per estimate
            services.make_quotation.sync(est, self.staff)

    def test_override_covers_only_the_approved_price(self):
        est = services.approve_estimate.sync(self.estimate(price=500000), self.admin, override_reason="Partner school")
        quotation = services.make_quotation.sync(est, self.staff)
        quotations.issue_quotation.sync(quotation, self.staff)  # 500,000 approved by the admin
        est2 = services.approve_estimate.sync(self.estimate(price=500000), self.admin, override_reason="Partner school")
        q2 = services.make_quotation.sync(est2, self.staff)
        with self.assertRaises(ValidationError):  # lower than the admin approved
            quotations.update_quotation.sync(q2, self.staff, client=self.client_, project=self.project,
                                             lines=[{"description": "Banners", "unit_price": "490000"}])

    def test_uncosted_quotation_still_issues(self):
        quotation = quotations.create_quotation.sync(self.staff, client=self.client_, lines=[{"description": "x", "unit_price": "1000"}])
        self.assertIsNone(quotation.estimate)
        quotations.issue_quotation.sync(quotation, self.staff)

    def test_reopen_removes_unsent_quotation(self):
        est = services.approve_estimate.sync(self.estimate(price=700000), self.finance)
        services.make_quotation.sync(est, self.staff)
        est = services.reopen_estimate.sync(est, self.staff)
        self.assertEqual((est.status, est.approved_cost, est.quotations.count()), (Estimate.Status.DRAFT, None, 0))

    def test_estimate_vs_actual(self):
        from asgiref.sync import async_to_sync

        from apps.projects.selectors import money_summary
        from .selectors import estimate_vs_actual
        est = services.approve_estimate.sync(self.estimate(price=700000), self.finance)
        services.make_quotation.sync(est, self.staff)
        printing = ExpenseCategory.objects.create(name="Printing", cost_category="materials")
        account = Account.objects.create(name="MoMo", opening_date=date(2026, 1, 1))
        Expense.objects.create(date=timezone.localdate(), amount=380000, fee=2000, account=account, category=printing,
                               project=self.project, description="Banners from the printer")
        result = async_to_sync(estimate_vs_actual)(self.project, async_to_sync(money_summary)(self.project))
        self.assertEqual((result["est_cost"], result["quoted"], result["spent"]), (462000, 700000, 382000))
        by_type = {label: (est_, act) for label, est_, act in result["by_type"]}
        self.assertEqual(by_type["Materials & printing"][1], 382000)


class PriceListTests(TestCase):
    def test_selling_price_must_be_above_cost(self):
        form = CostItemForm({"name": "Domain (.com)", "category": "recurring", "unit": "year", "unit_cost": "45,000",
                             "sell_price": "40,000", "is_active": "on"})
        self.assertFalse(form.is_valid())
        form = CostItemForm({"name": "Domain (.com)", "category": "recurring", "unit": "year", "unit_cost": "45,000",
                             "sell_price": "80,000", "is_active": "on"})
        self.assertTrue(form.is_valid(), form.errors)
        item = form.save()
        self.assertEqual((item.profit, item.margin), (35000, Decimal("43.8")))


class FakeDrafter:
    name = "Fake"

    def __init__(self, item_id):
        self.item_id, self.seen = item_id, None

    def draft(self, brief, price_list, examples):
        from .ai.base import build_prompt
        self.seen = build_prompt(brief, price_list, examples)
        return DraftEstimate(costs=[
            DraftCost(description="Pull-up banner", category="materials", quantity=2, unit="piece", unit_cost=1,
                      months=1, cost_item_id=self.item_id, confidence="high", reason="From the price list"),
            DraftCost(description="Delivery to Entebbe", category="transport", quantity=1, unit="trip", unit_cost=40000,
                      months=1, cost_item_id=None, confidence="low", reason="Boda or taxi to Entebbe"),
        ], assumptions=["Standard 85x200cm banners"], questions=["Is delivery needed?"])


class AiDraftTests(TestCase):
    def test_price_list_wins_and_ai_lines_are_flagged(self):
        staff = make_user(StaffProfile.Role.STAFF, "staff@dakdot.com")
        client = Client.objects.create(name="Secret School Ltd", email="head@secret.ug")
        banner = CostItem.objects.create(name="Pull-up banner", unit="piece", unit_cost=180000, sell_price=245000)
        est = services.create_estimate.sync(staff, client=client, title="Banners")
        drafter = FakeDrafter(banner.pk)
        added = services.draft_with_ai.sync(est, staff, brief="Two pull-up banners delivered to Entebbe", drafter=drafter)
        self.assertEqual(added, 2)
        listed, guessed = est.costs.all()
        self.assertEqual((listed.unit_cost, listed.source), (180000, "price_list"))  # not the AI's 1
        self.assertEqual((guessed.source, guessed.ai_confidence), ("ai", "low"))
        est.refresh_from_db()
        self.assertIn("Is delivery needed?", est.ai_assumptions)
        self.assertNotIn("Secret School", drafter.seen)
        self.assertNotIn("head@secret.ug", drafter.seen)

    def test_no_ai_configured(self):
        staff = make_user(StaffProfile.Role.STAFF, "staff@dakdot.com")
        est = services.create_estimate.sync(staff, client=Client.objects.create(name="X"), title="Y")
        with self.settings(ANTHROPIC_API_KEY="", OPENAI_API_KEY=""):
            with self.assertRaises(ValidationError):
                services.draft_with_ai.sync(est, staff, brief="Anything")


class PageTests(TestCase):
    def test_pages_render_and_editor_saves(self):
        admin = make_user(StaffProfile.Role.ADMIN, "admin@dakdot.com")
        self.client.force_login(admin)
        client = Client.objects.create(name="Olympus Pre-school")
        project = Project.objects.create(title="Graduation", kind=Project.Kind.CLIENT, client=client)
        CostItem.objects.create(name="Pull-up banner", unit="piece", unit_cost=180000, sell_price=245000)
        hx = {"HX-Request": "true"}
        for url in (reverse("pricing:estimates"), reverse("pricing:estimate-new") + f"?project={project.pk}",
                    reverse("pricing:price-list"), reverse("pricing:price-list-new")):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        response = self.client.post(reverse("pricing:estimate-new") + f"?project={project.pk}", {
            "client": client.pk, "project": project.pk, "title": "Banners", "brief": "Two banners",
            "overhead_pct": "10", "contingency_pct": "0", "target_margin_pct": "35",
            "cost_description": ["Pull-up banner"], "cost_category": ["materials"], "cost_quantity": ["2"],
            "cost_unit": ["piece"], "cost_unit_cost": ["180,000"], "cost_months": ["1"], "cost_item": [""],
            "cost_source": ["manual"], "cost_ai_confidence": [""], "cost_ai_note": [""],
            "description": ["Pull-up banners"], "note": [""], "quantity": ["2"], "unit_price": ["260,000"], "lump_sum": ["0"],
        }, headers=hx)
        self.assertEqual(response.status_code, 204, response.content)
        est = Estimate.objects.get()
        self.assertEqual((services.summary(est).direct, est.total), (360000, 520000))
        detail = self.client.get(reverse("pricing:estimate", args=[est.pk]))
        self.assertContains(detail, "Profitable")
        self.assertEqual(self.client.post(reverse("pricing:estimate-approve", args=[est.pk]), headers=hx).status_code, 204)
        response = self.client.post(reverse("pricing:estimate-quote", args=[est.pk]), headers=hx)
        self.assertIn("/quotations/", response["HX-Redirect"])
        quotation = est.quotations.get()
        self.assertContains(self.client.get(reverse("billing:quotation", args=[quotation.pk])), "Costed")
        self.assertContains(self.client.get(reverse("projects:detail", args=[project.pk])), "Estimated vs actual")
        self.assertEqual(self.client.get(reverse("billing:quotations")).status_code, 200)

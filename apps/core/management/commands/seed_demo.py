"""Demo data for development: a year of Dakdot's work through the real services, so numbers, balances, statuses
and history are what the app would have made itself.

    uv run python manage.py seed_basics      (accounts and expense categories first)
    uv run python manage.py seed_demo

Makes three staff sign-ins, nine clients, two products (DotScholar, Garagebaker) with plans and subscribers,
eight client projects and one internal one, quotations, invoices (paid, part-paid, overdue, drafts, one in
installments), receipts, expenses, other income, a price list, estimates and a few WhatsApp chats.
Each step runs "on" its own past date (django.utils.timezone.now is patched), so issue dates, document numbers
and created/updated times fall where they would have. Only with DEBUG=True, and only on a database without it."""
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

PASSWORD = "Developer2099"  # every demo sign-in; development databases only (DEBUG)
DEMO_MARK = "demo-seed"  # in the first client's notes: tells a re-run the data is already there


@contextmanager
def on(day, hour=10, minute=0):
    """Run the block as if it were `day` (Kampala time): services date and number what they make from it."""
    moment = timezone.make_aware(datetime(day.year, day.month, day.day, hour, minute))
    with mock.patch("django.utils.timezone.now", return_value=moment):
        yield


def run(fn, *args, **kwargs):
    """Services are called with .sync(); plain functions directly."""
    return (fn.sync if hasattr(fn, "sync") else fn)(*args, **kwargs)


def line(description, price, quantity=1, lump=False, note=""):
    return {"description": description, "unit_price": Decimal(price), "quantity": Decimal(quantity),
            "is_lump_sum": lump, "note": note}


# which services each demo project is (several split its income equally on the Reports page); one left untagged
SERVICES = {"DotScholar": ["dev"], "Garagebaker": ["dev"], "Dakdot website and brand refresh": ["dev", "brand"],
            "Hotel website and booking page": ["dev", "brand"], "Brand refresh": ["brand"],
            "Brand identity and packaging": ["brand"], "Launch video": ["motion"], "Signage and brand kit": ["brand"],
            "Online booking platform": ["dev"], "Instagram reels, festive season": ["motion"],
            "Clinic website": ["dev"]}


def tag_services():
    from apps.projects.models import Project, Service

    by_code = {s.code: s for s in Service.objects.all()}
    for project in Project.objects.filter(title__in=SERVICES):
        project.services.set([by_code[c] for c in SERVICES[project.title] if c in by_code])


class Command(BaseCommand):
    help = "Fill a development database with a year of demo data (clients, products, projects, money). DEBUG only."

    def handle(self, *args, **options):
        from apps.clients.models import Client

        if not settings.DEBUG:
            raise CommandError("seed_demo only runs with DEBUG=True: it is for development databases.")
        if Client.objects.filter(notes__contains=DEMO_MARK).exists():
            raise CommandError("The demo data is already here. For a fresh copy: dropdb dakdot_dev && createdb "
                               "dakdot_dev, then migrate, seed_basics and seed_demo again.")
        from apps.finance.models import Account

        if not Account.objects.exists():
            raise CommandError("Run `manage.py seed_basics` first (accounts and expense categories).")
        self.today = timezone.localdate()
        self.start = (self.today.replace(day=1) - timedelta(days=330)).replace(day=1)
        with transaction.atomic():
            self.people()
            self.money_setup()
            self.price_list()
            self.clients_()
            self.products()
            self.client_work()
            self.running_costs()
            self.subscriptions_billing()
            self.estimates()
            self.chats()
            tag_services()
        self.report()

    # --- who ---

    def people(self):
        from allauth.account.models import EmailAddress

        from apps.core.models import StaffProfile

        User = get_user_model()
        made = []
        for email, first, last, role, title, admin in [
            ("elijah@dakdot.com", "Elijah", "", StaffProfile.Role.ADMIN, "Director", True),
            ("finance@dakdot.com", "Grace", "Nakato", StaffProfile.Role.FINANCE, "Accounts", False),
            ("staff@dakdot.com", "Brian", "Okello", StaffProfile.Role.STAFF, "Designer", False),
        ]:
            user = User.objects.filter(email=email).first()
            if user is None:
                user = User.objects.create_user(email, password=PASSWORD, first_name=first, last_name=last)
            else:
                user.set_password(PASSWORD)
            user.is_staff = user.is_superuser = admin or user.is_superuser
            user.save()
            StaffProfile.objects.get_or_create(user=user, defaults={"role": role, "title": title})
            EmailAddress.objects.get_or_create(user=user, email=email, defaults={"verified": True, "primary": True})
            made.append(user)
        self.admin, self.finance, self.staff = made

    def money_setup(self):
        from apps.finance.models import Account, ExpenseCategory

        opening = self.start - timedelta(days=1)
        balances = {"Stanbic Bank": 8_400_000, "MTN Mobile Money": 1_250_000, "Cash": 350_000}
        for account in Account.objects.all():
            account.opening_balance = Decimal(balances.get(account.name, 0))
            account.opening_date = opening
            account.save()
        self.bank = Account.objects.get(name="Stanbic Bank")
        self.momo = Account.objects.get(name="MTN Mobile Money")
        self.cash = Account.objects.get(name="Cash")
        self.cat = {c.name: c for c in ExpenseCategory.objects.all()}

    def price_list(self):
        from apps.pricing.models import CostItem
        from apps.pricing.models.cost_item import CostCategory as C

        items = [
            ("Designer time", C.STAFF_TIME, "hour", 25_000, None),
            ("Developer time", C.STAFF_TIME, "hour", 35_000, None),
            ("Motion designer time", C.STAFF_TIME, "hour", 30_000, None),
            ("Logo and identity system", C.STAFF_TIME, "project", 900_000, 2_500_000),
            ("Business card print (100)", C.MATERIALS, "box", 45_000, 90_000),
            ("A5 flyer print", C.MATERIALS, "piece", 400, 1_000),
            ("Pull-up banner", C.MATERIALS, "piece", 180_000, 350_000),
            ("Website hosting", C.RECURRING, "month", 60_000, 120_000),
            ("Domain (.com)", C.RECURRING, "year", 55_000, 100_000),
            ("Explainer video (60s)", C.OUTSOURCED, "video", 1_200_000, 3_000_000),
            ("Boda delivery in Kampala", C.TRANSPORT, "trip", 10_000, None),
        ]
        self.items = {}
        for name, category, unit, cost, sell in items:
            self.items[name], _ = CostItem.objects.get_or_create(
                name=name, defaults={"category": category, "unit": unit, "unit_cost": Decimal(cost),
                                     "sell_price": Decimal(sell) if sell else None, "updated_by": self.admin})

    # --- clients and products ---

    def clients_(self):
        from apps.clients.models import Client

        rows = [
            ("Nile Crest Hotel", "Sarah Achieng", "+256 772 410 221", "bookings@nilecrest.test", "nilecresthotel", "Plot 12, Nile Avenue, Jinja"),
            ("Kabira Junior School", "Mr. Paul Ssemwanga", "+256 701 223 908", "bursar@kabirajunior.test", "", "Kabira Close, Kampala"),
            ("Mukwano Heights Academy", "Mrs. Ruth Namutebi", "+256 782 119 340", "admin@mukwanoheights.test", "", "Mukwano Road, Kampala"),
            ("Bukoto Auto Works", "Isaac Mugisha", "+256 753 662 107", "office@bukotoauto.test", "bukotoautoworks", "Bukoto Street, Kampala"),
            ("Entebbe Motor Clinic", "Daniel Ochieng", "+256 774 905 612", "service@entebbemotor.test", "", "Kitoro, Entebbe"),
            ("Savanna Roast Coffee", "Aisha Nansubuga", "+256 789 330 455", "hello@savannaroast.test", "savannaroast", "Ntinda Complex, Kampala"),
            ("Ssese Tours & Travel", "Moses Kato", "+256 700 448 213", "trips@ssesetours.test", "ssesetours", "Kalangala Road, Entebbe"),
            ("Kolo Fashion House", "Joan Akello", "+256 761 902 334", "studio@kolofashion.test", "kolofashionhouse", "Acacia Mall, Kampala"),
            ("Lakeview Clinic", "Dr. Henry Waiswa", "+256 775 230 118", "info@lakeviewclinic.test", "", "Ggaba Road, Kampala"),
        ]
        self.c = {}
        for n, (name, person, phone, email, ig, address) in enumerate(rows):
            with on(self.start + timedelta(days=n * 3)):
                self.c[name] = Client.objects.create(
                    name=name, contact_person=person, phone=phone, email=email, instagram=ig, address=address,
                    notes=DEMO_MARK if n == 0 else "")

    def products(self):
        from apps.billing.services import plans
        from apps.projects.models import Project

        with on(self.start):
            self.dotscholar = Project.objects.create(
                kind=Project.Kind.PRODUCT, code="dotscholar", title="DotScholar", status=Project.Status.ACTIVE,
                description="School management: admissions, fees, report cards and parents' app.",
                start_date=self.start, lead=self.admin, created_by=self.admin)
            self.garagebaker = Project.objects.create(
                kind=Project.Kind.PRODUCT, code="garagebaker", title="Garagebaker", status=Project.Status.ACTIVE,
                description="Garage management: job cards, parts, quotes and invoices for workshops.",
                start_date=self.start, lead=self.admin, created_by=self.admin)
            self.internal = Project.objects.create(
                kind=Project.Kind.INTERNAL, title="Dakdot website and brand refresh", status=Project.Status.ACTIVE,
                description="Our own site, case studies and social media look.", start_date=self.start,
                lead=self.staff, created_by=self.admin)
            mk = lambda product, name, code, months, lines, about: run(  # noqa: E731
                plans.create_plan, self.admin, product=product, name=name, code=code, interval_months=months,
                lines=lines, description=about)
            self.plan = {
                "ds-standard": mk(self.dotscholar, "Standard", "standard", 3,
                                  [line("DotScholar Standard: up to 400 pupils, per term", 450_000)],
                                  "Fees, report cards, SMS to parents."),
                "ds-premium": mk(self.dotscholar, "Premium", "premium", 12,
                                 [line("DotScholar Premium: unlimited pupils, per year", 1_500_000),
                                  line("Parents' app", 300_000, lump=True)], "Everything, plus the parents' app."),
                "gb-starter": mk(self.garagebaker, "Starter", "starter", 1,
                                 [line("Garagebaker Starter: 2 users", 120_000)], "Job cards and invoices."),
                "gb-pro": mk(self.garagebaker, "Pro", "pro", 1,
                             [line("Garagebaker Pro: 10 users, parts stock", 250_000)], "Adds parts stock and reports."),
            }

    def subscriptions_billing(self):
        """Subscribers start on their dates; billing runs day by day like the daily job, and most invoices are
        paid a few days after they are issued (the newest ones are left open)."""
        from apps.billing.models import Invoice
        from apps.billing.services import receipts, subscriptions as subs

        starts = [
            (self.c["Kabira Junior School"], "ds-standard", self.start + timedelta(days=36), "KJS-001", self.bank),
            (self.c["Mukwano Heights Academy"], "ds-premium", self.start + timedelta(days=62), "MHA-002", self.bank),
            (self.c["Bukoto Auto Works"], "gb-starter", self.start + timedelta(days=95), "BAW-001", self.momo),
            (self.c["Entebbe Motor Clinic"], "gb-pro", self.start + timedelta(days=185), "EMC-002", self.momo),
        ]
        pay_from = {}
        for client, plan, start, ref, account in starts:
            with on(start - timedelta(days=3)):
                sub = run(subs.create_subscription, self.finance, client=client, plan=self.plan[plan],
                          start_date=start, auto_issue=True, due_days=14, external_ref=ref)
            pay_from[sub.pk] = account
        day = self.start
        while day <= self.today:
            with on(day, 6):
                subs.bill_due_subscriptions(day)
            day += timedelta(days=1)
        for invoice in Invoice.objects.filter(subscription__isnull=False).order_by("date"):
            paid_on = invoice.date + timedelta(days=5 + invoice.pk % 7)
            if paid_on >= self.today - timedelta(days=10) or (invoice.client.name == "Bukoto Auto Works"
                                                                and invoice.date > self.today - timedelta(days=45)):
                continue  # recent ones open; Bukoto is behind (overdue)
            with on(paid_on, 11):
                run(receipts.record_payment, invoice, self.finance, amount=invoice.total, date=paid_on,
                    account=pay_from[invoice.subscription_id], reference=f"TXN{invoice.pk:05d}",
                    fee=Decimal(1_500) if pay_from[invoice.subscription_id] == self.momo else 0)
        with on(self.start + timedelta(days=40)):
            from apps.finance import services as fin

            run(fin.record_other_income, self.finance, account=self.bank, amount=Decimal(800_000),
                date=self.start + timedelta(days=40), project=self.dotscholar,
                description="DotScholar setup and data import, Kabira Junior School")

    # --- client work ---

    def project(self, client, title, status, start, due=None, about=""):
        from apps.projects.models import Project

        with on(start):
            return Project.objects.create(kind=Project.Kind.CLIENT, client=client, title=title, status=status,
                                          description=about, start_date=start, due_date=due, lead=self.staff,
                                          created_by=self.admin)

    def quote(self, client, project, lines, day, *, decide=None, valid=21):
        from apps.billing.services import quotations as q

        with on(day):
            quotation = run(q.create_quotation, self.staff, client=client, project=project, lines=lines,
                            valid_until=day + timedelta(days=valid))
            quotation = run(q.issue_quotation, quotation, self.staff)
        if decide is not None:
            with on(day + timedelta(days=4)):
                quotation = run(q.decide_quotation, quotation, self.staff, accepted=decide)
        return quotation

    def invoice(self, client, project, lines, day, *, due_days=14, installments=None, quotation=None, issue=True):
        from apps.billing.services import invoices as inv, quotations as q

        with on(day):
            if quotation is not None:
                invoice = run(q.convert_to_invoice, quotation, self.staff)
                if installments:
                    invoice = run(inv.update_invoice, invoice, self.staff, client=client, project=project,
                                  lines=[line(l.description, l.unit_price, l.quantity, l.is_lump_sum)
                                         for l in quotation.lines.all()],
                                  due_date=day + timedelta(days=due_days), installments=installments)
            else:
                invoice = run(inv.create_invoice, self.staff, client=client, project=project, lines=lines,
                              due_date=day + timedelta(days=due_days), installments=installments)
            if issue:
                invoice = run(inv.issue_invoice, invoice, self.finance)
        return invoice

    def pay(self, invoice, day, amount=None, account=None, fee=0):
        from apps.billing.services import receipts

        invoice.refresh_from_db()
        with on(day, 14):
            return run(receipts.record_payment, invoice, self.finance, amount=Decimal(amount or invoice.balance),
                       date=day, account=account or self.bank, reference=f"REF{invoice.pk:05d}{day:%m%d}",
                       fee=Decimal(fee))

    def spend(self, day, amount, category, description, project=None, account=None, payee="", fee=0):
        from apps.finance import services as fin

        with on(day, 16):
            run(fin.record_expense, self.finance, date=day, amount=Decimal(amount), category=self.cat[category],
                description=description, account=account or self.bank, project=project, payee=payee,
                fee=Decimal(fee))

    def client_work(self):
        from apps.projects.models import Project

        S, d = Project.Status, lambda n: self.start + timedelta(days=n)  # noqa: E731

        # Nile Crest Hotel: website, paid in two installments; a brand refresh they declined
        p = self.project(self.c["Nile Crest Hotel"], "Hotel website and booking page", S.COMPLETED, d(10), d(80),
                         "Five-page site with room gallery and a booking enquiry form.")
        q = self.quote(p.client, p, [line("Website design and build (5 pages)", 3_200_000, lump=True),
                                     line("Booking enquiry form", 600_000, lump=True),
                                     line("Hosting, first year", 120_000, 12, note="per month")], d(12), decide=True)
        i = self.invoice(p.client, p, None, d(18), quotation=q, installments=[
            {"label": "Deposit", "due_date": d(25), "percent": Decimal(50)},
            {"label": "On launch", "due_date": d(85), "percent": Decimal(50)}])
        self.pay(i, d(22), amount=i.total / 2)
        self.pay(i, d(84))
        self.spend(d(20), 100_000, "Hosting & domains", "nilecresthotel.com domain", project=p, payee="Namecheap")
        p2 = self.project(self.c["Nile Crest Hotel"], "Brand refresh", S.CANCELLED, d(190),
                          about="New logo and signage; the owners decided to wait.")
        self.quote(p2.client, p2, [line("Identity refresh", 2_500_000, lump=True)], d(192), decide=False)

        # Savanna Roast: identity and packaging (paid in parts), then a launch video
        p = self.project(self.c["Savanna Roast Coffee"], "Brand identity and packaging", S.COMPLETED, d(40), d(110),
                         "Logo, colours, coffee bag and label design.")
        i = self.invoice(p.client, p, [line("Logo and identity system", 2_500_000, lump=True),
                                       line("Coffee bag and label design", 900_000, 2),
                                       line("Business cards (100)", 90_000, 3)], d(60), due_days=21)
        self.pay(i, d(66), amount=2_000_000, account=self.momo, fee=7_500)
        self.pay(i, d(101))
        self.spend(d(95), 270_000, "Printing & production", "Business cards for Savanna Roast", project=p,
                   payee="Kampala Print Hub")
        self.spend(d(96), 20_000, "Transport", "Delivery of printed cards", project=p, account=self.cash)
        p = self.project(self.c["Savanna Roast Coffee"], "Launch video", S.COMPLETED, d(240), d(280),
                         "45-second product video for social media.")
        i = self.invoice(p.client, p, [line("Product launch video (45s)", 2_800_000, lump=True),
                                       line("Cut-downs for Instagram (3)", 150_000, 3)], d(275))
        self.pay(i, d(288))
        self.spend(d(250), 350_000, "Equipment", "Studio lights hire for the coffee shoot", project=p,
                   payee="Lens Hire UG")

        # Bukoto Auto Works: signage and brand, paid
        p = self.project(self.c["Bukoto Auto Works"], "Signage and brand kit", S.COMPLETED, d(70), d(100))
        i = self.invoice(p.client, p, [line("Logo clean-up and brand kit", 1_200_000, lump=True),
                                       line("Pull-up banner", 350_000, 2)], d(98), due_days=7)
        self.pay(i, d(104), account=self.momo, fee=5_000)
        self.spend(d(97), 360_000, "Printing & production", "Two pull-up banners", project=p,
                   payee="Kampala Print Hub")

        # Ssese Tours: booking platform, deposit paid, second part overdue
        p = self.project(self.c["Ssese Tours & Travel"], "Online booking platform", S.ACTIVE, d(250),
                         self.today + timedelta(days=30), "Tours catalogue, availability and mobile money deposits.")
        self.ssese = p
        q = self.quote(p.client, p, [line("Booking platform: design and build", 7_500_000, lump=True),
                                     line("Mobile money payments integration", 1_500_000, lump=True)], d(255),
                       decide=True)
        i = self.invoice(p.client, p, None, d(262), quotation=q, installments=[
            {"label": "Deposit", "due_date": d(269), "percent": Decimal(40)},
            {"label": "Beta release", "due_date": self.today - timedelta(days=4), "percent": Decimal(30)},
            {"label": "Launch", "due_date": self.today + timedelta(days=30), "percent": Decimal(30)}])
        self.pay(i, d(266), amount=i.total * Decimal("0.4"))
        self.spend(d(300), 240_000, "Software & subscriptions", "Payment gateway sandbox and SMS credits",
                   project=p, payee="Flutterwave")

        # Kolo Fashion House: reels package invoiced (not yet due), next month's draft
        p = self.project(self.c["Kolo Fashion House"], "Instagram reels, festive season", S.ACTIVE,
                         self.today - timedelta(days=20), self.today + timedelta(days=25))
        self.invoice(p.client, p, [line("Short reels (15-30s)", 350_000, 6)], self.today - timedelta(days=6),
                     due_days=21)
        self.invoice(p.client, p, [line("Short reels (15-30s), January", 350_000, 4)], self.today - timedelta(days=1),
                     issue=False)
        self.spend(self.today - timedelta(days=12), 90_000, "Transport", "Location shoot transport", project=p,
                   account=self.cash)

        # Lakeview Clinic: a lead with a quotation waiting
        p = self.project(self.c["Lakeview Clinic"], "Clinic website", S.LEAD, self.today - timedelta(days=9))
        self.lakeview = p
        self.quote(p.client, p, [line("Clinic website (6 pages)", 3_600_000, lump=True),
                                 line("Appointment request form", 500_000, lump=True)], self.today - timedelta(days=7),
                   valid=30)

        # Kabira Junior School: a one-off print job besides their subscription, part-paid and overdue
        p = self.project(self.c["Kabira Junior School"], "Term report card printing", S.ACTIVE,
                         self.today - timedelta(days=50))
        i = self.invoice(p.client, p, [line("Report cards, full colour", 2_500, 420),
                                       line("Envelopes", 300, 420)], self.today - timedelta(days=40), due_days=14)
        self.pay(i, self.today - timedelta(days=30), amount=500_000)
        self.spend(self.today - timedelta(days=42), 650_000, "Printing & production", "Report cards print run",
                   project=p, payee="Kampala Print Hub")

    def running_costs(self):
        """Monthly costs: software, internet, hosting for the products, and our own site."""
        day = self.start + timedelta(days=4)
        while day <= self.today:
            self.spend(day, 220_000, "Software & subscriptions", "Figma and Adobe licences", payee="Adobe / Figma")
            self.spend(day + timedelta(days=1), 150_000, "Internet & data", "Office fibre", payee="Roke Telkom")
            self.spend(day + timedelta(days=2), 180_000, "Hosting & domains", "DotScholar servers",
                       project=self.dotscholar, payee="DigitalOcean")
            self.spend(day + timedelta(days=2), 95_000, "Hosting & domains", "Garagebaker servers",
                       project=self.garagebaker, payee="DigitalOcean")
            day = (day.replace(day=1) + timedelta(days=32)).replace(day=5)
        self.spend(self.start + timedelta(days=150), 400_000, "Marketing", "Photo shoot for our case studies",
                   project=self.internal, account=self.momo, fee=2_500)
        self.spend(self.start + timedelta(days=210), 100_000, "Hosting & domains", "dakdot.com renewal",
                   project=self.internal)

    def estimates(self):
        from apps.pricing import services as pricing

        it = self.items
        with on(self.today - timedelta(days=8)):
            est = run(pricing.create_estimate, self.staff, client=self.lakeview.client, project=self.lakeview,
                      title="Clinic website", brief="Six pages, appointment form, hosting for a year.",
                      costs=[{"description": "Designer time", "category": "staff_time", "quantity": 24, "unit": "hour",
                              "unit_cost": it["Designer time"].unit_cost, "cost_item_id": it["Designer time"].pk},
                             {"description": "Developer time", "category": "staff_time", "quantity": 40,
                              "unit": "hour", "unit_cost": it["Developer time"].unit_cost,
                              "cost_item_id": it["Developer time"].pk},
                             {"description": "Website hosting", "category": "recurring", "quantity": 1,
                              "unit": "month", "unit_cost": it["Website hosting"].unit_cost, "months": 12,
                              "cost_item_id": it["Website hosting"].pk}])
            run(pricing.fill_prices, est, self.staff, mode="single")
        with on(self.today - timedelta(days=2)):
            run(pricing.create_estimate, self.staff, client=self.c["Savanna Roast Coffee"],
                title="Festive gift box design", brief="Gift box and card for the December coffee hamper.",
                costs=[{"description": "Designer time", "category": "staff_time", "quantity": 16, "unit": "hour",
                        "unit_cost": it["Designer time"].unit_cost, "cost_item_id": it["Designer time"].pk}])

    def chats(self):
        """A few WhatsApp messages, received the way the webhook stores them (no AI: nothing is sent)."""
        from apps.inbox import services as inbox

        def message(wa_id, name, body, minutes_ago, n):
            moment = timezone.now() - timedelta(minutes=minutes_ago)
            payload = {"object": "whatsapp_business_account", "entry": [{"id": "demo", "changes": [{
                "field": "messages", "value": {
                    "messaging_product": "whatsapp", "metadata": {"phone_number_id": "demo"},
                    "contacts": [{"profile": {"name": name}, "wa_id": wa_id}],
                    "messages": [{"from": wa_id, "id": f"wamid.demo.{n}", "timestamp": str(int(moment.timestamp())),
                                  "type": "text", "text": {"body": body}}]}}]}]}
            with mock.patch("django.utils.timezone.now", return_value=moment):
                run(inbox.receive, payload)

        message("256701223908", "Paul S.", "Hello, please send me our latest DotScholar invoice.", 95, 1)
        message("256761902334", "Joan | Kolo", "Hi! Can we add two more reels before Christmas?", 40, 2)
        message("256786554120", "Peter", "Good afternoon, how much is a logo and business cards?", 12, 3)

    def report(self):
        from apps.billing.models import Invoice, Quotation, Receipt, Subscription
        from apps.clients.models import Client
        from apps.finance.models import Expense
        from apps.projects.models import Project

        self.stdout.write(self.style.SUCCESS(
            f"Demo data ready: {Client.objects.count()} clients, "
            f"{Project.objects.filter(kind='product').count()} products, "
            f"{Project.objects.filter(kind='client').count()} client projects, "
            f"{Subscription.objects.count()} subscriptions, {Quotation.objects.count()} quotations, "
            f"{Invoice.objects.count()} invoices, {Receipt.objects.count()} receipts, "
            f"{Expense.objects.count()} expenses."))
        self.stdout.write(f"Sign in with elijah@dakdot.com (admin), finance@dakdot.com or staff@dakdot.com, "
                          f"password {PASSWORD}")

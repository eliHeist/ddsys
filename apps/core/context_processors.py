from django.conf import settings
from django.urls import reverse

from apps.inbox.selectors import attention_count

from . import permissions as p

# (group title, [(label, url name, icon, allowed roles or None for everyone, exact-match?)])
NAV = [
    ("Work", [
        ("Dashboard", "reports:dashboard", "home", None, True),
        ("Inbox", "inbox:inbox", "chat", None, False),
        ("Social", "social:planner", "camera", None, False),
        ("Clients", "clients:list", "users", None, False),
        ("Projects", "projects:list", "jobs", None, False),
        ("Products", "projects:products", "layers", None, False),
    ]),
    ("Billing", [
        ("Estimates", "pricing:estimates", "calculator", None, False),
        ("Price list", "pricing:price-list", "coins", None, False),
        ("Quotations", "billing:quotations", "file", None, False),
        ("Invoices", "billing:invoices", "receipt", None, False),
        ("Subscriptions", "billing:subscriptions", "repeat", None, False),
        ("Receipts", "billing:receipts", "check", p.MONEY, False),
    ]),
    ("Money", [
        ("Reports", "reports:reports", "pie", p.MONEY, False),
        ("Accounts", "finance:accounts", "cash", p.MONEY, False),
        ("Expenses", "finance:expenses", "box", p.MONEY, False),
        ("Owed back", "finance:loans", "coins", p.MONEY, False),
        ("Transactions", "finance:transactions", "chart", p.MONEY, False),
    ]),
    ("Admin", [
        ("Staff", "core:staff", "users", p.ADMINS, False),
        ("Integrations", "core:integrations", "external", p.ADMINS, False),
        ("API keys", "core:api-keys", "settings", p.ADMINS, False),
        ("Company settings", "core:company", "settings", p.ADMINS, False),
        ("Design", "core:design", "layers", None, False),
    ]),
]

# The header's "+ New" menu: (label, url name, icon, roles or None for everyone)
QUICK_CREATE = [
    ("Invoice", "billing:invoice-new", "receipt", None),
    ("Quotation", "billing:quotation-new", "file", None),
    ("Estimate", "pricing:estimate-new", "calculator", None),
    ("Expense", "finance:expense-new", "box", p.MONEY),
    ("Client", "clients:new", "users", None),
    ("Project", "projects:new", "jobs", None),
    ("Post", "social:post-new", "camera", None),
]


def nav(request):
    """Sidebar items the signed-in staff member may see. Needs no query: request.staff is set by staff_required."""
    staff = getattr(request, "staff", None)
    if staff is None:
        return {}
    everything = staff.user.is_superuser
    groups = []
    for title, items in NAV:
        shown = [
            {"label": label, "url": url, "icon": icon, "exact": exact}
            for label, name, icon, roles, exact in items
            for url in [reverse(name)]
            if everything or roles is None or staff.role in roles
        ]
        if shown:
            groups.append({"title": title, "items": shown})
    # one active item: the longest URL the path starts with (so /projects/products/ is Products, not Projects)
    # a view can say which item it belongs to (request.nav_url), e.g. a product's page lives under /projects/
    path = getattr(request, "nav_url", None) or request.path
    matches = [i for g in groups for i in g["items"]
               if (path == i["url"] if i["exact"] else path.startswith(i["url"]))]
    best = max(matches, key=lambda i: len(i["url"]), default=None)
    for g in groups:
        for i in g["items"]:
            i["active"] = i is best
    for g in groups:  # chats waiting for a person (one small query; templates render in a sync thread)
        for i in g["items"]:
            if i["url"] == reverse("inbox:inbox"):
                i["badge"] = attention_count()
    can = {"money": everything or staff.role in p.MONEY, "admin": everything or staff.role in p.ADMINS}
    quick = [{"label": label, "url": reverse(name), "icon": icon}
             for label, name, icon, roles in QUICK_CREATE if everything or roles is None or staff.role in roles]
    # breadcrumbs: the menu group and item this page is under; base.html adds the page's own title after them
    crumbs = []
    if best:
        group = next(g for g in groups if best in g["items"])
        crumbs = [{"label": group["title"], "url": ""}, {"label": best["label"], "url": best["url"]}]
    from apps.reports.alerts import alerts

    from .templatetags.ui import icon as icon_svg

    palette = [{"label": f"New {q['label'].lower()}", "url": q["url"], "icon": str(icon_svg(q["icon"])), "hint": "Create",
                "kind": "new"} for q in quick]
    palette += [{"label": f"Go to {i['label']}", "url": i["url"], "icon": str(icon_svg(i["icon"])), "hint": g["title"],
                 "kind": "go"} for g in groups for i in g["items"]]

    return {"nav": groups, "can": can, "quick_create": quick, "crumbs": crumbs,
            "crumbs_at_item": bool(best) and best["url"] == request.path,
            "alerts": alerts(staff.role, money=can["money"], admin=can["admin"]), "palette_actions": palette}


def brand(request):
    return {"BRAND": getattr(settings, "BRAND_NAME", "Dakdot")}

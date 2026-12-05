# CLAUDE.md

Guidance for Claude Code (claude.ai/code) in this repository.

Dakdot is the internal system of Dakdot Creations Limited (Kampala): clients, projects, quotations, invoices, receipts and
the money in Dakdot's accounts (bank, mobile money, cash). About four people use it. It follows the layout of
`garagebaker` (same author): async views, sync services, django-cotton-ui, Vite. `TIME_ZONE = Africa/Kampala`, currency UGX.

## Commands

Python deps: **uv** (`pyproject.toml` + `uv.lock`, Python >= 3.14).

```bash
uv sync
copy dakdot\.envtemp dakdot\.env            # then set SECRET_KEY (cp on macOS/Linux)
uv run python manage.py migrate
uv run python manage.py seed_basics         # company settings, Stanbic / MTN MoMo / Cash accounts, expense categories
uv run python manage.py seed_demo           # DEBUG only: a year of demo data (2 products, clients, projects, money); sign-ins in the command
uv run python manage.py createsuperuser
uv run uvicorn dakdot.asgi:application --reload --port 8000

# Tests: name the modules (apps/ has no __init__.py, so bare discovery misses them)
uv run python manage.py test apps.billing.tests apps.reports.test_pages apps.api.tests apps.projects.tests apps.pricing.tests apps.inbox.tests apps.social.tests
```

Frontend (`static/`, pnpm): `pnpm install`, `pnpm dev`, `pnpm build` (just `vite build`). The build goes to `static/dist`,
which Django serves and which is committed. `src/cotton-ui.sources.css` (committed, never edit it) lists the
django-cotton-ui sources for Tailwind: after upgrading django-cotton-ui, regenerate it with `pnpm sources` (runs Django).

New apps: `uv run djs startapp apps.<name>` (djangosetupheist), then fix the URL in `dakdot/appsConfig.py`.

## Architecture

### Apps and URLs
Apps are listed **only** in `dakdot/appsConfig.py`; that list feeds `INSTALLED_APPS` and mounts each app's URLs
(`app/<x>/`, namespaced). `accounts/` (custom email-login `User`, allauth + MFA) sits at the root; the rest are in `apps/`:
`core` (company settings, staff roles, shared helpers and components), `clients`, `projects`, `billing` (quotations,
invoices, receipts), `finance` (accounts, transactions, expenses, transfers), `pricing` (price list, estimates), `inbox` (WhatsApp and Instagram chats), `social` (Instagram post planner), `documents` (PDFs), `reports` (dashboard, search).

### Async views + sync services (the key pattern)
- Views are `async def`. Reads are in each app's `selectors.py` (async ORM). Writes go through `services`
  (`apps/billing/services/{quotations,invoices,receipts}.py`, `apps/finance/services.py`): plain sync functions with
  `@service` (apps/core/async_utils.py) + `@transaction.atomic`, so each runs as one transaction in a worker thread.
  Call `await svc(...)` from views, `svc.sync(...)` from tests and commands.
- Services check roles (`require_role`) and state and raise `ValidationError`; views only parse forms and render.
  `service_errors` turns those errors into a 422 fragment swapped into `#form-errors` (or the dialog).
- `apps/core/http.py`: `staff_required(*roles)` (sets `request.staff`, `request.actor`), `arender`, `form_page`,
  `avalidate`/`asave` (ModelForms touch the DB), `paginate`, `hx_redirect`, `redirect_with_message` (toast after a redirect).
- Roles: `StaffProfile.Role` = admin / finance / staff. Groups in `apps/core/permissions.py`: `ADMINS`, `MONEY`
  (finance + admin: issue invoices, record payments and expenses), `EVERYONE`. Superusers pass everything.

### Documents and money rules
- Numbers: `PREFIX + YY + DD + SEQ(3) + MM` (INV261000111 = 2026, 10th, first of the day, November), from
  `apps/core/mixins/numbering.py`. The number is made from the document's own `date`, inside the insert transaction.
- Quotations and invoices (`billing/models/base_document.py`) start as **drafts**: no number, no date, editable.
  Issuing sets today's date and the number and freezes them. Mistakes are fixed by voiding (keeps the number), never by deleting.
- Lines (`core.models.AbstractLine`): `is_lump_sum` rows ("Binding: 50,000") keep quantity 1 and print "-" for price and qty.
- A **receipt** is the only way client money comes in: `receipts.record_payment` creates the receipt (numbered from the
  payment date), a money-in `finance.Transaction` on the chosen account, and refreshes the invoice's paid amount/status.
  It stores invoice total / previously paid at that moment so reprints never change.
- Fees (mobile money / bank charges) are their own `FEE` transaction on the same account, linked to the receipt,
  expense or transfer they were charged on (`finance.services.record_fee`). A receipt's fee is taken off on the way in:
  the client is still credited the full amount. An expense's fee counts in its project's costs.
- Account balances are never stored: opening balance + valid transactions (`finance.selectors.balances`).
  Transactions are written only by services and voided with their receipt / expense / transfer, never deleted.
- History: `django-simple-history` on clients, projects, quotations, invoices, receipts, accounts and expenses.

### Projects, products and subscriptions
- `Project.kind`: **client** work (has a client; takes only that client's documents), **internal** (Dakdot's own
  work, no client, costs only) or **product** (a product Dakdot owns and sells; no client; needs a `code`).
  Projects page = client + internal; Products page = products. The project page's summary changes per kind.
- Other income (`finance.Transaction`, kind other_income) can carry a `project`, so a product's direct earnings count.
- `billing.Subscription`: a client billed every 1/3/6/12 months from its own lines, for a product plan or a service.
  `services/subscriptions.make_invoice` creates the invoice for `next_invoice_date`..period end (sets
  `Invoice.subscription/period_start/period_end`), issues it if `auto_issue`, and moves the date on.
  **`manage.py bill_subscriptions` must run daily** (cron / Task Scheduler) to bill what has fallen due.
  "Paid through" = latest `paid_until` of its invoices (see installments below).
- `Subscription.external_ref` is the customer's ID inside the product, so the product's app can match its users.
- Products are made with `ProductForm` (name, code, status), client/internal work with `ProjectForm`; the kind is
  fixed at creation (`projects.forms.form_for`).
- `billing.ProductPlan` (+ `PlanLine`): a product's priced plans (`services/plans.py`). A subscription on a plan copies
  its lines and interval when it starts; with no plan it is **custom** (own lines). A plan's new price reaches
  existing subscribers only with `update_subscribers=True`, from their next invoice.
- Paying ahead: `subscriptions.invoice_ahead` makes one invoice for N periods and moves `next_invoice_date` past them.
- Installments (`InvoiceInstallment`: label, due date, amount, optional percent). Any invoice can have a payment
  schedule from the editor ("Pay in installments": e.g. 50% deposit now, balance on delivery;
  `invoices.set_installments`, parts must come to the total). `Subscription.installments` (must divide the
  period's months) makes equal parts on each of its invoices. At issue, parts are re-fitted to the final total. `Invoice.refresh_payments` keeps `due_date` = the first unpaid
  installment (so "overdue" means behind schedule) and `paid_until` = the part of the period paid for, in proportion.
  "Paid through" = max `paid_until`.

### Pricing (apps/pricing)
- `CostItem` = the price list: what we pay per unit and (optional) what we sell at; a selling price must be above
  the cost. `Estimate` = a job's costs (`EstimateCost`: qty × unit cost × months for recurring fees) + overhead % +
  contingency %, and its selling lines (`EstimateLine`, what the client sees).
- Rules in `pricing/calc.py` (margin = profit / price): floor = cost / (1 − `CompanySettings.min_margin_pct`).
  `services.approve_estimate`: at or below cost is refused for everyone; below the floor needs an ADMIN and a
  written reason. Approval freezes `approved_cost` / `approved_price`.
- `make_quotation` creates a draft `Quotation` with `estimate` set; `billing.services.quotations` calls
  `pricing.services.check_quotation_price` on save and issue, so a costed quote never goes below cost, nor below
  the floor unless an admin approved that price. Quotations without an estimate are "Not costed".
- AI draft (`pricing/ai/`): `AI_PROVIDER` anthropic (default, `claude-opus-5-5`) or openai, keys in `.env`. Only the
  brief, the price list and past costed jobs are sent (no client details). Price-list costs override the AI's;
  other lines are marked AI suggestions. The AI never sets prices or approves. Tests use a fake drafter.
- Project page: "Estimated vs actual" from quoted estimates vs expenses (`ExpenseCategory.cost_category` maps
  expenses to cost types).

### Inbox (apps/inbox): WhatsApp (Meta Cloud API) and Instagram DMs (Instagram API with Instagram Login)
- Channels in `inbox/channels/` (`whatsapp.py`, `instagram.py`) share one interface (see `channels/__init__.py`);
  services and views call `channels.get(conv.channel)`, never a channel module directly (templates: WhatsApp only).
- Meta posts both to `inbox:webhook-meta` (`/app/inbox/webhook/meta/`, public, CSRF-exempt), told apart by the
  payload's `object`, trusted only via `X-Hub-Signature-256` with that channel's secret (`META_APP_SECRET` /
  `INSTAGRAM_APP_SECRET`). `services.receive` stores messages once (unique message id), matches WhatsApp numbers to
  clients (`phones.find_client`) and Instagram usernames to `Client.instagram` (`fetch_profile`). Instagram echoes
  (messages typed in the phone app) are stored `from_app` and pause automatic replies.
- Instagram's account is connected with a sign-in button (Integrations > Instagram > Connect, OAuth); the token is
  stored encrypted in `core.ConnectedAccount` and renewed by `process_inbox` before its 60 days run out. PDFs go
  as links Instagram fetches: `core.sharing` signed links (1 hour, `core:shared-file`), built from `SITE_URL`.
  The Instagram API details were written without access to Meta's docs: `channels/instagram.py` marks them (confirm).
- Claude drafts (`ai/replier.py`, structured `ReplyDraft`) from `context.build`: Dakdot's details, the price
  list's selling prices, the chat, and only for a linked client their documents/balances. Never phone numbers,
  emails, TIN, notes, secrets. Drafting waits `DEBOUNCE` (20 s) after the last message.
- A draft goes out on its own only if `services.auto_send_check` passes (code, not the AI): `MESSAGING_AUTO_REPLY`,
  chat not paused (a person sending pauses it 4 h), 24-hour window open, no media to look at, not sensitive, high
  confidence, intent in `AUTO_INTENTS`, unknown numbers only greetings/hours, every amount in the reply found in
  the context, attachments only the client's own issued documents. Otherwise it waits with the reason shown.
- Outside the 24-hour window only approved templates (`whatsapp.templates()`, made in Meta's WhatsApp Manager).
- The webhook follows up in an asyncio task (`INBOX_BACKGROUND_TASKS`, off in tests); the AI call runs off the
  shared DB thread (`adraft_reply`). **`manage.py process_inbox` must run every 1–5 minutes** (Railway cron: every 5) for what that misses.
- Tests: `apps/inbox/tests.py` (Meta = `httpx2.MockTransport` via `whatsapp.transport`, Claude = a fake replier).

### Social (apps/social): the Instagram post planner
- `Post` (brief, caption, hashtags, alt text, `scheduled_at`, status draft / approved / publishing / published /
  failed) + `PostImage` (upload and `prepared`: the JPEG for Instagram, 4:5 to 1.91:1, fitted with white borders
  on request, never cropped: `images.prepare`). One picture = a photo post, 2-10 = a carousel.
- Anyone drafts; MONEY approves (a post speaks for the company). Any change to an approved post sends it back
  to draft. Claude writes the caption from the brief (`ai.py`, `CaptionDraft`): sent Dakdot's details, the price
  list's selling prices and recent captions, never client details; amounts not on the price list or in the brief
  are flagged in its notes. Only the AI call runs off the shared DB thread (`caption_request` / `apply_caption`).
- Publishing (`social/instagram.py`, uses the inbox channel's connection): a container per picture (Instagram
  fetches it from a `core.sharing` link, so `SITE_URL` must be public https), wait for FINISHED, `media_publish`.
  **`manage.py publish_posts` must run every 5 minutes.** A post is claimed (`publishing`) before publishing, so
  it never goes out twice; one interrupted mid-way is marked failed for a person to check, never retried alone.

### Integrations (Admin › Integrations, `apps/core/integrations.py`)
- In-app setup guides for outside services (Claude, WhatsApp; Instagram and X marked "coming later"): steps, every
  setting with where to find it (secrets shown only as set / missing), the webhook URL, and a free "Test connection".
  **A new outside service or setting gets its guide entry here** (and in `.envtemp`).
- Scheduled jobs page: commands call `integrations.job_ran(name)` so the page shows when each last ran.

### API (apps/api, django-ninja)
- Read-only JSON at `/api/v1/` (mounted in `dakdot/urls.py`, outside the appsConfig namespaces so ninja's
  `api-v1:` URL names and docs work). Async endpoints in `apps/api/routers/` (one file per resource), schemas in
  `schemas.py`, querysets in `selectors.py`; every queryset is limited to `request.auth.product`.
- Auth: `Authorization: Bearer dak_<lookup>_<secret>` (`auth.ApiKeyAuth`, async). An `ApiKey` belongs to one product;
  only its SHA-256 is stored; the raw key is shown once when an admin makes it (Admin > API keys, `core:api-keys`).
- Endpoints: `/health` (no key), `/product`, `/customers/{external_ref}/status` (the "may they use it?" check),
  `/subscriptions`, `/invoices` (no drafts), `/invoices/{id}/pdf`, `/receipts`, `/receipts/{id}/pdf`. Lists take
  `limit`/`offset` and `updated_since`.
- Settings: `API_RATE_LIMIT` (per key, default 120/m, counted in the cache: set `CACHE_URL` to Redis with several
  workers), `API_DOCS_ENABLED` (docs at `/api/v1/docs`, admins only), `NINJA_*` pagination, `NINJA_NUM_PROXIES`.
- Tests: `apps/api/tests.py`.

### PDFs
`apps/documents/pdf.py` (the Dakdot look on fpdf2, DM Sans in `documents/fonts/dmsans/`) + `layouts.py` (invoice /
quotation, receipt, client statement). `documents:pdf` serves them inline. Drafts have no PDF.

### Design language (reference: Admin › Design, `core:design`, `/app/settings/design/`)
- From dakdot.com: **black and white are the brand**. Light = ink `#0b0d10` on white, dark = paper `#e9ecef` on ink;
  the primary button is the page's opposite colour. Tokens in `static/src/theme.css` (`bg-surface`, `bg-raised`,
  `border-rule`, `text-fg`, `text-muted`, `text-danger`, `bg-danger-soft`...): never hard-code `bg-white`,
  `red-600`, `dark:` pairs; tokens already follow the mode.
- **Colour means a service**: red development, blue brand design, yellow motion (`--color-service-<code>`), only on
  service tags, filters and charts, always in that order with a legend. **Statuses** have their own muted
  green / amber / red and always carry a word (`<c-status>`); "in play" (issued, active) is an ink outline.
- Inter Tight; pill buttons, inputs, badges, filters (`.segmented`); 12px boxes with hairlines, no shadows (only
  things that float: menus, dialogs, palette, toasts). Motif: **the Dot** (`<c-dot>`): current menu item,
  attention counts, loading, empty states. `<c-logo>` / `<c-logo mark>` is the website's wordmark.
- Shell: collapsible rail (`<c-rail>`, `[` key), breadcrumbs, command palette (Ctrl K / `/`: search + actions),
  "+ New" menu, alerts bell (`reports/alerts.py`). Charts: `apps/core/charts.py` + `<c-chart.stacked>` /
  `<c-chart.share>` (server-drawn SVG, hover tooltips, a table view).
- Services: `projects.Service` (dev / brand / motion, made by a migration), `Project.services` (several).
  Reports (`reports:reports`, MONEY): money figures and income by service, a project's income split equally
  between its services, the rest "Not tagged". Dashboard: Needs attention + Coming up (7 days).
- Signed-out pages use `<c-layout.signin>`; PDFs are ink on white with the wordmark (`documents/assets/dakdot-wordmark.svg`).

### Templates / UI
Templates live **in each app** (`apps/<app>/templates/<app>/`, with `partials/`); keep files small and use components.
Shared pieces are in `apps/core/templates/`: `base.html` (app shell), `cotton/` (`<c-page-header>`, `<c-section>`,
`<c-status>`, `<c-list-toolbar>`, layouts, kit overrides), `core/_ui.html` partials (`#stat`, `#empty`, `#pager`),
`core/_action_dialog.html` (one data-driven dialog: `$dispatch('open-dialog', {...})`), `core/_scripts.html`
(Alpine: `actionDialog`, `lineEditor`). Root `templates/` only overrides allauth pages.
django-cotton-ui notes: Alpine bindings on components need `::`; don't pass `class` to `<c-ui.input>`/`select`/`textarea`.

### Tests
`apps/billing/tests.py` covers the money rules through services; `apps/reports/test_pages.py` renders every page and
PDF with real templates.

"""Setup guides for the outside services Dakdot connects to, shown in the app (Admin > Integrations).

Each guide lists its settings (read from dakdot/.env through django.conf.settings), the steps to get them, and an
optional connection test. Secret values are never shown: only whether they are set. Steps are HTML written here
(not user input); {webhook_url}, {base_dir} and {env_file} are filled in for the page."""
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.utils import timezone


@dataclass
class Setting:
    name: str
    help: str
    secret: bool = False
    required: bool = True
    example: str = ""

    @property
    def value(self):
        return getattr(settings, self.name, "")

    @property
    def is_set(self):
        value = self.value
        return value not in ("", None)

    @property
    def shown(self):
        """What the page may show: secrets only as set / not set."""
        if not self.is_set:
            return ""
        return "set (hidden)" if self.secret else str(self.value)


@dataclass
class Integration:
    slug: str
    name: str
    icon: str
    summary: str
    used_for: str
    settings: list
    steps: list  # (title, html)
    planned: bool = False  # the guide is ready, the feature is not built yet
    webhook: str = ""  # URL name Meta/X call
    test: object = None  # callable -> message; raises ValidationError. Templates get `testable`, never this
    after: str = ""  # html shown under the steps

    @property
    def missing(self):
        return [s for s in self.settings if s.required and not s.is_set]

    @property
    def status(self):
        if self.planned:
            return "planned"
        return "ready" if not self.missing else ("partial" if any(s.is_set for s in self.settings if s.required) else "off")


STATUS_LABELS = {"ready": "Set up", "partial": "Half set up", "off": "Not set up", "planned": "Coming later"}


# --- Connection tests (each makes one cheap, free request) ---

def test_claude():
    import anthropic

    from apps.inbox.ai.replier import model

    if not settings.ANTHROPIC_API_KEY:
        raise ValidationError("ANTHROPIC_API_KEY is empty.")
    client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY, timeout=20.0)
    try:
        info = client.models.retrieve(model())
    except anthropic.AuthenticationError:
        raise ValidationError("Anthropic refused the key. Copy it again from the Console (API keys).")
    except anthropic.NotFoundError:
        raise ValidationError(f"The key works, but the model “{model()}” was not found. Check AI_MODEL.")
    except anthropic.APIConnectionError:
        raise ValidationError("Could not reach Anthropic. Check the server's internet connection.")
    except anthropic.APIStatusError as error:
        raise ValidationError(f"Anthropic answered with an error ({error.status_code}).")
    return f"Connected. Drafts will use {info.display_name or info.id}. (Checking costs nothing.)"


def test_whatsapp():
    from apps.inbox import whatsapp

    info = whatsapp._call("GET", settings.WHATSAPP_PHONE_NUMBER_ID,
                          params={"fields": "display_phone_number,verified_name,quality_rating"}).json()
    message = f"Connected to {info.get('display_phone_number', '?')} ({info.get('verified_name', 'no name yet')})."
    if info.get("quality_rating"):
        message += f" Quality: {info['quality_rating'].lower()}."
    templates = whatsapp.templates()
    message += f" {len(templates)} approved template(s)."
    if not settings.META_APP_SECRET:
        message += " Messages will not arrive until META_APP_SECRET is set (it checks the webhook)."
    return message


# --- Scheduled jobs: each command records when it last ran ---

# (command, how often, crontab on our own server (local time), Railway crontab (UTC, at least 5 minutes apart),
#  late after (the page warns when it has not run for this long), about)
JOBS = [
    ("process_inbox", "Every 1 to 5 minutes", "* * * * *", "*/5 * * * *", timedelta(minutes=15),
     "Inbox catch-up: drafts and media the webhook missed."),
    ("bill_subscriptions", "Once a day, 06:00 Kampala", "0 6 * * *", "0 3 * * *", timedelta(days=2),
     "Makes the invoices for subscriptions that fell due."),
]


def job_ran(name):
    cache.set(f"job-last-run:{name}", timezone.now(), None)


def jobs_status():
    rows = []
    for name, when, cron, railway_cron, late, about in JOBS:
        last = cache.get(f"job-last-run:{name}")
        rows.append({"name": name, "when": when, "cron": cron, "railway_cron": railway_cron, "about": about,
                     "last": last, "ok": bool(last) and timezone.now() - last < late})
    return rows


# --- The guides ---

ENV_HELP = """Settings live in <code>{env_file}</code> on the server (copy <code>dakdot/.envtemp</code> the first
time). On Azure App Service they can go in <em>Configuration › Application settings</em> instead. After changing
them, <strong>restart Dakdot</strong> so it reads them again."""

CLAUDE = Integration(
    slug="claude", name="Claude (AI)", icon="calculator",
    summary="Drafts estimate costs and WhatsApp replies.",
    used_for="“Suggest costs” on estimates and the inbox's drafts. Without it everything else works; those buttons hide.",
    settings=[
        Setting("ANTHROPIC_API_KEY", "The key from the Anthropic Console. Starts with sk-ant-.", secret=True),
        Setting("AI_PROVIDER", "Leave as anthropic.", required=False, example="anthropic"),
        Setting("AI_MODEL", "Empty = Claude Opus 5.5 (best). claude-sonnet-5-5 costs half and is good for most drafts.",
                required=False, example="claude-sonnet-5-5"),
    ],
    steps=[
        ("Make an Anthropic Console account",
         """Go to <a class="link" href="https://console.anthropic.com" target="_blank" rel="noopener">console.anthropic.com</a>
         and sign up with the company email. This is separate from a claude.ai chat account."""),
        ("Buy credits",
         """In <em>Settings › Billing</em>, add a card and buy credits (the minimum is $5; there are no free credits
         and no monthly fee). A virtual dollar card works. At Dakdot's volume, $5 lasts weeks."""),
        ("Set a spending limit",
         """In <em>Settings › Limits</em>, set a monthly limit (e.g. $20) so a mistake can never run up a bill."""),
        ("Create the key",
         """In <em>API keys › Create key</em>, name it “Dakdot server” and copy it straight away (it is shown once).
         Put it in <code>ANTHROPIC_API_KEY</code>. Optionally set <code>AI_MODEL=claude-sonnet-5-5</code> to halve the
         cost. Restart Dakdot."""),
        ("Test it", """Press <em>Test connection</em> on this page. It checks the key and the model without using credits."""),
    ],
    test=test_claude,
)

WHATSAPP = Integration(
    slug="whatsapp", name="WhatsApp", icon="chat",
    summary="Client chats in the Inbox, with Claude's drafts.",
    used_for="The Inbox: receiving and answering WhatsApp messages, sending invoices and receipts as PDFs.",
    webhook="inbox:webhook-meta",
    settings=[
        Setting("META_APP_ID", "Meta app › App settings › Basic › App ID. For your records; Dakdot doesn't need it yet.",
                required=False),
        Setting("META_APP_SECRET", "Meta app › App settings › Basic › App secret (Show). Checks that messages really come from Meta.",
                secret=True),
        Setting("META_WEBHOOK_VERIFY_TOKEN", "Any long random text you make up; type the same in Meta's webhook settings.",
                secret=True, example="dakdot-7f3k29xq"),
        Setting("META_GRAPH_VERSION", "The API version your app shows (top of the API Setup page).", required=False,
                example="v23.0"),
        Setting("WHATSAPP_PHONE_NUMBER_ID", "WhatsApp › API Setup › Phone number ID (a long number, not the phone number)."),
        Setting("WHATSAPP_BUSINESS_ACCOUNT_ID", "WhatsApp › API Setup › WhatsApp Business Account ID. Needed for templates."),
        Setting("WHATSAPP_ACCESS_TOKEN", "A permanent System User token (step 5), not the 24-hour test token.", secret=True),
        Setting("MESSAGING_AUTO_REPLY", "False = every reply waits for a person. Turn on (True) after a trial week.",
                required=False, example="False"),
    ],
    steps=[
        ("Meta Business account and verification",
         """At <a class="link" href="https://business.facebook.com" target="_blank" rel="noopener">business.facebook.com</a>,
         create a business portfolio for Dakdot Creations Limited (or use the one that owns your Facebook Page). Start
         <em>business verification</em> in <em>Settings › Security Center</em>: it asks for company documents and can
         take several days. You can do the next steps meanwhile."""),
        ("A Meta developer app",
         """At <a class="link" href="https://developers.facebook.com/apps" target="_blank" rel="noopener">developers.facebook.com › My Apps</a>,
         <em>Create app</em>, choose the WhatsApp / “Connect with customers through WhatsApp” use case (or type
         <em>Business</em>) and link it to the business portfolio. In <em>App settings › Basic</em> copy the
         <strong>App ID</strong> → <code>META_APP_ID</code> and the <strong>App secret</strong> →
         <code>META_APP_SECRET</code>. Add a privacy policy URL there too (needed to put the app live)."""),
        ("Try it with Meta's test number",
         """In the app, open <em>WhatsApp › API Setup</em>. Meta gives a free test number. Copy the
         <strong>Phone number ID</strong> → <code>WHATSAPP_PHONE_NUMBER_ID</code> and the <strong>WhatsApp Business
         Account ID</strong> → <code>WHATSAPP_BUSINESS_ACCOUNT_ID</code>. Add your own phone under “To” so the test
         number may message it."""),
        ("Add Dakdot's real number",
         """When ready, <em>API Setup › Add phone number</em>: the display name (Dakdot Creations, approved by Meta)
         and the new number, verified by SMS or a call. The number must not be in use on the WhatsApp or WhatsApp
         Business phone app (delete that account first, or use a new SIM). Its own Phone number ID replaces the test
         one in <code>WHATSAPP_PHONE_NUMBER_ID</code>. Add a payment method in WhatsApp Manager: templates sent
         after the 24-hour window are charged by Meta per message."""),
        ("A permanent access token",
         """In <em>Business settings › Users › System users</em>, add a system user (role Admin). <em>Assign
         assets</em>: the app (full control) and the WhatsApp account (full control). Then <em>Generate new token</em>
         for the app, expiry <strong>Never</strong>, with the permissions <code>whatsapp_business_messaging</code> and
         <code>whatsapp_business_management</code>. Copy it → <code>WHATSAPP_ACCESS_TOKEN</code>. (The token on the
         API Setup page expires after 24 hours: don't use it here.)"""),
        ("Your verify token, then restart",
         """Make up a long random text for <code>META_WEBHOOK_VERIFY_TOKEN</code>. Save the settings and restart
         Dakdot. <em>Test connection</em> on this page should now show the number."""),
        ("Point Meta's webhook at Dakdot",
         """In the app, <em>WhatsApp › Configuration › Webhook › Edit</em>: Callback URL
         <code>{webhook_url}</code> and the same verify token. <em>Verify and save</em> (Dakdot must be online on
         https for this). Then under <em>Webhook fields</em>, <strong>subscribe to messages</strong>. If messages
         from real phones don't arrive, switch the app to <em>Live</em> at the top of the app dashboard."""),
        ("Templates for after 24 hours",
         """WhatsApp only lets you write first, or answer after 24 hours, with an approved template. In
         <em>WhatsApp Manager › Message templates › Create</em>, category <em>Utility</em>, e.g. name
         <code>invoice_ready</code>: “Hello {{1}}, your invoice {{2}} from Dakdot Creations is ready. Reply here with
         any questions.” Approved templates appear in the Inbox when a chat is past 24 hours."""),
        ("The catch-up job",
         """Schedule <code>process_inbox</code> to run every few minutes (on Railway: every 5; see <a class="link" href="{jobs_url}">Scheduled
         jobs</a>). The webhook does the work itself; this catches anything missed after a restart."""),
        ("Try it, then switch on automatic replies",
         """Message the number from your phone: it appears in the Inbox and Claude drafts a reply (if Claude is set
         up). Read the drafts for a week with <code>MESSAGING_AUTO_REPLY=False</code>. When you trust them, set it to
         <code>True</code> and restart: routine replies then go out on their own, sensitive ones still wait."""),
    ],
    test=test_whatsapp,
)

INSTAGRAM = Integration(
    slug="instagram", name="Instagram", icon="camera", planned=True,
    summary="Instagram DMs in the Inbox and scheduled posts. Not built yet: these steps get the account ready.",
    used_for="Later: Instagram DMs beside WhatsApp, and posting from the social media planner.",
    settings=[
        Setting("FACEBOOK_PAGE_ID", "The Facebook Page linked to the Instagram account (Page › About › Page ID)."),
        Setting("INSTAGRAM_ACCOUNT_ID", "The Instagram professional account's ID (shown in the Meta app once linked)."),
        Setting("INSTAGRAM_ACCESS_TOKEN", "A System User token with the Instagram permissions; can be the WhatsApp one.",
                secret=True),
    ],
    steps=[
        ("Make the Instagram account a Business account",
         """In the Instagram app: <em>Settings › Account type and tools › Switch to professional account ›
         Business</em>."""),
        ("Link it to Dakdot's Facebook Page",
         """In the Page's settings (<em>Linked accounts › Instagram</em>) connect the account. Both must belong to the
         same Meta business portfolio as the WhatsApp app."""),
        ("Add Instagram to the same Meta app",
         """In the developer app, add the Instagram product. When the feature is built, the system user gets the
         permissions <code>instagram_basic</code>, <code>instagram_content_publish</code>,
         <code>instagram_manage_messages</code>, <code>pages_show_list</code>, <code>pages_read_engagement</code>,
         which need Meta's app review."""),
    ],
)

X = Integration(
    slug="x", name="X (Twitter)", icon="send", planned=True,
    summary="Scheduled posts and DMs on X. Not built yet: these steps get the account ready.",
    used_for="Later: posting from the social media planner, and X DMs in the Inbox.",
    settings=[
        Setting("X_API_KEY", "App › Keys and tokens › API Key.", secret=True),
        Setting("X_API_SECRET", "App › Keys and tokens › API Key Secret.", secret=True),
        Setting("X_ACCESS_TOKEN", "Access Token for Dakdot's X account (read and write, plus Direct Messages).", secret=True),
        Setting("X_ACCESS_TOKEN_SECRET", "The Access Token's secret.", secret=True),
        Setting("X_BEARER_TOKEN", "App › Keys and tokens › Bearer Token.", secret=True, required=False),
    ],
    steps=[
        ("A developer account",
         """Sign in as Dakdot's X account at <a class="link" href="https://developer.x.com" target="_blank"
         rel="noopener">developer.x.com</a> and apply. Check the current API plans: posting works on the lowest plan,
         but reading and answering DMs automatically needs a paid one."""),
        ("An app with the right access",
         """Create a project and an app. In <em>User authentication settings</em> set permissions to <em>Read and
         write and Direct message</em> <strong>before</strong> generating the access token (a token made earlier keeps
         the old permissions)."""),
        ("Generate the keys", """In <em>Keys and tokens</em>, generate them and keep them for the settings above."""),
    ],
)

INTEGRATIONS = [CLAUDE, WHATSAPP, INSTAGRAM, X]


def get(slug):
    return next((i for i in INTEGRATIONS if i.slug == slug), None)

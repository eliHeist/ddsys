from django.core.management.base import BaseCommand

from apps.core.integrations import job_ran
from apps.inbox.services import process_pending


class Command(BaseCommand):
    help = ("Inbox catch-up: download media, draft (and maybe send) replies that are due, mark sends WhatsApp never "
            "confirmed. Run every 1 to 5 minutes (cron, Railway cron service); the webhook does most of this itself.")

    def handle(self, *args, **options):
        done = process_pending()
        job_ran("process_inbox")
        self.stdout.write(f"{done['drafts']} draft(s), {done['media']} file(s), {done['stuck']} unconfirmed send(s), "
                          f"{done['errors']} error(s), {done['left']} left for the next run.")

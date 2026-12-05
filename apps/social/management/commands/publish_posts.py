from django.core.management.base import BaseCommand

from apps.core.integrations import job_ran
from apps.social import services


class Command(BaseCommand):
    help = "Publish approved posts whose time has come. Run every 5 minutes (Railway cron: */5 * * * *)."

    def handle(self, *args, **options):
        posts = services.publish_due()
        job_ran("publish_posts")
        for post in posts:
            line = f"{post.status}: {post.title}" + (f" ({post.error})" if post.error else "")
            self.stdout.write(self.style.SUCCESS(line) if post.status == "published" else self.style.WARNING(line))
        if not posts:
            self.stdout.write("Nothing due.")

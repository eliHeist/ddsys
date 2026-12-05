import io
import json
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

import httpx2
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.core.models import ConnectedAccount, StaffProfile
from apps.inbox.channels import instagram as ig_channel
from apps.inbox.tests import make_user
from apps.pricing.models import CostItem

from . import ai, images, instagram, services
from .models import Post

MEDIA = tempfile.mkdtemp(prefix="dakdot-social-tests-")


def picture(width=1080, height=1080, name="p.png", mode="RGB"):
    out = io.BytesIO()
    Image.new(mode, (width, height), "red").save(out, "PNG")
    return SimpleUploadedFile(name, out.getvalue(), content_type="image/png")


class FakeWriter:
    def __init__(self, caption="New A5 notebooks with your logo, UGX 15,000 each. DM us to order!"):
        self.caption_text, self.seen = caption, None

    def caption(self, brief, ctx):
        self.seen = ctx
        return ai.CaptionDraft(caption=self.caption_text, hashtags=["#Kampala", "printing", "#Notebooks"],
                               alt_text="A stack of red notebooks", best_time="Tuesday 7 pm",
                               notes=["Take a photo of the notebooks"])

    def ideas(self, count, ctx):
        return ai.Ideas(ideas=[ai.PostIdea(brief="Back-to-school notebooks", why="School term starts")])


class FakeInstagram:
    """Meta's publishing endpoints: containers, status, publish, permalink."""

    def __init__(self, status="FINISHED", fail_publish=False):
        self.status, self.fail_publish, self.calls, self.count = status, fail_publish, [], 0

    def __call__(self, request):
        path = request.url.path
        form = dict(httpx2.QueryParams(request.content.decode())) if request.content else {}
        self.calls.append((request.method, path, form))
        if path.endswith("/me/media") and request.method == "POST":
            self.count += 1
            return httpx2.Response(200, json={"id": f"c{self.count}"})
        if path.endswith("/me/media_publish"):
            if self.fail_publish:
                return httpx2.Response(400, json={"error": {"message": "Media could not be fetched"}})
            return httpx2.Response(200, json={"id": "m99"})
        if path.endswith("/me/content_publishing_limit"):
            return httpx2.Response(200, json={"data": [{"quota_usage": 3, "config": {"quota_total": 100}}]})
        if path.endswith("/m99"):
            return httpx2.Response(200, json={"permalink": "https://www.instagram.com/p/abc/"})
        if "/c" in path:
            return httpx2.Response(200, json={"status_code": self.status, "status": self.status})
        return httpx2.Response(404, json={"error": {"message": "unknown"}})


@override_settings(MEDIA_ROOT=MEDIA, SITE_URL="https://dakdot.test", INSTAGRAM_APP_ID="ig-app",
                   INSTAGRAM_APP_SECRET="ig-secret")
class SocialTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.staff = make_user(StaffProfile.Role.STAFF, "staff@dakdot.com")
        self.finance = make_user(StaffProfile.Role.FINANCE, "finance@dakdot.com")
        self.meta = FakeInstagram()
        ig_channel.transport = httpx2.MockTransport(self.meta)
        self.addCleanup(setattr, ig_channel, "transport", None)
        self.addCleanup(setattr, instagram, "POLL_SECONDS", instagram.POLL_SECONDS)
        instagram.POLL_SECONDS = 0
        acct = ConnectedAccount(provider="instagram", account_id="1789", username="dakdot.creations",
                                expires_at=timezone.now() + timedelta(days=50))
        acct.token = "long-token"
        acct.save()
        CostItem.objects.create(name="A5 notebook", unit="piece", unit_cost=Decimal("8000"), sell_price=Decimal("15000"))

    def post(self, *, images_=1, approve=False, when=None, **data):
        post = services.save_post.sync(self.staff, Post(), {"brief": "Notebooks", "caption": "Our notebooks",
                                                            "scheduled_at": when or timezone.now() - timedelta(minutes=1),
                                                            **data})
        if images_:
            services.add_images.sync(self.staff, post, [picture(name=f"p{n}.png") for n in range(images_)])
        if approve:
            post = services.approve.sync(self.finance, post)
        return Post.objects.get(pk=post.pk)

    # --- Pictures ---

    def test_pictures_become_jpeg_and_ratio_is_checked(self):
        jpeg, width, height = images.prepare(picture(2000, 2000, mode="RGBA"))
        self.assertTrue(jpeg.name.endswith(".jpg"))
        self.assertEqual((width, height), (images.LONGEST, images.LONGEST))
        self.assertEqual(Image.open(jpeg).format, "JPEG")
        with self.assertRaisesMessage(ValidationError, "too tall"):
            images.prepare(picture(500, 1000))
        jpeg, width, height = images.prepare(picture(500, 1000), fit=True)  # white borders: 4:5
        self.assertAlmostEqual(width / height, 0.8, places=2)
        with self.assertRaisesMessage(ValidationError, "too wide"):
            images.prepare(picture(2000, 500))
        with self.assertRaises(ValidationError):
            images.prepare(SimpleUploadedFile("x.png", b"not a picture"))

    def test_image_order(self):
        post = self.post(images_=3)
        first, second, third = post.images.all()
        services.move_image.sync(self.staff, third, -1)
        self.assertEqual([i.pk for i in post.images.all()], [first.pk, third.pk, second.pk])
        services.remove_image.sync(self.staff, first)
        self.assertEqual(list(post.images.values_list("order", flat=True)), [1, 2])

    # --- Rules ---

    def test_caption_limits_and_hashtags(self):
        post = self.post(images_=0, hashtags="kampala, #printing")
        self.assertEqual(post.hashtags, "#kampala #printing")
        self.assertEqual(post.full_caption, "Our notebooks\n\n#kampala #printing")
        with self.assertRaisesMessage(ValidationError, "2,200"):
            services.save_post.sync(self.staff, post, {"caption": "x" * 2200})
        with self.assertRaisesMessage(ValidationError, "hashtags"):
            services.save_post.sync(self.staff, post, {"hashtags": " ".join(f"#t{n}" for n in range(31))})

    def test_approval_needs_money_role_and_a_picture(self):
        post = self.post(images_=0)
        with self.assertRaisesMessage(ValidationError, "permission"):
            services.approve.sync(self.staff, post)
        with self.assertRaisesMessage(ValidationError, "picture"):
            services.approve.sync(self.finance, post)
        services.add_images.sync(self.staff, post, [picture()])
        post = services.approve.sync(self.finance, post)
        self.assertEqual((post.status, post.approved_by), ("approved", self.finance))

    def test_editing_an_approved_post_needs_approval_again(self):
        post = self.post(approve=True)
        post = services.save_post.sync(self.staff, post, {"caption": "Changed"})
        self.assertEqual((post.status, post.approved_by), ("draft", None))
        post = services.approve.sync(self.finance, post)
        services.add_images.sync(self.staff, post, [picture()])
        self.assertEqual(Post.objects.get(pk=post.pk).status, "draft")

    def test_published_posts_cannot_change(self):
        post = self.post(approve=True)
        services.publish_due()
        post.refresh_from_db()
        for call in (lambda: services.save_post.sync(self.staff, post, {"caption": "x"}),
                     lambda: services.delete_post.sync(self.staff, post),
                     lambda: services.add_images.sync(self.staff, post, [picture()])):
            with self.assertRaises(ValidationError):
                call()

    # --- Claude ---

    def test_claude_writes_the_caption(self):
        writer = FakeWriter()
        post = self.post(images_=0)
        with mock.patch.object(ai, "get_writer", return_value=writer):
            post = services.write_caption(self.staff, post)
        self.assertIn("A5 notebook: UGX 15,000 per piece", writer.seen)  # the price list's selling price
        self.assertNotIn("8,000", writer.seen)  # never what it costs us
        self.assertEqual(post.hashtags, "#Kampala #printing #Notebooks")
        self.assertEqual((post.source, post.alt_text), ("ai", "A stack of red notebooks"))
        self.assertIn("Best time: Tuesday 7 pm", post.ai_notes)
        self.assertNotIn("Check these amounts", post.ai_notes)

    def test_invented_amounts_are_flagged(self):
        post = self.post(images_=0)
        with mock.patch.object(ai, "get_writer", return_value=FakeWriter("Big sale: notebooks now UGX 9,000!")):
            post = services.write_caption(self.staff, post)
        self.assertIn("Check these amounts", post.ai_notes)
        self.assertIn("9,000", post.ai_notes)
        post = services.save_post.sync(self.staff, post, {"brief": "Notebook sale at 9,000 this week"})
        with mock.patch.object(ai, "get_writer", return_value=FakeWriter("Big sale: notebooks now UGX 9,000!")):
            post = services.write_caption(self.staff, post)  # the brief gave it: fine
        self.assertNotIn("Check these amounts", post.ai_notes)

    # --- Publishing ---

    def test_publishes_one_picture_when_due(self):
        later = self.post(approve=True, when=timezone.now() + timedelta(hours=2))
        draft = self.post()
        post = self.post(approve=True)
        call_command("publish_posts", stdout=io.StringIO())
        post.refresh_from_db()
        self.assertEqual((post.status, post.external_id, post.permalink),
                         ("published", "m99", "https://www.instagram.com/p/abc/"))
        self.assertEqual(Post.objects.get(pk=later.pk).status, "approved")  # not yet
        self.assertEqual(Post.objects.get(pk=draft.pk).status, "draft")  # never without approval
        container = next(form for method, path, form in self.meta.calls if path.endswith("/me/media"))
        self.assertEqual(container["caption"], "Our notebooks")
        self.assertTrue(container["image_url"].startswith("https://dakdot.test/app/settings/shared/"))
        response = self.client.get(container["image_url"].removeprefix("https://dakdot.test"))  # Instagram fetches it
        self.assertEqual((response.status_code, response["Content-Type"]), (200, "image/jpeg"))
        call_command("publish_posts", stdout=io.StringIO())  # never twice
        self.assertEqual(sum(path.endswith("/media_publish") for _, path, _ in self.meta.calls), 1)

    def test_carousel(self):
        post = self.post(images_=3, approve=True)
        services.publish_due()
        containers = [form for method, path, form in self.meta.calls if path.endswith("/me/media")]
        self.assertEqual([c.get("is_carousel_item") for c in containers[:3]], ["true"] * 3)
        self.assertEqual((containers[3]["media_type"], containers[3]["children"]), ("CAROUSEL", "c1,c2,c3"))
        self.assertEqual(Post.objects.get(pk=post.pk).status, "published")

    def test_failure_is_kept_and_can_be_retried(self):
        self.meta.fail_publish = True
        post = self.post(approve=True)
        services.publish_due()
        post.refresh_from_db()
        self.assertEqual(post.status, "failed")
        self.assertIn("Media could not be fetched", post.error)
        services.publish_due()  # a failed post is not tried on its own
        self.assertEqual(sum(path.endswith("/media_publish") for _, path, _ in self.meta.calls), 1)
        self.meta.fail_publish = False
        post = services.publish_now(self.finance, post)
        self.assertEqual(post.status, "published")

    def test_picture_instagram_could_not_take(self):
        self.meta.status = "ERROR"
        post = self.post(approve=True)
        services.publish_due()
        post.refresh_from_db()
        self.assertEqual(post.status, "failed")
        self.assertIn("SITE_URL", post.error)

    def test_interrupted_publish_is_not_repeated(self):
        post = self.post(approve=True)
        Post.objects.filter(pk=post.pk).update(status="publishing", updated_at=timezone.now() - timedelta(hours=1))
        services.publish_due()
        post.refresh_from_db()
        self.assertEqual(post.status, "failed")
        self.assertIn("Check Instagram", post.error)
        self.assertFalse(any(path.endswith("/media_publish") for _, path, _ in self.meta.calls))

    def test_publish_now_needs_money_role(self):
        post = self.post(approve=True, when=timezone.now() + timedelta(days=1))
        with self.assertRaisesMessage(ValidationError, "permission"):
            services.publish_now(self.staff, post)
        self.assertEqual(services.publish_now(self.finance, post).status, "published")

    def test_publishing_limit(self):
        self.assertEqual(instagram.publishing_limit(), (3, 100))

    # --- Pages ---

    def test_pages(self):
        self.client.force_login(self.finance)
        post = self.post(approve=True, when=timezone.now() + timedelta(days=1))
        self.assertContains(self.client.get(reverse("social:planner")), post.title)
        self.assertContains(self.client.get(reverse("social:planner"), {"view": "list"}), post.title)
        self.assertContains(self.client.get(reverse("social:planner"), {"view": "list", "status": "published"}), "No posts")
        page = self.client.get(reverse("social:post", args=[post.pk]))
        self.assertContains(page, "Publish now")
        self.assertContains(page, "Back to draft")
        response = self.client.get(reverse("social:post-new"), {"day": "2030-01-15"})
        new = Post.objects.latest("pk")
        self.assertEqual(response["Location"], reverse("social:post", args=[new.pk]))
        self.assertEqual(timezone.localtime(new.scheduled_at).strftime("%Y-%m-%d %H:%M"), "2030-01-15 19:00")
        self.assertContains(self.client.get(reverse("social:post", args=[new.pk])), "Add pictures")
        response = self.client.post(reverse("social:post-save", args=[new.pk]),
                                    {"brief": "b", "caption": "Hello", "hashtags": "#a", "alt_text": "",
                                     "scheduled_at": "2030-01-16T18:30"})
        self.assertEqual(response.status_code, 302)
        new.refresh_from_db()
        self.assertEqual((new.caption, timezone.localtime(new.scheduled_at).hour), ("Hello", 18))
        response = self.client.post(reverse("social:post-images", args=[new.pk]), {"images": [picture(), picture()]})
        self.assertEqual((response.status_code, new.images.count()), (302, 2))
        with mock.patch.object(ai, "get_writer", return_value=FakeWriter()):
            self.assertContains(self.client.post(reverse("social:ideas")), "Back-to-school notebooks")
        self.client.post(reverse("social:idea-draft"), {"brief": "Back-to-school notebooks"})
        self.assertTrue(Post.objects.filter(brief="Back-to-school notebooks").exists())

    def test_staff_cannot_approve_through_the_page(self):
        self.client.force_login(self.staff)
        post = self.post()
        self.assertEqual(self.client.post(reverse("social:post-approve", args=[post.pk])).status_code, 403)
        self.assertNotContains(self.client.get(reverse("social:post", args=[post.pk])),
                               reverse("social:post-approve", args=[post.pk]))

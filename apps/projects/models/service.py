from django.db import models


class Service(models.Model):
    """One of Dakdot's services. A project or product can be tagged with several; income and charts are split by
    them. Each has its brand colour (static/src/theme.css: --color-service-<code>): dev red, brand blue, motion
    yellow. Made by a migration; the codes are fixed, the names can change."""

    DEVELOPMENT, BRAND, MOTION = "dev", "brand", "motion"

    code = models.SlugField(max_length=20, unique=True)
    name = models.CharField(max_length=60)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ("sort_order", "name")

    def __str__(self):
        return self.name

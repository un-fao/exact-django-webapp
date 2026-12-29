from django.conf import settings
from django.db import models


class BiodiversityMap(models.Model):
    """The one biodiversity map of a project. The API stores the file and never looks inside it."""

    project = models.OneToOneField("api.Project", on_delete=models.CASCADE, related_name="biodiversity_map")
    file = models.BinaryField()
    revision = models.PositiveIntegerField()
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")

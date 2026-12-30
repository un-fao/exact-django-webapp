from django.db import models


class ReleaseNote(models.Model):
    month = models.DateField(unique=True, help_text="Any day of the release month. It is saved as the first of the month.")
    summary = models.TextField(blank=True)

    class Meta:
        ordering = ["-month"]

    def __str__(self):
        return f"{self.month:%m/%Y}"


class Change(models.Model):
    class Kind(models.TextChoices):
        NEW = "new"
        IMPROVED = "improved"
        FIXED = "fixed"

    release_note = models.ForeignKey(ReleaseNote, on_delete=models.CASCADE, related_name="changes")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    text = models.TextField(help_text="Plain text.")

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.text

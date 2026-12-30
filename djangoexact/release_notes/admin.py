from django import forms
from django.contrib import admin
from unfold.admin import ModelAdmin, TabularInline

from .models import Change, ReleaseNote


class ReleaseNoteForm(forms.ModelForm):
    def clean_month(self):
        # Runs before the unique check, so a repeated month is a form error.
        return self.cleaned_data["month"].replace(day=1)


class ChangeInline(TabularInline):
    model = Change
    extra = 0
    min_num = 1

    def get_formset(self, request, obj=None, **kwargs):
        return super().get_formset(request, obj, validate_min=True, **kwargs)


@admin.register(ReleaseNote)
class ReleaseNoteAdmin(ModelAdmin):
    form = ReleaseNoteForm
    inlines = [ChangeInline]
    list_display = ["month", "summary"]

    def has_add_permission(self, request):
        # Without permission on changes Django drops their rows, and the "at least one change" check with them.
        return super().has_add_permission(request) and request.user.has_perm("release_notes.add_change")

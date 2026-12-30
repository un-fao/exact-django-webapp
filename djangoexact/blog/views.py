from django.shortcuts import redirect, render

from release_notes.models import ReleaseNote


def home(request):
    return render(request, "blog_home.html", {"release_notes": ReleaseNote.objects.prefetch_related("changes")})


def post_detail(request, slug):
    # Each post used to have its own page; the list now shows everything.
    return redirect("home")

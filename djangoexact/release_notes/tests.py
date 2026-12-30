import contextlib
import io
from datetime import date, datetime, timezone
from importlib import import_module

from django.apps import apps
from django.contrib import admin
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APITestCase

from api.models import CustomUser
from blog.models import Post

from .models import ReleaseNote

copy_posts = import_module("release_notes.migrations.0001_initial").copy_posts

LIST_URL = "/api/release-notes/"


def create_note(month, *changes, summary=""):
    note = ReleaseNote.objects.create(month=month, summary=summary)
    for kind, text in changes:
        note.changes.create(kind=kind, text=text)
    return note


def stored_notes():
    return {note.month: [(change.kind, change.text) for change in note.changes.all()] for note in ReleaseNote.objects.all()}


class ReleaseNoteApiTests(APITestCase):
    def setUp(self):
        self.older = create_note(date(2026, 11, 1), ("improved", "Faster reports."), summary="Autumn release")
        self.newer = create_note(date(2026, 12, 1), ("new", "Added maps."), ("fixed", "Fixed <b> in names."))
        self.detail_url = f"{LIST_URL}{self.newer.pk}/"

    def test_anyone_reads_the_notes_newest_first_even_with_a_rejected_token(self):
        new, fixed = self.newer.changes.all()
        newer = {
            "id": self.newer.pk,
            "month": "2026-12-01",
            "summary": "",
            "changes": [
                {"id": new.pk, "kind": "new", "text": "Added maps."},
                {"id": fixed.pk, "kind": "fixed", "text": "Fixed <b> in names."},
            ],
        }
        older = {
            "id": self.older.pk,
            "month": "2026-11-01",
            "summary": "Autumn release",
            "changes": [{"id": self.older.changes.get().pk, "kind": "improved", "text": "Faster reports."}],
        }
        for headers in ({}, {"authorization": "Bearer expired-token"}):
            for url, expected in ((LIST_URL, [newer, older]), (self.detail_url, newer)):
                with self.subTest(url=url, headers=headers):
                    response = self.client.get(url, headers=headers)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json(), expected)

    def test_no_notes_is_an_empty_list_and_an_unknown_note_is_404(self):
        ReleaseNote.objects.all().delete()
        self.assertEqual(self.client.get(LIST_URL).json(), [])
        self.assertEqual(self.client.get(self.detail_url).status_code, 404)

    def test_nobody_can_write(self):
        before = stored_notes()
        body = {"month": "2027-01-01", "summary": "x", "changes": []}
        users = {
            "anonymous": None,
            "plain": CustomUser.objects.create_user(email="plain@example.com"),
            "staff": CustomUser.objects.create_user(email="staff@example.com", is_staff=True, is_superuser=True),
        }
        for name, user in users.items():
            self.client.force_authenticate(user)
            with self.subTest(user=name):
                self.assertEqual(self.client.post(LIST_URL, body, format="json").status_code, 405)
                self.assertEqual(self.client.put(self.detail_url, body, format="json").status_code, 405)
                self.assertEqual(self.client.patch(self.detail_url, body, format="json").status_code, 405)
                self.assertEqual(self.client.delete(self.detail_url).status_code, 405)
        self.assertEqual(stored_notes(), before)

    def test_the_list_costs_the_same_queries_for_any_number_of_notes(self):
        for month in range(1, 7):
            create_note(date(2026, month, 1), ("new", "One"), ("fixed", "Two"))
        with self.assertNumQueries(2):
            self.assertEqual(len(self.client.get(LIST_URL).json()), 8)

    def test_the_swagger_schema_includes_the_endpoint(self):
        response = self.client.get("/api/swagger/?format=openapi")
        self.assertEqual(response.status_code, 200)
        self.assertIn("/release-notes/", response.json()["paths"])


class ReleaseNoteAdminTests(TestCase):
    add_url = "/admin/release_notes/releasenote/add/"

    def setUp(self):
        self.client.force_login(CustomUser.objects.create_user(email="admin@example.com", is_staff=True, is_superuser=True))

    def form(self, month, *changes, stored=0):
        data = {"month": month, "summary": "", "changes-TOTAL_FORMS": len(changes), "changes-INITIAL_FORMS": stored}
        for index, change in enumerate(changes):
            data.update({f"changes-{index}-{field}": value for field, value in change.items()})
        return data

    def test_a_mid_month_day_is_saved_as_the_first_of_the_month(self):
        response = self.client.post(
            self.add_url,
            self.form("2026-12-15", {"kind": "new", "text": "Added maps."}, {"kind": "fixed", "text": "Fixed names."}),
        )
        self.assertRedirects(response, reverse("admin:release_notes_releasenote_changelist"))
        self.assertEqual(stored_notes(), {date(2026, 12, 1): [("new", "Added maps."), ("fixed", "Fixed names.")]})

    def test_a_repeated_month_is_a_form_error(self):
        create_note(date(2026, 12, 1), ("new", "Added maps."))
        response = self.client.post(self.add_url, self.form("2026-12-20", {"kind": "new", "text": "Again."}))
        self.assertContains(response, "Release note with this Month already exists.")
        self.assertEqual(stored_notes(), {date(2026, 12, 1): [("new", "Added maps.")]})

    def test_an_invalid_month_is_a_form_error(self):
        response = self.client.post(self.add_url, self.form("soon", {"kind": "new", "text": "Added maps."}))
        self.assertContains(response, "Enter a valid date.")

    def test_a_note_without_changes_is_refused(self):
        response = self.client.post(self.add_url, self.form("2026-12-15"))
        self.assertContains(response, "Please submit at least 1 form.")
        self.assertFalse(ReleaseNote.objects.exists())

    def test_the_last_change_of_a_note_cannot_be_deleted(self):
        note = create_note(date(2026, 12, 1), ("new", "Added maps."))
        change = {"id": note.changes.get().pk, "release_note": note.pk, "kind": "new", "text": "Added maps.", "DELETE": "on"}
        response = self.client.post(
            reverse("admin:release_notes_releasenote_change", args=[note.pk]), self.form("2026-12-01", change, stored=1)
        )
        self.assertContains(response, "Please submit at least 1 form.")
        self.assertEqual(note.changes.count(), 1)

    def test_adding_a_note_needs_permission_on_its_changes_too(self):
        editor = CustomUser.objects.create_user(email="editor@example.com", is_staff=True)
        editor.user_permissions.add(Permission.objects.get(codename="add_releasenote"))
        self.client.force_login(editor)
        self.assertEqual(self.client.post(self.add_url, self.form("2026-12-15")).status_code, 403)
        self.assertFalse(ReleaseNote.objects.exists())

        editor.user_permissions.add(Permission.objects.get(codename="add_change", content_type__app_label="release_notes"))
        self.client.post(self.add_url, self.form("2026-12-15", {"kind": "new", "text": "Added maps."}))
        self.assertEqual(stored_notes(), {date(2026, 12, 1): [("new", "Added maps.")]})

    def test_the_old_blog_posts_are_not_in_the_admin(self):
        self.assertFalse(admin.site.is_registered(Post))


class CopyPostsTests(TestCase):
    def setUp(self):
        self.author = CustomUser.objects.create_user(email="author@example.com")

    def create_post(self, title, content, created=datetime(2024, 10, 23, 17, tzinfo=timezone.utc), excerpt=None):
        post = Post.objects.create(title=title, content=content, excerpt=excerpt, author=self.author)
        Post.objects.filter(pk=post.pk).update(date_created=created)

    def copied(self):
        copy_posts(apps, None)
        return stored_notes()

    def test_each_list_item_becomes_one_plain_text_change(self):
        contents = {
            "<ul><li><p>Added maps. </p></li><li>Fixed names.</li></ul>": ["Added maps.", "Fixed names."],
            "<div> </div><p>&nbsp;</p><ul><li>Added maps.</li></ul>": ["Added maps."],
            "<ul><li>Added&nbsp;maps\n  &amp; &lt;b&gt; tags.</li></ul>": ["Added maps & <b> tags."],
            "<ul><li></li><li><p>&nbsp;</p></li><li>Added maps.</li></ul>": ["Added maps."],
            "<ul><li>Added <strong>map</strong>s.</li></ul>": ["Added maps."],
            "<ul><li><p>Added maps.</p><p>Many.<br>Really.</p></li></ul>": ["Added maps. Many. Really."],
            '<ul><LI class="x">Added maps:<ul><li>one</li><li>two</li></ul></LI></ul>': ["Added maps:", "one", "two"],
            "<p>Added maps.</p><p>Fixed names.</p>": ["Added maps. Fixed names."],
            "<p>Added maps.</p><ul><li></li></ul>": ["Added maps."],
            "<p>&nbsp;</p>": [],
        }
        for content, texts in contents.items():
            with self.subTest(content=content):
                Post.objects.all().delete()
                ReleaseNote.objects.all().delete()
                self.create_post("11/2026", content)
                (changes,) = self.copied().values()
                self.assertEqual([text for _, text in changes], texts)

    def test_the_month_comes_from_the_title_or_else_the_creation_date(self):
        self.create_post(" 9/2026 ", "<ul><li>A</li></ul>")
        self.create_post("11/2026", "<ul><li>B</li></ul>")
        self.create_post("1.0", "<ul><li>C</li></ul>")
        self.create_post("13/2026", "<ul><li>D</li></ul>", created=datetime(2025, 3, 31, tzinfo=timezone.utc))
        self.assertEqual(
            self.copied(),
            {
                date(2026, 11, 1): [("improved", "B")],
                date(2026, 9, 1): [("improved", "A")],
                date(2025, 3, 1): [("improved", "D")],
                date(2024, 10, 1): [("improved", "C")],
            },
        )

    def test_two_posts_in_one_month_become_one_note_oldest_first(self):
        self.create_post("11/2026", "<ul><li>Later</li></ul>", created=datetime(2026, 11, 20, tzinfo=timezone.utc), excerpt="Second")
        self.create_post("November", "<ul><li>Earlier</li></ul>", created=datetime(2026, 11, 2, tzinfo=timezone.utc), excerpt=" First ")
        self.assertEqual(self.copied(), {date(2026, 11, 1): [("improved", "Earlier"), ("improved", "Later")]})
        self.assertEqual(ReleaseNote.objects.get().summary, "First\nSecond")

    def test_text_outside_the_list_goes_to_the_summary(self):
        summaries = {
            "<div>Biomass is new.</div><ul><li>Added maps.</li></ul><p>Enjoy.</p>": "Autumn\nBiomass is new. Enjoy.",
            "<ul><li>Added maps:<ul><li>one</li></ul>for all projects.</li></ul>": "Autumn\nfor all projects.",
            "<div> </div><p>&nbsp;</p><ul><li>Added maps.</li></ul>": "Autumn",
            "<p>Added maps.</p>": "Autumn",
        }
        for content, summary in summaries.items():
            with self.subTest(content=content):
                Post.objects.all().delete()
                ReleaseNote.objects.all().delete()
                self.create_post("11/2026", content, excerpt="Autumn")
                self.copied()
                self.assertEqual(ReleaseNote.objects.get().summary, summary)

    def test_a_post_that_cannot_be_parsed_is_skipped_and_reported(self):
        self.create_post("09/2026", "<a " * 400)
        self.create_post("10/2026", f"<p>&#{'1' * 4301};</p>")
        self.create_post("11/2026", "<ul><li>Added maps.</li></ul>")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.copied(), {date(2026, 11, 1): [("new", "Added maps.")]})
        self.assertIn("09/2026", output.getvalue())
        self.assertIn("10/2026", output.getvalue())

    def test_the_kind_is_guessed_from_the_first_words(self):
        kinds = {
            "Fixed a crash": "fixed",
            "corrected units": "fixed",
            "Removed the old page": "fixed",
            "Minor bug fixes": "fixed",
            "Various minor bug fixes": "fixed",
            "Added maps": "new",
            "Release of the offline tool": "new",
            "Released maps": "new",
            "Introduced maps": "new",
            "Implemented maps": "new",
            "Projects can now be copied": "new",
            "Additional maps": "improved",
            "Improved maps, fixed names": "improved",
        }
        self.create_post("11/2026", "".join(f"<li>{text}</li>" for text in kinds))
        self.assertEqual(self.copied(), {date(2026, 11, 1): [(kind, text) for text, kind in kinds.items()]})

    def test_no_posts_copies_nothing(self):
        self.assertEqual(self.copied(), {})
